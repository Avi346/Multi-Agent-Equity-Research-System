from equity_research import agents, db, lead
from equity_research.db import Claim, Document, Page, Run, XbrlFact
from equity_research.tools import make_tools


def add(*rows):
    with db.get_session() as session:
        for row in rows:
            session.add(row)
        session.commit()


def exceptional(period, value):
    return XbrlFact(company="hero", period=period, basis="standalone", metric="exceptional_items", value_crore=value)


def test_the_head_start_lists_documents_and_pages_for_the_question(toolbox):
    add(Document(id=9, company="hero", sector="autos", fy_end="March", period="FY27Q2", doc_type="presentation",
                 path="slides.pdf", num_pages=1),
        Page(document_id=9, page_number=1, text="Sales volume: total vehicles sold 64.69 lakh units"))
    start = agents.head_start(toolbox, ["FY27Q1", "FY27Q2"], "B")
    assert "[doc 9] presentation FY27Q2 (1 pages)" in start
    assert "- [doc 9 page 1] presentation FY27Q2" in start
    assert "already on file" in start and "exceptional items line" not in start
    # another company's filings never appear
    assert "9,999.00" not in start and "doc 2" not in start


def test_a_quarter_without_filings_is_searched_in_the_filings_a_year_later(toolbox):
    assert agents.filing_periods(toolbox, ["FY26Q2", "FY27Q2"]) == ["FY27Q2"]
    assert agents.filing_periods(toolbox, ["FY27Q1", "FY27Q2"]) == ["FY27Q2", "FY27Q1"]


def test_readers_are_told_where_an_older_quarter_is_printed(toolbox):
    start = agents.head_start(toolbox, ["FY26Q2", "FY27Q2"], "B")
    assert "FY26Q2 has no filings here. The FY27Q2 filings print its figures" in start
    assert "FY27Q2 has no filings" not in start
    # RAG gets the same line
    assert "FY26Q2 has no filings here" in agents.on_file("hero", ["FY26Q2"], "B")[0]
    # nothing to say when the filings a year later are missing too, or for a quarter written another way
    assert agents.older_quarters("hero", ["FY25Q2", "Q2 FY27", "FY27H1"]) == []


def test_a_one_off_question_starts_with_the_filed_totals(toolbox):
    add(XbrlFact(company="hero", period="FY27Q2", basis="standalone", metric="net_profit", value_crore=100.0),
        exceptional("FY27Q2", -39.5), exceptional("FY27Q1", 0.0))
    start = agents.head_start(toolbox, ["FY27Q1", "FY27Q2"], "A")
    assert "FY27Q1: 0.00; FY27Q2: -39.50" in start


def test_a_free_form_question_gets_only_the_documents(toolbox):
    start = agents.head_start(toolbox, ["FY27Q2"], None)
    assert "[doc 1]" in start and "already on file" not in start and "first search" not in start


def test_a_follow_up_round_sees_what_was_saved(toolbox):
    assert agents.earlier_findings("hero", 1) == ""
    add(Claim(run_id=1, company="hero", kind="numeric", metric_label="Volume", statement="Volume was 64.69 lakh",
              period="FY27Q2", value=64.69, document_id=1, page=1, status="unconfirmed",
              verifier_note="the verifier did not find it"),
        Claim(run_id=1, company="tvsmotor", kind="numeric", metric_label="Volume", statement="other company",
              period="FY27Q2", value=1.0, document_id=2, page=1))
    text = agents.earlier_findings("hero", 1)
    assert "Volume was 64.69 lakh" in text and "did not find it" in text and "other company" not in text


def settled(items, totals):
    rows = []
    for period, value in totals.items():
        rows.append(exceptional(period, value))
    add(*rows)
    run = Run(id=5, question="q", companies=["hero"], periods=["FY27Q1", "FY27Q2"])
    with db.get_session() as session:
        return lead.use_filed_totals(session, run, items, {"hero": "standalone"})


def item(value, effect, line, period="FY27Q2", claim=7):
    return {"claim": claim, "company": "hero", "period": period, "value": value, "effect": effect, "line": line}


def test_items_that_add_up_to_the_filed_total_are_kept(toolbox):
    items = [item(43.23, "loss", "exceptional", claim=1), item(29.98, "gain", "exceptional", claim=2)]
    assert settled(items, {"FY27Q2": -13.25, "FY27Q1": 0.0}) == items


def test_the_filed_total_replaces_items_that_do_not_add_up(toolbox):
    result = settled([item(43.23, "loss", "exceptional"), item(9.0, "gain", "other")], {"FY27Q2": -13.25})
    assert [entry["value"] for entry in result] == [9.0, 13.25]
    assert result[1]["effect"] == "loss" and result[1]["claim"] is None


def test_a_missed_exceptional_line_is_filled_from_the_filed_total(toolbox):
    result = settled([], {"FY27Q1": 20.0, "FY27Q2": -0.02})
    assert len(result) == 1 and (result[0]["period"], result[0]["effect"]) == ("FY27Q1", "gain")


def test_with_no_filed_total_the_pick_stands(toolbox):
    items = [item(43.23, "loss", "exceptional")]
    assert settled(items, {"FY27Q2": 0.0}) == items


def test_the_verifiers_toolbox_never_holds_filed_totals(toolbox):
    assert "exceptional" not in agents.list_documents(make_tools("hero", 1, 5, role="verifier"))
