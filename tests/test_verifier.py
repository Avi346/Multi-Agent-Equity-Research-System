import json
import re
from pathlib import Path

import httpx
import openai
import pytest
from conftest import RESULTS_PAGE
from sqlmodel import select

from equity_research import config, db, llm
from equity_research.agents import closing_step, notes_so_far, run_agent
from equity_research.db import Claim, Document, Page, XbrlFact
from equity_research.tools import make_tools, run_tool
from equity_research.verifier import (
    check_computed_claims,
    compare,
    first_look,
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
        {"content": "", "tool_calls": [tool_call("s", "search_pages", {"query": "Revenue from operations"}),
                                       tool_call("r", "read_page", {"document_id": 1, "page": 1})]},
        {"content": "", "tool_calls": [tool_call("a", "answer", {
            "question": 1, "found": True, "value": value, "unit": "crore", "document_id": 1, "page": 1,
            "quote": "Revenue from operations 14,687.43"})]},
        {"content": "", "tool_calls": [tool_call("f", "finish", {"summary": "All answered."})]},
    ]


def fake_llm(replies, seen):
    def call(provider, model, messages, tools=None, **kwargs):
        seen.append({"model": (provider, model), "messages": list(messages), "tools": tools,
                     "must_call": kwargs.get("must_call")})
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
    # what the verifier is told, apart from the filing page itself: no value, statement or quote from the claim
    told = seen[0]["messages"][0]["content"] + seen[0]["messages"][1]["content"]
    assert RESULTS_PAGE in told
    told = told.replace(RESULTS_PAGE, "")
    assert "12,500.10" not in told and "12500.1" not in told
    assert WRONG_COLUMN["statement"] not in told and WRONG_COLUMN["quote"] not in told
    names = []
    for spec in seen[0]["tools"]:
        names.append(spec["function"]["name"])
    assert sorted(names) == ["answer", "finish", "list_documents", "navigate_tree", "read_page", "search_pages"]


def test_an_answer_from_another_periods_column_is_not_saved(toolbox, project_dir, monkeypatch):
    save_claim(toolbox)
    replies = verifier_replies(14687.43)
    replies.insert(1, {"content": "", "tool_calls": [tool_call("w", "answer", {
        "question": 1, "found": True, "value": 12500.10, "unit": "crore", "document_id": 1, "page": 1,
        "quote": "Revenue from operations 14,687.43 12,500.10", "printed_period": "Quarter ended 30.06.2026"})]})
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_llm(replies, seen))

    verify_company("hero", run_id=1)

    assert "is FY27Q1, not FY27Q2" in seen[2]["messages"][-1]["content"]
    # the wrong reading agrees with the wrong claim, so without the check the claim would have been verified
    assert all_claims()[0].status == "disagreed" and all_claims()[0].verifier_value == 14687.43


def test_the_verifier_is_told_the_same_whatever_was_claimed(toolbox, project_dir, monkeypatch):
    # its first search is made from the question, so another value, page or quote must not change a word of it
    prompts = []
    for run_id, value, page in [(1, 12500.10, 1), (2, 9.0, 4)]:
        with db.get_session() as session:
            session.add(Claim(run_id=run_id, company="hero", kind="numeric", statement=f"Revenue was {value} crore",
                              metric_label="Revenue from operations", period="FY27Q2", basis="standalone",
                              value=value, unit="crore", document_id=page, page=page, quote=f"revenue {value}"))
            session.commit()
        seen = []
        monkeypatch.setattr(llm, "call_llm", fake_llm(verifier_replies(14687.43), seen))
        verify_company("hero", run_id=run_id)
        prompts.append(seen[0]["messages"][0]["content"])
    assert prompts[0] == prompts[1]
    assert "- question 1: doc 1 page 1 (results)" in prompts[0]


def add_slides(*texts):
    with db.get_session() as session:
        session.add(Document(id=9, company="hero", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="presentation", path="slides.pdf", num_pages=len(texts)))
        for number, text in enumerate(texts, start=1):
            session.add(Page(document_id=9, page_number=number, text=text))
        session.commit()


def start_for(*metrics, basis="standalone"):
    questions = {}
    for number, metric in enumerate(metrics, start=1):
        questions[number] = {"company": "hero", "period": "FY27Q2", "basis": basis, "metric": metric,
                             "form": "figure"}
    return first_look(make_tools("hero", run_id=1, budget=12, role="verifier"), questions)


def test_the_best_page_of_every_question_is_open_at_the_start(toolbox):
    add_slides("Vehicles sold in the quarter: 64.69 lakh", "Vehicles by state, a map without figures",
               "Scooter share of the market 8.1%")
    start = start_for("vehicles sold", "scooter share of vehicles sold")
    opened = start.split("already open for you:")[1]
    # the best page of each question comes before anyone's second page, and a page found for both is shown once
    places = []
    for page in [f"Doc 1, page 1:\n{RESULTS_PAGE}", "Doc 9, page 1:\nVehicles sold", "Doc 9, page 3:\nScooter share",
                 "Doc 9, page 2:\nVehicles by state"]:
        assert opened.count(page) == 1
        places.append(opened.index(page))
    assert places == sorted(places)
    # another company's results have the same words, but they are not this company's pages
    assert "9,999.00" not in start and "Doc 2" not in start


def test_a_long_start_opens_only_the_best_page_of_each_kind(toolbox, monkeypatch):
    add_slides("Vehicles sold in the quarter: 64.69 lakh", "Vehicles by state, a map without figures")
    monkeypatch.setattr("equity_research.verifier.START_CHARS", 20)
    start = start_for("vehicles sold")
    assert "- question 1: doc 1 page 1 (results), doc 9 page 1 (presentation), doc 9 page 2 (presentation)" in start
    assert RESULTS_PAGE in start and "Doc 9, page 1:" in start and "Doc 9, page 2:" not in start


def test_the_results_page_with_the_asked_basis_comes_first(toolbox):
    # both statements have the line, and the slide uses the same name for a smaller figure
    add_slides("Revenue from operations 13,000 crore")
    with db.get_session() as session:
        session.add(Page(document_id=1, page_number=2, text=RESULTS_PAGE.replace("standalone", "consolidated")))
        session.commit()
    for basis, pages in [("standalone", "doc 1 page 1 (results), doc 1 page 2 (results)"),
                         ("consolidated", "doc 1 page 2 (results), doc 1 page 1 (results)")]:
        start = start_for("Revenue from operations", basis=basis)
        assert f"- question 1: {pages}, doc 9 page 1 (presentation)" in start
    assert "- question 1: doc 1" in start_for("Revenue from operations", basis=None)


def test_a_question_without_any_page_found_starts_with_the_documents_only(toolbox):
    start = start_for("semiconductor yield")
    assert "[doc 1] results FY27Q2" in start and "already open" not in start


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


SAME_UNIT_WRITTEN_TWO_WAYS = [
    # (claim value, claim unit, claim precision, found value, found unit)
    (5098.0, "Rs/t", 0, 5098.0, "Rs per tonne"),
    (35.98, "Lakh Tons", 2, 35.98, "Lac Tonnes"),
    (31.58, "million tonnes", 2, 31.58, "MnT"),
    (27.6, "MTPA", 1, 27.6, "million tonnes per annum"),
    (2.83, "MT", 2, 2.83, "million tonnes"),
    (2830000.0, "MT", 0, 2.83, "MnT"),
    (6632.4, "INR Crs", 1, 6632.42, "crore"),
    (0.0202, "crore", 4, 201891.0, "INR"),
    (66687.0, "INR per occupied bed day", 0, 66687.0, "INR"),
    (81668.0, "patients", 0, 81668.0, "count"),
    (60214.0, "patients", 0, 60214.0, "volumes"),
    (3115.0, "beds", 0, 3115.0, "count"),
    (173064.0, "bed days", 0, 173064.0, "days"),
    (1100928.0, "OPD encounters", 0, 1100928.0, "volumes"),
    (1560.0, "Nos. in Q/E '000", 0, 1560.0, "thousand units"),
    (368.0, "kilometres", 0, 368.0, "Kms"),
    (171.0, "K units", 0, 171000.0, "units"),
    (1544.0, "Nos. in ‘000", 0, 1544454.0, "units"),
]


@pytest.mark.parametrize("value, unit, precision, found_value, found_unit", SAME_UNIT_WRITTEN_TWO_WAYS)
def test_the_same_unit_written_two_ways_is_one_unit(value, unit, precision, found_value, found_unit):
    claim = number_claim(value, unit=unit, precision=precision)
    assert compare(claim, found(found_value, unit=found_unit, precision=precision))[0] == "verified"


def test_units_that_really_differ_stay_apart():
    assert compare(number_claim(8.0, unit="%", precision=0), found(8.0, unit="crore"))[0] == "unconfirmed"
    assert compare(number_claim(731010.0, unit="patients", precision=0),
                   found(731010.0, unit="visits", precision=0))[0] == "unconfirmed"
    assert compare(number_claim(5098.0, unit="Rs/t", precision=0),
                   found(5098.0, unit="MnT", precision=0))[0] == "unconfirmed"
    assert compare(number_claim(62.6, unit="%", precision=1),
                   found(62.6, unit="beds", precision=1))[0] == "unconfirmed"


def test_a_loose_unit_family_still_needs_the_same_number():
    assert compare(number_claim(5042.0, unit="Rs/t", precision=0),
                   found(5084.0, unit="Rs per tonne", precision=0))[0] == "disagreed"
    assert compare(number_claim(7.1, unit="million tons", precision=1),
                   found(6.9, unit="MnT", precision=1))[0] == "disagreed"
    assert compare(number_claim(81668.0, unit="patients", precision=0),
                   found(72493.0, unit="count", precision=0))[0] == "disagreed"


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


FIGURES = [("Revenue from operations", 14687.43, "crore", "Revenue from operations 14,687.43"),
           ("Net profit", -1203.50, "crore", "Net profit for the period (1,203.50) 980.00"),
           ("Basic EPS", 12.50, "Rs", "Basic EPS (Rs) 12.50 10.10"),
           ("Vehicles sold", 64.69, "lakh units", "Vehicles sold 64.69 lakh units")]


def answers_reply(figures):
    calls = []
    for number, (_, value, unit, quote) in enumerate(figures, start=1):
        calls.append(tool_call(f"a{number}", "answer", {"question": number, "found": True, "value": value, "unit": unit,
                                                        "document_id": 1, "page": 1, "quote": quote}))
    return {"content": "", "tool_calls": calls}


def finish_reply():
    return {"content": "", "tool_calls": [tool_call("f", "finish", {"summary": "All answered."})]}


def save_figures(toolbox):
    for label, value, unit, quote in FIGURES:
        save_claim(toolbox, statement=f"{label} as printed", metric_label=label, value=value, unit=unit, quote=quote)


def questions_asked(call):
    return call["messages"][0]["content"].split("## Your questions")[1].split("##")[0].strip().splitlines()


def test_questions_are_checked_three_at_a_time(toolbox, project_dir, monkeypatch):
    save_figures(toolbox)
    seen = []
    replies = [answers_reply(FIGURES[:3]), finish_reply(), answers_reply(FIGURES[3:]), finish_reply()]
    monkeypatch.setattr(llm, "call_llm", fake_llm(replies, seen))

    result = verify_company("hero", run_id=1)

    assert result["questions"] == 4 and result["counts"] == {"verified": 4} and result["calls_used"] == 4
    first, second = questions_asked(seen[0]), questions_asked(seen[2])
    assert len(first) == 3 and first[2].startswith("3. Basic EPS")
    # the fourth question starts a run of its own, with calls of its own
    assert len(second) == 1 and second[0].startswith("1. Vehicles sold")
    trace = json.loads(Path(result["trace_path"]).read_text(encoding="utf-8"))
    assert "Vehicles sold" in str(trace) and "Basic EPS" in str(trace)


def test_a_failed_run_leaves_only_its_own_claims_pending(toolbox, project_dir, monkeypatch):
    save_figures(toolbox)
    replies = [answers_reply(FIGURES[3:]), finish_reply()]

    def fails_on_the_first_run(provider, model, messages, **kwargs):
        if "1. Revenue from operations" in messages[0]["content"]:
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
        return replies.pop(0)
    monkeypatch.setattr(llm, "call_llm", fails_on_the_first_run)

    result = verify_company("hero", run_id=1)

    statuses = []
    for claim in all_claims():
        statuses.append(claim.status)
    assert statuses == ["pending", "pending", "pending", "verified"]
    assert result["error"].startswith("APIConnectionError") and result["counts"] == {"verified": 1}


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


def test_the_verifier_cannot_finish_with_questions_left_open_more_than_once(toolbox):
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    verifier["questions"] = {1: "figure", 2: "figure"}
    verifier["answers"][1] = {"found": False}
    result = run_tool(verifier, "finish", {"summary": "done"})
    assert "questions 2 have no answer" in result and not verifier["finished"]
    assert run_tool(verifier, "finish", {"summary": "done"}).startswith("Investigation finished.")


def test_a_verifier_with_every_question_answered_finishes_at_once(toolbox):
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    verifier["questions"] = {1: "figure"}
    verifier["answers"][1] = {"found": False}
    assert run_tool(verifier, "finish", {"summary": "done"}).startswith("Investigation finished.")


def test_answers_are_still_taken_after_the_budget_is_used_up(toolbox):
    verifier = make_tools("hero", run_id=1, budget=1, role="verifier")
    verifier["questions"] = {1: "figure", 2: "figure"}
    run_tool(verifier, "answer", {"question": 1, "found": False})
    assert verifier["calls_left"] == 0
    assert "saved: not found" in run_tool(verifier, "answer", {"question": 2, "found": False})
    assert verifier["calls_left"] == 0
    assert "Budget used up" in run_tool(verifier, "read_page", {"document_id": 1, "page": 1})


def test_the_verifiers_closing_turns_ask_for_one_open_answer_each(toolbox):
    verifier = make_tools("hero", run_id=1, budget=1, role="verifier")
    verifier["questions"] = {1: "figure", 2: "figure", 3: "figure"}
    verifier["answers"][2] = {"found": False}
    asked = []
    for _ in range(3):
        message = closing_step({"toolbox": verifier, "messages": [], "trace": []})["messages"][-1]["content"]
        asked.append(message.split(",")[0])
    # a question that stays open does not keep the others from being asked
    assert asked == ["Stop reading now and answer question 1", "Stop reading now and answer question 3",
                     "Stop reading now and answer question 1"]
    investigator = make_tools("hero", run_id=1, budget=1)
    message = closing_step({"toolbox": investigator, "messages": [], "trace": []})["messages"][-1]["content"]
    assert message == "Stop working now and call finish with your summary."


def test_a_miscopied_quote_does_not_lose_a_figure_that_is_on_the_page(toolbox):
    with db.get_session() as session:
        session.add(Page(document_id=1, page_number=2, text="Sales Realisation\nCement (domestic)\n"
                         "Q1FY26: 3,770 | Q1FY27: 3,847\nLoss from associates | (45.20) | 12.10"))
        session.commit()
    verifier = make_tools("hero", run_id=1, budget=20, role="verifier")
    verifier["questions"] = {1: "figure"}
    answer = {"question": 1, "found": True, "value": 3847, "unit": "Rs/t", "document_id": 1, "page": 2,
              "quote": "Sales Realisation (Rs/t) Q1FY26: 3,770 | Q1FY27: 3,847", "printed_period": "Q1FY27"}
    assert "Answer to question 1 saved" in run_tool(verifier, "answer", answer)
    assert verifier["answers"][1]["value"] == 3847
    # the value itself must still stand on the page that is named, with its sign, in this company's filing
    for wrong in [{"value": 3850}, {"page": 1}, {"page": 7}, {"document_id": 2, "page": 1, "value": 9999.0},
                  {"value": 45.20, "quote": "Loss from associates 45.20 crore"}]:
        assert "Not saved" in run_tool(verifier, "answer", dict(answer, **wrong)), wrong


def test_a_full_year_slide_figure_is_no_answer_for_a_quarter(toolbox):
    with db.get_session() as session:
        session.add(Page(document_id=1, page_number=2, text="Average Occupancy Rate\nFY25: 65.3% | FY26: 61.2%"))
        session.commit()
    verifier = make_tools("hero", run_id=1, budget=20, role="verifier")
    verifier["questions"] = {1: "figure"}
    verifier["question_periods"] = {1: "FY26Q4"}
    answer = {"question": 1, "found": True, "value": 61.2, "unit": "%", "document_id": 1, "page": 2,
              "quote": "Average Occupancy Rate(2) | 61.2%", "printed_period": "FY26Q4"}
    assert "'FY26' is FY26, not FY26Q4" in run_tool(verifier, "answer", answer)
    assert verifier["answers"] == {}


def test_the_word_none_counts_as_a_field_left_out(toolbox):
    verifier = make_tools("hero", run_id=1, budget=20, role="verifier")
    verifier["questions"] = {1: "figure"}
    answer = {"question": 1, "found": True, "value": 14687.43, "value_low": "None", "value_high": "None",
              "label": "None", "unit": "crore", "document_id": 1, "page": 1, "printed_period": "none",
              "quote": "Revenue from operations 14,687.43"}
    assert "Answer to question 1 saved" in run_tool(verifier, "answer", answer)
    assert verifier["answers"][1]["kind"] == "numeric" and verifier["answers"][1]["label"] is None
    assert "needs unit" in run_tool(verifier, "answer", dict(answer, unit="None"))


def test_a_range_with_two_equal_ends_is_one_figure(toolbox):
    verifier = make_tools("hero", run_id=1, budget=20, role="verifier")
    verifier["questions"] = {1: "figure"}
    answer = {"question": 1, "found": True, "value": 14687.43, "value_low": 14687.43, "value_high": 14687.43,
              "unit": "crore", "document_id": 1, "page": 1, "quote": "Revenue from operations 14,687.43"}
    for given in [answer, dict(answer, value=None)]:
        assert "Answer to question 1 saved" in run_tool(verifier, "answer", given)
        stored = verifier["answers"][1]
        assert (stored["kind"], stored["value"], stored["value_low"]) == ("numeric", 14687.43, None)


def test_each_page_the_verifier_reads_lists_its_open_questions(toolbox):
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    verifier["questions"] = {1: "figure", 2: "figure"}
    verifier["answers"][1] = {"found": False}
    run_tool(verifier, "search_pages", {"query": "Revenue from operations"})
    assert "Questions still open: 2." in run_tool(verifier, "read_page", {"document_id": 1, "page": 1})
    verifier["answers"][2] = {"found": False}
    assert "Questions still open" not in run_tool(verifier, "read_page", {"document_id": 1, "page": 1})
    assert "Questions still open" not in run_tool(toolbox, "read_page", {"document_id": 1, "page": 1})


def test_with_reading_closed_the_verifier_can_still_open_a_page_its_search_returned(toolbox):
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    verifier["calls_left"] = 5
    assert "doc 3 page 1" in run_tool(verifier, "search_pages", {"query": "associate gain"})
    assert run_tool(verifier, "read_page", {"document_id": 3, "page": 1}).startswith("Doc 3, page 1")
    refused = run_tool(verifier, "read_page", {"document_id": 1, "page": 1})
    assert refused.startswith("Reading new pages is closed") and "a page your search returned" in refused
    # the investigator keeps the old rule, so v2 investigations stay as they were run
    investigator = make_tools("hero", run_id=1, budget=10)
    investigator["calls_left"] = 5
    run_tool(investigator, "search_pages", {"query": "associate gain"})
    assert run_tool(investigator, "read_page", {"document_id": 3, "page": 1}).startswith("Reading new pages is closed")


def test_the_verifier_opens_only_pages_its_search_found(toolbox):
    with db.get_session() as session:
        for number in [2, 3, 4]:
            session.add(Page(document_id=1, page_number=number, text=f"Notes page {number}"))
        session.commit()
    verifier = make_tools("hero", run_id=1, budget=10, role="verifier")
    refused = run_tool(verifier, "read_page", {"document_id": 1, "page": 3})
    assert refused.startswith("Search first") and verifier["calls_left"] == 10
    assert run_tool(verifier, "read_page", {"document_id": 1, "page": "1"}).startswith("Search first")
    assert "doc 1 page 1" in run_tool(verifier, "search_pages", {"query": "Revenue from operations"})
    assert "Doc 1, page 1" in run_tool(verifier, "read_page", {"document_id": 1, "page": 1})
    assert "Doc 1, page 2" in run_tool(verifier, "read_page", {"document_id": 1, "page": 2})
    # the page next to a search result is allowed, but not the one after it
    assert run_tool(verifier, "read_page", {"document_id": 1, "page": 3}).startswith("Search first")
    assert "Doc 1, page 2" in run_tool(verifier, "read_page", {"document_id": 1, "page": 2})
    assert "Doc 1, page 3" in run_tool(toolbox, "read_page", {"document_id": 1, "page": 3})


def run_scripted_verifier(monkeypatch, replies, questions, budget=9):
    verifier = make_tools("hero", run_id=1, budget=budget, role="verifier")
    for number in range(1, questions + 1):
        verifier["questions"][number] = "figure"
        verifier["question_texts"][number] = f"{number}. Figure {number}: FY27Q2, standalone."
    seen = []
    monkeypatch.setattr(llm, "call_llm", fake_llm(replies, seen))
    trace = run_agent(verifier, "Check the figures.", budget)
    return verifier, seen, trace


def one_call(name, **arguments):
    return {"content": "", "tool_calls": [tool_call("x", name, arguments)]}


def right_answer(number, quote="Revenue from operations 14,687.43"):
    return one_call("answer", question=number, found=True, value=14687.43, unit="crore", document_id=1, page=1,
                    quote=quote)


def test_a_verifier_out_of_budget_saves_its_answers_one_turn_at_a_time(toolbox, monkeypatch):
    not_on_the_page = one_call("answer", question=2, found=True, value=99.5, unit="crore", document_id=1, page=1,
                               quote="Revenue from operations 99.50")
    replies = [one_call("search_pages", query="Revenue from operations"), right_answer(1), not_on_the_page,
               right_answer(2), right_answer(3)]
    verifier, seen, _ = run_scripted_verifier(monkeypatch, replies, questions=3, budget=1)
    # the refused answer to question 2 does not end the run, and it stops once nothing is open
    assert sorted(verifier["answers"]) == [1, 2, 3] and replies == []
    last_message = seen[-1]["messages"][-1]["content"]
    assert "3. Figure 3: FY27Q2, standalone." in last_message and "2. Figure 2" not in last_message


def test_a_verifier_that_never_answers_is_stopped(toolbox, monkeypatch):
    replies = [{"content": "I am thinking.", "tool_calls": None} for _ in range(40)]
    verifier, _, _ = run_scripted_verifier(monkeypatch, replies, questions=2)
    # 1 reply, 3 after reminders, then 2 questions + 2 spare closing turns
    assert verifier["answers"] == {} and len(replies) == 40 - 8
    replies = [one_call("read_page", document_id=1, page=9) for _ in range(40)]
    verifier, _, _ = run_scripted_verifier(monkeypatch, replies, questions=4)
    assert verifier["answers"] == {} and len(replies) == 40 - 9


def test_the_longest_possible_verifier_run_stays_inside_the_step_limit(toolbox, monkeypatch):
    replies = [{"content": "", "tool_calls": None} for _ in range(3)]
    replies += [one_call("list_documents") for _ in range(8)] + [one_call("answer", question=99, found=False)] * 40
    verifier, _, trace = run_scripted_verifier(monkeypatch, replies, questions=4, budget=18)
    assert verifier["closing_turns"] == 6 and trace[-1]["step"] == "tool"


def test_an_empty_or_text_reply_gets_a_reminder_not_the_end(toolbox, monkeypatch):
    replies = [{"content": "", "tool_calls": None}, one_call("search_pages", query="Revenue from operations"),
               {"content": "Question 1: 14,687.43 crore.", "tool_calls": None}, right_answer(1),
               one_call("finish", summary="done")]
    verifier, seen, trace = run_scripted_verifier(monkeypatch, replies, questions=1)
    assert verifier["answers"][1]["value"] == 14687.43 and verifier["finished"] and not verifier["closing"]
    assert [step["step"] for step in trace].count("reminder") == 2
    assert "nothing from it was saved" in seen[1]["messages"][-1]["content"]


def test_told_to_wrap_up_the_verifier_must_answer(toolbox, monkeypatch):
    replies = [{"content": "I am thinking.", "tool_calls": None} for _ in range(4)]
    replies.append(one_call("answer", question=1, found=False))
    verifier, seen, _ = run_scripted_verifier(monkeypatch, replies, questions=1)
    assert seen[0]["must_call"] is None and seen[-1]["must_call"] == "answer"
    claim = Claim(kind="not_disclosed", metric_label="Order book", period="FY27Q2")
    assert compare(claim, verifier["answers"][1])[0] == "verified"
    claim = Claim(kind="numeric", metric_label="Order book", period="FY27Q2", value=5.0, unit="crore")
    assert compare(claim, verifier["answers"][1])[0] == "unconfirmed"
