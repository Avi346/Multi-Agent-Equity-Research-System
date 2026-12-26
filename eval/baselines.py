import copy
import json
import math
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import openai
from sqlmodel import select

from equity_research import agents, config, db, graph, lead, llm, report, verifier
from equity_research.db import Claim, Run
from equity_research.normalise import to_basis, to_period
from equity_research.tool_specs import specs_for
from equity_research.tools import company_fy_end, make_tools, pages_read_text, run_tool
from eval import rag

SINGLE_AGENT_PROMPT = Path(__file__).parent / "single_agent.md"
RAG_PROMPT = Path(__file__).parent / "rag.md"
CLOSED_BOOK_PROMPT = Path(__file__).parent / "closed_book.md"
# a question needs at most a few figures per company and period; more than this is not an answer
MAX_CLOSED_BOOK_FIGURES = 60
# the budget fixed in PREREGISTRATION.md, for every system
CALLS_PER_COMPANY = 24
# add_lead is left out: leads are for the supervisor's follow-up rounds, and the single agent has no supervisor
SINGLE_AGENT_TOOLS = ["list_documents", "navigate_tree", "read_page", "search_pages", "get_xbrl_fact",
                      "calculate", "write_claim", "run_python", "finish"]
# RAG and full context answer from the pages they were given, so they have no tool that reads or searches pages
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
        toolboxes[company]["companies"] = companies
        calls_by_company[company] = 0
    return {"run_id": run_id, "name": name, "tools": tools, "companies": list(toolboxes), "toolboxes": toolboxes, "calls_left": budget,
            "calls_by_company": calls_by_company, "finished": False, "closing": False, "free_turns": 0, "last_calls": [], "summary": "",
            "error": ""}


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
    toolbox["closing"] = agent["closing"]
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
    shorter = agents.compact(messages, first_toolbox, len(agent["companies"]))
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
    # the same stopping rules as the investigator: budget, free turns, one closing turn.
    # each investigator has its free turns for one company, so an agent for several companies gets them for each
    free_turns_allowed = agents.MAX_FREE_TURNS * len(agent["companies"])
    turns_left = agent["calls_left"] + free_turns_allowed + 6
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
        calls = agents.turn_calls(message)
        repeated = calls == agent["last_calls"]
        agent["last_calls"] = calls
        for call in message["tool_calls"]:
            name = call["function"]["name"]
            result = run_single_tool(agent, name, call["function"]["arguments"])
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            trace.append({"step": "tool", "name": name, "arguments": call["function"]["arguments"],
                          "result": result})
        if (agent["calls_left"] == calls_before or repeated) and not agent["finished"]:
            agent["free_turns"] += 1
        if agent["finished"] or agent["closing"]:
            break
        if agent["calls_left"] <= 0 or agent["free_turns"] >= free_turns_allowed:
            close(agent, messages, trace)
    return trace


def single_agent_prompt(question: str, agent: dict, periods: list[str], total_budget: int,
                        question_type: str | None) -> str:
    # the same head start our investigators get, for every company at once
    starts = []
    for company, toolbox in agent["toolboxes"].items():
        starts.append(f"### {company}\n\n{agents.head_start(toolbox, periods, question_type)}")
    prompt = SINGLE_AGENT_PROMPT.read_text(encoding="utf-8")
    values = {"{question}": question, "{periods}": ", ".join(periods), "{start}": "\n\n".join(starts),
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
    verification, crash = graph.guarded(verifier.verify_company, company, run_id, "verifier")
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


def rag_prompt(question: str, periods: list[str], pages_note: str, pages: str, total_budget: int,
               question_type: str | None) -> str:
    prompt = RAG_PROMPT.read_text(encoding="utf-8")
    values = {"{question}": question, "{periods}": ", ".join(periods), "{pages_note}": pages_note,
              "{pages}": pages, "{total_budget}": str(total_budget)}
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt + "\n\n# Guides\n\n" + agents.load_skills(question_type)


def give_pages(agent: dict, company: str, pages: list[dict], found_with: str) -> list[list[int]]:
    # the given pages count as read, so claims record how the page reached the model
    toolbox = agent["toolboxes"][company]
    given = []
    for page in pages:
        where = (page["document_id"], page["page"])
        toolbox["seen"].setdefault(where, found_with)
        if where not in toolbox["pages_read"]:
            toolbox["pages_read"].append(where)
        given.append([page["document_id"], page["page"]])
    return given


def run_with_pages(system: str, agent: dict, question: str, periods: list[str], total_budget: int,
                   question_type: str | None) -> list[dict]:
    # RAG and full context differ only in which pages go into the prompt
    blocks = []
    given = {}
    if system == "rag":
        queries = rag.write_queries(question, agent["run_id"])
        for company in agent["companies"]:
            pages = rag.retrieve_for_company(company, periods, queries)
            given[company] = give_pages(agent, company, pages, "rag")
            # the retrieval went through every filing of these periods, so it counts as RAG's search of them;
            # without this RAG could never say that a figure is not disclosed
            for period in rag.normal_periods(company, periods):
                agent["toolboxes"][company]["searched"].append((None, period))
            known = "\n\n".join(agents.on_file(company, periods, question_type))
            blocks.append(f"### {company}\n\n{known}\n\n{rag.pages_text(pages)}")
        note = "A search over each company's filings for these periods found the pages below."
        step = {"step": "retrieval", "queries": queries, "pages": given}
    else:
        dropped = {}
        char_budget = rag.FULL_CONTEXT_CHARS // len(agent["companies"])
        for company in agent["companies"]:
            pages, dropped[company] = rag.full_context_pages(company, periods, char_budget)
            given[company] = give_pages(agent, company, pages, "full_context")
            block = f"### {company}\n\n{rag.pages_text(pages)}"
            if dropped[company]:
                block += f"\n\nLeft out, as they did not fit: {', '.join(dropped[company])}."
            blocks.append(block)
        note = "These are each company's documents for these periods, in full."
        step = {"step": "full_context", "pages": given, "dropped": dropped}
        record_config(agent["run_id"], "dropped", dropped)
    prompt = rag_prompt(question, periods, note, "\n\n".join(blocks), total_budget, question_type)
    return [step] + run_single_agent(agent, prompt)


def record_config(run_id: int, key: str, value) -> None:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        # a JSON column is only saved when it is given a new object
        new_config = dict(run.config)
        new_config[key] = value
        run.config = new_config
        session.add(run)
        session.commit()


def closed_book_prompt(question: str, companies: list[str], periods: list[str], question_type: str | None) -> str:
    prompt = CLOSED_BOOK_PROMPT.read_text(encoding="utf-8")
    values = {"{question}": question, "{companies}": ", ".join(companies), "{periods}": ", ".join(periods)}
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt + "\n\n# Guides\n\n" + agents.load_skills(question_type)


def closed_book_value(item: dict) -> float | None:
    value = item.get("value")
    # True and False are numbers to Python, but never a figure
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        try:
            number = float(value.replace(",", ""))
        except ValueError:
            return None
    else:
        return None
    # JSON allows NaN and Infinity, and so does float("nan"); neither is a figure
    if not math.isfinite(number):
        return None
    return number


def closed_book_claim(item, companies: list[str], run_id: int) -> tuple[Claim | None, str]:
    # the same field checks write_claim makes, except the citation: closed-book has no pages to cite
    if not isinstance(item, dict):
        return None, "an item is not an object"
    company = item.get("company")
    if not isinstance(company, str) or company not in companies:
        return None, f"unknown company {company}"
    metric_label = item.get("metric_label")
    period = item.get("period")
    if not isinstance(metric_label, str) or not metric_label.strip() or not isinstance(period, str):
        return None, f"{company}: an item has no metric_label or period"
    normal_period = to_period(period, company_fy_end(company))
    if normal_period is None:
        return None, f"{company}: could not understand the period {period}"
    basis = item.get("basis")
    if isinstance(basis, str):
        basis = to_basis(basis)
    else:
        basis = None
    claim = Claim(run_id=run_id, company=company, kind="not_disclosed", metric_label=metric_label.strip(),
                  period=normal_period, basis=basis, source="closed_book", status="unsourced",
                  statement=f"{metric_label.strip()} for {normal_period} is not known.")
    if item.get("not_known") is True:
        return claim, ""
    value = closed_book_value(item)
    unit = item.get("unit")
    if value is None or not isinstance(unit, str) or not unit.strip():
        return None, f"{company}: {metric_label} {period} needs a number and a unit, or not_known"
    claim.kind = "numeric"
    claim.value = value
    claim.unit = unit.strip()
    claim.statement = f"{metric_label.strip()} for {normal_period} was {value:,} {unit.strip()}."
    return claim, ""


def parse_closed_book(content: str | None, companies: list[str], run_id: int) -> tuple[list[Claim], list[str]]:
    if not content or "[" not in content or "]" not in content:
        return [], ["the reply has no JSON list"]
    try:
        items = json.loads(content[content.index("["):content.rindex("]") + 1])
    except json.JSONDecodeError:
        return [], ["the reply is not valid JSON"]
    if not isinstance(items, list):
        return [], ["the reply is not a JSON list"]
    claims = []
    problems = []
    for item in items[:MAX_CLOSED_BOOK_FIGURES]:
        claim, problem = closed_book_claim(item, companies, run_id)
        if claim is None:
            problems.append(problem)
        else:
            claims.append(claim)
    if len(items) > MAX_CLOSED_BOOK_FIGURES:
        problems.append(f"only the first {MAX_CLOSED_BOOK_FIGURES} figures were kept")
    return claims, problems


def closed_book_report(question: str, claims: list[Claim], problems: list[str]) -> str:
    note = "Closed-book: answered from the model's memory, with no documents. Nothing here is checked against a filing."
    lines = [f"# {question}", "", note, "", "| Company | Figure | Period | Basis | Value |", "|---|---|---|---|---|"]
    for claim in claims:
        value = "not known"
        if claim.kind == "numeric":
            value = f"{claim.value:,} {claim.unit}"
        lines.append(f"| {claim.company} | {claim.metric_label} | {claim.period} | {claim.basis} | {value} |")
    if problems:
        lines += ["", "Left out of the answer:"]
        for problem in problems:
            lines.append(f"- {problem}")
    return "\n".join(lines)


def run_closed_book(run_id: int, question: str, companies: list[str], periods: list[str],
                    question_type: str | None) -> dict:
    provider, model = config.MAIN_MODEL
    messages = [{"role": "user", "content": closed_book_prompt(question, companies, periods, question_type)}]
    reply = llm.call_llm(provider, model, messages, run_id=str(run_id), agent="closed_book")
    claims, problems = parse_closed_book(reply["content"], companies, run_id)
    numbers = 0
    with db.get_session() as session:
        for claim in claims:
            if claim.kind == "numeric":
                numbers += 1
            session.add(claim)
        run = session.get(Run, run_id)
        run.plan = {"problems": problems}
        run.report = closed_book_report(question, claims, problems)
        session.add(run)
        session.commit()
    agents.save_trace(run_id, "closed_book", [{"step": "llm", "text": reply["content"], "problems": problems}])
    return {"run_id": run_id, "figures": numbers, "not_known": len(claims) - numbers, "problems": problems}


def run_baseline(system: str, question: str, companies: list[str], periods: list[str], total_budget: int,
                 question_type: str | None = None) -> dict:
    if not companies:
        raise ValueError("A run needs at least one company.")
    if len(set(companies)) != len(companies):
        raise ValueError("A company is listed twice.")
    with db.get_session() as session:
        run = Run(question=question, companies=companies, periods=periods,
                  config={"system": system, "total_budget": total_budget, "question_type": question_type,
                          "verify": system != "closed_book"})
        session.add(run)
        session.commit()
        run_id = run.id
    graph.set_status(run_id, "running")
    started = time.time()
    try:
        if system == "closed_book":
            result = run_closed_book(run_id, question, companies, periods, question_type)
            report.save_metrics(run_id, time.time() - started)
            graph.finish_run(run_id)
            return result
        if system == "single_agent":
            agent = make_agent(companies, run_id, total_budget)
            trace = run_single_agent(agent, single_agent_prompt(question, agent, periods, total_budget,
                                                                question_type))
        else:
            agent = make_agent(companies, run_id, total_budget, system, RAG_TOOLS)
            trace = run_with_pages(system, agent, question, periods, total_budget, question_type)
        agents.save_trace(run_id, system, trace)
        # only the single agent reads pages itself, so only it gets the retry that reads them again
        save_round(run_id, agent, verify_all(companies, run_id, system == "single_agent"))
        lead.run_lead(run_id, question_type)
    except openai.APIError as error:
        # a provider that gave up: recorded on the run, as our system's run_graph does, so it can be run again
        report.save_metrics(run_id, time.time() - started)
        graph.mark_failed(run_id, error)
        return {"run_id": run_id, "error": f"{type(error).__name__}: {error}"}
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


SYSTEMS = {"single": "single_agent", "rag": "rag", "full": "full_context", "closed": "closed_book"}
USAGE = ('usage: python -m eval.baselines single|rag|full|closed "question" company1,company2 FY27Q1,FY27Q2 '
         '[A|B] [total_budget]')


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
