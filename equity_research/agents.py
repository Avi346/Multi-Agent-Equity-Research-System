import json
from pathlib import Path
from typing import TypedDict

import openai
from langgraph.graph import END, START, StateGraph
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.db import Claim, XbrlFact
from equity_research.tool_specs import TOOL_SPECS
from equity_research.tools import compute, make_tools, run_tool

OTHER_BASIS = {"consolidated": "standalone", "standalone": "consolidated"}
SKILLS_BY_TYPE = {
    "A": ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated", "finding_one_offs"],
    "B": ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated"],
    None: ["units_and_periods", "standalone_vs_consolidated"],
}
COMPACT_AT_CHARS = 30000
HARD_LIMIT_CHARS = 60000
KEEP_FULL_RESULTS = 2
START_MESSAGE = "Start the investigation."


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


def load_skills(question_type: str | None) -> str:
    texts = []
    for name in SKILLS_BY_TYPE[question_type]:
        texts.append((config.ROOT_DIR / "skills" / f"{name}.md").read_text(encoding="utf-8").strip())
    return "\n\n".join(texts)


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
        total += len(message.get("content") or "")
    return total


def notes_so_far(toolbox: dict) -> str:
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == toolbox["run_id"],
                                                  Claim.company == toolbox["company"])).all()
    lines = ["Notes so far (written by code; older tool results above were shortened):"]
    for claim in claims:
        lines.append(f"- claim {claim.id}: {claim.metric_label}, {claim.period}, {claim.basis or 'basis not given'}, "
                     f"value {claim.value} {claim.unit or ''} (doc {claim.document_id} page {claim.page})")
    pages = []
    for document_id, page in toolbox["pages_read"]:
        pages.append(f"doc {document_id} page {page}")
    lines.append("Pages already read: " + (", ".join(pages) or "none"))
    return "\n".join(lines)


def shorten(message: dict) -> dict:
    first_line = message["content"].splitlines()[0][:120]
    # the tool_call_id must stay: the API needs every tool request to have its answer
    return {"role": "tool", "tool_call_id": message["tool_call_id"],
            "content": f"{first_line} [shortened to save space; call the tool again if you need it]"}


def last_claim_position(messages: list[dict]) -> int:
    last = 0
    for position, message in enumerate(messages):
        for call in message.get("tool_calls") or []:
            if call["function"]["name"] == "write_claim":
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
    message = {"role": "assistant", "content": reply["content"] or ""}
    if reply["tool_calls"]:
        calls = []
        for call in reply["tool_calls"]:
            calls.append({"id": call["id"], "type": "function",
                          "function": {"name": call["function"]["name"],
                                       "arguments": call["function"]["arguments"]}})
        message["tool_calls"] = calls
    return message


def llm_step(state: InvestigatorState) -> dict:
    provider, model = config.MAIN_MODEL
    toolbox = state["toolbox"]
    messages = compact(state["messages"], toolbox)
    try:
        reply = llm.call_llm(provider, model, messages, tools=TOOL_SPECS,
                             run_id=str(toolbox["run_id"]), agent=f"investigator:{toolbox['company']}")
    except openai.APIError as error:
        # the provider gave up after all retries: stop this agent but keep its claims and trace
        toolbox["error"] = f"{type(error).__name__}: {error}"
        return {"trace": state["trace"] + [{"step": "error", "error": toolbox["error"]}]}
    message = assistant_message(reply)
    step = {"step": "llm", "text": message["content"], "tool_calls": message.get("tool_calls", []),
            "history_chars": history_chars(messages)}
    return {"messages": messages + [message], "trace": state["trace"] + [step]}


def tool_step(state: InvestigatorState) -> dict:
    toolbox = state["toolbox"]
    new_messages = []
    new_steps = []
    for call in state["messages"][-1]["tool_calls"]:
        name = call["function"]["name"]
        result = run_tool(toolbox, name, call["function"]["arguments"])
        new_messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        new_steps.append({"step": "tool", "name": name, "arguments": call["function"]["arguments"],
                          "result": result})
    return {"messages": state["messages"] + new_messages, "trace": state["trace"] + new_steps}


def after_llm(state: InvestigatorState) -> str:
    if state["toolbox"]["error"]:
        return END
    if "tool_calls" in state["messages"][-1]:
        return "tools"
    return END


def closing_step(state: InvestigatorState) -> dict:
    state["toolbox"]["closing"] = True
    message = {"role": "user", "content": "Your tool budget is used up. Call finish now with your summary."}
    return {"messages": state["messages"] + [message], "trace": state["trace"] + [{"step": "closing"}]}


def after_tools(state: InvestigatorState) -> str:
    toolbox = state["toolbox"]
    if toolbox["finished"]:
        return END
    if toolbox["calls_left"] > 0:
        return "llm"
    # one last turn so the agent can call finish, then stop whatever it does
    if toolbox["closing"]:
        return END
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
    return graph.compile()


def save_trace(run_id: int, company: str, trace: list[dict]) -> Path:
    path = config.ROOT_DIR / "traces" / f"run_{run_id}_{company}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def investigator(company: str, tasks: list[str], run_id: int, budget: int = 20,
                 question_type: str | None = None) -> dict:
    toolbox = make_tools(company, run_id, budget)
    messages = [{"role": "system", "content": investigator_prompt(company, tasks, question_type)},
                {"role": "user", "content": START_MESSAGE}]
    # each llm turn plus each tool turn is one graph step, so allow two per tool call and some slack
    limit = 2 * budget + 12
    final = build_investigator().invoke({"toolbox": toolbox, "messages": messages, "trace": []},
                                        {"recursion_limit": limit})
    trace_path = save_trace(run_id, company, final["trace"])
    return {"summary": toolbox["summary"], "calls_used": budget - toolbox["calls_left"],
            "finished": toolbox["finished"], "error": toolbox["error"], "trace_path": trace_path}
