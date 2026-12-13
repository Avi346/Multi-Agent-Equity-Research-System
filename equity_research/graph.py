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
    round: int
    # the companies to investigate in this round, with their budget and tasks; empty when the run ends
    jobs: dict
    # each company job adds its result here; operator.add joins the lists instead of overwriting
    results: Annotated[list[dict], operator.add]


class CompanyJob(TypedDict):
    run_id: int
    company: str
    round: int
    tasks: list[str]
    budget: int
    question_type: str | None
    verify: bool


def plan_step(state: ResearchState) -> dict:
    budget = agents.round_one_budget(state["total_budget"])
    plan = agents.supervisor_plan(state["question"], state["companies"], state["periods"], budget,
                                  state["run_id"], state["question_type"])
    with db.get_session() as session:
        run = session.get(Run, state["run_id"])
        run.plan = plan
        session.add(run)
        session.commit()
    return {"plan": plan, "round": 1, "jobs": plan["companies"]}


def send_companies(state: ResearchState) -> list[Send] | str:
    if not state["jobs"]:
        return END
    jobs = []
    for company, entry in state["jobs"].items():
        job = {"run_id": state["run_id"], "company": company, "round": state["round"],
               "tasks": agents.task_texts(entry), "budget": entry["budget"],
               "question_type": state["question_type"], "verify": state["verify"]}
        jobs.append(Send("company", job))
    return jobs


def clear_company(run_id: int, company: str, round_number: int) -> None:
    # a job stopped half way is run again from the start on resume, so the claims and leads it already
    # wrote in this round go first; earlier rounds are kept
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.round == round_number)).all()
        for claim in claims:
            session.delete(claim)
        run = session.get(Run, run_id)
        leads = []
        for lead in run.leads:
            if lead["company"] != company or lead["round"] != round_number:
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
    round_number = job["round"]
    clear_company(run_id, company, round_number)
    result = {"company": company, "round": round_number, "budget": job["budget"], "summary": "",
              "calls_used": 0, "finished": False, "error": "", "trace_path": None, "verification": None,
              "retry": None, "errors": []}
    investigated, crash = guarded(agents.investigator, company, job["tasks"], run_id, job["budget"],
                                  job["question_type"], round_number)
    if crash:
        result["error"] = crash
        # how many calls it made before the error is lost, so the whole budget counts as spent
        result["calls_used"] = job["budget"]
    else:
        result.update(investigated)
        result["trace_path"] = str(investigated["trace_path"])
    add_error(result, "investigator", result["error"])
    if not job["verify"]:
        return {"results": [result]}

    # verifying inside the same job lets each company start as soon as its own investigator is done;
    # claims saved before an investigator error are still checked
    result["verification"], crash = guarded(verifier.verify_company, company, run_id, None,
                                            agents.trace_name("verifier", round_number))
    if crash:
        add_error(result, "verifier", crash)
    else:
        add_error(result, "verifier", result["verification"]["error"])
    result["retry"], crash = guarded(recheck_disagreed, company, run_id, round_number)
    if crash:
        add_error(result, "retry", crash)
    elif result["retry"] is not None:
        add_error(result, "retry", result["retry"]["error"])
        add_error(result, "reverifier", result["retry"]["verification"]["error"])
    return {"results": [result]}


def recheck_disagreed(company: str, run_id: int, round_number: int = 1) -> dict | None:
    # each disagreed claim goes back to the investigator once; whatever it changes is verified again
    claim_ids = verifier.claims_to_retry(company, run_id, round_number)
    if not claim_ids:
        return None
    retry = agents.retry_investigator(company, run_id, claim_ids, round_number)
    verifier.settle_retry(retry)
    retry["verification"] = verifier.verify_company(company, run_id, None,
                                                    agents.trace_name("reverifier", round_number))
    verifier.mark_disputed(company, run_id)
    retry["outcomes"] = verifier.retry_outcomes(retry)
    return retry


def join_step(state: ResearchState) -> dict:
    round_number = state["round"]
    calls_used = {}
    incomplete = []
    for result in state["results"]:
        if result["round"] != round_number:
            continue
        calls_used[result["company"]] = result["calls_used"]
        for problem in result["errors"]:
            # the first line is enough for the report; the traceback stays in the run's result
            incomplete.append({"company": result["company"], "round": round_number, "stage": problem["stage"],
                               "error": problem["error"].splitlines()[0]})
    with db.get_session() as session:
        run = session.get(Run, state["run_id"])
        # entries for this round are replaced, so a join run again on resume does not add them twice
        rounds = []
        for entry in run.rounds:
            if entry["round"] != round_number:
                rounds.append(entry)
        rounds.append({"round": round_number, "calls_used": calls_used})
        run.rounds = rounds
        kept = []
        for entry in run.incomplete:
            if entry["round"] != round_number:
                kept.append(entry)
        run.incomplete = kept + incomplete
        session.add(run)
        session.commit()
    return {}


def calls_left(state: ResearchState) -> int:
    used = 0
    for result in state["results"]:
        used += result["calls_used"]
    return state["total_budget"] - used


def decide(state: ResearchState, budget_left: int) -> dict:
    # the limits are checked by code before the supervisor is asked anything
    rounds_left = agents.MAX_FOLLOW_UP_ROUNDS - (state["round"] - 1)
    if rounds_left <= 0:
        return {"decision": "finish", "reason": "no follow-up rounds left"}
    if budget_left < agents.MIN_COMPANY_BUDGET:
        return {"decision": "finish", "reason": f"only {budget_left} tool calls left"}
    summary = agents.review_summary(state["run_id"], state["companies"], state["results"])
    return agents.supervisor_review(state["question"], state["companies"], state["periods"], state["run_id"],
                                    summary, budget_left, rounds_left, state["question_type"])


def followed_leads(review: dict) -> list[int]:
    numbers = []
    if review["decision"] != "follow_up":
        return numbers
    for entry in review["companies"].values():
        for task in entry["tasks"]:
            if "lead" in task:
                numbers.append(task["lead"])
    return numbers


def record_review(run_id: int, round_number: int, review: dict, budget_left: int) -> None:
    lead_numbers = followed_leads(review)
    with db.get_session() as session:
        run = session.get(Run, run_id)
        rounds = []
        for entry in run.rounds:
            updated = dict(entry)
            if entry["round"] == round_number:
                updated.update({"decision": review["decision"], "reason": review["reason"],
                                "budget_left": budget_left, "leads_followed": lead_numbers})
                if review["decision"] == "follow_up":
                    updated["follow_up"] = review["companies"]
            rounds.append(updated)
        run.rounds = rounds
        # new lists, because changing a JSON value in place is not seen as a change and would not be saved
        leads = []
        for number, lead in enumerate(run.leads, start=1):
            updated = dict(lead)
            if number in lead_numbers:
                updated["status"] = "followed"
                updated["followed_in_round"] = round_number + 1
            leads.append(updated)
        run.leads = leads
        session.add(run)
        session.commit()


def recovered(entry: dict, rounds: list[dict], incomplete: list[dict]) -> bool:
    # an error is covered when the same company ran again in a later round without an error
    for later in rounds:
        if later["round"] <= entry["round"] or entry["company"] not in later["calls_used"]:
            continue
        failed_again = False
        for other in incomplete:
            if other["company"] == entry["company"] and other["round"] == later["round"]:
                failed_again = True
        if not failed_again:
            return True
    return False


def unresolved_errors(run: Run) -> list[dict]:
    # Run.incomplete keeps every error as a log; the status and report only count what was never made up
    unresolved = []
    for entry in run.incomplete:
        if not recovered(entry, run.rounds, run.incomplete):
            unresolved.append(entry)
    return unresolved


def finish_run(run_id: int) -> None:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        run.status = "done"
        failed = []
        for entry in unresolved_errors(run):
            name = entry["company"]
            if entry["stage"] != "investigator":
                name = f"{name} {entry['stage']}"
            if entry["round"] > 1:
                name = f"{name} in round {entry['round']}"
            failed.append(name)
        if failed:
            run.status = "partial"
            run.report = "Stopped by an error: " + ", ".join(sorted(failed))
        session.add(run)
        session.commit()


def review_step(state: ResearchState) -> dict:
    budget_left = calls_left(state)
    review = decide(state, budget_left)
    record_review(state["run_id"], state["round"], review, budget_left)
    if review["decision"] == "finish":
        finish_run(state["run_id"])
        return {"jobs": {}}
    return {"jobs": review["companies"], "round": state["round"] + 1}


def build_graph(checkpointer: SqliteSaver | None = None):
    graph = StateGraph(ResearchState)
    graph.add_node("plan", plan_step)
    graph.add_node("company", company_step)
    graph.add_node("join", join_step)
    graph.add_node("review", review_step)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", send_companies, ["company", END])
    graph.add_edge("company", "join")
    graph.add_edge("join", "review")
    # the loop: the review either sends some companies out again or ends the run
    graph.add_conditional_edges("review", send_companies, ["company", END])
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
             "round": 1, "jobs": {}, "results": []}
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
