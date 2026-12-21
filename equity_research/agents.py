import json
import re
from pathlib import Path
from typing import TypedDict

import openai
from langgraph.graph import END, START, StateGraph
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.db import Claim, Document, Run, XbrlFact
from equity_research.tool_specs import specs_for
from equity_research.tools import (
    CLAIM_KINDS,
    compute,
    make_tools,
    pages_read_text,
    run_tool,
    unanswered_questions,
    without_labels,
)

OTHER_BASIS = {"consolidated": "standalone", "standalone": "consolidated"}
SKILLS_BY_TYPE = {
    "A": ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated", "finding_one_offs"],
    "B": ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated", "finding_operating_metrics"],
    # free-form questions, and runs with no question type
    None: ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated",
           "reading_management_commentary"],
}
COMPACT_AT_CHARS = 30000
HARD_LIMIT_CHARS = 60000
KEEP_FULL_RESULTS = 2
# turns that cost no tool call (a refused read, a rejected finish) are allowed only a few times
MAX_FREE_TURNS = 3
START_MESSAGE = "Start the investigation."
MAX_TASKS_PER_COMPANY = 6
MIN_COMPANY_BUDGET = 5
# a task needs at least one read and one claim, and a third of the budget is kept for claims
CALLS_PER_TASK = 3
PLAN_ATTEMPTS = 2
# v1 lost a whole run (A05) when the first plan failed twice; a run cannot start without it
FIRST_PLAN_ATTEMPTS = 3
SAVING_TOOLS = ["write_claim", "answer", "revise_claim", "recompute_claim", "keep_claim"]
# the retry budget is set by code, like the verifier's: enough to read two pages and decide, per claim
RETRY_BASE_CALLS = 2
RETRY_CALLS_PER_CLAIM = 3
RETRY_SKILLS = ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated"]
MAX_FOLLOW_UP_ROUNDS = 2


def xbrl_value(session, company: str, metric: str, period: str, basis: str) -> float | None:
    fact = session.exec(select(XbrlFact).where(XbrlFact.company == company, XbrlFact.metric == metric,
                                               XbrlFact.period == period, XbrlFact.basis == basis)).first()
    if fact is None or not fact.checks_passed:
        return None
    return fact.value_crore


def company_values(session, company: str, metric: str, periods: list[str], basis: str) -> tuple[str, dict]:
    for try_basis in [basis, OTHER_BASIS[basis]]:
        values = {}
        found = False
        for period in periods:
            values[period] = xbrl_value(session, company, metric, period, try_basis)
            if values[period] is not None:
                found = True
        if found:
            return try_basis, values
    return basis, values


def period_pairs(periods: list[str]) -> list[tuple[str, str]]:
    pairs = []
    for i in range(1, len(periods)):
        pairs.append((periods[i - 1], periods[i]))
    return pairs


def changes_between(values: dict, periods: list[str]) -> dict:
    changes = {}
    for old, new in period_pairs(periods):
        change = {"pct": None, "diff": None}
        if values[old] is not None and values[new] is not None:
            change["diff"] = compute("diff", values[new], values[old])
            # a % change from a loss or from zero is not meaningful, so only the change in crore is kept
            if values[old] > 0:
                change["pct"] = compute("pct_change", values[old], values[new])
        changes[f"{old}->{new}"] = change
    return changes


def format_number(value: float | None) -> str:
    if value is None:
        return "not available"
    return f"{value:,.2f}"


def format_change(change: dict) -> str:
    if change["pct"] is not None:
        return f"{change['pct']:+.1f}%"
    if change["diff"] is not None:
        return f"n/m ({change['diff']:+,.2f} crore)"
    return "not available"


def answer_table(rows: list[dict], metric: str, periods: list[str]) -> str:
    header = ["Company", "Basis"] + periods
    for old, new in period_pairs(periods):
        header.append(f"Change {old} to {new}")
    lines = [f"{metric} (Rs crore, from XBRL)", "", "| " + " | ".join(header) + " |",
             "|" + "---|" * len(header)]
    for row in rows:
        cells = [row["company"], row["basis"]]
        for period in periods:
            cells.append(format_number(row["values"][period]))
        for change in row["changes"].values():
            cells.append(format_change(change))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def structured_answer(companies: list[str], metric: str, periods: list[str],
                      basis: str = "consolidated") -> dict:
    rows = []
    with db.get_session() as session:
        for company in companies:
            used_basis, values = company_values(session, company, metric, periods, basis)
            rows.append({"company": company, "basis": used_basis, "values": values,
                         "changes": changes_between(values, periods)})
    return {"rows": rows, "table": answer_table(rows, metric, periods)}


class InvestigatorState(TypedDict):
    toolbox: dict
    messages: list[dict]
    trace: list[dict]


def skill_texts(names: list[str]) -> str:
    texts = []
    for name in names:
        texts.append((config.ROOT_DIR / "skills" / f"{name}.md").read_text(encoding="utf-8").strip())
    return "\n\n".join(texts)


def load_skills(question_type: str | None) -> str:
    return skill_texts(SKILLS_BY_TYPE[question_type])


def investigator_prompt(company: str, tasks: list[str], question_type: str | None = None) -> str:
    template = (config.ROOT_DIR / "prompts" / "investigator.md").read_text(encoding="utf-8")
    task_lines = []
    for number, task in enumerate(tasks, start=1):
        task_lines.append(f"{number}. {task}")
    prompt = template.replace("{company}", company).replace("{tasks}", "\n".join(task_lines))
    return prompt + "\n\n# Guides\n\n" + load_skills(question_type)


def history_chars(messages: list[dict]) -> int:
    total = 0
    for message in messages:
        content = message.get("content")
        if content:
            total += len(content)
    return total


def notes_so_far(toolbox: dict) -> str:
    lines = ["Notes so far (written by code; older tool results above were shortened):"]
    if toolbox["role"] == "verifier":
        # only the verifier's own answers: the investigator's claims must never reach it
        for number, found in toolbox["answers"].items():
            if found["found"]:
                lines.append(f"- question {number}: answered")
            else:
                lines.append(f"- question {number}: answered (not found)")
    else:
        with db.get_session() as session:
            claims = session.exec(select(Claim).where(Claim.run_id == toolbox["run_id"],
                                                      Claim.company == toolbox["company"])).all()
        for claim in claims:
            basis = claim.basis
            if not basis:
                basis = "basis not given"
            unit = claim.unit
            if unit is None:
                unit = ""
            lines.append(f"- claim {claim.id} ({claim.status}): {claim.metric_label}, {claim.period}, "
                         f"{basis}, value {claim.value} {unit} "
                         f"(doc {claim.document_id} page {claim.page})")
    lines.append("Pages already read: " + pages_read_text(toolbox))
    return "\n".join(lines)


def shorten(message: dict) -> dict:
    first_line = message["content"].splitlines()[0][:120]
    # the tool_call_id must stay: the API needs every tool request to have its answer
    return {"role": "tool", "tool_call_id": message["tool_call_id"],
            "content": f"{first_line} [shortened to save space; call the tool again if you need it]"}


def last_claim_position(messages: list[dict]) -> int:
    last = 0
    for position, message in enumerate(messages):
        calls = message.get("tool_calls")
        if not calls:
            continue
        for call in calls:
            if call["function"]["name"] in SAVING_TOOLS:
                last = position
    return last


def compact(messages: list[dict], toolbox: dict) -> list[dict]:
    if history_chars(messages) <= COMPACT_AT_CHARS:
        return messages
    tool_positions = []
    for position, message in enumerate(messages):
        if message["role"] == "tool" and len(message["content"]) > 300:
            tool_positions.append(position)
    recent = tool_positions[-KEEP_FULL_RESULTS:]
    # pages read since the last saved claim are probably about to be quoted, so keep them unless the
    # history is far too long
    keep_unsaved = history_chars(messages) <= HARD_LIMIT_CHARS
    since_last_claim = last_claim_position(messages)
    compacted = []
    for position, message in enumerate(messages):
        unsaved = position > since_last_claim
        if position in tool_positions and position not in recent and not (unsaved and keep_unsaved):
            message = shorten(message)
        compacted.append(message)
    compacted[1] = {"role": "user", "content": START_MESSAGE + "\n\n" + notes_so_far(toolbox)}
    return compacted


def assistant_message(reply: dict) -> dict:
    content = reply["content"]
    if content is None:
        content = ""
    message = {"role": "assistant", "content": content}
    if reply["tool_calls"]:
        calls = []
        for call in reply["tool_calls"]:
            kept = {"id": call["id"], "type": "function",
                    "function": {"name": call["function"]["name"], "arguments": call["function"]["arguments"]}}
            if "extra_content" in call:
                kept["extra_content"] = call["extra_content"]
            calls.append(kept)
        message["tool_calls"] = calls
    return message


def is_empty(message: dict) -> bool:
    return "tool_calls" not in message and message["content"].strip() == ""


def llm_step(state: InvestigatorState) -> dict:
    toolbox = state["toolbox"]
    if toolbox["role"] == "verifier":
        provider, model = config.VERIFIER_MODEL
    else:
        provider, model = config.MAIN_MODEL
    messages = compact(state["messages"], toolbox)
    try:
        reply = llm.call_llm(provider, model, messages, tools=specs_for(toolbox["role"]),
                             run_id=str(toolbox["run_id"]), agent=f"{toolbox['role']}:{toolbox['company']}")
    except openai.APIError as error:
        # the provider gave up after all retries: stop this agent but keep its claims and trace
        toolbox["error"] = f"{type(error).__name__}: {error}"
        return {"trace": state["trace"] + [{"step": "error", "error": toolbox["error"]}]}
    message = assistant_message(reply)
    step = {"step": "llm", "text": message["content"], "tool_calls": message.get("tool_calls", []),
            "history_chars": history_chars(messages)}
    # NVIDIA rejects a request whose history holds an empty assistant message (400), so it is not kept
    if is_empty(message):
        return {"messages": messages, "trace": state["trace"] + [step]}
    return {"messages": messages + [message], "trace": state["trace"] + [step]}


def tool_step(state: InvestigatorState) -> dict:
    toolbox = state["toolbox"]
    calls_before = toolbox["calls_left"]
    new_messages = []
    new_steps = []
    for call in state["messages"][-1]["tool_calls"]:
        name = call["function"]["name"]
        result = run_tool(toolbox, name, call["function"]["arguments"])
        new_messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        new_steps.append({"step": "tool", "name": name, "arguments": call["function"]["arguments"],
                          "result": result})
    if toolbox["calls_left"] == calls_before and not toolbox["finished"]:
        toolbox["free_turns"] += 1
    return {"messages": state["messages"] + new_messages, "trace": state["trace"] + new_steps}


def after_llm(state: InvestigatorState) -> str:
    if state["toolbox"]["error"]:
        return END
    if "tool_calls" in state["messages"][-1]:
        return "tools"
    # a reply without tool calls gets one last turn to call finish
    if state["toolbox"]["closing"]:
        return END
    return "closing"


def closing_step(state: InvestigatorState) -> dict:
    toolbox = state["toolbox"]
    toolbox["closing"] = True
    text = "Stop working now and call finish with your summary."
    if toolbox["role"] == "verifier" and unanswered_questions(toolbox):
        text = ("Stop reading now. In this last turn, call answer for every question that has no answer yet "
                "(found false if you did not find it), then call finish.")
    message = {"role": "user", "content": text}
    return {"messages": state["messages"] + [message], "trace": state["trace"] + [{"step": "closing"}]}


def after_tools(state: InvestigatorState) -> str:
    toolbox = state["toolbox"]
    if toolbox["finished"]:
        return END
    # the closing turn is the last one, whatever the agent did in it
    if toolbox["closing"]:
        return END
    if toolbox["calls_left"] > 0 and toolbox["free_turns"] < MAX_FREE_TURNS:
        return "llm"
    return "closing"


def build_investigator():
    graph = StateGraph(InvestigatorState)
    graph.add_node("llm", llm_step)
    graph.add_node("tools", tool_step)
    graph.add_node("closing", closing_step)
    graph.add_edge(START, "llm")
    graph.add_edge("closing", "llm")
    graph.add_conditional_edges("llm", after_llm)
    graph.add_conditional_edges("tools", after_tools)
    # no checkpoints inside an agent: a stopped company job starts again from a clean slate,
    # and its toolbox (with the search index) is not saved after every call
    return graph.compile(checkpointer=False)


def trace_name(name: str, round_number: int) -> str:
    # round 1 keeps the plain name, later rounds get their own files instead of overwriting it
    if round_number > 1:
        return f"{name}_round{round_number}"
    return name


def save_trace(run_id: int, name: str, trace: list[dict]) -> Path:
    path = config.ROOT_DIR / "traces" / f"run_{run_id}_{name}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def run_agent(toolbox: dict, system_prompt: str, budget: int) -> list[dict]:
    # the same tool loop serves the investigator and the verifier; the toolbox's role picks model and tools
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": START_MESSAGE}]
    # each turn is an llm step and a tool step; turns are capped by the budget plus the free turns
    limit = 2 * (budget + MAX_FREE_TURNS) + 12
    final = build_investigator().invoke({"toolbox": toolbox, "messages": messages, "trace": []},
                                        {"recursion_limit": limit})
    return final["trace"]


def investigator(company: str, tasks: list[str], run_id: int, budget: int = 20,
                 question_type: str | None = None, round_number: int = 1) -> dict:
    toolbox = make_tools(company, run_id, budget, round_number=round_number)
    trace = run_agent(toolbox, investigator_prompt(company, tasks, question_type), budget)
    trace_path = save_trace(run_id, trace_name(company, round_number), trace)
    return {"summary": toolbox["summary"], "calls_used": budget - toolbox["calls_left"],
            "finished": toolbox["finished"], "error": toolbox["error"], "trace_path": trace_path}


def claim_reading(claim: Claim) -> str:
    unit = claim.unit
    if unit is None:
        unit = ""
    if claim.kind == "not_disclosed":
        return "that it is not disclosed"
    if claim.kind == "range":
        return f"{claim.value_low} to {claim.value_high} {unit}"
    if claim.kind == "categorical":
        return f"'{claim.label}'"
    return f"{claim.value} {unit}"


def retry_line(claim: Claim) -> str:
    basis = claim.basis
    if not basis:
        basis = "basis not given"
    line = f"- claim {claim.id}: {claim.metric_label}, {claim.period}, {basis}. "
    if claim.source == "computed":
        code_lines = []
        for code_line in claim.code.splitlines():
            code_lines.append("    " + code_line)
        line += f"A computed claim: you got {claim_reading(claim)} from this code:\n" + "\n".join(code_lines)
        line += f"\n  The check: {claim.verifier_note}."
        return line
    line += f"You saved {claim_reading(claim)}"
    if claim.document_id is not None:
        line += f", from doc {claim.document_id} page {claim.page}, quoting \"{claim.quote}\""
    return line + f". The check: {claim.verifier_note}."


def retry_prompt(company: str, claim_ids: list[int]) -> str:
    # the investigator sees what the verifier found; the verifier never sees the investigator's work
    lines = []
    with db.get_session() as session:
        for claim_id in claim_ids:
            lines.append(retry_line(session.get(Claim, claim_id)))
    template = (config.ROOT_DIR / "prompts" / "retry.md").read_text(encoding="utf-8")
    prompt = template.replace("{company}", company).replace("{claims}", "\n".join(lines))
    return prompt + "\n\n# Guides\n\n" + skill_texts(RETRY_SKILLS)


def retry_investigator(company: str, run_id: int, claim_ids: list[int], round_number: int = 1) -> dict:
    budget = RETRY_BASE_CALLS + RETRY_CALLS_PER_CLAIM * len(claim_ids)
    toolbox = make_tools(company, run_id, budget, role="retry", round_number=round_number)
    toolbox["retry_ids"] = list(claim_ids)
    trace = run_agent(toolbox, retry_prompt(company, claim_ids), budget)
    trace_path = save_trace(run_id, trace_name(f"{company}_retry", round_number), trace)
    return {"claims": list(claim_ids), "budget": budget, "calls_used": budget - toolbox["calls_left"],
            "finished": toolbox["finished"], "error": toolbox["error"], "revised": toolbox["revised"],
            "kept": toolbox["kept"], "trace_path": str(trace_path)}


def documents_by_company(companies: list[str]) -> dict:
    available = {}
    with db.get_session() as session:
        for company in companies:
            documents = session.exec(select(Document).where(Document.company == company)
                                     .order_by(Document.doc_type, Document.period)).all()
            available[company] = {}
            for document in documents:
                if document.doc_type not in available[company]:
                    available[company][document.doc_type] = []
                available[company][document.doc_type].append(document.period)
    return available


def documents_text(available: dict) -> str:
    lines = []
    for company, doc_types in available.items():
        parts = []
        for doc_type, periods in doc_types.items():
            parts.append(f"{doc_type} ({', '.join(periods)})")
        lines.append(f"- {company}: {'; '.join(parts)}")
    return "\n".join(lines)


def supervisor_prompt(question: str, available: dict, periods: list[str], total_budget: int,
                      question_type: str | None) -> str:
    prompt = (config.ROOT_DIR / "prompts" / "supervisor.md").read_text(encoding="utf-8")
    values = {
        "{question}": question,
        "{periods}": ", ".join(periods),
        "{documents}": documents_text(available),
        "{total_budget}": str(total_budget),
        "{min_budget}": str(MIN_COMPANY_BUDGET),
        "{max_tasks}": str(MAX_TASKS_PER_COMPANY),
        "{calls_per_task}": str(CALLS_PER_TASK),
    }
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt + "\n\n# Guides the investigators will follow\n\n" + load_skills(question_type)


def parse_plan(text: str | None) -> dict | None:
    # models often wrap JSON in ``` fences or add a line before it, so take the outermost braces
    if text is None:
        return None
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end < start:
        return None
    try:
        plan = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(plan, dict):
        return None
    return plan


def is_list_of_strings(value) -> bool:
    if not isinstance(value, list) or not value:
        return False
    for item in value:
        if not isinstance(item, str):
            return False
    return True


def task_errors(company: str, number: int, task, doc_types: list[str]) -> list[str]:
    where = f"{company} task {number}"
    if not isinstance(task, dict):
        return [f"{where} must be an object with goal, claim_kinds and documents."]
    errors = []
    if not isinstance(task.get("goal"), str) or not task["goal"].strip():
        errors.append(f"{where} needs a goal.")
    elif re.search(r"\d", without_labels(task["goal"])):
        # a figure in the goal would tell the investigator what to find instead of letting it look
        errors.append(f"{where} has a number in its goal; name the period but no figures.")
    if not is_list_of_strings(task.get("claim_kinds")):
        errors.append(f"{where} needs a list of claim_kinds.")
    else:
        for kind in task["claim_kinds"]:
            if kind not in CLAIM_KINDS:
                errors.append(f"{where} has unknown claim kind '{kind}'.")
    if not is_list_of_strings(task.get("documents")):
        errors.append(f"{where} needs a list of documents.")
    else:
        for doc_type in task["documents"]:
            if doc_type not in doc_types:
                errors.append(f"{where} names '{doc_type}', which {company} does not have.")
    return errors


def is_whole_number(value) -> bool:
    # bool is a kind of int in Python, so true would count as 1 without this check
    return isinstance(value, int) and not isinstance(value, bool)


def company_errors(company: str, entry: dict, doc_types: list[str]) -> list[str]:
    errors = []
    budget = entry.get("budget")
    budget_ok = is_whole_number(budget) and budget >= MIN_COMPANY_BUDGET
    if not budget_ok:
        errors.append(f"{company} needs a whole-number budget of at least {MIN_COMPANY_BUDGET}.")
    tasks = entry.get("tasks")
    if not isinstance(tasks, list) or len(tasks) < 1 or len(tasks) > MAX_TASKS_PER_COMPANY:
        errors.append(f"{company} needs between 1 and {MAX_TASKS_PER_COMPANY} tasks.")
        return errors
    if budget_ok and budget < CALLS_PER_TASK * len(tasks):
        errors.append(f"{company} has {len(tasks)} tasks but a budget of {budget}; "
                      f"give at least {CALLS_PER_TASK} calls per task or fewer tasks.")
    for number, task in enumerate(tasks, start=1):
        errors += task_errors(company, number, task, doc_types)
    return errors


def validate_plan(plan: dict | None, available: dict, total_budget: int) -> list[str]:
    if plan is None or not isinstance(plan.get("companies"), dict):
        return ['The reply must be JSON with a "companies" object.']
    entries = plan["companies"]
    errors = []
    for company in entries:
        if company not in available:
            errors.append(f"'{company}' is not one of the companies in this run.")
    budget_sum = 0
    budgets_ok = True
    for company, doc_types in available.items():
        entry = entries.get(company)
        if not isinstance(entry, dict):
            errors.append(f"{company} has no plan.")
            budgets_ok = False
            continue
        errors += company_errors(company, entry, list(doc_types))
        budget = entry.get("budget")
        if is_whole_number(budget) and budget >= MIN_COMPANY_BUDGET:
            budget_sum += budget
        else:
            budgets_ok = False
    # only check the total when every company's budget is valid, or the message would be confusing
    if budgets_ok and budget_sum != total_budget:
        errors.append(f"The budgets add up to {budget_sum}, but they must add up to {total_budget}.")
    return errors


def supervisor_plan(question: str, companies: list[str], periods: list[str], total_budget: int,
                    run_id: int, question_type: str | None = None) -> dict:
    available = documents_by_company(companies)
    for company in companies:
        if not available[company]:
            raise ValueError(f"unknown company or no documents: {company}")
    if total_budget < MIN_COMPANY_BUDGET * len(companies):
        raise ValueError(f"a budget of {total_budget} cannot give {len(companies)} companies "
                         f"{MIN_COMPANY_BUDGET} calls each")
    provider, model = config.MAIN_MODEL
    messages = [{"role": "system", "content": supervisor_prompt(question, available, periods, total_budget,
                                                                question_type)},
                {"role": "user", "content": "Write the plan."}]
    for attempt in range(FIRST_PLAN_ATTEMPTS):
        reply = llm.call_llm(provider, model, messages, run_id=str(run_id), agent="supervisor")
        plan = parse_plan(reply["content"])
        errors = validate_plan(plan, available, total_budget)
        if not errors:
            return plan
        feedback = ("The plan was rejected:\n- " + "\n- ".join(errors)
                    + "\nReply with the whole corrected plan as JSON only.")
        content = reply["content"]
        if content is None:
            content = ""
        messages = messages + [{"role": "assistant", "content": content},
                               {"role": "user", "content": feedback}]
    raise ValueError("supervisor plan rejected: " + "; ".join(errors))


def round_one_budget(total_budget: int) -> int:
    # a quarter of the total is kept for follow-up rounds; calls that round 1 does not use are added to it
    return total_budget - total_budget // 4


def claim_line(claim: Claim) -> str:
    basis = claim.basis
    if not basis:
        basis = "basis not given"
    return f"- claim {claim.id} (round {claim.round}, {claim.status}): {claim.statement} [{claim.period}, {basis}]"


def company_summary(session, run_id: int, company: str, results: list[dict], leads: list[dict]) -> str:
    lines = [f"### {company}"]
    for result in results:
        if result["company"] != company:
            continue
        line = f"Round {result['round']}: {result['calls_used']} of {result['budget']} calls used."
        if result["summary"]:
            line += f" Investigator's summary: {result['summary']}"
        lines.append(line)
        for problem in result["errors"]:
            lines.append(f"Stopped by an error in round {result['round']} ({problem['stage']}): "
                         f"{problem['error'].splitlines()[0]}")
    claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company)
                          .order_by(Claim.id)).all()
    claim_lines = []
    for claim in claims:
        # a superseded claim was replaced by a later one, which is listed instead
        if claim.status != "superseded":
            claim_lines.append(claim_line(claim))
    if not claim_lines:
        claim_lines.append("- no claims")
    lines.append("Claims:")
    lines += claim_lines
    lead_lines = []
    for number, lead in enumerate(leads, start=1):
        if lead["company"] == company and lead["status"] == "open":
            lead_lines.append(f"- lead {number}: {lead['description']} Look in: {lead['where_to_look']}")
    if lead_lines:
        lines.append("Open leads:")
        lines += lead_lines
    return "\n".join(lines)


def review_summary(run_id: int, companies: list[str], results: list[dict]) -> str:
    with db.get_session() as session:
        leads = session.get(Run, run_id).leads
        parts = []
        for company in companies:
            parts.append(company_summary(session, run_id, company, results, leads))
    return "\n\n".join(parts)


def review_prompt(question: str, available: dict, periods: list[str], summary: str, budget_left: int,
                  rounds_left: int, question_type: str | None) -> str:
    prompt = (config.ROOT_DIR / "prompts" / "review.md").read_text(encoding="utf-8")
    values = {
        "{question}": question,
        "{periods}": ", ".join(periods),
        "{documents}": documents_text(available),
        "{summary}": summary,
        "{budget_left}": str(budget_left),
        "{rounds_left}": str(rounds_left),
        "{min_budget}": str(MIN_COMPANY_BUDGET),
        "{max_tasks}": str(MAX_TASKS_PER_COMPANY),
        "{calls_per_task}": str(CALLS_PER_TASK),
    }
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt + "\n\n# Guides the investigators will follow\n\n" + load_skills(question_type)


def lead_errors(company: str, number: int, task, leads: list[dict]) -> list[str]:
    if not isinstance(task, dict) or "lead" not in task:
        return []
    lead = task["lead"]
    where = f"{company} task {number}"
    if not is_whole_number(lead) or lead < 1 or lead > len(leads):
        return [f"{where} names lead {lead}, which does not exist."]
    if leads[lead - 1]["company"] != company:
        return [f"{where} names lead {lead}, which belongs to {leads[lead - 1]['company']}."]
    if leads[lead - 1]["status"] != "open":
        return [f"{where} names lead {lead}, which was already followed."]
    return []


def follow_up_errors(entries, available: dict, budget_left: int, leads: list[dict]) -> list[str]:
    # the same checks as a round-1 plan, except that only some companies need more work
    # and the budgets must fit in what is left instead of adding up to a fixed total
    if not isinstance(entries, dict) or not entries:
        return ['A follow-up needs a "companies" object with at least one company.']
    errors = []
    budget_sum = 0
    for company, entry in entries.items():
        if company not in available:
            errors.append(f"'{company}' is not one of the companies in this run.")
            continue
        if not isinstance(entry, dict):
            errors.append(f"{company} needs a budget and tasks.")
            continue
        errors += company_errors(company, entry, list(available[company]))
        if is_whole_number(entry.get("budget")):
            budget_sum += entry["budget"]
        if isinstance(entry.get("tasks"), list):
            for number, task in enumerate(entry["tasks"], start=1):
                errors += lead_errors(company, number, task, leads)
    if budget_sum > budget_left:
        errors.append(f"The budgets add up to {budget_sum}, but only {budget_left} calls are left.")
    return errors


def validate_review(review: dict | None, available: dict, budget_left: int, leads: list[dict]) -> list[str]:
    if review is None or review.get("decision") not in ["finish", "follow_up"]:
        return ['The reply must be JSON with "decision" set to "finish" or "follow_up".']
    errors = []
    if not isinstance(review.get("reason"), str) or not review["reason"].strip():
        errors.append("Give a reason for the decision.")
    if review["decision"] == "follow_up":
        errors += follow_up_errors(review.get("companies"), available, budget_left, leads)
    return errors


def supervisor_review(question: str, companies: list[str], periods: list[str], run_id: int, summary: str,
                      budget_left: int, rounds_left: int, question_type: str | None = None) -> dict:
    available = documents_by_company(companies)
    with db.get_session() as session:
        leads = session.get(Run, run_id).leads
    provider, model = config.MAIN_MODEL
    messages = [{"role": "system", "content": review_prompt(question, available, periods, summary, budget_left,
                                                            rounds_left, question_type)},
                {"role": "user", "content": "Review the results and decide."}]
    errors = []
    for attempt in range(PLAN_ATTEMPTS):
        try:
            reply = llm.call_llm(provider, model, messages, run_id=str(run_id), agent="supervisor_review")
        except openai.APIError as error:
            # the rounds so far are saved and checked; a review that cannot be had ends the run instead of failing it
            return {"decision": "finish", "reason": f"review failed: {type(error).__name__}: {error}"}
        review = parse_plan(reply["content"])
        errors = validate_review(review, available, budget_left, leads)
        if not errors:
            return review
        feedback = ("The decision was rejected:\n- " + "\n- ".join(errors)
                    + "\nReply with the whole corrected decision as JSON only.")
        content = reply["content"]
        if content is None:
            content = ""
        messages = messages + [{"role": "assistant", "content": content},
                               {"role": "user", "content": feedback}]
    return {"decision": "finish", "reason": "review rejected: " + "; ".join(errors)}


def task_texts(entry: dict) -> list[str]:
    texts = []
    for task in entry["tasks"]:
        texts.append(f"{task['goal'].strip()} (save as: {', '.join(task['claim_kinds'])}; "
                     f"look first in: {', '.join(task['documents'])})")
    return texts
