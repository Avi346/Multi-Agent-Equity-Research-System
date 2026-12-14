import json
import threading

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from sqlmodel import select

from equity_research import db, graph, llm
from equity_research.db import Claim, Run
from equity_research.graph import resume_research, run_research

TASK = {"goal": "Find revenue for FY27Q2.", "claim_kinds": ["numeric"], "documents": ["results"]}
# round 1 gets three quarters of the total, so a total of 26 lets a 20-call plan through
TOTAL = 26
FINISH_REVIEW = {"content": json.dumps({"decision": "finish", "reason": "Everything needed is verified."})}
PLAN = {"companies": {"hero": {"budget": 10, "tasks": [TASK]}, "tvsmotor": {"budget": 10, "tasks": [TASK]}}}
HERO_CLAIM = {"kind": "numeric", "statement": "Revenue was 14,687.43 crore", "metric_label": "revenue",
              "period": "FY27Q2", "basis": "standalone", "document_id": 1, "page": 1,
              "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}
TVS_CLAIM = HERO_CLAIM | {"statement": "Revenue was 9,999.00 crore", "document_id": 2,
                          "quote": "Revenue from operations 9,999.00", "value": 9999.0}


class Killed(BaseException):
    # like Ctrl+C or a closed laptop: not an Exception, so nothing in our code catches it
    pass


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def reply(call_id, name, arguments):
    return {"content": "", "tool_calls": [tool_call(call_id, name, arguments)]}


def finish_reply():
    return reply("f", "finish", {"summary": "Done, see the claims."})


def claims_by_company():
    found = {}
    with db.get_session() as session:
        for claim in session.exec(select(Claim).order_by(Claim.id)).all():
            found.setdefault(claim.company, []).append(claim.value)
    return found


def run_row(run_id):
    with db.get_session() as session:
        return session.get(Run, run_id)


def test_a_stopped_run_resumes_without_redoing_finished_companies(toolbox, project_dir, monkeypatch):
    hero_saved = threading.Event()

    class WatchedSaver(SqliteSaver):
        def put_writes(self, config, writes, task_id, task_path=""):
            super().put_writes(config, writes, task_id, task_path)
            for channel, value in writes:
                if channel == "results" and value[0]["company"] == "hero":
                    hero_saved.set()
    monkeypatch.setattr(graph, "SqliteSaver", WatchedSaver)

    def first_try(provider, model, messages, agent=None, **kwargs):
        if agent == "supervisor":
            return {"content": json.dumps(PLAN)}
        if agent == "supervisor_review":
            return FINISH_REVIEW
        if agent == "investigator:hero" and len(messages) == 2:
            return reply("h", "write_claim", HERO_CLAIM)
        if agent == "investigator:tvsmotor" and len(messages) == 2:
            return reply("t", "write_claim", TVS_CLAIM)
        if agent == "investigator:tvsmotor":
            # killed half way, once hero's finished job is safely in the checkpoint file
            assert hero_saved.wait(10)
            raise Killed()
        return finish_reply()
    monkeypatch.setattr(llm, "call_llm", first_try)

    with pytest.raises(Killed):
        run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)
    assert run_row(2).status == "running"
    assert claims_by_company() == {"hero": [14687.43], "tvsmotor": [9999.0]}

    called = []

    def second_try(provider, model, messages, agent=None, **kwargs):
        called.append(agent)
        if agent == "supervisor_review":
            return FINISH_REVIEW
        if agent == "investigator:tvsmotor" and len(messages) == 2:
            return reply("t", "write_claim", TVS_CLAIM)
        return finish_reply()
    monkeypatch.setattr(llm, "call_llm", second_try)

    result = resume_research(2)

    # the plan and hero's job were saved, so only tvsmotor runs again, from a clean start
    assert called == ["investigator:tvsmotor", "investigator:tvsmotor", "supervisor_review", "lead", "lead"]
    assert claims_by_company() == {"hero": [14687.43], "tvsmotor": [9999.0]}
    assert [result["results"][0]["company"], result["results"][1]["company"]] == ["hero", "tvsmotor"]
    assert run_row(2).status == "done"
    with pytest.raises(ValueError, match="only a stopped run can be resumed"):
        resume_research(2)


def test_an_error_in_one_company_marks_only_it_incomplete(toolbox, project_dir, monkeypatch):
    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "supervisor":
            return {"content": json.dumps(PLAN)}
        if agent == "supervisor_review":
            return FINISH_REVIEW
        if agent == "investigator:hero" and len(messages) == 2:
            return reply("h", "write_claim", HERO_CLAIM)
        if agent == "investigator:hero":
            raise TypeError("a bug in our code")
        if agent == "verifier:hero" and len(messages) == 2:
            return reply("a", "answer", {"question": 1, "found": True, "value": 14687.43, "unit": "crore",
                                         "document_id": 1, "page": 1, "quote": "Revenue from operations 14,687.43"})
        return finish_reply()
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    result = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL)

    hero, tvs = result["results"]
    assert hero["error"].startswith("TypeError: a bug in our code") and "Traceback" in hero["error"]
    assert tvs["finished"] and tvs["errors"] == []
    run = run_row(result["run_id"])
    assert run.status == "partial" and run.report_data["incomplete"] == ["hero"]
    assert run.incomplete == [{"company": "hero", "round": 1, "stage": "investigator",
                               "error": "TypeError: a bug in our code"}]
    # the claim saved before the error is still checked
    assert hero["verification"]["counts"] == {"verified": 1}


def test_a_reused_run_id_starts_from_nothing(toolbox, project_dir, monkeypatch):
    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "supervisor":
            return {"content": json.dumps(PLAN)}
        if agent == "supervisor_review":
            return FINISH_REVIEW
        return finish_reply()
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)
    first = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)
    with db.get_session() as session:
        session.delete(session.get(Run, first["run_id"]))
        session.commit()

    second = run_research("q", ["hero", "tvsmotor"], ["FY27Q2"], TOTAL, verify=False)

    # SQLite gives the deleted id out again; the old checkpoints under it must not add their results
    assert second["run_id"] == first["run_id"]
    assert len(second["results"]) == 2
