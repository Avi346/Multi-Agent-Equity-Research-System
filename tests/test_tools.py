import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from equity_research import db
from equity_research.db import Claim, Document, Page, Run, TreeNode, XbrlFact
from equity_research.search import build_index, search
from equity_research.tool_specs import TOOL_SPECS
from equity_research.tools import TOOLS, is_done, make_tools, quote_on_page, run_tool

RESULTS_PAGE = ("Statement of standalone financial results for the quarter ended 30.09.2026\n"
                "Revenue from operations 14,687.43 12,500.10\n"
                "Net profit for the period (1,203.50) 980.00")


@pytest.fixture
def toolbox(monkeypatch):
    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    with Session(engine) as session:
        session.add(Run(id=1, question="q"))
        session.add(Document(id=1, company="hero", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="results", path="hero.pdf", num_pages=1))
        session.add(Document(id=2, company="tvsmotor", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="results", path="tvs.pdf", num_pages=1))
        session.add(Page(document_id=1, page_number=1, text=RESULTS_PAGE))
        session.add(Page(document_id=2, page_number=1, text="Revenue from operations 9,999.00 secret tvs ebitda"))
        session.add(TreeNode(id=1, document_id=1, title="Results", level=1, page_start=1, page_end=1))
        session.add(XbrlFact(company="hero", period="FY27Q2", basis="standalone", metric="revenue",
                             value_crore=14687.43))
        session.commit()
    return make_tools("hero", run_id=1, budget=20)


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
    assert saved_claims() == []


def test_a_value_that_is_not_in_its_quote_is_rejected(toolbox):
    result = run_tool(toolbox, "write_claim", numeric_claim(value=14700))
    assert "not in the quote" in result
    assert saved_claims() == []


def test_quote_matching_forgives_spacing_but_not_a_changed_number():
    page = ["Revenue from\n operations   14,687.43 crore in Q2"]
    assert quote_on_page("revenue from operations 14687.43", page)
    assert quote_on_page("Revenue form operations 14,687.43", page)
    assert not quote_on_page("Revenue from operations 14,887.43", page)


def test_negative_numbers_in_brackets_and_lakh_units(toolbox):
    claim = numeric_claim(quote="Net profit for the period (1,203.50)", value=-1203.5, unit="lakh")
    assert "saved" in run_tool(toolbox, "write_claim", claim)
    assert saved_claims()[0].value == pytest.approx(-12.035)
    assert saved_claims()[0].unit == "crore"


def test_not_disclosed_needs_no_quote_but_others_need_their_fields(toolbox):
    not_disclosed = {"kind": "not_disclosed", "statement": "EBITDA per vehicle is not disclosed",
                     "metric_label": "EBITDA per vehicle", "period": "FY27Q2"}
    assert "saved" in run_tool(toolbox, "write_claim", not_disclosed)
    assert "needs value" in run_tool(toolbox, "write_claim", numeric_claim(value=None))
    assert "period" in run_tool(toolbox, "write_claim", numeric_claim(period="sometime"))


def test_calculator():
    assert TOOLS["calculate"]({}, "pct_change", 100, 125) == "pct_change(100, 125) = 25.0"
    assert TOOLS["calculate"]({}, "pct_change", -50, -25) == "pct_change(-50, -25) = 50.0"
    assert TOOLS["calculate"]({}, "diff", 10, 4) == "diff(10, 4) = 6"
    assert TOOLS["calculate"]({}, "ratio", 1, 3) == "ratio(1, 3) = 0.3333"
    assert TOOLS["calculate"]({}, "margin", 25, 200) == "margin(25, 200) = 12.5"
    assert TOOLS["calculate"]({}, "sum", 1.5, 2) == "sum(1.5, 2) = 3.5"
    assert "zero" in TOOLS["calculate"]({}, "ratio", 1, 0)
    assert "Unknown op" in TOOLS["calculate"]({}, "power", 2, 3)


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


def test_tree_and_xbrl_tools(toolbox):
    assert "[node 1] Results (pages 1-1)" in run_tool(toolbox, "navigate_tree", {"document_id": 1})
    result = run_tool(toolbox, "get_xbrl_fact", {"metric": "revenue", "period": "Q2 FY27", "basis": "Standalone"})
    assert "14687.43 crore (checks passed)" in result


def test_budget_stops_at_zero(toolbox):
    toolbox["calls_left"] = 2
    assert run_tool(toolbox, "list_documents", {}).endswith("(tool calls left: 1)")
    assert run_tool(toolbox, "no_such_tool", {}).endswith("(tool calls left: 0)")
    assert is_done(toolbox)
    assert run_tool(toolbox, "list_documents", {}) == "Budget used up. No more tool calls."
    assert toolbox["calls_left"] == 0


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
