from equity_research import compute, config, db
from equity_research.db import Document, XbrlFact

Q1_Q2 = ["FY27Q1", "FY27Q2"]


def add_company(company, sector):
    with db.get_session() as session:
        session.add(Document(company=company, sector=sector, fy_end="March", period="FY27Q2", doc_type="results",
                             path=f"{company}.pdf", num_pages=1))
        session.commit()


def add_revenue(company, period, basis, value):
    with db.get_session() as session:
        session.add(XbrlFact(company=company, period=period, basis=basis, metric="revenue", value_crore=value))
        session.commit()


def figure(company, period, name, value, unit):
    return {"claim": 1, "company": company, "period": period, "input": name, "value": value, "unit": unit}


def type_b(company, items, periods=Q1_Q2):
    with db.get_session() as session:
        return compute.type_b(session, company, periods, items)


def test_units_and_days():
    assert compute.unit_parts("lakh units") == (100000, "units")
    assert compute.unit_parts("'000 units") == (1000, "units")
    assert compute.unit_parts("Mn T") == (1000000, "t")
    assert compute.unit_parts("Rs./t") == compute.unit_parts("Rs per tonne") == compute.unit_parts("INR/t") == (1, "rs/t")
    assert compute.unit_parts(None) == (1, "")
    assert compute.unit_parts("per cent") == compute.unit_parts("%") == (1, "%")
    # an ARPOB written in Rs lakh is stored by write_claim as crore; it is still rupees
    assert compute.unit_parts("crore", money=True) == (10000000, "rs") and compute.unit_parts("Rs") == (1, "rs")
    # write_claim also stores a bare "in lakh" as crore; for a volume that is just a scale
    assert compute.unit_parts("crore") == (10000000, "")
    assert compute.unit_parts("units in lakh") == (100000, "units")
    assert compute.unit_parts("Nos. in lakh") == (100000, "nos")
    assert compute.unit_parts("tonnes in '000") == (1000, "t")
    assert compute.unit_parts("Rs/MT") == compute.unit_parts("Rs per tonne") == (1, "rs/t")
    assert compute.unit_parts("Rs per day") == compute.unit_parts("INR") == (1, "rs")
    assert compute.period_days("FY27Q2", "March") == 92
    assert compute.period_days("FY27Q4", "March") == 90
    assert compute.period_days("FY28Q4", "March") == 91
    assert compute.period_days("FY27", "March") == 365
    assert compute.period_days("FY27Q1", "December") == 90
    assert compute.period_days("FY27H1", "March") is None


def test_autos_price_is_standalone_revenue_per_unit(toolbox):
    # the fixture has hero's standalone revenue: 12,000 then 14,687.43 crore; consolidated must not be used
    add_revenue("hero", "FY27Q1", "consolidated", 99999.0)
    items = [figure("hero", "FY27Q1", "volume", 15.0, "lakh units"),
             figure("hero", "FY27Q2", "volume", 1650000.0, "units"),
             figure("tvsmotor", "FY27Q2", "volume", 1.0, "units")]

    result = type_b("hero", items)

    pair = result["pairs"][0]
    assert (result["sector"], result["revenue_basis"], pair["problems"]) == ("autos", "standalone", [])
    assert (pair["volume_from"], pair["volume_to"], pair["volume_unit"]) == (1500000.0, 1650000.0, "units")
    assert (pair["price_from"], pair["price_to"], pair["price_unit"]) == (80000.0, 89014.7273, "rupees per unit")
    assert (pair["volume_change_pct"], pair["price_change_pct"]) == (10.0, 11.2684)
    assert (pair["volume_share"], pair["price_share"]) == (47.1681, 52.8319)
    assert pair["revenue_change_pct"] == 22.3953


def test_cement_volumes_written_in_different_units(toolbox):
    add_company("indiacem", "cement")
    add_revenue("indiacem", "FY27Q1", "consolidated", 1000.0)
    add_revenue("indiacem", "FY27Q2", "consolidated", 1100.0)
    items = [figure("indiacem", "FY27Q1", "volume", 2.5, "million tonnes"),
             figure("indiacem", "FY27Q2", "volume", 28.3, "lakh tonnes"),
             figure("indiacem", "FY27Q1", "price", 5000.0, "Rs./t"),
             figure("indiacem", "FY27Q2", "price", 5100.0, "Rs per tonne")]

    pair = type_b("indiacem", items)["pairs"][0]

    assert (pair["volume_change_pct"], pair["price_change_pct"]) == (13.2, 2.0)
    # midpoint split: 0.33 Mt at the average price and Rs 100/t on the average volume, out of 1,933 crore
    assert (pair["volume_share"], pair["price_share"]) == (86.2131, 13.7869)
    assert (pair["revenue_from"], pair["revenue_to"], pair["revenue_change_pct"]) == (1000.0, 1100.0, 10.0)

    for value, unit in [(2.5, "MT"), (2.5, "MnT"), (2.5, "MTPA"), (25.0, "lakh MT"), (2500000.0, "MT")]:
        items[0] = figure("indiacem", "FY27Q1", "volume", value, unit)
        assert type_b("indiacem", items)["pairs"][0]["volume_share"] == 86.2131

    # a price per bag beside a price per tonne, and a volume that is out by ten times
    wrong_unit = "more than doubles or halves between FY27Q1 and FY27Q2, so the two figures are probably not in the "
    items[2] = figure("indiacem", "FY27Q1", "price", 250.0, "Rs per bag")
    pair = type_b("indiacem", items)["pairs"][0]
    assert pair["problems"] == [f"price {wrong_unit}same unit or not the same measure"]
    assert (pair["volume_share"], pair["volume_change_pct"]) == (None, None)
    items[2] = figure("indiacem", "FY27Q1", "price", 5000.0, "Rs./t")
    items[1] = figure("indiacem", "FY27Q2", "volume", 28.3, "million tonnes")
    assert type_b("indiacem", items)["pairs"][0]["problems"] == [f"volume {wrong_unit}same unit or not the same measure"]


def test_hospital_volume_is_occupied_bed_days(toolbox):
    add_company("jupiter", "hospitals")
    items = [figure("jupiter", "FY27Q1", "beds", 1000.0, "beds"),
             figure("jupiter", "FY27Q2", "beds", 1000.0, "census beds"),
             figure("jupiter", "FY27Q1", "occupancy", 60.0, "%"), figure("jupiter", "FY27Q2", "occupancy", 62.0, "%"),
             figure("jupiter", "FY27Q1", "price", 70000.0, "INR"),
             figure("jupiter", "FY27Q2", "price", 72000.0, "Rs per occupied bed per day")]

    pair = type_b("jupiter", items)["pairs"][0]

    # 1,000 beds x 60% x 91 days, then x 62% x 92 days
    assert (pair["volume_from"], pair["volume_to"], pair["volume_unit"]) == (54600.0, 57040.0, "occupied bed-days")
    assert (pair["volume_change_pct"], pair["price_change_pct"]) == (4.4689, 2.8571)
    assert (pair["volume_share"], pair["price_share"]) == (60.8116, 39.1884)
    assert pair["revenue_from"] is None and pair["problems"] == []


def test_missing_or_bad_figures_give_no_split(toolbox):
    add_company("jupiter", "hospitals")
    add_company("acme", "it")
    items = [figure("jupiter", "FY27Q1", "beds", 1000.0, "beds"), figure("jupiter", "FY27Q2", "beds", 1000.0, "beds"),
             figure("jupiter", "FY27Q1", "occupancy", 0.6, ""), figure("jupiter", "FY27Q2", "occupancy", 62.0, "%"),
             figure("jupiter", "FY27Q2", "price", 72000.0, "Rs"), figure("jupiter", "FY27Q2", "price", 71000.0, "Rs")]

    pair = type_b("jupiter", items)["pairs"][0]

    assert pair["problems"] == ["no figure for price in FY27Q1 (not disclosed or not found)",
                                "two different figures for price in FY27Q2"]
    assert pair["volume_share"] is None and pair["price_share"] is None
    del items[1:]
    items += [figure("jupiter", "FY27Q2", "beds", 1000.0, "beds"),
              figure("jupiter", "FY27Q1", "price", 70000.0, "Rs"), figure("jupiter", "FY27Q2", "price", 72000.0, "Rs")]
    items += [figure("jupiter", "FY27Q1", "occupancy", 0.6, ""), figure("jupiter", "FY27Q2", "occupancy", 62.0, "%")]
    assert type_b("jupiter", items)["pairs"][0]["problems"] == ["occupancy for FY27Q1 is not a % up to 100"]
    hero_tonnes = [figure("hero", "FY27Q1", "volume", 1.5, "MT"), figure("hero", "FY27Q2", "volume", 1.6, "MT")]
    assert type_b("hero", hero_tonnes)["pairs"][0]["problems"] == ["volume for FY27Q1 is in t, not a count of vehicles",
                                                                    "volume for FY27Q2 is in t, not a count of vehicles"]
    hero_growth = [figure("hero", "FY27Q1", "volume", 10.0, "% YoY"), figure("hero", "FY27Q2", "volume", 8.0, "%")]
    assert type_b("hero", hero_growth)["pairs"][0]["problems"] == [
        "volume for FY27Q1 is a %, not the figure itself", "volume for FY27Q2 is a %, not the figure itself"]
    add_company("bajaj", "autos")
    add_revenue("bajaj", "FY27Q1", "standalone", 0.0)
    add_revenue("bajaj", "FY27Q2", "standalone", 500.0)
    units = [figure("bajaj", "FY27Q1", "volume", 1.0, "units"), figure("bajaj", "FY27Q2", "volume", 2.0, "units")]
    assert type_b("bajaj", units)["pairs"][0]["problems"] == ["no checked XBRL revenue above zero for FY27Q1"]
    assert type_b("acme", [])["problems"] == ["no volume x price formula for the it sector"]
    assert type_b("nobody", [])["problems"] == ["no documents for nobody"]


def test_same_figure_twice_scales_and_missing_values(toolbox):
    add_company("indiacem", "cement")
    items = [figure("indiacem", "FY27Q1", "volume", 2.5, "million tonnes"),
             figure("indiacem", "FY27Q1", "volume", 25.0, "lakh tonnes"),
             # a volume with no unit word matches the other quarter's tonnes
             figure("indiacem", "FY27Q2", "volume", 2830000.0, ""),
             figure("indiacem", "FY27Q1", "price", 5000.0, "Rs/MT"),
             figure("indiacem", "FY27Q2", "price", 5100.0, "Rs./t"),
             figure("indiacem", "FY27Q2", "price", None, "Rs./t")]

    pair = type_b("indiacem", items)["pairs"][0]

    assert pair["problems"] == []
    assert (pair["volume_from"], pair["volume_to"], pair["volume_unit"]) == (2500000.0, 2830000.0, "t")
    assert pair["volume_share"] == 86.2131
    items[3] = figure("indiacem", "FY27Q1", "price", None, "Rs/MT")
    assert type_b("indiacem", items)["pairs"][0]["problems"] == [
        "no figure for price in FY27Q1 (not disclosed or not found)"]


def test_crore_volumes_are_refused(toolbox):
    add_company("indiacem", "cement")
    prices = [figure("indiacem", "FY27Q1", "price", 5000.0, "Rs/t"), figure("indiacem", "FY27Q2", "price", 5100.0, "Rs/t")]
    # rupee amounts and bare "in lakh" are both stored as crore by write_claim, so neither can be a volume
    items = prices + [figure("indiacem", "FY27Q1", "volume", 4000.0, "crore"),
                      figure("indiacem", "FY27Q2", "volume", 2.6, "MT")]
    assert type_b("indiacem", items)["pairs"][0]["problems"] == [
        "volume for FY27Q1 is in crore (an amount in rupees or a bare scale), not a count"]


def test_an_odd_year_end_gives_no_day_count(toolbox):
    assert compute.period_days("FY27Q2", "FY-end Mar") is None
    with db.get_session() as session:
        session.add(Document(company="jupiter", sector="hospitals", fy_end="", period="FY27Q2", doc_type="results",
                             path="jupiter.pdf", num_pages=1))
        session.commit()
    items = []
    for period in Q1_Q2:
        items += [figure("jupiter", period, "beds", 1000.0, "beds"), figure("jupiter", period, "occupancy", 60.0, "%"),
                  figure("jupiter", period, "price", 70000.0, "Rs")]
    assert type_b("jupiter", items)["pairs"][0]["problems"] == ["cannot count the days in FY27Q1",
                                                                "cannot count the days in FY27Q2"]


def test_a_company_can_override_its_sector_revenue_basis(toolbox, monkeypatch):
    add_company("ultratech", "cement")
    add_revenue("ultratech", "FY27Q1", "consolidated", 20000.0)
    add_revenue("ultratech", "FY27Q2", "consolidated", 22000.0)
    add_revenue("ultratech", "FY27Q1", "standalone", 15000.0)
    monkeypatch.setattr(config, "TYPE_B_REVENUE_BASIS", {"ultratech": "standalone"})

    result = type_b("ultratech", [])

    # standalone only, with no fallback to consolidated for the quarter that has no standalone figure
    assert result["revenue_basis"] == "standalone"
    assert (result["pairs"][0]["revenue_from"], result["pairs"][0]["revenue_to"]) == (15000.0, None)


def test_any_word_for_a_vehicle_is_a_count():
    formula = config.SECTOR_FORMULAS["autos"]
    for unit in ["motorcycles", "vehicle", "unit", "tractors", "twowheelers", "nos", ""]:
        assert compute.input_problems(formula, {"volume": {"value": 332940.0, "unit": unit}}, "FY27Q1") == []
    for unit in ["t", "rs", "rs/t"]:
        assert compute.input_problems(formula, {"volume": {"value": 1.5, "unit": unit}}, "FY27Q1") == [
            f"volume for FY27Q1 is in {unit}, not a count of vehicles"]
