import json
import re

import httpx
import openai
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.agents import notes_so_far
from equity_research.db import Claim, XbrlFact
from equity_research.tools import make_tools, run_tool
from equity_research.verifier import (
    check_computed_claims,
    compare,
    question_text,
    verification_question,
    verify_company,
)

WRONG_COLUMN = {"kind": "numeric", "statement": "Revenue was 12,500.10 crore in the quarter",
                "metric_label": "Revenue from operations", "period": "FY27Q2", "basis": "standalone",
                "document_id": 1, "page": 1, "quote": "Revenue from operations 14,687.43 12,500.10",
                "value": 12500.10, "unit": "crore"}


def tool_call(call_id, name, arguments):
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}


def save_claim(toolbox, **changes):
    args = dict(WRONG_COLUMN)
    args.update(changes)
    assert "saved" in run_tool(toolbox, "write_claim", args)


def all_claims():
    with db.get_session() as session:
        return session.exec(select(Claim).order_by(Claim.id)).all()


def verifier_replies(value):
    return [
        {"content": "", "tool_calls": [tool_call("r", "read_page", {"document_id": 1, "page": 1})]},
        {"content": "", "tool_calls": [tool_call("a", "answer", {
            "question": 1, "found": True, "value": value, "unit": "crore", "document_id": 1, "page": 1,
            "quote": "Revenue from operations 14,687.43"})]},
        {"content": "", "tool_calls": [tool_call("f", "finish", {"summary": "All answered."})]},
    ]


def fake_llm(replies, seen):
    def call(provider, model, messages, tools=None, **kwargs):
        seen.append({"model": (provider, model), "messages": list(messages), "tools": tools})
        return replies.pop(0)
    return call


def test_a_wrong_column_claim_is_caught_by_a_blind_verifier(toolbox, project_dir, monkeypatch):
    save_claim(toolbox)
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_llm(verifier_replies(14687.43), seen))

    result = verify_company("hero", run_id=1)

    claim = all_claims()[0]
    assert claim.status == "disagreed" and claim.verifier_value == 14687.43
    assert (claim.verifier_document_id, claim.verifier_page) == (1, 1)
    assert result["counts"] == {"disagreed": 1}
    assert seen[0]["model"] == config.VERIFIER_MODEL
    # what the verifier is told: no value, statement, quote or page from the claim
    told = seen[0]["messages"][0]["content"] + seen[0]["messages"][1]["content"]
    assert "12,500.10" not in told and "12500.1" not in told
    assert WRONG_COLUMN["statement"] not in told and WRONG_COLUMN["quote"] not in told
    assert "page 1" not in told and "doc 1" not in told
    names = []
    for spec in seen[0]["tools"]:
        names.append(spec["function"]["name"])
    assert sorted(names) == ["answer", "finish", "list_documents", "navigate_tree", "read_page", "search_pages"]


def test_a_correct_claim_is_verified(toolbox, project_dir, monkeypatch):
    save_claim(toolbox, value=14687.43, statement="Revenue was 14,687.43 crore")
    monkeypatch.setattr(llm, "call_llm", fake_llm(verifier_replies(14687.43), []))

    verify_company("hero", run_id=1)

    assert all_claims()[0].status == "verified"


def test_the_verifier_cannot_write_or_use_claims(toolbox):
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    assert run_tool(verifier, "write_claim", WRONG_COLUMN).startswith("Unknown tool write_claim")
    assert run_tool(verifier, "calculate", {"op": "sum", "a": "claim 1", "b": "claim 1"}).startswith("Unknown tool")
    assert all_claims() == []


def test_the_question_gives_nothing_away():
    claim = Claim(run_id=1, company="hero", kind="not_disclosed", statement="secret 397 statement",
                  metric_label="One-off gain of 397 crore (nil in FY26)", period="FY27Q2", basis="consolidated",
                  value=397.0, document_id=7, page=12, quote="a quote")
    question = verification_question(claim)
    assert sorted(question) == ["basis", "company", "form", "metric", "period"]
    assert (question["period"], question["basis"], question["form"]) == ("FY27Q2", "consolidated", "figure")
    assert question["metric"].startswith("One-off gain of crore")
    text = question_text(1, question)
    assert re.search(r"\d", text.replace("1.", "", 1).replace("FY27Q2", "")) is None
    assert "nil" not in text.lower()


def test_verifier_notes_never_show_claims(toolbox):
    save_claim(toolbox)
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    verifier["answers"][1] = {"found": False}
    notes = notes_so_far(verifier)
    assert "12500" not in notes and "claim" not in notes


def test_answers_go_through_the_claim_checks(toolbox):
    verifier = make_tools("hero", run_id=1, budget=20, role="verifier")
    verifier["questions"] = {1: "figure"}
    good = {"question": 1, "found": True, "value": -1203.50, "unit": "Rs lakh", "document_id": 1, "page": 1,
            "quote": "Net profit for the period (1,203.50) 980.00"}
    assert "no question 2" in run_tool(verifier, "answer", dict(good, question=2))
    assert "not on page 1" in run_tool(verifier, "answer", dict(good, quote="Net profit for the period 1,999.00"))
    assert "not one of hero's documents" in run_tool(verifier, "answer", dict(good, document_id=2))
    assert "not in the quote" in run_tool(verifier, "answer", dict(good, value=1203.50))
    assert "saved" in run_tool(verifier, "answer", good)
    assert verifier["answers"][1]["value"] == -12.035 and verifier["answers"][1]["precision"] == 4
    assert "not found" in run_tool(verifier, "answer", {"question": 1, "found": False})


def number_claim(value, unit="crore", precision=2, kind="numeric", **fields):
    return Claim(run_id=1, company="hero", kind=kind, statement="", value=value, unit=unit,
                 precision=precision, **fields)


def found(value, unit="crore", precision=2, kind="numeric", **fields):
    answer = {"found": True, "kind": kind, "value": value, "value_low": None, "value_high": None,
              "label": None, "unit": unit, "precision": precision, "document_id": 1, "page": 1}
    answer.update(fields)
    return answer


def test_compare_allows_rounding_but_not_another_column():
    claim = number_claim(1860.55)
    assert compare(claim, found(1861.0, precision=0))[0] == "verified"
    assert compare(claim, found(1320.98))[0] == "disagreed"
    assert compare(claim, found(-1860.55))[0] == "disagreed"
    assert compare(number_claim(1860.0, precision=0), found(1861.0, precision=0))[0] == "disagreed"


def test_compare_turns_counts_into_the_same_unit():
    claim = number_claim(64.69, unit="lakh units")
    assert compare(claim, found(6469000.0, unit="units", precision=0))[0] == "verified"
    assert compare(claim, found(6470000.0, unit="units", precision=0))[0] == "disagreed"
    assert compare(number_claim(12.5, unit="%"), found(12.5, unit="per cent"))[0] == "verified"
    assert compare(number_claim(12.5, unit="crore"), found(12.5, unit="%"))[0] == "unconfirmed"


def test_a_bare_lakh_answer_is_read_as_the_count_it_sits_beside():
    # "18.68" with unit "lakh" is stored as 0.1868 crore, like money
    claim = number_claim(18.68, unit="lakh units", precision=2)
    assert compare(claim, found(0.1868, unit="crore", precision=4))[0] == "verified"
    assert compare(claim, found(0.1869, unit="crore", precision=4))[0] == "disagreed"
    assert compare(number_claim(0.1868, unit="crore", precision=4), found(1868000.0, unit="vehicles", precision=0))[0] == "verified"
    assert compare(number_claim(18.68, unit="%"), found(0.1868, unit="crore", precision=4))[0] == "unconfirmed"
    assert compare(number_claim(12.5, unit="crore"), found(12.5, unit="crore"))[0] == "verified"


def test_compare_missing_and_not_disclosed_answers():
    not_disclosed = Claim(run_id=1, company="hero", kind="not_disclosed", statement="")
    assert compare(not_disclosed, {"found": False})[0] == "verified"
    assert compare(not_disclosed, found(397.0))[0] == "disagreed"
    assert compare(number_claim(397.0), {"found": False})[0] == "unconfirmed"
    assert compare(number_claim(397.0), None)[0] == "unconfirmed"


def test_compare_ranges_and_labels():
    claim = number_claim(None, kind="range", value_low=14.0, value_high=16.0, unit="%", precision=0)
    answer = found(None, kind="range", value_low=14.0, value_high=16.0, unit="%", precision=0)
    assert compare(claim, answer)[0] == "verified"
    assert compare(claim, dict(answer, value_high=17.0))[0] == "disagreed"
    assert compare(claim, found(15.0, unit="%", precision=0))[0] == "disagreed"
    label = Claim(run_id=1, company="hero", kind="categorical", statement="", label="Two Wheelers")
    assert compare(label, found(None, kind="categorical", label="two wheelers"))[0] == "verified"
    assert compare(label, found(None, kind="categorical", label="Spares"))[0] == "disagreed"


def test_quote_claims_need_no_verifier_call(toolbox, project_dir, monkeypatch):
    run_tool(toolbox, "write_claim", {"kind": "quote", "statement": "Management called it one-off",
                                      "metric_label": "explanation", "period": "FY27Q1", "document_id": 3,
                                      "page": 1, "quote": "Management called the associate gain a one-off."})

    def no_call(*args, **kwargs):
        raise AssertionError("the verifier should not be called")
    monkeypatch.setattr(llm, "call_llm", no_call)

    result = verify_company("hero", run_id=1)

    assert result["questions"] == 0 and all_claims()[0].status == "verified"


def test_a_provider_failure_leaves_unanswered_claims_pending(toolbox, project_dir, monkeypatch):
    save_claim(toolbox)

    def failing(*args, **kwargs):
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(llm, "call_llm", failing)

    result = verify_company("hero", run_id=1)

    assert result["error"].startswith("APIConnectionError")
    assert all_claims()[0].status == "pending"


def test_budget_messages_speak_to_the_verifier(toolbox):
    verifier = make_tools("hero", run_id=1, budget=6, role="verifier")
    verifier["calls_left"] = 2
    refused = run_tool(verifier, "read_page", {"document_id": 1, "page": 1})
    assert "for saving answers." in refused and "Use answer," in refused and "claim" not in refused
    verifier["questions"] = {1: "figure"}
    verifier["calls_left"] = 2
    assert "Save your remaining answers now" in run_tool(verifier, "answer", {"question": 1, "found": False})
    # its summary is never used, so numbers in it are allowed
    assert run_tool(verifier, "finish", {"summary": "Found them on doc 86 page 9."}).startswith("Investigation finished")


def test_claims_about_the_same_metric_share_one_question(toolbox, project_dir, monkeypatch):
    save_claim(toolbox)
    save_claim(toolbox, value=14687.43, statement="Revenue was 14,687.43 crore")
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_llm(verifier_replies(14687.43), seen))

    result = verify_company("hero", run_id=1)

    assert result["questions"] == 1
    assert "2." not in seen[0]["messages"][0]["content"].split("## Your questions")[1].split("##")[0]
    statuses = []
    for claim in all_claims():
        statuses.append(claim.status)
    assert statuses == ["disagreed", "verified"]


def add_claim(status="verified", company="hero", code=None):
    with db.get_session() as session:
        source = "pdf"
        if code is not None:
            source = "computed"
        claim = Claim(run_id=1, company=company, kind="numeric", statement="s", metric_label="revenue",
                      value=1.0, source=source, code=code, status=status)
        session.add(claim)
        session.commit()
        return claim.id


def computed_code(inputs):
    return f"# inputs: {json.dumps(inputs)}\nresult = a / b"


def claim_status(claim_id):
    with db.get_session() as session:
        return session.get(Claim, claim_id).status


def test_computed_claims_follow_their_inputs(toolbox, project_dir):
    good = add_claim("verified")
    bad = add_claim("disagreed")
    unsure = add_claim("unconfirmed")
    waiting = add_claim("pending")
    other_company = add_claim("verified", company="tvsmotor")
    checked_xbrl = "xbrl revenue FY27Q2 standalone"

    from_good = add_claim(code=computed_code({"a": f"claim {good}", "b": checked_xbrl}), status="pending")
    from_bad = add_claim(code=computed_code({"a": f"claim {good}", "b": f"claim {bad}"}), status="pending")
    from_unsure = add_claim(code=computed_code({"a": f"claim {good}", "b": f"claim {unsure}"}), status="pending")
    from_waiting = add_claim(code=computed_code({"a": f"claim {waiting}", "b": f"claim {good}"}), status="pending")
    from_other = add_claim(code=computed_code({"a": f"claim {other_company}"}), status="pending")
    no_inputs = add_claim(code=computed_code({}), status="pending")
    # a claim computed from an earlier computed claim
    chained = add_claim(code=computed_code({"a": f"claim {from_good}", "b": f"claim {good}"}), status="pending")

    counts = check_computed_claims("hero", run_id=1)

    assert claim_status(from_good) == "verified"
    assert claim_status(from_bad) == "disagreed"
    assert claim_status(from_unsure) == "unconfirmed"
    assert claim_status(from_waiting) == "pending"
    assert claim_status(from_other) == "unconfirmed"
    assert claim_status(no_inputs) == "unconfirmed"
    assert claim_status(chained) == "verified"
    assert counts == {"verified": 2, "disagreed": 1, "unconfirmed": 3}


def test_an_xbrl_input_that_failed_its_checks_is_not_verified(toolbox, project_dir):
    with db.get_session() as session:
        session.add(XbrlFact(company="hero", period="FY27Q3", basis="standalone", metric="revenue",
                             value_crore=1.0, checks_passed=False))
        session.commit()
    claim_id = add_claim(code=computed_code({"a": "xbrl revenue FY27Q3 standalone"}), status="pending")

    check_computed_claims("hero", run_id=1)

    assert claim_status(claim_id) == "unconfirmed"


def test_verify_company_checks_computed_claims_after_the_pdf_claims(toolbox, project_dir, monkeypatch):
    save_claim(toolbox, value=14687.43, statement="Revenue was 14,687.43 crore")
    computed = add_claim(code=computed_code({"a": "claim 1", "b": "xbrl revenue FY27Q1 standalone"}),
                         status="pending")
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_llm(verifier_replies(14687.43), seen))

    result = verify_company("hero", run_id=1)

    assert result["counts"] == {"verified": 2}
    assert claim_status(computed) == "verified"
    # the computed claim is never put to the verifier as a question
    assert result["questions"] == 1


def test_the_verifier_cannot_read_xbrl(toolbox):
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    xbrl = {"metric": "revenue", "period": "FY27Q2", "basis": "standalone"}
    assert run_tool(verifier, "get_xbrl_fact", xbrl).startswith("Unknown tool")
