import json

import httpx
import openai
import pytest
from sqlmodel import select

from equity_research import db, llm
from equity_research.db import Claim, Document, Run
from eval import baselines

TVS_CLAIM = {"company": "tvsmotor", "kind": "numeric", "statement": "Revenue was 9,999.00 crore",
             "metric_label": "revenue", "period": "FY27Q2", "basis": "standalone", "document_id": 2, "page": 1,
             "quote": "Revenue from operations 9,999.00", "value": 9999.0, "unit": "crore"}
TVS_ANSWER = {"question": 1, "found": True, "value": 9999.0, "unit": "crore", "document_id": 2, "page": 1,
              "quote": "Revenue from operations 9,999.00"}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def test_each_call_goes_to_the_named_company_and_stays_scoped(toolbox):
    agent = baselines.make_agent(["hero", "tvsmotor"], run_id=1, budget=10)

    tvs_page = baselines.run_single_tool(agent, "read_page", {"company": "tvsmotor", "document_id": 2, "page": 1})
    # hero's tools still cannot open tvsmotor's document
    crossed = baselines.run_single_tool(agent, "read_page", {"company": "hero", "document_id": 2, "page": 1})

    assert "secret tvs" in tvs_page
    assert "not one of hero's documents" in crossed and "secret tvs" not in crossed
    assert agent["calls_by_company"] == {"hero": 1, "tvsmotor": 1} and agent["calls_left"] == 8


def test_bad_company_tool_or_arguments_cost_one_call(toolbox):
    agent = baselines.make_agent(["hero", "tvsmotor"], run_id=1, budget=10)

    no_company = baselines.run_single_tool(agent, "list_documents", {})
    unknown = baselines.run_single_tool(agent, "list_documents", {"company": "maruti"})
    lead = baselines.run_single_tool(agent, "add_lead", {"company": "hero", "description": "x", "where_to_look": "y"})
    broken = baselines.run_single_tool(agent, "read_page", "{not json")

    assert no_company.startswith("Unknown company None") and unknown.startswith("Unknown company maruti")
    assert lead.startswith("Unknown tool add_lead") and broken.startswith("The arguments for read_page")
    assert agent["calls_left"] == 6 and agent["calls_by_company"] == {"hero": 0, "tvsmotor": 0}
    with db.get_session() as session:
        assert session.get(Run, 1).leads == []


def test_the_budget_is_shared_and_runs_out_for_every_company(toolbox):
    agent = baselines.make_agent(["hero", "tvsmotor"], run_id=1, budget=3)

    baselines.run_single_tool(agent, "list_documents", {"company": "hero"})
    baselines.run_single_tool(agent, "list_documents", {"company": "tvsmotor"})
    baselines.run_single_tool(agent, "write_claim", TVS_CLAIM)
    after_hero = baselines.run_single_tool(agent, "list_documents", {"company": "hero"})
    after_tvs = baselines.run_single_tool(agent, "list_documents", {"company": "tvsmotor"})
    finished = baselines.run_single_tool(agent, "finish", {"summary": "See claim 1."})

    assert after_hero.startswith("Budget used up") and after_tvs.startswith("Budget used up")
    assert agent["calls_left"] == 0 and agent["calls_by_company"] == {"hero": 1, "tvsmotor": 2}
    assert finished.startswith("Investigation finished.") and agent["finished"] and agent["summary"] == "See claim 1."
    assert baselines.run_single_tool(agent, "list_documents", {"company": "hero"}).startswith(
        "The investigation is finished")


def test_the_reading_reserve_follows_the_shared_budget(toolbox):
    # a budget of 6 keeps the last 2 calls for claims, whichever company the first 4 went to
    agent = baselines.make_agent(["hero", "tvsmotor"], run_id=1, budget=6)
    for company in ["hero", "tvsmotor", "hero", "tvsmotor"]:
        baselines.run_single_tool(agent, "list_documents", {"company": company})

    closed = baselines.run_single_tool(agent, "read_page", {"company": "tvsmotor", "document_id": 2, "page": 1})
    saved = baselines.run_single_tool(agent, "write_claim", TVS_CLAIM)

    assert closed.startswith("Reading new pages is closed") and agent["calls_by_company"]["tvsmotor"] == 3
    assert saved.startswith("Claim 1 saved")


def test_the_specs_add_a_company_to_every_tool_but_finish():
    specs = baselines.single_agent_specs(["hero", "tvsmotor"], baselines.SINGLE_AGENT_TOOLS)
    names = []
    for item in specs:
        name = item["function"]["name"]
        names.append(name)
        parameters = item["function"]["parameters"]
        if name == "finish":
            assert "company" not in parameters["properties"]
        else:
            assert parameters["properties"]["company"]["enum"] == ["hero", "tvsmotor"]
            assert parameters["required"][0] == "company"
    assert names == ["list_documents", "navigate_tree", "read_page", "search_pages", "get_xbrl_fact", "calculate",
                     "write_claim", "run_python", "finish"]
    # the shared specs are copied, not changed: the investigator's tools have no company argument
    assert "company" not in baselines.specs_for("investigator")[0]["function"]["parameters"]["properties"]


def test_a_single_agent_run_is_verified_and_reported_like_ours(toolbox, project_dir, monkeypatch):
    replies = {
        "single_agent": [
            {"content": "", "tool_calls": [tool_call("s1", "read_page", {"company": "tvsmotor", "document_id": 2,
                                                                          "page": 1})]},
            {"content": "", "tool_calls": [tool_call("s2", "write_claim", TVS_CLAIM)]},
            {"content": "", "tool_calls": [tool_call("s3", "finish", {"summary": "See claim 1."})]},
        ],
        "verifier:tvsmotor": [
            {"content": "", "tool_calls": [tool_call("v1", "answer", TVS_ANSWER)]},
            {"content": "", "tool_calls": [tool_call("v2", "finish", {"summary": "Answered."})]},
        ],
        "lead": [{"content": "Revenue was 9,999.00 crore [claim 1]."}],
    }
    seen = {}

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        seen.setdefault(agent, []).append({"messages": messages, "tools": kwargs.get("tools")})
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = baselines.run_single_agent_baseline("How did revenue change?", ["hero", "tvsmotor"], ["FY27Q2"], 48)

    prompt = seen["single_agent"][0]["messages"][0]["content"]
    assert "- hero: results (FY27Q2); transcript (FY27Q1)" in prompt and "48 tool calls" in prompt
    assert "# Guides" in prompt and "verifier:hero" not in seen
    assert result["calls_by_company"] == {"hero": 0, "tvsmotor": 2} and result["finished"]
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        claim = session.exec(select(Claim).where(Claim.run_id == run.id)).one()
        assert claim.company == "tvsmotor" and claim.status == "verified"
        assert session.get(Document, claim.document_id).company == "tvsmotor"
        assert run.config["system"] == "single_agent" and run.status == "done"
        assert run.rounds == [{"round": 1, "calls_used": {"hero": 0, "tvsmotor": 2}}]
        assert run.lead["conclusion"] == "Revenue was 9,999.00 crore [claim 1]." and run.report


def test_a_provider_error_stops_the_agent_and_marks_every_company(toolbox, project_dir, monkeypatch):
    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "single_agent":
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
        return {"content": "No claims to write about."}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = baselines.run_single_agent_baseline("q", ["hero", "tvsmotor"], ["FY27Q2"], 48)

    assert result["error"].startswith("APIConnectionError")
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        assert run.status == "partial" and run.report_data["incomplete"] == ["hero", "tvsmotor"]


def test_an_agent_that_stops_calling_tools_gets_one_closing_turn(toolbox, project_dir, monkeypatch):
    calls = []

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "single_agent":
            calls.append(messages[-1]["content"])
            return {"content": "I think I am done.", "tool_calls": []}
        return {"content": "Nothing to conclude."}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = baselines.run_single_agent_baseline("q", ["hero"], ["FY27Q2"], 24)

    assert len(calls) == 2 and calls[1] == baselines.CLOSING_MESSAGE and not result["finished"]


def test_an_empty_reply_is_not_sent_back_to_the_provider(toolbox, project_dir, monkeypatch):
    seen = []

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "single_agent":
            seen.append(list(messages))
            return {"content": "  ", "tool_calls": []}
        return {"content": "Nothing to conclude."}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    baselines.run_single_agent_baseline("q", ["hero"], ["FY27Q2"], 24)

    assert len(seen) == 2 and seen[1][-1]["content"] == baselines.CLOSING_MESSAGE
    for message in seen[1]:
        assert message["role"] != "assistant"


def test_a_company_that_is_not_text_is_refused(toolbox):
    agent = baselines.make_agent(["hero"], run_id=1, budget=5)

    result = baselines.run_single_tool(agent, "list_documents", {"company": ["hero"]})

    assert result.startswith("Unknown company ['hero']") and agent["calls_left"] == 4


def test_a_company_listed_twice_is_refused_before_any_llm_call(toolbox, project_dir, monkeypatch):
    def no_llm(*args, **kwargs):
        raise AssertionError("no LLM call expected")
    monkeypatch.setattr(llm, "call_llm", no_llm)

    with pytest.raises(ValueError):
        baselines.run_single_agent_baseline("q", ["hero", "hero"], ["FY27Q2"], 48)
