import pytest

from equity_research.normalise import (
    periods_in_heading,
    stated_money_scales,
    to_basis,
    to_crore,
    to_period,
    unit_words,
)


@pytest.mark.parametrize(("text", "expected"), [
    ("Q2 FY27", "FY27Q2"),
    ("Q2FY27", "FY27Q2"),
    ("FY27Q2", "FY27Q2"),
    ("Q2 FY 2026-27", "FY27Q2"),
    ("Q4 FY'26", "FY26Q4"),
    ("H1 FY27", "FY27H1"),
    ("9M FY27", "FY27M9"),
    ("FY27M9", "FY27M9"),
    ("2QFY27", "FY27Q2"),
    ("1H FY27", "FY27H1"),
    ("Q2-FY27", "FY27Q2"),
    ("FY 2026-27 Q2", "FY27Q2"),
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


@pytest.mark.parametrize(("heading", "expected"), [
    ("Quarter ended 30.09.2026", "FY27Q2"),
    ("3 months ended (30/09/2026)", "FY27Q2"),
    ("Corresponding 3 months ended 30/09/2025 in the previous year", "FY26Q2"),
    ("Half year ended | 30-Sep-26 | (Unaudited)", "FY27H1"),
    ("Six months ended September 30, 2026", "FY27H1"),
    ("Nine months ended 31st December 2026", "FY27M9"),
    ("Previous year ended 31.03.2026", "FY26"),
    ("H1 FY27", "FY27H1"),
    ("2QFY27 (Unaudited)", "FY27Q2"),
    ("(Q1FY'27)", "FY27Q1"),
    ("FY 2025-26 Audited", "FY26"),
])
def test_a_clear_heading_names_its_period(heading, expected):
    assert periods_in_heading(heading, "March") == [expected]


@pytest.mark.parametrize(("heading", "expected"), [
    ("June 30, 2026", ["FY27Q1"]),
    ("30.09.2026", ["FY27Q2", "FY27H1"]),
    ("As at 30.09.2026", ["FY27Q2", "FY27H1"]),
    ("Quarter and half year ended 30.09.2026", ["FY27Q2", "FY27H1"]),
    ("Year to date figures for the previous year ended 30/09/2025", ["FY26Q2", "FY26H1"]),
    ("31.12.2026", ["FY27Q3", "FY27M9"]),
    ("31.03.2026", ["FY26Q4", "FY26H2", "FY26"]),
])
def test_a_date_alone_can_mean_every_period_that_ends_on_it(heading, expected):
    assert periods_in_heading(heading, "March") == expected


@pytest.mark.parametrize("heading", [
    "Q2 & H1 FY27",
    "Q4 and FY26",
    "FY27 (H1)",
    "YTD FY27",
    "Q2FY27 vs Q2FY26",
    "Quarter ended 30.06.2026 | Quarter ended 30.09.2026",
    "Results for the quarter, 28 October 2026",
    "Quarter ended 31.09.2026",
    "Year on year",
    "none",
    "",
])
def test_an_unclear_heading_names_no_period(heading):
    assert periods_in_heading(heading, "March") == []


def test_period_for_a_december_year_end():
    assert to_period("Quarter ended 30.09.2026", fy_end="December") == "FY26Q3"
    assert to_period("Year ended 31.12.2026", fy_end="December") == "FY26"
    assert periods_in_heading("Half year ended 30.06.2026", "December") == ["FY26H1"]
    assert periods_in_heading("31.03.2026", "December") == ["FY26Q1"]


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


@pytest.mark.parametrize(("text", "scales"), [
    ("(₹ in Million, unless otherwise stated)", [0.1]),
    ("Rs. in Lakhs", [0.01]),
    ("All amounts in INR Mn", [0.1]),
    ("(Rupees in\ncrore, except per share data)", [1]),
    ("Revenue (₹ Cr) | EBITDA (₹ Cr)", [1]),
    ("Statement of results (₹ in crore). Segments (Rs. lakhs)", [0.01, 1]),
    ("A penalty of ₹ 50 lakh was paid", []),
    ("Vehicles sold (in Lakhs)", []),
    ("Volume in million tonnes", []),
])
def test_the_scale_a_page_gives_its_money_in(text, scales):
    assert list(stated_money_scales(text)) == scales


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


def test_mt_is_million_tonnes_only_for_small_numbers():
    for unit in ["MT", "Mt", "MnT", "MMT", "MTPA", "MnTPA"]:
        assert unit_words(unit, 2.83) == "million tonnes"
    assert unit_words("MT", 45000.0) == "tonnes"
    assert unit_words("lakh MT", 28.3) == "lakh tonnes"
    assert unit_words("MnT", 2830.0) == "million tonnes"
    assert unit_words("Rs/MT", 5098.0) == "rs/tonnes"
    assert unit_words("Lakh units", 18.68) == "lakh units"
    assert unit_words(None, 5.0) == ""


def test_k_and_000_mean_thousand():
    assert unit_words("K units", 171.0) == "thousand units"
    assert unit_words("Nos. in ‘000", 1544.0) == "nos. in thousand"
    assert unit_words("units in 000s", 171.0) == "units in thousand"
    assert unit_words("per 1,000 units", 5.0) == "per 1,000 units"
    assert unit_words("km", 5.0) == "km"
