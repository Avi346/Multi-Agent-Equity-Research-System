import json

import httpx
import openai
import pytest
from sqlmodel import Session

from equity_research import config, db, llm
from equity_research.agents import investigator, structured_answer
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


@pytest.fixture
def project_dir(tmp_path, monkeypatch):
    (tmp_path / "prompts").mkdir()
    prompt = (config.ROOT_DIR / "prompts" / "investigator.md").read_text(encoding="utf-8")
    (tmp_path / "prompts" / "investigator.md").write_text(prompt, encoding="utf-8")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    return tmp_path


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


def test_investigator_stops_when_the_budget_runs_out(toolbox, project_dir, monkeypatch):
    replies = []
    for number in range(10):
        replies.append({"content": "", "tool_calls": [tool_call(str(number), "list_documents", "{}")]})
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=3)

    assert result["calls_used"] == 3 and not result["finished"]
    assert len(replies) == 6


def test_an_agent_out_of_budget_gets_one_turn_to_finish(toolbox, project_dir, monkeypatch):
    replies = [
        {"content": "", "tool_calls": [tool_call("a", "list_documents", "{}")]},
        {"content": "", "tool_calls": [tool_call("b", "list_documents", "{}")]},
        {"content": "", "tool_calls": [tool_call("c", "finish", '{"summary": "Nothing found, see claim 1."}')]},
    ]
    seen = []
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, seen))

    result = investigator("hero", ["Look around."], run_id=1, budget=2)

    assert result["finished"] and result["summary"] == "Nothing found, see claim 1."
    assert seen[2][-1]["content"] == "Your tool budget is used up. Call finish now with your summary."


def test_investigator_stops_when_the_llm_stops_asking_for_tools(toolbox, project_dir, monkeypatch):
    replies = [{"content": "I think I am done.", "tool_calls": None}]
    monkeypatch.setattr(llm, "call_llm", scripted_llm(replies, []))

    result = investigator("hero", ["Look around."], run_id=1, budget=3)

    assert result["calls_used"] == 0 and not result["finished"]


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
