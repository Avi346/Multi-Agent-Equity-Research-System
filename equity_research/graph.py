import operator
import sqlite3
import traceback
from typing import Annotated, TypedDict

import openai
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from sqlmodel import select

from equity_research import agents, config, db, verifier
from equity_research.db import Claim, Run


class ResearchState(TypedDict):
    run_id: int
    question: str
    companies: list[str]
    periods: list[str]
    question_type: str | None
    total_budget: int
    verify: bool
    plan: dict
    # each company job adds its result here; operator.add joins the lists instead of overwriting
    results: Annotated[list[dict], operator.add]


class CompanyJob(TypedDict):
    run_id: int
    company: str
    tasks: list[str]
    budget: int
    question_type: str | None
    verify: bool


def plan_step(state: ResearchState) -> dict:
    plan = agents.supervisor_plan(state["question"], state["companies"], state["periods"],
                                  state["total_budget"], state["run_id"], state["question_type"])
    with db.get_session() as session:
        run = session.get(Run, state["run_id"])
        run.plan = plan
        session.add(run)
        session.commit()
    return {"plan": plan}


def send_companies(state: ResearchState) -> list[Send]:
    jobs = []
    for company, entry in state["plan"]["companies"].items():
        job = {"run_id": state["run_id"], "company": company, "tasks": agents.task_texts(entry),
               "budget": entry["budget"], "question_type": state["question_type"], "verify": state["verify"]}
        jobs.append(Send("company", job))
    return jobs


def clear_company(run_id: int, company: str) -> None:
    # a job stopped half way is run again from the start on resume, so its earlier claims and leads go first
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company)).all()
        for claim in claims:
            session.delete(claim)
        run = session.get(Run, run_id)
        leads = []
        for lead in run.leads:
            if lead["company"] != company:
                leads.append(lead)
        run.leads = leads
        session.add(run)
        session.commit()


def guarded(work, *args) -> tuple[object, str]:
    # an unexpected error in one company (a bug, Docker, the database) must not stop the other companies;
    # it is kept with its traceback and the company is marked incomplete
    try:
        return work(*args), ""
    except Exception as error:  # noqa: BLE001
        return None, f"{type(error).__name__}: {error}\n{traceback.format_exc()}"


def add_error(result: dict, stage: str, error: str) -> None:
    if error:
        result["errors"].append({"stage": stage, "error": error})


def company_step(job: CompanyJob) -> dict:
    company = job["company"]
    run_id = job["run_id"]
    clear_company(run_id, company)
    result = {"company": company, "budget": job["budget"], "summary": "", "calls_used": 0, "finished": False,
              "error": "", "trace_path": None, "verification": None, "retry": None, "errors": []}
    investigated, crash = guarded(agents.investigator, company, job["tasks"], run_id, job["budget"],
                                  job["question_type"])
    if crash:
        result["error"] = crash
    else:
        result.update(investigated)
        result["trace_path"] = str(investigated["trace_path"])
    add_error(result, "investigator", result["error"])
    if not job["verify"]:
        return {"results": [result]}

    # verifying inside the same job lets each company start as soon as its own investigator is done;
    # claims saved before an investigator error are still checked
    result["verification"], crash = guarded(verifier.verify_company, company, run_id)
    if crash:
        add_error(result, "verifier", crash)
    else:
        add_error(result, "verifier", result["verification"]["error"])
    result["retry"], crash = guarded(recheck_disagreed, company, run_id)
    if crash:
        add_error(result, "retry", crash)
    elif result["retry"] is not None:
        add_error(result, "retry", result["retry"]["error"])
        add_error(result, "reverifier", result["retry"]["verification"]["error"])
    return {"results": [result]}


def recheck_disagreed(company: str, run_id: int) -> dict | None:
    # each disagreed claim goes back to the investigator once; whatever it changes is verified again
    claim_ids = verifier.claims_to_retry(company, run_id)
    if not claim_ids:
        return None
    retry = agents.retry_investigator(company, run_id, claim_ids)
    verifier.settle_retry(retry)
    retry["verification"] = verifier.verify_company(company, run_id, trace_name="reverifier")
    verifier.mark_disputed(company, run_id)
    retry["outcomes"] = verifier.retry_outcomes(retry)
    return retry


def join_step(state: ResearchState) -> dict:
    failed = []
    incomplete = []
    for result in state["results"]:
        for problem in result["errors"]:
            name = result["company"]
            if problem["stage"] != "investigator":
                name = f"{name} {problem['stage']}"
            failed.append(name)
            # the first line is enough for the report; the traceback stays in the run's result
            incomplete.append({"company": result["company"], "stage": problem["stage"],
                               "error": problem["error"].splitlines()[0]})
    with db.get_session() as session:
        run = session.get(Run, state["run_id"])
        run.rounds = 1
        run.status = "round_1_done"
        run.incomplete = incomplete
        if failed:
            run.status = "round_1_partial"
            run.report = "Stopped by an error: " + ", ".join(sorted(failed))
        session.add(run)
        session.commit()
    return {}


def build_graph(checkpointer: SqliteSaver | None = None):
    graph = StateGraph(ResearchState)
    graph.add_node("plan", plan_step)
    graph.add_node("company", company_step)
    graph.add_node("join", join_step)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", send_companies, ["company"])
    graph.add_edge("company", "join")
    graph.add_edge("join", END)
    return graph.compile(checkpointer=checkpointer)


def set_status(run_id: int, status: str, report: str = "") -> None:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        run.status = status
        run.report = report
        session.add(run)
        session.commit()


def mark_failed(run_id: int, error: Exception) -> None:
    set_status(run_id, "failed", f"Stopped: {type(error).__name__}: {error}")


def run_graph(run_id: int, start: dict | None) -> dict:
    # the run id names the run's thread in the checkpoint file; with no start state, LangGraph goes on
    # from the last saved step, and company jobs that had finished are not run again
    set_status(run_id, "running")
    connection = sqlite3.connect(config.CHECKPOINT_DB, check_same_thread=False)
    checkpointer = SqliteSaver(connection)
    thread = {"configurable": {"thread_id": str(run_id)}}
    try:
        if start is not None:
            # run ids are reused after runs are deleted, so old checkpoints under this id must go
            checkpointer.delete_thread(str(run_id))
        final = build_graph(checkpointer).invoke(start, thread)
    except (ValueError, openai.APIError) as error:
        # a rejected plan or a provider that gave up: record it so the run is not left running
        mark_failed(run_id, error)
        return {"run_id": run_id, "plan": {}, "results": [], "error": f"{type(error).__name__}: {error}"}
    except Exception as error:
        # a bug in our code: still record the run as failed, then let the error show
        mark_failed(run_id, error)
        raise
    finally:
        connection.close()
    results = []
    for company in sorted(final["companies"]):
        for result in final["results"]:
            if result["company"] == company:
                results.append(result)
    return {"run_id": run_id, "plan": final["plan"], "results": results, "error": ""}


def run_research(question: str, companies: list[str], periods: list[str], total_budget: int,
                 question_type: str | None = None, verify: bool = True) -> dict:
    with db.get_session() as session:
        run = Run(question=question, companies=companies, periods=periods,
                  config={"total_budget": total_budget, "question_type": question_type, "verify": verify})
        session.add(run)
        session.commit()
        run_id = run.id
    start = {"run_id": run_id, "question": question, "companies": companies, "periods": periods,
             "question_type": question_type, "total_budget": total_budget, "verify": verify, "plan": {},
             "results": []}
    return run_graph(run_id, start)


def resume_research(run_id: int) -> dict:
    # only a run that was stopped (killed, or failed and since fixed) can go on
    with db.get_session() as session:
        run = session.get(Run, run_id)
        if run is None:
            raise ValueError(f"There is no run {run_id}.")
        status = run.status
    if status not in ["running", "failed"]:
        raise ValueError(f"Run {run_id} is {status}; only a stopped run can be resumed.")
    return run_graph(run_id, None)
