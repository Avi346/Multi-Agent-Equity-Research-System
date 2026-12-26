import json
from types import SimpleNamespace

import httpx
import openai
from conftest import RESULTS_PAGE
from sqlmodel import select

from equity_research import config, db, llm, sandbox
from equity_research.db import Claim, Run
from equity_research.graph import recheck_disagreed, run_research
from equity_research.tools import make_tools, run_tool
from equity_research.verifier import claims_to_retry, verify_company

WRONG_COLUMN = {"kind": "numeric", "statement": "Revenue was 12,500.10 crore in the quarter",
                "metric_label": "Revenue from operations", "period": "FY27Q2", "basis": "standalone",
                "document_id": 1, "page": 1, "quote": "Revenue from operations 14,687.43 12,500.10",
                "value": 12500.10, "unit": "crore"}
REVISION = {"claim_id": 1, "kind": "numeric", "statement": "Revenue was 14,687.43 crore in the quarter",
            "document_id": 1, "page": 1, "quote": "Revenue from operations 14,687.43", "value": 14687.43,
            "unit": "crore"}
NOTE = "the verifier found 14687.43 crore (doc 1 page 1)"
RIGHT_COLUMN = WRONG_COLUMN | {"statement": "Revenue was 14,687.43 crore in the quarter", "value": 14687.43}
WRONG_REVISION = REVISION | {"statement": "Revenue was 12,500.10 crore in the quarter",
                             "quote": "Revenue from operations 14,687.43 12,500.10", "value": 12500.10}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def reply(call_id, name, arguments):
    return {"content": "", "tool_calls": [tool_call(call_id, name, arguments)]}


def finish_reply():
    return reply("f", "finish", {"summary": "Done, see the claims."})


def verifier_replies(value, quote):
    return [reply("r", "read_page", {"document_id": 1, "page": 1}),
            reply("a", "answer", {"question": 1, "found": True, "value": value, "unit": "crore",
                                  "document_id": 1, "page": 1, "quote": quote}),
            finish_reply()]


def fake_agents(replies, seen):
    # replies are kept per agent; an agent with no replies listed was not expected to run
    def call(provider, model, messages, tools=None, agent=None, **kwargs):
        seen.setdefault(agent, []).append({"messages": list(messages), "tools": tools})
        return replies[agent].pop(0)
    return call


def disagree(claim_id, note=NOTE):
    with db.get_session() as session:
        claim = session.get(Claim, claim_id)
        claim.status = "disagreed"
        claim.verifier_note = note
        if note == NOTE:
            claim.verifier_value = 14687.43
            claim.verifier_document_id = 1
            claim.verifier_page = 1
        session.add(claim)
        session.commit()


def all_claims():
    with db.get_session() as session:
        return session.exec(select(Claim).order_by(Claim.id)).all()


def statuses():
    found = []
    for claim in all_claims():
        found.append(claim.status)
    return found


def tool_names(tools):
    names = []
    for item in tools:
        names.append(item["function"]["name"])
    return sorted(names)


def told(call):
    return call["messages"][0]["content"] + call["messages"][1]["content"]


def test_a_revised_claim_is_verified_again(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    disagree(1)
    replies = {"retry:hero": [reply("r", "read_page", {"document_id": 1, "page": 1}),
                              reply("v", "revise_claim", REVISION), finish_reply()],
               "verifier:hero": verifier_replies(14687.43, "Revenue from operations 14,687.43")}
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, seen))

    result = recheck_disagreed("hero", run_id=1)

    retry_prompt = told(seen["retry:hero"][0])
    assert "- claim 1: Revenue from operations, FY27Q2, standalone. You saved 12500.1 crore, from doc 1 page 1" in retry_prompt
    assert f"The check: {NOTE}." in retry_prompt
    assert tool_names(seen["retry:hero"][0]["tools"]) == ["finish", "get_xbrl_fact", "keep_claim", "list_documents",
                                                          "navigate_tree", "read_page", "recompute_claim",
                                                          "revise_claim", "search_pages"]
    # the second check is as blind as the first: apart from the filing page itself, it sees neither reading
    second_check = told(seen["verifier:hero"][0]).replace(RESULTS_PAGE, "")
    for figure in ["12,500.10", "12500.1", "14,687.43", "14687.43"]:
        assert figure not in second_check
    old, new = all_claims()
    assert (old.status, old.retries) == ("superseded", 1) and old.verifier_note == f"{NOTE}; replaced by claim 2"
    assert (new.status, new.retries, new.replaces, new.value) == ("verified", 1, 1, 14687.43)
    assert (new.metric_label, new.period, new.basis) == ("Revenue from operations", "FY27Q2", "standalone")
    assert result["outcomes"] == [{"claim": 1, "action": "revised", "old_value": 12500.1, "verifier_value": 14687.43,
                                   "new_claim": 2, "new_value": 14687.43, "status": "verified"}]
    assert result["trace_path"].endswith("run_1_hero_retry.json")
    assert result["verification"]["trace_path"].endswith("run_1_hero_reverifier.json")


def test_a_revision_the_verifier_still_disagrees_with_is_disputed(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    disagree(1)
    replies = {"retry:hero": [reply("v", "revise_claim", REVISION), finish_reply()],
               "verifier:hero": verifier_replies(980.00, "Net profit for the period (1,203.50) 980.00")}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, {}))

    result = recheck_disagreed("hero", run_id=1)

    # three looks, three figures: nothing to settle it with
    assert statuses() == ["superseded", "disputed"]
    assert all_claims()[1].verifier_note.endswith("; still disagreed after the retry")
    assert result["outcomes"][0]["status"] == "disputed"
    # one retry only: nothing is left to send back
    assert claims_to_retry("hero", run_id=1) == []
    assert recheck_disagreed("hero", run_id=1) is None


def test_a_replaced_claim_comes_back_when_the_second_check_finds_it(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", RIGHT_COLUMN)
    disagree(1, note="the verifier found 12500.1 crore (doc 1 page 1)")
    replies = {"retry:hero": [reply("v", "revise_claim", WRONG_REVISION), finish_reply()],
               "verifier:hero": verifier_replies(14687.43, "Revenue from operations 14,687.43")}
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, seen))

    result = recheck_disagreed("hero", run_id=1)

    # the second check still knows neither figure, apart from the filing page itself
    second_check = told(seen["verifier:hero"][0]).replace(RESULTS_PAGE, "")
    for figure in ["12,500.10", "12500.1", "14,687.43", "14687.43"]:
        assert figure not in second_check
    original, revision = all_claims()
    assert (original.status, original.value, original.verifier_value) == ("verified", 14687.43, 14687.43)
    assert "replaced by claim 2; brought back, the second check agrees: the verifier found 14687.43" in original.verifier_note
    assert revision.status == "superseded" and revision.verifier_note.endswith("; claim 1 was brought back")
    assert (result["outcomes"][0]["action"], result["outcomes"][0]["status"]) == ("brought back", "verified")
    assert recheck_disagreed("hero", run_id=1) is None


def test_the_second_check_is_not_the_first_one_played_back(toolbox, project_dir, monkeypatch):
    # the real call_llm with its saved replies; only the provider behind it is faked
    waiting = (verifier_replies(12500.10, "Revenue from operations 14,687.43 12,500.10")
               + [reply("v", "revise_claim", WRONG_REVISION), finish_reply()]
               + verifier_replies(14687.43, "Revenue from operations 14,687.43"))

    def next_reply(**request):
        return waiting.pop(0)

    def fake_client(provider):
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=next_reply)))

    def already_read(message):
        return message, {"prompt_tokens": 0, "completion_tokens": 0}
    monkeypatch.setattr(config, "CACHE_DIR", project_dir / "cache")
    monkeypatch.setattr(llm, "get_client", fake_client)
    monkeypatch.setattr(llm, "read_stream", already_read)
    run_tool(toolbox, "write_claim", RIGHT_COLUMN)

    verify_company("hero", run_id=1)
    assert statuses() == ["disagreed"]
    recheck_disagreed("hero", run_id=1)

    assert waiting == []
    assert statuses() == ["verified", "superseded"]


def test_a_result_made_from_a_dropped_revision_is_not_used(toolbox, project_dir, monkeypatch):
    def fake_sandbox(code, inputs):
        return {"ok": True, "stdout": "", "result": inputs["a"] - inputs["b"], "error": ""}
    monkeypatch.setattr(sandbox, "run_python", fake_sandbox)
    run_tool(toolbox, "write_claim", RIGHT_COLUMN)
    change = {"code": "result = inputs['a'] - inputs['b']", "statement": "Revenue change",
              "inputs": {"a": "claim 1", "b": "xbrl revenue FY27Q1 standalone"}}
    run_tool(toolbox, "run_python", change | {"metric_label": "revenue change", "period": "FY27Q2", "unit": "crore",
                                              "basis": "standalone"})
    disagree(1, note="the verifier found 12500.1 crore (doc 1 page 1)")
    disagree(2, note="its input claim 1 was disagreed by the verifier")
    from_revision = change | {"claim_id": 2, "inputs": change["inputs"] | {"a": "claim 3"}}
    replies = {"retry:hero": [reply("v", "revise_claim", WRONG_REVISION),
                              reply("c", "recompute_claim", from_revision), finish_reply()],
               "verifier:hero": verifier_replies(14687.43, "Revenue from operations 14,687.43")}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, {}))

    recheck_disagreed("hero", run_id=1)

    assert statuses() == ["verified", "superseded", "superseded", "unconfirmed"]


def test_a_kept_claim_is_disputed_without_a_second_check(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    disagree(1)
    replies = {"retry:hero": [reply("k1", "keep_claim", {"claim_id": 1, "reason": "Doc 1 page 1 prints it."}),
                              reply("k2", "keep_claim", {"claim_id": 1, "reason": "It is the quarter column."}),
                              finish_reply()]}
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, seen))

    result = recheck_disagreed("hero", run_id=1)

    assert "keep numbers out of the reason" in seen["retry:hero"][1]["messages"][-1]["content"]
    claim = all_claims()[0]
    assert (claim.status, claim.retries) == ("disputed", 1)
    assert claim.verifier_note == f"{NOTE}; kept by the investigator: It is the quarter column."
    assert result["verification"]["questions"] == 0 and "verifier:hero" not in seen
    assert result["outcomes"][0]["action"] == "kept"


def test_a_claim_with_no_decision_is_disputed(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    disagree(1)
    monkeypatch.setattr(llm, "call_llm", fake_agents({"retry:hero": [finish_reply()]}, {}))

    result = recheck_disagreed("hero", run_id=1)

    claim = all_claims()[0]
    assert (claim.status, claim.verifier_note) == ("disputed", f"{NOTE}; no decision in the retry")
    assert result["outcomes"][0]["action"] == "no decision"


def test_a_provider_error_in_the_retry_leaves_the_claim_for_later(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    disagree(1)

    def failing(*args, **kwargs):
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(llm, "call_llm", failing)

    result = recheck_disagreed("hero", run_id=1)

    assert result["error"].startswith("APIConnectionError")
    # it never had its look again, so it is not called disputed and can still be retried
    assert (all_claims()[0].status, all_claims()[0].retries) == ("disagreed", 0)
    assert claims_to_retry("hero", run_id=1) == [1]


def test_retry_tools_only_change_the_listed_claims(toolbox):
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    disagree(1)
    run_tool(toolbox, "write_claim", WRONG_COLUMN | {"value": 14687.43, "statement": "Revenue was 14,687.43 crore"})
    retry = make_tools("hero", run_id=1, budget=20, role="retry")
    retry["retry_ids"] = [1]

    assert run_tool(retry, "write_claim", WRONG_COLUMN).startswith("Unknown tool write_claim")
    assert "claim 2 is not one of the claims to recheck" in run_tool(retry, "revise_claim", REVISION | {"claim_id": 2})
    assert "claim_id must be a claim number" in run_tool(retry, "keep_claim", {"claim_id": "one", "reason": "r"})
    same = run_tool(retry, "revise_claim", REVISION | {"value": 12500.10, "quote": WRONG_COLUMN["quote"],
                                                       "statement": "Revenue was 12,500.10 crore"})
    assert "same reading as claim 1" in same
    assert "not on page 1" in run_tool(retry, "revise_claim", REVISION | {"quote": "Revenue was 14,687.43 crore"})
    assert "Use revise_claim" in run_tool(retry, "recompute_claim", {"claim_id": 1, "code": "result = inputs['a']",
                                                                     "inputs": {"a": "claim 2"}, "statement": "s"})
    half_year = REVISION | {"printed_period": "Half year ended 30.09.2026"}
    assert "is FY27H1, not FY27Q2" in run_tool(retry, "revise_claim", half_year)
    assert "Claim 3 saved in place of claim 1" in run_tool(retry, "revise_claim", REVISION)
    assert "already revised or kept" in run_tool(retry, "revise_claim", REVISION)
    assert "already revised or kept" in run_tool(retry, "keep_claim", {"claim_id": 1, "reason": "right"})
    assert "keep numbers out of the summary" in run_tool(retry, "finish", {"summary": "Revised to 14,687.43."})
    assert statuses() == ["superseded", "pending", "pending"]


def test_a_computed_claim_is_recomputed_from_the_revised_input(toolbox, project_dir, monkeypatch):
    def fake_sandbox(code, inputs):
        return {"ok": True, "stdout": "", "result": inputs["a"] - inputs["b"], "error": ""}
    monkeypatch.setattr(sandbox, "run_python", fake_sandbox)
    run_tool(toolbox, "write_claim", WRONG_COLUMN)
    code = "result = inputs['a'] - inputs['b']"
    run_tool(toolbox, "run_python", {"code": code, "inputs": {"a": "claim 1", "b": "xbrl revenue FY27Q1 standalone"},
                                     "statement": "Revenue change", "metric_label": "revenue change",
                                     "period": "FY27Q2", "unit": "crore", "basis": "standalone"})
    disagree(1)
    disagree(2, note="its input claim 1 was disagreed by the verifier")
    recompute = {"claim_id": 2, "code": code, "statement": "Revenue change",
                 "inputs": {"a": "claim 1", "b": "xbrl revenue FY27Q1 standalone"}}
    replies = {"retry:hero": [reply("v", "revise_claim", REVISION),
                              reply("c1", "recompute_claim", recompute),
                              reply("c2", "recompute_claim", recompute | {"inputs": {
                                  "a": "claim 3", "b": "xbrl revenue FY27Q1 standalone"}}),
                              finish_reply()],
               "verifier:hero": verifier_replies(14687.43, "Revenue from operations 14,687.43")}
    seen = {}
    monkeypatch.setattr(llm, "call_llm", fake_agents(replies, seen))

    result = recheck_disagreed("hero", run_id=1)

    assert "- claim 2: revenue change, FY27Q2, standalone. A computed claim" in told(seen["retry:hero"][0])
    # the old input is no longer usable, so the result has to come from the revised claim
    assert "claim 1 has no usable value" in seen["retry:hero"][2]["messages"][-1]["content"]
    assert statuses() == ["superseded", "superseded", "verified", "verified"]
    recomputed = all_claims()[3]
    assert (recomputed.replaces, round(recomputed.value, 2), recomputed.unit) == (2, 2687.43, "crore")
    assert result["verification"]["questions"] == 1


def test_a_retry_error_marks_the_round_partial(toolbox, project_dir, monkeypatch):
    plan = {"companies": {"hero": {"budget": 10, "tasks": [{"goal": "Find revenue for FY27Q2.",
                                                            "claim_kinds": ["numeric"],
                                                            "documents": ["results"]}]}}}

    def fake_call_llm(provider, model, messages, agent=None, **kwargs):
        if agent == "supervisor":
            return {"content": json.dumps(plan)}
        if agent == "supervisor_review":
            return {"content": json.dumps({"decision": "finish", "reason": "Done."})}
        if agent == "retry:hero":
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
        if agent == "investigator:hero" and len(messages) == 2:
            return reply("w", "write_claim", WRONG_COLUMN)
        if agent == "verifier:hero" and len(messages) == 2:
            return verifier_replies(14687.43, "Revenue from operations 14,687.43")[1]
        return finish_reply()
    monkeypatch.setattr(llm, "call_llm", fake_call_llm)

    # round 1 gets three quarters of 13, which is the plan's 10
    result = run_research("q", ["hero"], ["FY27Q2"], 13)

    assert result["results"][0]["retry"]["error"].startswith("APIConnectionError")
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        assert run.status == "partial" and run.report_data["incomplete"] == ["hero retry"]
    assert statuses() == ["disagreed"]
