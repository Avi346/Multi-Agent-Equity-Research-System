import operator
from typing import Annotated, TypedDict

import openai
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from equity_research import agents, db, verifier
from equity_research.db import Run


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


def company_step(job: CompanyJob) -> dict:
    # verifying inside the same job lets each company start as soon as its own investigator is done
    result = agents.investigator(job["company"], job["tasks"], job["run_id"], job["budget"],
                                 job["question_type"])
    result["company"] = job["company"]
    result["budget"] = job["budget"]
    result["trace_path"] = str(result["trace_path"])
    result["verification"] = None
    if job["verify"]:
        result["verification"] = verifier.verify_company(job["company"], job["run_id"])
    return {"results": [result]}


def join_step(state: ResearchState) -> dict:
    failed = []
    for result in state["results"]:
        if result["error"]:
            failed.append(result["company"])
        if result["verification"] is not None and result["verification"]["error"]:
            failed.append(f"{result['company']} verifier")
    with db.get_session() as session:
        run = session.get(Run, state["run_id"])
        run.rounds = 1
        run.status = "round_1_done"
        if failed:
            run.status = "round_1_partial"
            run.report = "Stopped by an error: " + ", ".join(sorted(failed))
        session.add(run)
        session.commit()
    return {}


def build_graph():
    graph = StateGraph(ResearchState)
    graph.add_node("plan", plan_step)
    graph.add_node("company", company_step)
    graph.add_node("join", join_step)
    graph.add_edge(START, "plan")
    graph.add_conditional_edges("plan", send_companies, ["company"])
    graph.add_edge("company", "join")
    graph.add_edge("join", END)
    return graph.compile()


def mark_failed(run_id: int, error: Exception) -> None:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        run.status = "failed"
        run.report = f"Stopped: {type(error).__name__}: {error}"
        session.add(run)
        session.commit()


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
    try:
        final = build_graph().invoke(start)
    except (ValueError, openai.APIError) as error:
        # a rejected plan or a provider that gave up: record it so the run is not left pending
        mark_failed(run_id, error)
        return {"run_id": run_id, "plan": {}, "results": [], "error": f"{type(error).__name__}: {error}"}
    except Exception as error:
        # a bug in our code: still record the run as failed, then let the error show
        mark_failed(run_id, error)
        raise
    results = []
    for company in sorted(companies):
        for result in final["results"]:
            if result["company"] == company:
                results.append(result)
    return {"run_id": run_id, "plan": final["plan"], "results": results, "error": ""}
