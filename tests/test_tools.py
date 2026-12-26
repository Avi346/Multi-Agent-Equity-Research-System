import re

import pytest
from sqlmodel import select

from equity_research import db
from equity_research.db import Claim, Document, Page, Run
from equity_research.search import build_index, search
from equity_research.tool_specs import TOOL_SPECS
from equity_research.tools import (
    TOOLS,
    closest_passage,
    compute,
    heading_beside,
    is_done,
    make_tools,
    precision_in_quote,
    quote_on_page,
    run_tool,
    without_labels,
)


def numeric_claim(**changes):
    args = {"kind": "numeric", "statement": "Revenue was 14,687.43 crore", "metric_label": "revenue",
            "period": "Q2 FY27", "basis": "standalone", "document_id": 1, "page": 1,
            "quote": "Revenue from operations 14,687.43", "value": 14687.43, "unit": "crore"}
    args.update(changes)
    return args


def saved_claims():
    with db.get_session() as session:
        return session.exec(select(Claim)).all()


def test_a_good_claim_is_normalised_and_saved(toolbox):
    run_tool(toolbox, "read_page", {"document_id": 1, "page": 1})
    result = run_tool(toolbox, "write_claim", numeric_claim())

    assert "Claim 1 saved" in result
    claim = saved_claims()[0]
    assert (claim.period, claim.basis, claim.precision, claim.found_with) == ("FY27Q2", "standalone", 2, "read_page")


def test_a_quote_that_is_not_on_the_page_is_rejected(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(quote="Revenue from sales grew strongly 14,687.43"))
    assert "not on page 1" in result
    assert "Lines on this page with that value: Revenue from operations 14,687.43 12,500.10" in result
    assert saved_claims() == []


def test_a_short_quote_is_shown_the_row_with_its_value(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(quote="14,687.43"))
    assert "too short" in result and "Revenue from operations 14,687.43 12,500.10" in result


def test_a_chart_value_with_its_period_is_a_long_enough_quote(toolbox):
    with db.get_session() as session:
        session.add(Page(document_id=1, page_number=9, text="Occupancy",
                         tables_md="Occupancy | ARPOB\nQ1FY26: 60.1% | Q1FY27: 59.6% | Q1FY26: 67,300"))
        session.commit()
    chart = {"statement": "Occupancy was as shown", "metric_label": "occupancy", "page": 9, "unit": "%"}
    # a number alone, a number cut short, and a value from beside another period
    for quote, value in [("60.1%", 60.1), ("Q1FY26: 60", 60), ("Q1FY26: 59.6%", 59.6)]:
        result = run_tool(toolbox, "write_claim", numeric_claim(**chart, period="FY26Q1", quote=quote, value=value))
        assert "too short" in result, quote
    other_period = numeric_claim(**chart, period="FY27Q1", quote="Q1FY26: 60.1%", value=60.1)
    assert "is FY26Q1, not FY27Q1" in run_tool(toolbox, "write_claim", other_period)
    assert saved_claims() == []

    result = run_tool(toolbox, "write_claim", numeric_claim(**chart, period="FY26Q1", quote="Q1FY26: 60.1%", value=60.1))
    assert "Claim 1 saved" in result


def test_a_negative_value_finds_its_bracketed_row(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(quote="Net profit was 1,203.50 crore", value=-1203.50))
    assert "Net profit for the period (1,203.50) 980.00" in result


def test_without_a_row_for_the_value_the_closest_text_is_shown(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(quote="Revenue from sales grew strongly 14,000.00",
                                                           value=14000.0))
    assert 'Closest text on the page: "Revenue from operations 14,687.43 12,500.10' in result
    assert saved_claims() == []


def test_a_search_for_a_quarter_with_no_documents_points_a_year_later(toolbox):
    result = run_tool(toolbox, "search_pages", {"query": "net profit", "period": "FY26Q2"})
    assert "no document is for FY26Q2" in result and "Search with period FY27Q2" in result
    result = run_tool(toolbox, "search_pages", {"query": "nothing like this", "period": "FY27Q2"})
    assert result.startswith("No pages matched.")


def test_a_value_that_is_not_in_its_quote_is_rejected(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(value=14700))
    assert "not in the quote" in result
    assert saved_claims() == []


def test_a_value_under_the_heading_of_another_period_is_rejected(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(printed_period="Half year ended 30.09.2026 (Unaudited)"))
    assert "is FY27H1, not FY27Q2" in result
    result = run_tool(toolbox, "write_claim", numeric_claim(printed_period="Quarter ended 30.09.2025"))
    assert "is FY26Q2, not FY27Q2" in result
    # a date alone may end a quarter or a half year, but not a period of another year
    result = run_tool(toolbox, "write_claim", numeric_claim(printed_period="September 30, 2025"))
    assert "is FY26Q2 or FY26H1, not FY27Q2" in result
    assert saved_claims() == []

    result = run_tool(toolbox, "write_claim", numeric_claim(printed_period="Half year ended 30.09.2026",
                                                            period="H1 FY27"))
    assert "Claim 1 saved" in result


@pytest.mark.parametrize("printed", ["Quarter ended 30.09.2026", "30.09.2026", "none", "", None, 2026])
def test_a_heading_that_fits_or_cannot_be_read_is_accepted(toolbox, printed):
    result = run_tool(toolbox, "write_claim", numeric_claim(printed_period=printed))
    assert "Claim 1 saved" in result


def add_page_in_million():
    with db.get_session() as session:
        session.add(Page(document_id=1, page_number=2, text="Statement of results (₹ in million)\n"
                         "Other income 105.86 98.10\nVehicles sold 16.77 17.14\n"
                         "The company paid a dividend of ₹ 50 crore in July"))
        session.commit()


def test_a_money_unit_must_be_the_one_the_page_uses(toolbox):
    add_page_in_million()
    other_income = numeric_claim(page=2, metric_label="other income", statement="Other income was 105.86",
                                 quote="Other income 105.86 98.10", value=105.86)
    result = run_tool(toolbox, "write_claim", other_income)
    assert "gives money as '₹ in million', not in crore" in result
    assert "saved" in run_tool(toolbox, "write_claim", other_income | {"unit": "₹ million"})
    assert (saved_claims()[0].value, saved_claims()[0].unit) == (10.586, "crore")

    dividend = numeric_claim(page=2, metric_label="dividend", statement="The dividend was 50 crore",
                             quote="a dividend of ₹ 50 crore", value=50)
    assert "saved" in run_tool(toolbox, "write_claim", dividend)
    vehicles = numeric_claim(page=2, metric_label="vehicles sold", statement="It sold 16.77 lakh vehicles",
                             quote="Vehicles sold 16.77 17.14", value=16.77, unit="lakh")
    assert "say what it counts" in run_tool(toolbox, "write_claim", vehicles)
    assert "saved" in run_tool(toolbox, "write_claim", vehicles | {"unit": "lakh units"})


def test_the_verifier_must_use_the_unit_of_the_page_too(toolbox):
    add_page_in_million()
    verifier = make_tools("hero", run_id=1, budget=20, role="verifier")
    verifier["questions"] = {1: "figure"}
    answer = {"question": 1, "found": True, "value": 105.86, "unit": "crore", "document_id": 1, "page": 2,
              "quote": "Other income 105.86 98.10"}
    assert "gives money as '₹ in million'" in run_tool(verifier, "answer", answer)
    assert "saved" in run_tool(verifier, "answer", answer | {"unit": "million"})


def test_quote_matching_forgives_layout_but_not_changed_words_or_numbers():
    page = ["Net pro\ufb01t from opera- tions\n increased   to 14,687.43 crore in Q2"]
    assert quote_on_page("net profit from operations increased to 14687.43", page)
    assert not quote_on_page("Net profit from operations decreased to 14,687.43", page)
    assert not quote_on_page("Net profit from operations increased to 14,887.43", page)


def test_the_sign_must_match_brackets_on_the_page(toolbox):
    quote = "Net profit for the period (1,203.50)"
    assert "not in the quote" in run_tool(toolbox, "write_claim", numeric_claim(quote=quote, value=1203.5, statement="Net loss"))
    assert "saved" in run_tool(toolbox, "write_claim", numeric_claim(quote=quote, value=-1203.5, unit="lakh",
                                                                       statement="Net loss"))
    assert saved_claims()[0].value == pytest.approx(-12.035)
    assert saved_claims()[0].unit == "crore"
    # 2 decimals in lakh are 4 decimals in crore
    assert saved_claims()[0].precision == 4


def test_numbers_in_the_statement_must_be_in_the_quote(toolbox):
    made_up = numeric_claim(statement="Revenue was 14,687.43 crore, up 21% in FY27Q2")
    assert "not in the quote (21)" in run_tool(toolbox, "write_claim", made_up)
    honest = numeric_claim(statement="Revenue for Q2 FY27 was 14,687.43 crore against 12,500.10 crore",
                           quote="Revenue from operations 14,687.43 12,500.10")
    assert "saved" in run_tool(toolbox, "write_claim", honest)
    labels = numeric_claim(statement="In FY 2026-27 (year 2026-27) revenue was 14,687.43 crore")
    assert "saved" in run_tool(toolbox, "write_claim", labels)
    gap = {"kind": "not_disclosed", "statement": "Margin of 15% is not disclosed for FY27Q2",
           "metric_label": "EBITDA margin", "period": "FY27Q2"}
    run_tool(toolbox, "search_pages", {"query": "EBITDA margin"})
    assert "not in the quote (15)" in run_tool(toolbox, "write_claim", gap)


def test_not_disclosed_is_refused_until_the_quarters_filings_were_looked_at(toolbox):
    claim = {"kind": "not_disclosed", "statement": "Volume is not disclosed", "metric_label": "Sales volume",
             "period": "FY27Q2"}
    assert "have not searched or read the FY27Q2 results" in run_tool(toolbox, "write_claim", claim)
    # a search in another quarter or another kind of filing does not count
    run_tool(toolbox, "search_pages", {"query": "volume", "period": "FY27Q1"})
    run_tool(toolbox, "search_pages", {"query": "volume", "doc_type": "transcript"})
    assert "have not searched" in run_tool(toolbox, "write_claim", claim)
    # a quarter with no filings of its own is looked up in the filings a year later
    claim["period"] = "FY26Q2"
    assert "the FY27Q2 results" in run_tool(toolbox, "write_claim", claim)
    run_tool(toolbox, "read_page", {"document_id": 1, "page": 1})
    assert "saved" in run_tool(toolbox, "write_claim", claim)


def test_a_figure_that_looks_like_a_year_is_still_a_figure():
    for text in ["was 1901.53 crore", "was 1,901.53 crore", "was 2013 crore", "Rs 1950 a tonne", "\u20b92041 per day",
                 "2050 lakh units", "rose 2000%", "up from 1999.5"]:
        assert re.search(r"\d", without_labels(text)), text
    assert "1901.53" in without_labels("three months ended 31.03.2026 was 1901.53 crore")
    for text in ["in 2026, profit rose", "year 2026-27", "March 31, 2026 was", "for 2026.", "(2025)"]:
        assert re.search(r"\d", without_labels(text)) is None, text


CHART = "Sales Volume\nLakh Tons\n33.26\n38.96\n35.98\nQ1 FY'26\nQ4 FY'26\nQ1 FY'27"
CHART_ROWS = "Sales Volume\nLakh Tons\nQ1 FY'26: 33.26 | Q4 FY'26: 38.96 | Q1 FY'27: 35.98"


def add_chart_page(table=CHART_ROWS, text=CHART, from_image=False):
    with db.get_session() as session:
        session.add(Document(id=9, company="hero", sector="autos", fy_end="March", period="FY27Q1",
                             doc_type="presentation", path="hero_slides.pdf", num_pages=1))
        session.add(Page(document_id=9, page_number=1, text=text, tables_md=table, from_image=from_image))
        session.commit()


def test_a_slide_with_matched_charts_is_shown_once(toolbox):
    add_chart_page()
    shown = run_tool(toolbox, "read_page", {"document_id": 9, "page": 1})
    assert CHART_ROWS in shown and CHART not in shown


MARGIN = "Margin\n7.0\n8.8\nQ1 FY'26\nQ1 FY'27"
MARGIN_ROWS = "8.8\n7.0\nMargin\nQ1 FY'26 | Q1 FY'27"


def test_a_slide_with_an_unmatched_chart_is_shown_with_its_plain_text(toolbox):
    # one chart was matched, the other was not: its rows alone would sort the values by the height of the bars
    add_chart_page(f"{CHART_ROWS}\n{MARGIN_ROWS}", f"{MARGIN}\n{CHART}")
    shown = run_tool(toolbox, "read_page", {"document_id": 9, "page": 1})
    assert CHART_ROWS in shown and MARGIN_ROWS in shown and MARGIN in shown
    # the matched chart's values are not repeated: in the plain text they can stand under another chart's name
    assert shown.count("33.26") == shown.count("38.96") == shown.count("35.98") == 1


def test_a_value_printed_in_both_charts_stays_in_the_plain_text(toolbox):
    margin = MARGIN.replace("7.0", "33.26")
    add_chart_page(f"{CHART_ROWS}\n{MARGIN_ROWS.replace('7.0', '33.26')}", f"{margin}\n{CHART}")
    assert margin in run_tool(toolbox, "read_page", {"document_id": 9, "page": 1})


def test_a_scanned_slide_is_shown_once(toolbox):
    add_chart_page(table=CHART, from_image=True)
    assert run_tool(toolbox, "read_page", {"document_id": 9, "page": 1}).count("Sales Volume") == 1


def test_a_chart_value_is_saved_with_the_periods_around_it(toolbox):
    add_chart_page()
    claim = {"kind": "numeric", "statement": "Sales volume was 38.96 lakh tons", "metric_label": "Sales volume",
             "period": "FY26Q4", "document_id": 9, "page": 1, "quote": "38.96", "value": 38.96, "unit": "lakh tons"}
    refusal = run_tool(toolbox, "write_claim", claim)
    # the refusal must offer a quote that is accepted when copied
    offered = refusal.split("with that value: ")[1].split(" Copy one of them")[0]
    assert offered == "Q1 FY'26: 33.26 | Q4 FY'26: 38.96 | Q1 FY'27: 35.98"
    claim["quote"] = offered
    assert "saved" in run_tool(toolbox, "write_claim", claim)


def test_a_figure_saved_as_a_quote_is_checked_like_a_figure(toolbox):
    assert "saved" in run_tool(toolbox, "write_claim", numeric_claim(kind="quote"))
    assert saved_claims()[0].kind == "numeric"
    assert "not in the quote" in run_tool(toolbox, "write_claim", numeric_claim(kind="quote", value=99.0))


def test_the_search_treats_both_spellings_and_plurals_as_one_word():
    index = build_index(["net sales realization per tonne", "employee costs", "sales volumes in tonnes"])
    assert search(index, "realisations") == [0]
    assert search(index, "volume")[0] == 2


def test_dates_are_not_figures():
    assert re.search(r"\d", without_labels("quarter ended September 30, 2026 and 30th Sept 2025")) is None
    assert re.search(r"\d", without_labels("as at 31.03.2026 and 1 Apr")) is None
    assert "25" in without_labels("profit declined 25% in March")
    assert "30" in without_labels("market share of 30 percent")


def test_period_labels_and_claim_ids_are_not_figures():
    labels = ["Q2FY27 and Q2FY26", "Q2 FY27", "FY27Q2", "H1FY27", "9MFY27", "9M FY27", "2QFY27", "Q2FY2027",
              "FY2026-27", "FY 2026-27", "FY'27", "Claim 3 records", "see Claims 1, 2 and 3", "claims 10–13"]
    for text in labels:
        assert re.search(r"\d", without_labels(text)) is None, text


def test_figures_next_to_labels_are_still_caught():
    assert "27" in without_labels("revenue 27 crore in Q2")
    assert "1,203.50" in without_labels("FY27 revenue 1,203.50")
    assert "45" in without_labels("claims 1 and 2 total 45")
    assert "56.4" in without_labels("H1 FY27 PAT 56.4")
    assert "45" in without_labels("FY27 - 45 crore")
    assert "9" in without_labels("a one-off of Rs 9M")


def test_a_dash_counts_as_zero(toolbox):
    claim = numeric_claim(quote="Exceptional items - -", value=0, metric_label="exceptional items",
                          statement="No exceptional items")
    assert "saved" in run_tool(toolbox, "write_claim", claim)


def test_a_quote_of_dashes_is_on_no_page(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(quote="- - -", value=0, statement="No revenue"))
    assert "The quote is not on page 1" in result
    assert saved_claims() == []


@pytest.mark.parametrize("wrong", [{"basis": None}, {"unit": 5}, {"statement": None}, {"page": [1]},
                                   {"quote": ["Revenue from operations 14,687.43"]}])
def test_a_wrongly_typed_argument_goes_back_to_the_agent(toolbox, wrong):
    result = run_tool(toolbox, "write_claim", numeric_claim(**wrong))
    assert result.startswith("Bad arguments for write_claim")
    assert saved_claims() == []


def test_only_money_amounts_are_turned_into_crore(toolbox):
    run_tool(toolbox, "write_claim", numeric_claim(quote="Basic EPS (Rs) 12.50", value=12.5, unit="Rs",
                                                   statement="Basic EPS"))
    run_tool(toolbox, "write_claim", numeric_claim(quote="Vehicles sold 64.69 lakh units", value=64.69,
                                                   unit="lakh units", statement="Vehicles sold"))
    units = []
    for claim in saved_claims():
        units.append((claim.value, claim.unit))
    assert units == [(12.5, "Rs"), (64.69, "lakh units")]


def test_found_with_keeps_how_the_page_was_first_found(toolbox):
    run_tool(toolbox, "search_pages", {"query": "revenue from operations"})
    run_tool(toolbox, "read_page", {"document_id": 1, "page": 1})
    run_tool(toolbox, "write_claim", numeric_claim())
    assert saved_claims()[0].found_with == "search_pages"


def test_not_disclosed_needs_no_quote_but_others_need_their_fields(toolbox):
    not_disclosed = {"kind": "not_disclosed", "statement": "EBITDA per vehicle is not disclosed",
                     "metric_label": "EBITDA per vehicle", "period": "FY27Q2"}
    run_tool(toolbox, "search_pages", {"query": "EBITDA per vehicle"})
    assert "saved" in run_tool(toolbox, "write_claim", not_disclosed)
    assert "needs value" in run_tool(toolbox, "write_claim", numeric_claim(value=None))
    assert "period" in run_tool(toolbox, "write_claim", numeric_claim(period="sometime"))


def test_calculator_maths():
    assert compute("pct_change", 100, 125) == 25.0
    assert compute("diff", 10, 4) == 6
    assert compute("ratio", 1, 3) == 0.3333
    assert compute("margin", 25, 200) == 12.5
    assert compute("sum", 1.5, 2) == 3.5
    for op, a, b in [("ratio", 1, 0), ("pct_change", 0, 5), ("pct_change", -50, -25), ("power", 2, 3)]:
        with pytest.raises(ValueError):
            compute(op, a, b)


def test_calculate_only_works_on_saved_facts(toolbox):
    assert "Not calculated" in run_tool(toolbox, "calculate", {"op": "diff", "a": "100", "b": "4"})
    result = run_tool(toolbox, "calculate", {"op": "pct_change", "a": "xbrl revenue FY27Q1 standalone",
                                             "b": "xbrl revenue FY27Q2 standalone"})
    assert "= 22.3953" in result
    assert toolbox["calculations"][0]["result"] == 22.3953


def test_finish_summary_must_not_contain_numbers(toolbox):
    assert "Not finished" in run_tool(toolbox, "finish", {"summary": "Profit rose 41% in FY27Q2."})
    assert not toolbox["finished"]
    assert "Not finished" in run_tool(toolbox, "finish", {"summary": "Profit was 1,860.55 crore, see claim 1."})
    summary = "Profit rose in Q2 and H1 FY27 versus FY26Q2 (claims 1, 2 and 3; claims 10\u201313; see claim 4)."
    assert run_tool(toolbox, "finish", {"summary": summary}).startswith("Investigation finished")


def test_one_company_cannot_see_another_companys_documents(toolbox):
    assert "not one of hero's" in run_tool(toolbox, "read_page", {"document_id": 2, "page": 1})
    assert "not one of hero's" in run_tool(toolbox, "navigate_tree", {"document_id": 2})
    assert "doc 2" not in run_tool(toolbox, "list_documents", {})
    stolen = numeric_claim(document_id=2, quote="Revenue from operations 9,999.00", value=9999)
    assert "not one of hero's" in run_tool(toolbox, "write_claim", stolen)


def test_search_only_returns_this_companys_pages(toolbox):
    result = run_tool(toolbox, "search_pages", {"query": "revenue from operations secret tvs ebitda"})
    assert "[doc 1 page 1]" in result
    assert "doc 2" not in result
    assert "No pages matched" in run_tool(toolbox, "search_pages", {"query": "secret tvs"})


def test_search_can_keep_one_period(toolbox):
    assert "[doc 3 page 1]" in run_tool(toolbox, "search_pages", {"query": "one-off gain"})
    assert "No pages matched" in run_tool(toolbox, "search_pages", {"query": "one-off gain", "period": "Q2 FY27"})


def test_tree_and_xbrl_tools(toolbox):
    assert "[node 1] Results (pages 1-1)" in run_tool(toolbox, "navigate_tree", {"document_id": 1})
    result = run_tool(toolbox, "get_xbrl_fact", {"metric": "revenue", "period": "Q2 FY27", "basis": "Standalone"})
    assert "14687.43 crore (checks passed)" in result


def test_budget_stops_at_zero_but_finish_is_free(toolbox):
    xbrl = {"metric": "revenue", "period": "FY27Q2", "basis": "standalone"}
    toolbox["calls_left"] = 5
    assert run_tool(toolbox, "get_xbrl_fact", xbrl).endswith("(tool calls left: 4)")
    assert "left: 3. Save your remaining claims now, then call finish." in run_tool(toolbox, "get_xbrl_fact", xbrl)
    run_tool(toolbox, "get_xbrl_fact", xbrl)
    run_tool(toolbox, "get_xbrl_fact", xbrl)
    assert run_tool(toolbox, "no_such_tool", {}).endswith("(tool calls left: 0)")
    assert is_done(toolbox)
    assert run_tool(toolbox, "get_xbrl_fact", xbrl).startswith("Budget used up.")
    assert run_tool(toolbox, "finish", {"summary": "done, see claim 1"}).startswith("Investigation finished")
    assert toolbox["calls_left"] == 0


def test_last_third_of_budget_is_for_writing(toolbox):
    assert toolbox["writing_reserve"] == 7
    toolbox["calls_left"] = 8
    assert "Reading new pages is now closed" in run_tool(toolbox, "read_page", {"document_id": 1, "page": 1})
    for name, args in [("search_pages", {"query": "revenue"}), ("read_page", {"document_id": 3, "page": 1}),
                       ("navigate_tree", {"document_id": 1}), ("list_documents", {})]:
        refused = run_tool(toolbox, name, args)
        assert refused.startswith("Reading new pages is closed") and "(doc 1 page 1)" in refused
    assert toolbox["calls_left"] == 7
    # a page it already read can be opened again, so nothing has to be saved from memory; it still costs a call
    assert run_tool(toolbox, "read_page", {"document_id": 1, "page": 1}).startswith("Doc 1, page 1")
    assert toolbox["calls_left"] == 6
    assert "checks passed" in run_tool(toolbox, "get_xbrl_fact",
                                       {"metric": "revenue", "period": "FY27Q2", "basis": "standalone"})
    assert "saved" in run_tool(toolbox, "write_claim", numeric_claim())
    assert toolbox["calls_left"] == 4


def test_leads_and_finish(toolbox):
    run_tool(toolbox, "add_lead", {"description": "margin fell", "where_to_look": "Q2 transcript"})
    run_tool(toolbox, "finish", {"summary": "done"})
    assert is_done(toolbox)
    assert "finished" in run_tool(toolbox, "list_documents", {})
    with db.get_session() as session:
        assert session.get(Run, 1).leads[0]["where_to_look"] == "Q2 transcript"


def test_bm25_ranks_the_page_with_rare_words_first():
    index = build_index(["revenue revenue profit", "ebitda per tonne fell", "revenue grew"])
    assert search(index, "ebitda per tonne")[0] == 1
    assert search(index, "nothing here") == []


def test_every_tool_has_a_spec():
    names = []
    for item in TOOL_SPECS:
        names.append(item["function"]["name"])
    assert sorted(names) == sorted(TOOLS)


def test_the_hint_shows_the_whole_table_row():
    # a real rejected quote: the label was joined to a value from a later column
    page = ("| 8 Tax expense | 600.12 | 480.40 | 410.00 |\n"
            "| 9 Profit after tax (7-8) | 1,860.55 | 1,417.93 | 1,320.98 | 3,278.48 |\n"
            "| 10 Other comprehensive income | 28.31 | (7.36) | 22.19 |")
    hint = closest_passage("Profit after tax 1,320.98", page)
    assert hint == "| 9 Profit after tax (7-8) | 1,860.55 | 1,417.93 | 1,320.98 | 3,278.48 |"
    assert closest_passage("anything", "") == ""


def test_the_same_figure_is_not_saved_twice(toolbox):
    assert "Claim 1 saved" in run_tool(toolbox, "write_claim", numeric_claim())
    result = run_tool(toolbox, "write_claim", numeric_claim(metric_label="revenue from operations (consolidated view)"))
    assert "already claim 1" in result
    assert "Claim 2 saved" in run_tool(toolbox, "write_claim", numeric_claim(period="FY27Q1"))
    assert len(saved_claims()) == 2


def test_the_period_code_wrote_beside_a_slide_value_must_be_the_claimed_one(toolbox):
    row = "FY25: 1,061 / 929 | FY26: 1,248 / 1,052 | FY25: 65.3% | FY26: 61.2%"
    with db.get_session() as session:
        session.add(Page(document_id=1, page_number=2, text="Beds | Average Occupancy Rate\n" + row))
        session.commit()
    # the agent says the heading is the quarter's, but the slide shows a full-year figure
    claim = numeric_claim(statement="Occupancy was 61.2%", metric_label="occupancy", page=2, quote=row, value=61.2,
                          unit="%", printed_period="Q2 FY27")
    assert "'FY26' is FY26, not FY27Q2" in run_tool(toolbox, "write_claim", claim)
    claim.update(period="FY26", printed_period="FY26")
    assert "saved" in run_tool(toolbox, "write_claim", claim)
    assert heading_beside(1052, row) == "FY26" and heading_beside(929, row) == "FY25"
    # no opinion on a table row, a sentence, or a value that stands in two places
    for value, quote in [(1013, "| Net sales | 1,021 | 1,013 |"), (10, "Q1FY27: 10% | Q2FY27: 10%"),
                         (2.2, "Q1FY27: volume of 2.58 against 2.20 a year ago")]:
        assert heading_beside(value, quote) == ""


def test_the_digits_of_a_period_are_not_a_figure():
    quote = "Q1FY26: 67,300 | Q1 FY\u201927: 73,500 | H1FY2027: 540"
    assert precision_in_quote(73500, quote) == 0 and precision_in_quote(540, quote) == 0
    for digits in [1, 26, 27, 2027]:
        assert precision_in_quote(digits, quote) is None
    # a table can hold a number that only looks like a year
    assert precision_in_quote(2013, "Patients in Q1FY27 | 2013 | 1950") == 0


def test_a_dash_is_a_zero_only_in_a_place_of_its_own():
    for quote in ["Exceptional items | - | (109)", "Exceptional items (refer note 6) | -", "- | - | 47.80",
                  "Exceptional item (Refer Note: 7) -", "Impact of new Labour Codes - - - 47.80",
                  "Exceptional items: Nil", "Share in associates | 0.00 | 0.05"]:
        assert precision_in_quote(0, quote) is not None, quote
    for quote in ["Census Beds Non - Census Beds", "Operational Beds | Volumes (\u2018000)(3)", "EBITDA margin -5.2%",
                  "Exceptional items | 10,000", "Loss - exceptional items | 47.80"]:
        assert precision_in_quote(0, quote) is None, quote


def test_a_refused_claim_does_not_use_up_a_call(toolbox):
    toolbox["calls_left"] = 2
    for _ in range(5):
        assert "too short" in run_tool(toolbox, "write_claim", numeric_claim(quote="14,687.43"))
    assert toolbox["calls_left"] == 2
    assert "saved" in run_tool(toolbox, "write_claim", numeric_claim())
    assert toolbox["calls_left"] == 1


def ask_volume_or_price(question_type="B"):
    with db.get_session() as session:
        session.add(Document(id=8, company="jupiter", sector="hospitals", fy_end="March", period="FY27Q2",
                             doc_type="results", path="jupiter.pdf", num_pages=1))
        run = session.get(Run, 1)
        run.periods = ["FY27Q1", "FY27Q2"]
        run.config = {"question_type": question_type}
        session.add(run)
        session.commit()


def add_finding(company, period, label, kind="numeric", status="pending"):
    with db.get_session() as session:
        session.add(Claim(run_id=1, company=company, kind=kind, statement="s", metric_label=label, period=period,
                          status=status))
        session.commit()


def test_a_reader_is_told_once_which_figures_are_still_open(toolbox):
    ask_volume_or_price()
    add_finding("hero", "FY27Q1", "Vehicles sold")
    add_finding("hero", "FY27Q2", "Net profit")
    add_finding("hero", "FY27Q2", "Vehicles sold", status="superseded")
    add_finding("hero", "FY27Q2", "Vehicles sold", kind="quote")
    first = run_tool(toolbox, "finish", {"summary": "All done."})
    assert first.startswith("Not finished: Nothing is saved yet for hero FY27Q2: vehicles sold")
    assert "FY27Q1" not in first and "not_disclosed" in first and not toolbox["finished"]
    # refused only once, so a reader that cannot settle it still ends
    assert run_tool(toolbox, "finish", {"summary": "All done."}).startswith("Investigation finished.")


def test_a_settled_reader_can_finish_at_once(toolbox):
    ask_volume_or_price()
    beds = make_tools("jupiter", run_id=1, budget=20)
    for period in ["FY27Q1", "FY27Q2"]:
        add_finding("jupiter", period, "Operational beds")
        add_finding("jupiter", period, "Average occupancy")
        add_finding("jupiter", period, "ARPOB", kind="not_disclosed")
    assert run_tool(beds, "finish", {"summary": "All done."}).startswith("Investigation finished.")


def test_only_volume_or_price_readers_with_calls_left_are_held_back(toolbox):
    ask_volume_or_price("A")
    assert run_tool(toolbox, "finish", {"summary": "All done."}).startswith("Investigation finished.")
    with db.get_session() as session:
        run = session.get(Run, 1)
        run.config = {"question_type": "B"}
        session.add(run)
        session.commit()
    empty = make_tools("hero", run_id=1, budget=0)
    assert run_tool(empty, "finish", {"summary": "All done."}).startswith("Investigation finished.")
    closing = make_tools("hero", run_id=1, budget=5)
    closing["closing"] = True
    assert run_tool(closing, "finish", {"summary": "All done."}).startswith("Investigation finished.")
    checker = make_tools("hero", run_id=1, budget=5, role="verifier")
    assert run_tool(checker, "finish", {"summary": "All done."}).startswith("Investigation finished.")


def test_open_figures_are_named_when_reading_closes(toolbox):
    ask_volume_or_price()
    reader = make_tools("hero", run_id=1, budget=3)
    run_tool(reader, "list_documents", {})
    closed = run_tool(reader, "list_documents", {})
    assert "Reading new pages is now closed" in closed and "hero FY27Q1: vehicles sold" in closed
    add_finding("hero", "FY27Q1", "Vehicles sold")
    add_finding("hero", "FY27Q2", "Vehicles sold")
    settled = make_tools("hero", run_id=1, budget=3)
    run_tool(settled, "list_documents", {})
    assert "Nothing is saved yet" not in run_tool(settled, "list_documents", {})
