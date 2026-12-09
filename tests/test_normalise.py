import pytest

from equity_research.normalise import to_basis, to_crore, to_period


@pytest.mark.parametrize(("text", "expected"), [
    ("Q2 FY27", "FY27Q2"),
    ("Q2FY27", "FY27Q2"),
    ("FY27Q2", "FY27Q2"),
    ("Q2 FY 2026-27", "FY27Q2"),
    ("Q4 FY'26", "FY26Q4"),
    ("H1 FY27", "FY27H1"),
    ("9M FY27", "FY27M9"),
    ("FY2026", "FY26"),
    ("FY 2026-27", "FY27"),
    ("Quarter ended 30.09.2026", "FY27Q2"),
    ("30.09.2026", "FY27Q2"),
    ("31/12/2026 Unaudited", "FY27Q3"),
    ("Quarter ended 31-03-2026 Audited", "FY26Q4"),
    ("Three months ended 30.06.2026", "FY27Q1"),
    ("Half year ended 30.09.2026", "FY27H1"),
    ("Six months ended 31.03.2027", "FY27H2"),
    ("Nine months ended 31.12.2026", "FY27M9"),
    ("Year ended 31.03.2026", "FY26"),
    ("Quarter ended September 30, 2026", "FY27Q2"),
    ("for the quarter ended 30th September, 2026", "FY27Q2"),
    ("31 Dec 2026", "FY27Q3"),
    ("Revenue from operations", None),
])
def test_periods_for_march_year(text, expected):
    assert to_period(text) == expected


def test_period_for_a_december_year_end():
    assert to_period("Quarter ended 30.09.2026", fy_end="December") == "FY26Q3"
    assert to_period("Year ended 31.12.2026", fy_end="December") == "FY26"


@pytest.mark.parametrize(("text", "expected"), [
    ("same quarter last year", "FY26Q2"),
    ("the corresponding quarter of the previous year", "FY26Q2"),
    ("previous quarter", "FY27Q1"),
    ("the preceding quarter", "FY27Q1"),
    ("last financial year", "FY26"),
    ("this quarter", "FY27Q2"),
])
def test_relative_periods(text, expected):
    assert to_period(text, current="FY27Q2") == expected


def test_previous_quarter_crosses_the_year():
    assert to_period("previous quarter", current="FY27Q1") == "FY26Q4"


@pytest.mark.parametrize(("value", "unit", "expected"), [
    (1_14_203.0, "₹ in lakhs", 1142.03),
    (14_687.43, "Rs. in Crore", 14687.43),
    (1_234.5, "INR Mn", 123.45),
    (2.5, "₹ billion", 250.0),
    (50_000.0, "Rupees in thousands", 5.0),
    (10**8, "₹", 10.0),
])
def test_units_to_crore(value, unit, expected):
    assert to_crore(value, unit) == pytest.approx(expected)


def test_unknown_unit_is_an_error():
    with pytest.raises(ValueError):
        to_crore(5.0, "tonnes")


@pytest.mark.parametrize(("text", "expected"), [
    ("Statement of Consolidated Unaudited Financial Results", "consolidated"),
    ("Standalone Statement of Assets and Liabilities", "standalone"),
    ("Stand-alone results", "standalone"),
    ("Standalone and Consolidated results", None),
    ("Press release", None),
])
def test_basis(text, expected):
    assert to_basis(text) == expected
