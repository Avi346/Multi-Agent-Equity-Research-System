from datetime import date

from equity_research.xbrl import (
    adjust_for_associates,
    failed_checks,
    quarter_end,
    read_facts,
)


def context(context_id, start, end, segment=""):
    return (f"<xbrli:context id='{context_id}'><xbrli:entity>{segment}</xbrli:entity><xbrli:period>"
            f"<xbrli:startDate>{start}</xbrli:startDate><xbrli:endDate>{end}</xbrli:endDate>"
            "</xbrli:period></xbrli:context>")


def fact(name, context_id, value, scale="7", sign=""):
    sign_attr = ""
    if sign:
        sign_attr = f" sign='{sign}'"
    return (f"<ix:nonFraction name='in-capmkt:{name}' contextRef='{context_id}' unitRef='INR' "
            f"scale='{scale}'{sign_attr}>{value}</ix:nonFraction>")


def test_quarter_end_for_march_year():
    assert quarter_end("FY27Q2") == date(2026, 9, 30)
    assert quarter_end("FY26Q4") == date(2026, 3, 31)


def test_only_quarter_facts_are_read_and_converted_to_crore(tmp_path):
    segment = "<xbrli:segment><xbrldi:explicitMember>Two wheelers</xbrldi:explicitMember></xbrli:segment>"
    html = "".join([
        context("Q", "2026-07-01", "2026-09-30"),
        context("H", "2026-04-01", "2026-09-30"),
        context("S", "2026-07-01", "2026-09-30", segment),
        fact("RevenueFromOperations", "Q", "14,687.43"),
        fact("RevenueFromOperations", "H", "27,686.25"),
        fact("RevenueFromOperations", "S", "999.00"),
        fact("ExceptionalItemsBeforeTax", "Q", "1,200.00", scale="5", sign="-"),
    ])
    path = tmp_path / "standalone.html"
    path.write_text(html, encoding="utf-8")

    assert read_facts(path, "FY27Q2") == {"revenue": 14687.43, "exceptional_items": -12.0}


def test_checks_catch_numbers_that_do_not_add_up():
    good = {"revenue": 1000.0, "other_income": 10.0, "total_expenses": 800.0,
            "profit_before_exceptional": 210.0, "exceptional_items": -10.0, "profit_before_tax": 200.0,
            "tax": 50.0, "profit_continuing": 150.0, "share_of_associates": 20.0, "net_profit": 170.0}
    assert failed_checks(good) == []

    assert failed_checks(good | {"profit_before_tax": 210.0}) == ["exceptional items", "tax"]
    assert failed_checks(good | {"net_profit": 150.0}) == ["net profit"]
    assert failed_checks(good | {"revenue": 0.001}) == ["income minus expenses", "revenue scale"]


def test_share_of_associates_is_added_before_tax_like_the_results_pdf():
    facts = {"profit_before_tax": 1944.01, "share_of_associates": 417.38, "tax": 500.84}
    adjusted = adjust_for_associates(facts)
    assert adjusted["profit_before_tax"] == 2361.39
    assert adjusted["profit_before_tax_xbrl"] == 1944.01
    assert adjust_for_associates({"profit_before_tax": 100.0, "share_of_associates": 0.0}) == {
        "profit_before_tax": 100.0, "share_of_associates": 0.0}
