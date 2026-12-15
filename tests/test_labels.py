import json
from pathlib import Path

from equity_research import db, router
from equity_research.db import Document, Page, XbrlFact
from eval import labels

GOLD_DIR = Path(__file__).parent.parent / "eval" / "gold"
NOTE_PAGE = ("3. Exceptional items include a loss on sale of assets of Rs. 12.40 crore.\n"
             "Deferred tax includes a credit of Rs 50 Mn for an earlier year.")


def add_acme(session, sector: str = "cement"):
    document = Document(company="acme", sector=sector, fy_end="March", period="FY27Q1", doc_type="results",
                        path="data/raw/acme/FY27Q1/results.pdf", num_pages=1)
    session.add(document)
    session.commit()
    session.add(Page(document_id=document.id, page_number=1, text=NOTE_PAGE))
    session.commit()


def add_filed(session, period: str, metric: str, value: float):
    session.add(XbrlFact(company="acme", period=period, basis="consolidated", metric=metric, value_crore=value))
    session.commit()


def make_fact(**changes) -> dict:
    fact = {"id": "F001", "type": "A", "company": "acme", "period": "FY27Q1", "basis": "consolidated",
            "item": "one_off", "label": "Loss on sale of assets", "value": 12.4, "derived_value": None,
            "unit": "Rs. crore", "effect": "loss", "within": "exceptional_items",
            "document": "data/raw/acme/FY27Q1/results.pdf", "page": 1,
            "quote": "a loss on sale of assets of Rs. 12.40 crore", "alternatives": [], "note": "",
            "source": "pdf_only", "reviewed": False}
    fact.update(changes)
    return fact


def test_a_hand_label_must_be_on_its_page_with_its_value(toolbox):
    with db.get_session() as session:
        add_acme(session)
        companies = ["acme"]
        assert labels.fact_problems(session, make_fact(), companies) == []
        assert labels.fact_problems(session, make_fact(page=2), companies) == [
            "no page 2 in data/raw/acme/FY27Q1/results.pdf"]
        assert labels.fact_problems(session, make_fact(value=12.5), companies) == ["12.5 is not in the quote"]
        assert labels.fact_problems(session, make_fact(quote="a gain on sale of assets"), companies) == [
            "quote is not on page 1 of data/raw/acme/FY27Q1/results.pdf"]
        # the toolbox's hero.pdf is another company's document
        assert labels.fact_problems(session, make_fact(document="hero.pdf"), companies) == ["hero.pdf belongs to hero"]
        assert labels.fact_problems(session, make_fact(effect=""), companies) == [
            "a one-off needs the effect gain or loss"]
        assert labels.fact_problems(session, make_fact(item="volume"), companies) == ["volume is not a type A item"]
        assert labels.fact_problems(session, make_fact(period="FY27"), companies) == ["FY27 is not a quarter"]
        assert labels.fact_problems(session, make_fact(within="exceptional"), companies) == [
            "within must be one of ['', 'exceptional_items']"]
        assert labels.fact_problems(session, make_fact(unit="%"), companies) == [
            "a one-off must be an amount in rupees, not %"]
        assert labels.fact_problems(session, make_fact(quote=""), companies) == ["a value needs a quote"]
        not_disclosed = make_fact(value=None, quote="", document=None, page=None)
        assert labels.fact_problems(session, not_disclosed, companies) == [
            "a label with no value needs a note saying why"]
        not_disclosed["note"] = "not disclosed"
        assert labels.fact_problems(session, not_disclosed, companies) == []
        other = {"value": 12.0, "document": "data/raw/acme/FY27Q1/results.pdf", "page": 1,
                 "quote": "a loss on sale of assets of Rs. 12.40 crore"}
        assert labels.fact_problems(session, make_fact(alternatives=[other]), companies) == [
            "alternative: 12.0 is not in the quote"]
        assert "zeta is not a test company" in labels.fact_problems(session, make_fact(company="zeta"), companies)
        incomplete = make_fact()
        del incomplete["reviewed"]
        assert labels.fact_problems(session, incomplete, companies) == ["missing reviewed"]


def test_exceptional_items_count_at_the_filed_total_and_other_one_offs_at_their_label(toolbox):
    with db.get_session() as session:
        add_acme(session)
        add_filed(session, "FY27Q1", "net_profit", 100.0)
        add_filed(session, "FY27Q2", "net_profit", 150.0)
        add_filed(session, "FY27Q1", "exceptional_items", -12.4)
        add_filed(session, "FY27Q2", "exceptional_items", 0.0)
        # the labelled part of the exceptional items is already in the filed total, so it is not added again
        part = make_fact()
        tax_credit = make_fact(id="F002", period="FY27Q2", label="Deferred tax credit", value=50, unit="Rs Mn",
                               effect="gain", within="", quote="a credit of Rs 50 Mn")
        unknown = make_fact(id="F003", period="FY27Q2", value=None, within="", quote="", note="no amount given")
        standalone = make_fact(id="F004", period="FY27Q2", basis="standalone", within="")
        items = labels.one_off_items(session, "acme", ["FY27Q1", "FY27Q2"], [part, tax_credit, unknown, standalone])
        assert items == [{"company": "acme", "period": "FY27Q1", "value": -12.4, "effect": "loss"},
                         {"company": "acme", "period": "FY27Q2", "value": 5.0, "effect": "gain"}]
        question = {"id": "A01", "type": "A", "companies": ["acme"], "periods": ["FY27Q1", "FY27Q2"]}
        answer = labels.expected_answer(session, question, [part, tax_credit, unknown])
        pair = answer["results"][0]["pairs"][0]
        assert answer["answerable"]
        assert (pair["profit_change"], pair["one_off_change"], pair["one_off_share"]) == (50.0, 17.4, 34.8)
        assert labels.exceptional_mismatches(session, [part]) == []
        assert labels.exceptional_mismatches(session, [make_fact(value=10.0)]) == [
            "acme FY27Q1: labelled parts add up to -10.0 crore, filed -12.4"]


def test_a_volume_question_needs_every_figure_but_takes_one_worked_out_in_code(toolbox):
    with db.get_session() as session:
        add_acme(session, "cement")
        add_filed(session, "FY27Q1", "revenue", 1000.0)
        add_filed(session, "FY27Q2", "revenue", 1100.0)
        volume_q1 = make_fact(type="B", item="volume", value=5.0, unit="MMT", effect="", within="")
        volume_q2 = make_fact(type="B", item="volume", period="FY27Q2", value=None, derived_value=5.5, unit="MMT",
                              effect="", within="", note="worked out from the half year")
        price_q1 = make_fact(type="B", item="price", value=None, unit="Rs/t", effect="", within="",
                             note="not disclosed")
        question = {"id": "B01", "type": "B", "companies": ["acme"], "periods": ["FY27Q1", "FY27Q2"]}
        answer = labels.expected_answer(session, question, [volume_q1, volume_q2, price_q1])
        assert not answer["answerable"]
        assert "no figure for price in FY27Q1 (not disclosed or not found)" in answer["results"][0]["pairs"][0][
            "problems"]
        price_q1["value"] = 2000.0
        price_q2 = make_fact(type="B", item="price", period="FY27Q2", value=2000.0, unit="Rs/t", effect="", within="")
        answer = labels.expected_answer(session, question, [volume_q1, volume_q2, price_q1, price_q2])
        pair = answer["results"][0]["pairs"][0]
        assert answer["answerable"]
        assert (pair["volume_change_pct"], pair["volume_share"], pair["price_share"]) == (10.0, 100.0, 0.0)


def test_every_asked_quarter_needs_its_labels(toolbox):
    with db.get_session() as session:
        add_acme(session, "cement")
        questions = [{"id": "A01", "type": "A", "companies": ["acme"], "periods": ["FY27Q1", "FY27Q2"]},
                     {"id": "B01", "type": "B", "companies": ["acme"], "periods": ["FY27Q1"]}]
        nothing = make_fact(id="F002", period="FY27Q2", item="none", value=None, quote="", note="no one-offs")
        both = make_fact(id="F003", period="FY27Q2", value=None, quote="", note="no amount")
        volume = make_fact(id="F004", type="B", item="volume", value=None, quote="", note="not disclosed")
        assert labels.coverage_problems(session, questions, [make_fact(), nothing, volume]) == [
            "acme FY27Q1: no label for price"]
        assert labels.coverage_problems(session, questions, [nothing, both]) == [
            "acme FY27Q1: needs one-off labels or 'none', has []",
            "acme FY27Q2: needs one-off labels or 'none', has ['one_off', 'none']",
            "acme FY27Q1: no label for volume", "acme FY27Q1: no label for price"]


def test_sheets_are_never_written_over_and_marks_are_read_back(monkeypatch, tmp_path):
    monkeypatch.setattr(labels, "GOLD_DIR", tmp_path)
    facts = [make_fact(), make_fact(id="F002"), make_fact(id="F003", value=None, note="not disclosed")]
    assert labels.write_sheet(labels.REVIEW_SHEET, labels.REVIEW_COLUMNS, labels.review_rows(facts))
    rows = labels.read_sheet(labels.REVIEW_SHEET)
    assert rows[2]["value"] == "not disclosed"
    rows[0]["ok"] = " Y "
    rows[1]["ok"] = "n"
    rows[2]["ok"] = "maybe"
    (tmp_path / labels.REVIEW_SHEET).unlink()
    assert labels.write_sheet(labels.REVIEW_SHEET, labels.REVIEW_COLUMNS, rows)
    assert not labels.write_sheet(labels.REVIEW_SHEET, labels.REVIEW_COLUMNS, labels.review_rows(facts))
    assert labels.apply_review(facts) == ["F002", "F003"]
    assert [facts[0]["reviewed"], facts[1]["reviewed"], facts[2]["reviewed"]] == [True, False, False]


def test_two_labellers_agree_on_the_same_amount_in_any_scale(monkeypatch, tmp_path):
    assert labels.same_amount(15.44, "Lakh units", 1544000, "units")
    assert labels.same_amount(-29.98, "crore", 29.98, "Rs crore")
    assert labels.same_amount(1249, "Rs lakh", 12.49, "crore")
    assert not labels.same_amount(5098, "Rs/T", 5042, "Rs/T")
    assert not labels.same_amount(15.44, "Lakh units", 15.44, "Lakh tonnes")
    monkeypatch.setattr(labels, "GOLD_DIR", tmp_path)
    facts = [make_fact(), make_fact(id="F002", value=None, note="not disclosed"), make_fact(id="F003"),
             make_fact(id="F004")]
    answers = [{"id": "F001", "your_value": "(1,240)", "your_unit": "Rs lakh"},
               {"id": "F002", "your_value": "Not disclosed", "your_unit": ""},
               {"id": "F003", "your_value": "about 12", "your_unit": "crore"},
               {"id": "F004", "your_value": "", "your_unit": ""},
               {"id": "F099", "your_value": "7", "your_unit": "crore"}]
    rows = []
    for answer in answers:
        rows.append({"id": answer["id"], "company": "acme", "period": "FY27Q1", "label": "x",
                     "your_value": answer["your_value"], "your_unit": answer["your_unit"], "your_document": "",
                     "your_page": ""})
    labels.write_sheet(labels.BLIND_SHEET, labels.BLIND_COLUMNS, rows)
    answered, differences = labels.agreement(facts)
    assert answered == 4
    assert differences == ["F003: draft 12.4 Rs. crore, yours about 12 crore", "F099: no draft label with this id"]


def read_gold(name: str) -> list[dict]:
    rows = []
    for line in (GOLD_DIR / name).read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def test_hand_label_files_are_well_formed():
    facts = read_gold("pdf_facts.jsonl")
    ids = []
    for fact in facts:
        assert list(fact) == labels.FACT_KEYS
        assert fact["item"] in labels.ITEMS[fact["type"]] and fact["source"] == "pdf_only"
        if fact["value"] is not None:
            assert fact["quote"] and fact["document"] and isinstance(fact["page"], int)
        else:
            assert fact["note"]
        if fact["item"] == "one_off":
            assert fact["effect"] in labels.EFFECTS
        ids.append(fact["id"])
    assert ids == sorted(ids) and len(ids) == len(set(ids))
    questions = read_gold("questions.jsonl")
    answers = read_gold("expected.jsonl")
    assert len(answers) == len(questions)
    for question, answer in zip(questions, answers, strict=True):
        assert question["id"] == answer["id"] and question["answerable"] == answer["answerable"]
    main_ids = []
    for question in questions:
        if question["set"] == "main":
            main_ids.append(question["id"])
    rubric_ids = []
    for rubric in read_gold("conclusions.jsonl"):
        assert rubric["points"]
        rubric_ids.append(rubric["id"])
    assert rubric_ids == main_ids
    freeform = read_gold("freeform.jsonl")
    assert len(freeform) == 10
    for question in freeform:
        assert question["companies"] and question["periods"] and question["question"]
        for fact in question["key_facts"]:
            assert fact["text"] and fact["quote"] and isinstance(fact["page"], int)
    routing = read_gold("routing.jsonl")
    assert len(routing) == 10
    for question in routing:
        expected = question["expected"]
        assert expected["route"] in router.ROUTES
        assert list(expected) == ["route", "question_type", "metric", "companies", "periods", "stopped"]
