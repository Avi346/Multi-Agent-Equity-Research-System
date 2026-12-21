import json
import threading

import httpx
import openai
import pytest
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.agents import supervisor_plan, validate_plan
from equity_research.db import Claim, Document, Run
from equity_research.graph import run_research

# round 1 gets three quarters of the total, so a total of 26 lets a 20-call plan through
TOTAL = 26
FINISH_REVIEW = {"content": json.dumps({"decision": "finish", "reason": "Everything needed is verified."})}
CONCLUSION = {"content": "Revenue was 9,999.00 crore [claim 1]."}
AVAILABLE = {"hero": {"results": ["FY27Q2"], "transcript": ["FY27Q1"]}, "tvsmotor": {"results": ["FY27Q2"]}}


def task(goal="Find revenue for FY27Q2.", kinds=None, documents=None):
    if kinds is None:
        kinds = ["numeric"]
    if documents is None:
        documents = ["results"]
    return {"goal": goal, "claim_kinds": kinds, "documents": documents}


def good_plan():
    return {"companies": {"hero": {"budget": 12, "tasks": [task(), task("Explain the change.", ["quote"],
                                                                         ["transcript"])]},
                          "tvsmotor": {"budget": 8, "tasks": [task()]}}}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def test_a_good_plan_passes():
    assert validate_plan(good_plan(), AVAILABLE, 20) == []


def test_an_unknown_company_is_rejected():
    plan = good_plan()
    plan["companies"]["maruti"] = plan["companies"].pop("tvsmotor")
    errors = validate_plan(plan, AVAILABLE, 20)
    assert "'maruti' is not one of the companies in this run." in errors
    assert "tvsmotor has no plan." in errors


def test_too_many_tasks_are_rejected():
    plan = good_plan()
    plan["companies"]["tvsmotor"]["tasks"] = [task()] * 7
    assert validate_plan(plan, AVAILABLE, 20) == ["tvsmotor needs between 1 and 6 tasks."]


def test_budgets_must_add_up_to_the_total():
    assert validate_plan(good_plan(), AVAILABLE, 30) == ["The budgets add up to 20, but they must add up to 30."]


def test_bad_budgets_are_rejected():
    plan = good_plan()
    plan["companies"]["hero"]["budget"] = True
    plan["companies"]["tvsmotor"]["budget"] = 2
    errors = validate_plan(plan, AVAILABLE, 20)
    assert "hero needs a whole-number budget of at least 5." in errors
    assert "tvsmotor needs a whole-number budget of at least 5." in errors


def test_bad_tasks_are_rejected():
    plan = good_plan()
    plan["companies"]["hero"]["budget"] = 11
    plan["companies"]["tvsmotor"]["budget"] = 9
    plan["companies"]["tvsmotor"]["tasks"] = [task(" "), task(kinds=["guess"]), task(documents=["annual_report"])]
    assert validate_plan(plan, AVAILABLE, 20) == ["tvsmotor task 1 needs a goal.",
                                                  "tvsmotor task 2 has unknown claim kind 'guess'.",
                                                  "tvsmotor task 3 names 'annual_report', which tvsmotor does not have."]


def test_each_task_needs_three_calls():
    plan = good_plan()
    plan["companies"]["tvsmotor"]["tasks"] = [task()] * 3
    message = "tvsmotor has 3 tasks but a budget of 8; give at least 3 calls per task or fewer tasks."
    assert validate_plan(plan, AVAILABLE, 20) == [message]
    plan["companies"]["hero"]["budget"] = 11
    plan["companies"]["tvsmotor"]["budget"] = 9
    assert validate_plan(plan, AVAILABLE, 20) == []


def test_a_goal_with_figures_is_rejected():
    plan = good_plan()
    plan["companies"]["tvsmotor"]["tasks"] = [task("Confirm revenue of 14,687 crore for FY27Q2."),
                                               task("Find revenue for Q2 FY 2026-27, see claim 3.")]
    assert validate_plan(plan, AVAILABLE, 20) == ["tvsmotor task 1 has a number in its goal; name the period but no figures."]


def test_a_reply_that_is_not_a_plan_is_rejected():
    assert validate_plan(None, AVAILABLE, 20) == ['The reply must be JSON with a "companies" object.']


def test_the_supervisor_gets_one_retry_with_the_reasons(toolbox, project_dir, monkeypatch):
    bad = good_plan()
    bad["companies"]["hero"]["budget"] = 50
    replies = [{"content": json.dumps(bad)}, {"content": "```json\n" + json.dumps(good_plan()) + "\n```"}]
    seen = []

    def fake_call_llm(provider, model, messages, **kwargs):
        seen.append(messages)
        return replies.pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    plan = supervisor_plan("How did revenue change?", ["hero", "tvsmotor"], ["FY27Q2"], 20, run_id=1)

    assert plan == good_plan()
    assert "- hero: results (FY27Q2); transcript (FY27Q1)" in seen[0][0]["content"]
    assert "The budgets add up to 58, but they must add up to 20." in seen[1][-1]["content"]


def test_a_plan_rejected_three_times_stops_the_run(toolbox, project_dir, monkeypatch):
    calls = []

    def not_a_plan(*args, **kwargs):
        calls.append(1)
        return {"content": "I would look at revenue."}
    monkeypatch.setattr(llm, "call_llm", not_a_plan)
    with pytest.raises(ValueError, match="supervisor plan rejected"):
        supervisor_plan("How did revenue change?", ["hero", "tvsmotor"], ["FY27Q2"], 20, run_id=1)
    assert len(calls) == 3


def test_a_third_plan_attempt_can_still_start_the_run(toolbox, project_dir, monkeypatch):
    replies = [{"content": ""}, {"content": "I would look at revenue."}, {"content": json.dumps(good_plan())}]

    def fake_call_llm(provider, model, messages, **kwargs):
        return replies.pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)
    plan = supervisor_plan("How did revenue change?", ["hero", "tvsmotor"], ["FY27Q2"], 20, run_id=1)
    assert plan == good_plan()


def test_an_unknown_company_stops_the_run_before_any_llm_call(toolbox, project_dir, monkeypatch):
    def no_llm(*args, **kwargs):
        raise AssertionError("no LLM call expected")
    monkeypatch.setattr(llm, "call_llm", no_llm)
    with pytest.raises(ValueError, match="unknown company or no documents: nobody"):
        supervisor_plan("q", ["hero", "nobody"], ["FY27Q2"], 20, run_id=1)


def test_investigators_run_in_parallel_and_keep_to_their_company(toolbox, project_dir, monkeypatch):
    replies = {
        "supervisor": [{"content": json.dumps(good_plan())}],
        "supervisor_review": [FINISH_REVIEW],
        "lead": [CONCLUSION],
        "investigator:hero": [
            {"content": "", "tool_calls": [tool_call("h1", "read_page", {"document_id": 2, "page": 1})]},
            {"content": "", "tool_calls": [tool_call("h2", "write_claim", {
                "kind": "numeric", "statement": "Revenue was 9,999.00 crore", "metric_label": "revenue",
                "period": "FY27Q2", "basis": "standalone", "document_id": 2, "page": 1,
                "quote": "Revenue from operations 9,999.00", "value": 9999.0, "unit": "crore"})]},
            {"content": "", "tool_calls": [tool_call("h3", "finish", {"summary": "Done."})]},
        ],
        "investigator:tvsmotor": [
            {"content": "", "tool_calls": [tool_call("t1", "write_claim", {
                "kind": "numeric", "statement": "Revenue was 9,999.00 crore", "metric_label": "revenue",
                "period": "FY27Q2", "basis": "standalone", "document_id": 2, "page": 1,
                "quote": "Revenue from operations 9,999.00", "value": 9999.0, "unit": "crore"})]},
            {"content": "", "tool_calls": [tool_call("t2", "finish", {"summary": "Done."})]},
        ],
    }
    seen = {}
    # both investigators must reach their first LLM call before either can go on, so a run
    # that does them one after the other fails here instead of passing
    both_started = threading.Barrier(2, timeout=10)

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent.startswith("investigator") and agent not in seen:
            both_started.wait()
        seen.setdefault(agent, []).append(messages)
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = run_research("How did revenue change?", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)

    hero, tvs = result["results"]
    assert (hero["company"], hero["budget"], hero["finished"]) == ("hero", 12, True)
    assert (tvs["company"], tvs["budget"], tvs["finished"]) == ("tvsmotor", 8, True)
    assert "1. Find revenue for FY27Q2. (save as: numeric; look first in: results)" in seen["investigator:hero"][0][0]["content"]
    assert "2. Explain the change." in seen["investigator:hero"][0][0]["content"]
    assert "2. Explain" not in seen["investigator:tvsmotor"][0][0]["content"]
    # hero tried to read tvsmotor's page and quote it: both must fail
    assert "not one of hero's documents" in seen["investigator:hero"][1][-1]["content"]
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).all()
        run = session.get(Run, result["run_id"])
        assert run.plan == good_plan() and run.status == "done"
        assert len(claims) == 1 and claims[0].company == "tvsmotor"
        for claim in claims:
            assert session.get(Document, claim.document_id).company == claim.company
        # with the verifier off, claims stay pending and no verifier runs; the lead uses them, marked unverified
        assert claims[0].status == "pending" and run.config["verify"] is False
        assert run.lead["conclusion"] == "Revenue was 9,999.00 crore [claim 1]." and run.lead["removed_numbers"] == []
        assert "(not verified)" in run.report
    assert "verifier:tvsmotor" not in seen and tvs["verification"] is None


def test_a_failed_plan_marks_the_run_failed(toolbox, project_dir, monkeypatch):
    def busy(*args, **kwargs):
        # a first try that did get an answer is in the log before the provider gives up
        line = {"time": "2999-01-01 00:00:00", "model": "moonshotai/kimi-k3.1-pro", "run_id": kwargs["run_id"],
                "agent": "supervisor", "prompt_tokens": 100, "completion_tokens": 10, "seconds": 2.0,
                "seconds_rate_limited": 0.0}
        config.LLM_LOG.write_text(json.dumps(line) + "\n", encoding="utf-8")
        raise openai.InternalServerError("busy", response=httpx.Response(503, request=httpx.Request("POST", "https://x")),
                                         body=None)
    monkeypatch.setattr(llm, "call_llm", busy)

    result = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], 20)

    assert result["error"].startswith("InternalServerError")
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        assert run.status == "failed" and run.report.startswith("Stopped: InternalServerError")
        # what a failed run used is kept, and a resume adds to it
        assert run.tokens == 110 and run.seconds_by_stage == {"plan": 2.0}


def test_a_bug_in_our_code_marks_the_run_failed_and_still_shows(toolbox, project_dir, monkeypatch):
    def broken(*args, **kwargs):
        raise TypeError("bad setting")
    monkeypatch.setattr(llm, "call_llm", broken)

    with pytest.raises(TypeError):
        run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], 20)

    with db.get_session() as session:
        run = session.exec(select(Run).order_by(Run.id.desc())).first()
        assert run.status == "failed" and run.report == "Stopped: TypeError: bad setting"


def test_an_investigator_error_marks_the_round_partial(toolbox, project_dir, monkeypatch):
    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "supervisor":
            return {"content": json.dumps(good_plan())}
        if agent == "supervisor_review":
            return FINISH_REVIEW
        if agent == "investigator:hero":
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
        return {"content": "", "tool_calls": [tool_call("t", "finish", {"summary": "Nothing found."})]}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL)

    assert result["results"][0]["error"] and not result["results"][1]["error"]
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        assert run.status == "partial" and run.report_data["incomplete"] == ["hero"]


def test_each_company_is_verified_after_its_investigator(toolbox, project_dir, monkeypatch):
    tvs_claim = {"kind": "numeric", "statement": "Revenue was 9,999.00 crore", "metric_label": "revenue",
                 "period": "FY27Q2", "basis": "standalone", "document_id": 2, "page": 1,
                 "quote": "Revenue from operations 9,999.00", "value": 9999.0, "unit": "crore"}
    tvs_answer = {"question": 1, "found": True, "value": 9999.0, "unit": "crore", "document_id": 2, "page": 1,
                  "quote": "Revenue from operations 9,999.00"}
    replies = {
        "supervisor": [{"content": json.dumps(good_plan())}],
        "supervisor_review": [FINISH_REVIEW],
        "lead": [CONCLUSION],
        "investigator:hero": [{"content": "", "tool_calls": [tool_call("h", "finish", {"summary": "Nothing."})]}],
        "investigator:tvsmotor": [
            {"content": "", "tool_calls": [tool_call("t1", "write_claim", tvs_claim)]},
            {"content": "", "tool_calls": [tool_call("t2", "finish", {"summary": "Done."})]},
        ],
        "verifier:tvsmotor": [
            {"content": "", "tool_calls": [tool_call("v1", "answer", tvs_answer)]},
            {"content": "", "tool_calls": [tool_call("v2", "finish", {"summary": "Answered."})]},
        ],
    }
    order = []

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        order.append(agent)
        return replies[agent].pop(0)
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = run_research("How did revenue change?", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL)

    hero, tvs = result["results"]
    assert hero["verification"]["questions"] == 0 and "verifier:hero" not in order
    assert tvs["verification"]["counts"] == {"verified": 1}
    assert order.index("verifier:tvsmotor") > order.index("investigator:tvsmotor")
    with db.get_session() as session:
        claim = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).one()
        run = session.get(Run, result["run_id"])
        assert claim.status == "verified" and run.status == "done" and run.config["verify"] is True


def test_a_verifier_error_marks_the_round_partial(toolbox, project_dir, monkeypatch):
    claim = {"kind": "numeric", "statement": "Revenue was 9,999.00 crore", "metric_label": "revenue",
             "period": "FY27Q2", "basis": "standalone", "document_id": 2, "page": 1,
             "quote": "Revenue from operations 9,999.00", "value": 9999.0, "unit": "crore"}

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "supervisor":
            return {"content": json.dumps(good_plan())}
        if agent == "supervisor_review":
            return FINISH_REVIEW
        if agent == "verifier:tvsmotor":
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
        if agent == "investigator:tvsmotor" and len(messages) == 2:
            return {"content": "", "tool_calls": [tool_call("t1", "write_claim", claim)]}
        return {"content": "", "tool_calls": [tool_call("f", "finish", {"summary": "Done."})]}
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL)

    assert result["results"][1]["verification"]["error"].startswith("APIConnectionError")
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        saved = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).one()
        assert run.status == "partial" and run.report_data["incomplete"] == ["tvsmotor verifier"]
        assert saved.status == "pending"
