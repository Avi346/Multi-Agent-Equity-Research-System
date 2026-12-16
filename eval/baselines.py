import copy
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import openai
from sqlmodel import select

from equity_research import agents, config, db, graph, lead, llm, report, verifier
from equity_research.db import Claim, Run
from equity_research.tool_specs import specs_for
from equity_research.tools import make_tools, pages_read_text, run_tool
from eval import rag

SINGLE_AGENT_PROMPT = Path(__file__).parent / "single_agent.md"
RAG_PROMPT = Path(__file__).parent / "rag.md"
# the budget fixed in PREREGISTRATION.md, for every system
CALLS_PER_COMPANY = 24
# add_lead is left out: leads are for the supervisor's follow-up rounds, and the single agent has no supervisor
SINGLE_AGENT_TOOLS = ["list_documents", "navigate_tree", "read_page", "search_pages", "get_xbrl_fact",
                      "calculate", "write_claim", "run_python", "finish"]
# RAG answers from the pages it was given, so it has no tool that reads or searches pages
RAG_TOOLS = ["get_xbrl_fact", "calculate", "write_claim", "run_python", "finish"]
CLOSING_MESSAGE = "Stop working now and call finish with your summary."


def single_agent_specs(companies: list[str], tools: list[str]) -> list[dict]:
    # the investigator's tools, each with a company argument that picks whose documents it works on
    specs = []
    for item in specs_for("investigator"):
        name = item["function"]["name"]
        if name not in tools:
            continue
        item = copy.deepcopy(item)
        if name != "finish":
            parameters = item["function"]["parameters"]
            parameters["properties"]["company"] = {"type": "string", "enum": companies}
            parameters["required"] = ["company"] + parameters["required"]
        specs.append(item)
    return specs


def make_agent(companies: list[str], run_id: int, budget: int, name: str = "single_agent",
               tools: list[str] = SINGLE_AGENT_TOOLS) -> dict:
    # one toolbox per company keeps every tool scoped to one company; the budget is one shared count
    toolboxes = {}
    calls_by_company = {}
    for company in companies:
        toolboxes[company] = make_tools(company, run_id, budget)
        calls_by_company[company] = 0
    return {"run_id": run_id, "name": name, "tools": tools, "companies": list(toolboxes), "toolboxes": toolboxes, "calls_left": budget,
            "calls_by_company": calls_by_company, "finished": False, "closing": False, "free_turns": 0, "summary": "", "error": ""}


def parse_arguments(arguments) -> dict | None:
    if isinstance(arguments, dict):
        return dict(arguments)
    if arguments is None or arguments == "":
        return {}
    try:
        parsed = json.loads(arguments)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    return parsed


def refused(agent: dict, reason: str) -> str:
    # a call the agent got wrong costs one call, as a bad call does in run_tool
    if agent["finished"]:
        return "The investigation is finished. No more tool calls."
    if agent["calls_left"] <= 0:
        return "Budget used up. No more tool calls. Call finish now."
    agent["calls_left"] -= 1
    return f"{reason}\n(tool calls left: {agent['calls_left']})"


def run_single_tool(agent: dict, name: str, arguments) -> str:
    first_company = agent["companies"][0]
    # the investigator's toolbox also allows add_lead, so a tool left out of the specs must be refused here
    if name not in agent["tools"]:
        return refused(agent, f"Unknown tool {name}.")
    if name == "finish":
        # finish needs no company; any toolbox can check the summary
        company = first_company
        args = arguments
    else:
        args = parse_arguments(arguments)
        if args is None:
            return refused(agent, f"The arguments for {name} were not a valid JSON object.")
        company = args.pop("company", None)
        # a list or a number as the company would break the lookup, so only text is looked up
        if not isinstance(company, str) or company not in agent["toolboxes"]:
            return refused(agent, f"Unknown company {company}. Use one of: {', '.join(agent['toolboxes'])}.")
    toolbox = agent["toolboxes"][company]
    # the toolbox works on the shared count, so its reading reserve and budget messages follow the whole budget
    toolbox["calls_left"] = agent["calls_left"]
    toolbox["finished"] = agent["finished"]
    result = run_tool(toolbox, name, args)
    if name != "finish":
        agent["calls_by_company"][company] += agent["calls_left"] - toolbox["calls_left"]
    agent["calls_left"] = toolbox["calls_left"]
    if toolbox["finished"] and not agent["finished"]:
        agent["finished"] = True
        agent["summary"] = toolbox["summary"]
    return result


def single_agent_notes(agent: dict) -> str:
    lines = ["Notes so far (written by code; older tool results above were shortened):"]
    with db.get_session() as session:
        for company, toolbox in agent["toolboxes"].items():
            claims = session.exec(select(Claim).where(Claim.run_id == agent["run_id"], Claim.company == company)
                                  .order_by(Claim.id)).all()
            lines.append(f"{company}:")
            for claim in claims:
                lines.append(agents.claim_line(claim))
            lines.append(f"  pages already read: {pages_read_text(toolbox)}")
    return "\n".join(lines)


def compacted(messages: list[dict], agent: dict) -> list[dict]:
    first_toolbox = agent["toolboxes"][agent["companies"][0]]
    shorter = agents.compact(messages, first_toolbox)
    if shorter is messages:
        return messages
    # the investigator's notes cover one company; the single agent's notes cover all of them
    shorter[1] = {"role": "user", "content": agents.START_MESSAGE + "\n\n" + single_agent_notes(agent)}
    return shorter


def close(agent: dict, messages: list[dict], trace: list[dict]) -> None:
    agent["closing"] = True
    messages.append({"role": "user", "content": CLOSING_MESSAGE})
    trace.append({"step": "closing"})


def run_single_agent(agent: dict, system_prompt: str) -> list[dict]:
    provider, model = config.MAIN_MODEL
    specs = single_agent_specs(agent["companies"], agent["tools"])
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": agents.START_MESSAGE}]
    trace = []
    # the same stopping rules as the investigator: budget, free turns, one closing turn
    turns_left = agent["calls_left"] + agents.MAX_FREE_TURNS + 6
    while turns_left > 0:
        turns_left -= 1
        messages = compacted(messages, agent)
        try:
            reply = llm.call_llm(provider, model, messages, tools=specs, run_id=str(agent["run_id"]),
                                 agent=agent["name"])
        except openai.APIError as error:
            agent["error"] = f"{type(error).__name__}: {error}"
            trace.append({"step": "error", "error": agent["error"]})
            break
        message = agents.assistant_message(reply)
        if not agents.is_empty(message):
            messages.append(message)
        trace.append({"step": "llm", "text": message["content"], "tool_calls": message.get("tool_calls", []),
                      "history_chars": agents.history_chars(messages)})
        if "tool_calls" not in message:
            if agent["closing"]:
                break
            close(agent, messages, trace)
            continue
        calls_before = agent["calls_left"]
        for call in message["tool_calls"]:
            name = call["function"]["name"]
            result = run_single_tool(agent, name, call["function"]["arguments"])
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            trace.append({"step": "tool", "name": name, "arguments": call["function"]["arguments"],
                          "result": result})
        if agent["calls_left"] == calls_before and not agent["finished"]:
            agent["free_turns"] += 1
        if agent["finished"] or agent["closing"]:
            break
        if agent["calls_left"] <= 0 or agent["free_turns"] >= agents.MAX_FREE_TURNS:
            close(agent, messages, trace)
    return trace


def single_agent_prompt(question: str, companies: list[str], periods: list[str], total_budget: int,
                        question_type: str | None) -> str:
    prompt = SINGLE_AGENT_PROMPT.read_text(encoding="utf-8")
    values = {"{question}": question, "{periods}": ", ".join(periods),
              "{documents}": agents.documents_text(agents.documents_by_company(companies)),
              "{total_budget}": str(total_budget)}
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt + "\n\n# Guides\n\n" + agents.load_skills(question_type)


def first_line(error: str) -> str:
    return error.splitlines()[0]


def dispute_disagreed(company: str, run_id: int) -> None:
    # with no retry, a disagreed claim is final, as one still disagreed after a retry is in our system
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.status == "disagreed")).all()
        for claim in claims:
            claim.status = "disputed"
            claim.verifier_note = f"{claim.verifier_note}; no retry in this baseline"
            session.add(claim)
        session.commit()


def verify_one(company: str, run_id: int, retry_disagreed: bool) -> list[dict]:
    # the same checks as our system's company job: verifier, one retry of disagreed claims, verifier again
    problems = []
    verification, crash = graph.guarded(verifier.verify_company, company, run_id, None, "verifier")
    if crash:
        problems.append({"company": company, "round": 1, "stage": "verifier", "error": first_line(crash)})
    elif verification["error"]:
        problems.append({"company": company, "round": 1, "stage": "verifier", "error": verification["error"]})
    # the retry agent reads new pages, so RAG, which has one retrieval pass, gets no retry
    if not retry_disagreed:
        dispute_disagreed(company, run_id)
        return problems
    retry, crash = graph.guarded(graph.recheck_disagreed, company, run_id, 1)
    if crash:
        problems.append({"company": company, "round": 1, "stage": "retry", "error": first_line(crash)})
    elif retry is not None:
        if retry["error"]:
            problems.append({"company": company, "round": 1, "stage": "retry", "error": retry["error"]})
        if retry["verification"]["error"]:
            problems.append({"company": company, "round": 1, "stage": "reverifier",
                             "error": retry["verification"]["error"]})
    return problems


def verify_all(companies: list[str], run_id: int, retry_disagreed: bool) -> list[dict]:
    # companies are checked in parallel, as our system's company jobs are
    with ThreadPoolExecutor(max_workers=len(companies)) as pool:
        found = list(pool.map(verify_one, companies, [run_id] * len(companies),
                              [retry_disagreed] * len(companies)))
    problems = []
    for company_problems in found:
        problems += company_problems
    return problems


def save_round(run_id: int, agent: dict, problems: list[dict]) -> None:
    incomplete = []
    if agent["error"]:
        # an error stops the one agent, so every company's research stopped with it
        for company in agent["toolboxes"]:
            incomplete.append({"company": company, "round": 1, "stage": "investigator",
                               "error": first_line(agent["error"])})
    with db.get_session() as session:
        run = session.get(Run, run_id)
        run.rounds = [{"round": 1, "calls_used": agent["calls_by_company"]}]
        run.incomplete = incomplete + problems
        run.plan = {"summary": agent["summary"]}
        session.add(run)
        session.commit()


def rag_prompt(question: str, periods: list[str], pages: str, total_budget: int,
               question_type: str | None) -> str:
    prompt = RAG_PROMPT.read_text(encoding="utf-8")
    values = {"{question}": question, "{periods}": ", ".join(periods), "{pages}": pages,
              "{total_budget}": str(total_budget)}
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt + "\n\n# Guides\n\n" + agents.load_skills(question_type)


def run_rag(agent: dict, question: str, periods: list[str], total_budget: int,
            question_type: str | None) -> list[dict]:
    queries = rag.write_queries(question, agent["run_id"])
    blocks = []
    retrieved = {}
    for company in agent["companies"]:
        pages = rag.retrieve_for_company(company, periods, queries)
        toolbox = agent["toolboxes"][company]
        retrieved[company] = []
        for page in pages:
            # the given pages count as read, so claims record that retrieval found them
            toolbox["seen"].setdefault((page["document_id"], page["page"]), "rag")
            toolbox["pages_read"].append((page["document_id"], page["page"]))
            retrieved[company].append([page["document_id"], page["page"]])
        blocks.append(f"### {company}\n\n{rag.pages_text(pages)}")
    prompt = rag_prompt(question, periods, "\n\n".join(blocks), total_budget, question_type)
    trace = [{"step": "retrieval", "queries": queries, "pages": retrieved}]
    return trace + run_single_agent(agent, prompt)


def run_baseline(system: str, question: str, companies: list[str], periods: list[str], total_budget: int,
                 question_type: str | None = None) -> dict:
    if not companies:
        raise ValueError("A run needs at least one company.")
    if len(set(companies)) != len(companies):
        raise ValueError("A company is listed twice.")
    with db.get_session() as session:
        run = Run(question=question, companies=companies, periods=periods,
                  config={"system": system, "total_budget": total_budget, "question_type": question_type,
                          "verify": True})
        session.add(run)
        session.commit()
        run_id = run.id
    graph.set_status(run_id, "running")
    started = time.time()
    try:
        if system == "rag":
            agent = make_agent(companies, run_id, total_budget, "rag", RAG_TOOLS)
            trace = run_rag(agent, question, periods, total_budget, question_type)
        else:
            agent = make_agent(companies, run_id, total_budget)
            trace = run_single_agent(agent, single_agent_prompt(question, companies, periods, total_budget,
                                                                question_type))
        agents.save_trace(run_id, system, trace)
        save_round(run_id, agent, verify_all(companies, run_id, system != "rag"))
        lead.run_lead(run_id, question_type)
    except Exception as error:
        graph.mark_failed(run_id, error)
        raise
    report.save_metrics(run_id, time.time() - started)
    report.make_report(run_id)
    graph.finish_run(run_id)
    return {"run_id": run_id, "calls_by_company": agent["calls_by_company"], "calls_left": agent["calls_left"],
            "finished": agent["finished"], "error": agent["error"]}


def run_single_agent_baseline(question: str, companies: list[str], periods: list[str], total_budget: int,
                              question_type: str | None = None) -> dict:
    return run_baseline("single_agent", question, companies, periods, total_budget, question_type)


def run_rag_baseline(question: str, companies: list[str], periods: list[str], total_budget: int,
                     question_type: str | None = None) -> dict:
    return run_baseline("rag", question, companies, periods, total_budget, question_type)


SYSTEMS = {"single": "single_agent", "rag": "rag"}
USAGE = ('usage: python -m eval.baselines single|rag "question" company1,company2 FY27Q1,FY27Q2 [A|B] [total_budget]')


def main() -> None:
    if len(sys.argv) < 5 or sys.argv[1] not in SYSTEMS:
        print(USAGE)
        return
    question = sys.argv[2]
    companies = sys.argv[3].split(",")
    periods = sys.argv[4].split(",")
    question_type = None
    total_budget = CALLS_PER_COMPANY * len(companies)
    for argument in sys.argv[5:]:
        if argument in ["A", "B"]:
            question_type = argument
        else:
            total_budget = int(argument)
    db.create_db()
    result = run_baseline(SYSTEMS[sys.argv[1]], question, companies, periods, total_budget, question_type)
    print(json.dumps(result, indent=2))
    with db.get_session() as session:
        print(session.get(Run, result["run_id"]).report)


if __name__ == "__main__":
    main()
