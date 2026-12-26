import json

import httpx
import openai
from sqlmodel import Session

from equity_research import db, llm
from equity_research.agents import (
    compact,
    investigator,
    investigator_prompt,
    structured_answer,
)
from equity_research.db import XbrlFact


def add_facts(engine, facts):
    with Session(engine) as session:
        for company, basis, period, value, passed in facts:
            session.add(XbrlFact(company=company, period=period, basis=basis, metric="net_profit",
                                 value_crore=value, checks_passed=passed))
        session.commit()


def no_llm(*args, **kwargs):
    raise AssertionError("the structured path must not call an LLM")


def test_net_profit_change_for_three_companies_needs_no_llm(toolbox, monkeypatch):
    monkeypatch.setattr(llm, "call_llm", no_llm)
    add_facts(db.engine, [
        ("hero", "consolidated", "FY27Q1", 1454.0, True), ("hero", "consolidated", "FY27Q2", 1861.0, True),
        ("indiacem", "consolidated", "FY27Q1", -50.0, True), ("indiacem", "consolidated", "FY27Q2", 25.0, True),
        ("jupiter", "standalone", "FY27Q1", 80.0, True), ("jupiter", "standalone", "FY27Q2", 60.0, True),
    ])

    answer = structured_answer(["hero", "indiacem", "jupiter"], "net_profit", ["FY27Q1", "FY27Q2"])

    changes = {}
    for row in answer["rows"]:
        changes[row["company"]] = (row["basis"], row["changes"]["FY27Q1->FY27Q2"])
    assert changes == {"hero": ("consolidated", {"pct": 27.9917, "diff": 407.0}),
                       "indiacem": ("consolidated", {"pct": None, "diff": 75.0}),
                       "jupiter": ("standalone", {"pct": -25.0, "diff": -20.0})}
    assert "| hero | consolidated | 1,454.00 | 1,861.00 | +28.0% |" in answer["table"]
    assert "| indiacem | consolidated | -50.00 | 25.00 | n/m (+75.00 crore) |" in answer["table"]
    assert "| jupiter | standalone | 80.00 | 60.00 | -25.0% |" in answer["table"]


def test_missing_or_failed_facts_are_not_available(toolbox):
    add_facts(db.engine, [("hero", "consolidated", "FY27Q1", 1454.0, True),
                          ("hero", "consolidated", "FY27Q2", 1861.0, False)])

    answer = structured_answer(["hero", "nobody"], "net_profit", ["FY27Q1", "FY27Q2"])

    assert answer["rows"][0]["values"]["FY27Q2"] is None
    assert answer["rows"][0]["changes"]["FY27Q1->FY27Q2"] == {"pct": None, "diff": None}
    assert "| nobody | consolidated | not available | not available | not available |" in answer["table"]


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def scripted_llm(replies, seen):
    def fake_call_llm(provider, model, messages, **kwargs):
        seen.append(list(messages))
        return replies.pop(0)
    return fake_call_llm


def test_investigator_runs_tools_until_finish(toolbox, project_dir, monkeypatch):
    replies = [
        {"content": "", "tool_calls": [tool_call("a", "read_page", '{"document_id": 1, "page": 1}')]},
        {"content": "", "tool_calls": [tool_call("b", "write_claim", json.dumps({
            "kind": "numeric", "statement": "Revenue was 14,687.43 crore", "metric_label": "revenue",
            "period": "FY27Q2", "basis": "standalone", "document_id": 1, "page": 1,
            "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}))]},
        {"content": "", "tool_calls": [tool_call("c", "finish", '{"summary": "Revenue found."}')]},
    ]
    seen = []
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, seen))

    result = investigator("hero", ["Find revenue for FY27Q2."], run_id=1, budget=5)

    assert result["finished"] and result["summary"] == "Revenue found." and result["calls_used"] == 2
    assert "hero" in seen[0][0]["content"] and "1. Find revenue for FY27Q2." in seen[0][0]["content"]
    assert seen[1][-1] == {"role": "tool", "tool_call_id": "a", "content": seen[1][-1]["content"]}
    assert "Claim 1 saved" in seen[2][-1]["content"]
    trace = json.loads(result["trace_path"].read_text(encoding="utf-8"))
    names = []
    for step in trace:
        if step["step"] == "tool":
            names.append(step["name"])
    assert names == ["read_page", "write_claim", "finish"]
    assert result["trace_path"].parent == project_dir / "traces"


XBRL_ARGS = '{"metric": "revenue", "period": "FY27Q2", "basis": "standalone"}'


def test_investigator_stops_when_the_budget_runs_out(toolbox, project_dir, monkeypatch):
    replies = []
    for number in range(10):
        replies.append({"content": "", "tool_calls": [tool_call(str(number), "get_xbrl_fact", XBRL_ARGS)]})
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=3)

    assert result["calls_used"] == 3 and not result["finished"]
    assert len(replies) == 6


def test_refused_reads_are_free_but_cannot_loop_forever(toolbox, project_dir, monkeypatch):
    replies = []
    for number in range(20):
        query = json.dumps({"query": f"revenue {number}"})
        replies.append({"content": "", "tool_calls": [tool_call(str(number), "search_pages", query)]})
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=6)

    # 4 reads before the reserve of 2, then 3 free turns of refused reads, then the closing turn
    assert result["calls_used"] == 4 and not result["finished"]
    assert len(replies) == 20 - 8


def test_sending_the_same_calls_again_and_again_ends_the_reading(toolbox, project_dir, monkeypatch):
    replies = []
    for number in range(20):
        replies.append({"content": "", "tool_calls": [tool_call(str(number), "write_claim", json.dumps({
            "kind": "numeric", "statement": "Revenue was 14,687.43 crore", "metric_label": "revenue",
            "period": "FY27Q2", "basis": "standalone", "document_id": 1, "page": 1,
            "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}))]})
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Find revenue for FY27Q2."], run_id=1, budget=18)

    # the save, three turns that repeat it, then the closing turn; a figure saved twice costs a call
    assert len(replies) == 20 - 5 and result["calls_used"] == 5


def test_a_rejected_finish_cannot_loop_forever(toolbox, project_dir, monkeypatch):
    replies = []
    for number in range(20):
        replies.append({"content": "", "tool_calls": [tool_call(str(number), "finish", '{"summary": "PAT was 45"}')]})
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=20)

    assert result["calls_used"] == 0 and not result["finished"]
    assert len(replies) == 20 - 4


def test_an_agent_out_of_budget_gets_one_turn_to_finish(toolbox, project_dir, monkeypatch):
    replies = [
        {"content": "", "tool_calls": [tool_call("a", "get_xbrl_fact", XBRL_ARGS)]},
        {"content": "", "tool_calls": [tool_call("b", "get_xbrl_fact", XBRL_ARGS)]},
        {"content": "", "tool_calls": [tool_call("c", "finish", '{"summary": "Nothing found, see claim 1."}')]},
    ]
    seen = []
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, seen))

    result = investigator("hero", ["Look around."], run_id=1, budget=2)

    assert result["finished"] and result["summary"] == "Nothing found, see claim 1."
    assert seen[2][-1]["content"] == "Stop working now and call finish with your summary."


def test_a_reply_without_tools_gets_one_turn_to_finish(toolbox, project_dir, monkeypatch):
    replies = [{"content": "I think I am done.", "tool_calls": None},
               {"content": "", "tool_calls": [tool_call("a", "finish", '{"summary": "Done, see claim 1."}')]}]
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=3)

    assert result["finished"] and result["calls_used"] == 0


def test_an_empty_reply_is_not_sent_back_to_the_provider(toolbox, project_dir, monkeypatch):
    replies = [{"content": "", "tool_calls": None},
               {"content": "", "tool_calls": [tool_call("a", "finish", '{"summary": "Done, see claim 1."}')]}]
    seen = []
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, seen))

    result = investigator("hero", ["Look around."], run_id=1, budget=3)

    assert result["finished"]
    assert seen[1][-1] == {"role": "user", "content": "Stop working now and call finish with your summary."}
    for message in seen[1]:
        assert message["role"] != "assistant"


def test_investigator_stops_when_the_llm_keeps_replying_without_tools(toolbox, project_dir, monkeypatch):
    replies = [{"content": "I think I am done.", "tool_calls": None},
               {"content": "Still done.", "tool_calls": None},
               {"content": "never asked", "tool_calls": None}]
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=3)

    assert not result["finished"] and len(replies) == 1


def test_bad_json_arguments_still_cost_a_call(toolbox, project_dir, monkeypatch):
    replies = [
        {"content": "", "tool_calls": [tool_call("a", "read_page", "{document_id: 1")]},
        {"content": "", "tool_calls": [tool_call("b", "finish", '{"summary": "gave up"}')]},
    ]
    seen = []
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, seen))

    result = investigator("hero", ["Read page 1."], run_id=1, budget=5)

    assert "not a valid JSON object" in seen[1][-1]["content"]
    assert result["calls_used"] == 1


def test_a_provider_failure_stops_the_agent_but_keeps_its_work(toolbox, project_dir, monkeypatch):
    calls = []

    def flaky_llm(provider, model, messages, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return {"content": "", "tool_calls": [tool_call("a", "list_documents", "{}")]}
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://example.test"))
    monkeypatch.setattr(llm, "call_llm", flaky_llm)

    result = investigator("hero", ["Look around."], run_id=1, budget=5)

    assert result["error"].startswith("APIConnectionError") and not result["finished"]
    trace = json.loads(result["trace_path"].read_text(encoding="utf-8"))
    assert trace[-1]["step"] == "error" and trace[1]["name"] == "list_documents"


def test_skills_are_loaded_by_question_type(project_dir):
    one_offs = investigator_prompt("hero", ["Find one-offs."], "A")
    volumes = investigator_prompt("hero", ["Find volumes."], "B")
    assert "## Finding one-time items" in one_offs and "## Reading results tables" in one_offs
    assert "## Finding one-time items" not in volumes and "## Reading results tables" in volumes
    assert "## Units and periods" in investigator_prompt("hero", ["Anything."])


def long_history(pages):
    messages = [{"role": "system", "content": "prompt"}, {"role": "user", "content": "Start the investigation."}]
    for number in range(pages):
        call = tool_call(f"c{number}", "read_page", f'{{"document_id": 1, "page": {number}}}')
        messages.append({"role": "assistant", "content": "", "tool_calls": [call]})
        messages.append({"role": "tool", "tool_call_id": f"c{number}",
                         "content": f"Doc 1, page {number}:\n" + "Revenue 14,687.43 " * 600})
    return messages


def test_compaction_shortens_old_pages_and_keeps_the_rest(toolbox):
    toolbox["pages_read"] = [(1, 0), (1, 1)]
    messages = long_history(6)

    compacted = compact(messages, toolbox)

    assert len(compacted) == len(messages)
    assert compacted[0] == messages[0]
    assert "Pages already read: doc 1 page 0, doc 1 page 1" in compacted[1]["content"]
    assert compacted[3]["content"].startswith("Doc 1, page 0: [shortened")
    assert compacted[3]["tool_call_id"] == "c0"
    assert compacted[-1] == messages[-1] and compacted[-3] == messages[-3]
    assert compact(long_history(1), toolbox) == long_history(1)


def test_pages_read_since_the_last_claim_are_kept_until_the_hard_limit(toolbox):
    messages = long_history(2)
    claim_call = tool_call("w", "write_claim", "{}")
    messages.append({"role": "assistant", "content": "", "tool_calls": [claim_call]})
    messages.append({"role": "tool", "tool_call_id": "w", "content": "Claim 1 saved."})
    for message in long_history(3)[2:]:
        messages.append(message)

    compacted = compact(messages, toolbox)

    assert compacted[3]["content"].endswith("call the tool again if you need it]")
    assert compacted[5]["content"].endswith("call the tool again if you need it]")
    assert compacted[9] == messages[9]
    too_long = compact(messages[:6] + long_history(7)[2:], toolbox)
    assert too_long[7]["content"].endswith("call the tool again if you need it]")
