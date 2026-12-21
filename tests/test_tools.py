import re

import pytest
from sqlmodel import select

from equity_research import db
from equity_research.db import Claim, Run
from equity_research.search import build_index, search
from equity_research.tool_specs import TOOL_SPECS
from equity_research.tools import (
    TOOLS,
    closest_passage,
    compute,
    is_done,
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
    assert "not in the quote (15)" in run_tool(toolbox, "write_claim", gap)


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
