import re
from datetime import date

from sqlmodel import select

from equity_research import config, normalise
from equity_research.agents import company_values, period_pairs, xbrl_value
from equity_research.db import Document
from equity_research.tools import compute, without_labels

PROFIT_METRIC = "net_profit"
PROFIT_BASIS = "consolidated"
REVENUE_METRIC = "revenue"
COUNT_UNITS = ["", "units", "unit", "vehicles", "vehicle", "motorcycles", "motorcycle", "nos", "numbers"]
AMBIGUOUS_UNITS = ["mt"]


def profit_basis(session, company: str, periods: list[str]) -> str:
    # consolidated when XBRL has it, else standalone; the one-offs must be on the same basis
    return company_values(session, company, PROFIT_METRIC, periods, PROFIT_BASIS)[0]


def one_off_total(items: list[dict], period: str) -> float:
    # the lead says whether each item raised or lowered profit; the amount is taken without its sign
    total = 0.0
    for item in items:
        if item["period"] != period:
            continue
        amount = abs(item["value"])
        if item["effect"] == "loss":
            amount = -amount
        total += amount
    return round(total, 4)


def type_a_pair(profits: dict, items: list[dict], old: str, new: str) -> dict:
    row = {"from": old, "to": new, "profit_from": profits[old], "profit_to": profits[new],
           "one_offs_from": one_off_total(items, old), "one_offs_to": one_off_total(items, new),
           "profit_change": None, "profit_change_pct": None, "underlying_change": None, "one_off_share": None}
    row["one_off_change"] = compute("diff", row["one_offs_to"], row["one_offs_from"])
    if profits[old] is None or profits[new] is None:
        return row
    row["profit_change"] = compute("diff", profits[new], profits[old])
    row["underlying_change"] = compute("diff", row["profit_change"], row["one_off_change"])
    if profits[old] > 0:
        row["profit_change_pct"] = compute("pct_change", profits[old], profits[new])
    # with no change in profit, a share of it means nothing
    if row["profit_change"] != 0:
        row["one_off_share"] = compute("share", row["one_off_change"], row["profit_change"])
    return row


def type_a(session, company: str, periods: list[str], items: list[dict]) -> dict:
    # share of the profit change that came from one-offs = change in one-offs / change in net profit;
    # one-offs are taken at their reported amounts (exceptional items are before tax)
    basis, profits = company_values(session, company, PROFIT_METRIC, periods, PROFIT_BASIS)
    own_items = []
    for item in items:
        if item["company"] == company:
            own_items.append(item)
    pairs = []
    for old, new in period_pairs(periods):
        pairs.append(type_a_pair(profits, own_items, old, new))
    return {"company": company, "basis": basis, "pairs": pairs}


def unit_parts(unit: str | None, money: bool = False) -> tuple[int, str]:
    # "units in lakh" -> (100000, "units"); the scale words are the ones used for money, whose factors are to crore.
    # A volume in "MT" is left alone: it can mean million tonnes or metric tonnes
    words = ""
    if unit is not None:
        words = unit.lower().strip()
    # write_claim stores money, and also a bare scale word like "in lakh", as "crore"
    if words == "crore" and money:
        words = "rs crore"
    words = re.sub(r"\bper\s?cent\b|\bpct\b", "%", words).replace(" per ", "/")
    words = re.sub(r"₹|\brs\b|\brupees?\b|\binr\b", "rs", words)
    words = re.sub(r"\btonnes?\b|\btons?\b", "t", words)
    words = re.sub(r"\bmtpa\b", "mt", words)
    # a price per MT is per metric tonne, and ARPOB is always per day
    words = re.sub(r"/\s*mt\b", "/t", words)
    words = re.sub(r"/\s*day\b", "", words)
    multiplier = 1
    for pattern, crore_factor in normalise.UNITS:
        if re.search(pattern, words):
            multiplier = round(crore_factor * 10**7)
            words = re.sub(pattern, " ", words)
            break
    words = re.sub(r"\bin\b", " ", words)
    return multiplier, re.sub(r"[\s.]+", "", words)


def month_start(year: int, month: int) -> date:
    # month may run past 12: 13 is January of the next year
    return date(year + (month - 1) // 12, (month - 1) % 12 + 1, 1)


def period_days(period: str, fy_end: str) -> int | None:
    # FY27Q2 with a March year end runs from July to September 2026
    match = re.fullmatch(r"FY(\d{2})(Q[1-4])?", period)
    if match is None:
        return None
    try:
        first_month = normalise.month_number(fy_end) + 1
    except ValueError:
        return None
    months = 12
    if match.group(2) is not None:
        first_month += 3 * (int(match.group(2)[1]) - 1)
        months = 3
    year = 2000 + int(match.group(1)) - 1
    return (month_start(year, first_month + months) - month_start(year, first_month)).days


def same_figure(first: dict, second: dict) -> bool:
    # 1.53 million and 15.3 lakh differ in the last float digit after scaling
    return first["unit"] == second["unit"] and abs(first["value"] - second["value"]) <= 1e-9 * abs(first["value"])


def units_match(old_units: dict, new_units: dict) -> bool:
    # a bare scale ("in lakh") leaves no unit word; for a volume it matches the other period's unit, unless that
    # unit's own scale is unclear (MT). Prices must match exactly
    for name, old_unit in old_units.items():
        new_unit = new_units[name]
        if old_unit == new_unit:
            continue
        either_bare = old_unit == "" or new_unit == ""
        if name != "price" and either_bare and not is_ambiguous(old_unit) and not is_ambiguous(new_unit):
            continue
        return False
    return True


def is_ambiguous(unit: str) -> bool:
    return unit.split(" ")[0] in AMBIGUOUS_UNITS


def period_inputs(items: list[dict], period: str, names: list[str]) -> tuple[dict, list[str]]:
    # each input in its base unit (lakh units become units), plus what is missing or doubled
    found = {}
    problems = []
    refused = []
    for item in items:
        # a not-disclosed or range claim has no single value, so it counts as no figure
        if item["period"] != period or item["input"] not in names or item["value"] is None:
            continue
        name = item["input"]
        # write_claim stores rupee amounts, and bare scales like "in lakh", as crore: neither is a count
        if name != "price" and item["unit"] == "crore":
            problems.append(f"{name} for {period} is in crore (an amount in rupees or a bare scale), not a count")
            refused.append(name)
            continue
        multiplier, unit = unit_parts(item["unit"], name == "price")
        # "lakh MT" is lakh metric tonnes but "MT" alone is often million tonnes, so the scale stays in the unit
        if unit in AMBIGUOUS_UNITS and multiplier != 1:
            unit = f"{unit} x{multiplier}"
        entry = {"value": item["value"] * multiplier, "unit": unit}
        # the same figure is often saved from two documents; only different figures are a problem
        if name in found and not same_figure(found[name], entry):
            problems.append(f"two different figures for {name} in {period}")
        found[name] = entry
    for name in names:
        if name not in found and name not in refused:
            problems.append(f"no figure for {name} in {period} (not disclosed or not found)")
    return found, problems


def input_problems(formula: dict, inputs: dict, period: str) -> list[str]:
    problems = []
    for name, entry in inputs.items():
        if entry["value"] <= 0:
            problems.append(f"{name} for {period} is not above zero")
    occupancy = inputs.get("occupancy")
    if occupancy is not None and (occupancy["unit"] != "%" or occupancy["value"] > 100):
        problems.append(f"occupancy for {period} is not a % up to 100")
    # revenue / units only gives a price per vehicle when the volume is a count
    if formula["price"] == "revenue_per_unit" and inputs["volume"]["unit"] not in COUNT_UNITS:
        problems.append(f"volume for {period} is in {inputs['volume']['unit']}, not a count of units")
    return problems


def volume_of(formula: dict, inputs: dict, days: int | None) -> tuple[float | None, str]:
    if formula["volume"] == "bed_days":
        if days is None:
            return None, ""
        return inputs["beds"]["value"] * inputs["occupancy"]["value"] / 100 * days, "occupied bed-days"
    return inputs["volume"]["value"], inputs["volume"]["unit"]


def price_of(formula: dict, inputs: dict, volume: float, revenue: float | None) -> tuple[float | None, str]:
    if formula["price"] == "revenue_per_unit":
        if revenue is None or revenue <= 0:
            return None, ""
        return revenue * 10**7 / volume, "rupees per unit"
    return inputs["price"]["value"], inputs["price"]["unit"]


def period_side(formula: dict, items: list[dict], period: str, revenue: float | None, days: int | None) -> dict:
    side = {"volume": None, "price": None, "volume_unit": "", "price_unit": "", "units": {}}
    inputs, side["problems"] = period_inputs(items, period, list(formula["inputs"]))
    if not side["problems"]:
        side["problems"] = input_problems(formula, inputs, period)
    if side["problems"]:
        return side
    for name, entry in inputs.items():
        side["units"][name] = entry["unit"]
    side["volume"], side["volume_unit"] = volume_of(formula, inputs, days)
    if side["volume"] is None:
        side["problems"].append(f"cannot count the days in {period}")
        return side
    side["price"], side["price_unit"] = price_of(formula, inputs, side["volume"], revenue)
    if side["price"] is None:
        side["problems"].append(f"no checked XBRL revenue above zero for {period}")
    return side


def type_b_pair(revenues: dict, old_side: dict, new_side: dict, old: str, new: str) -> dict:
    row = {"from": old, "to": new, "revenue_from": revenues[old], "revenue_to": revenues[new],
           "revenue_change_pct": None, "problems": old_side["problems"] + new_side["problems"],
           "volume_from": None, "volume_to": None, "volume_unit": new_side["volume_unit"],
           "price_from": None, "price_to": None, "price_unit": new_side["price_unit"],
           "volume_change_pct": None, "price_change_pct": None, "volume_share": None, "price_share": None}
    if row["volume_unit"] == "":
        row["volume_unit"] = old_side["volume_unit"]
    if revenues[old] is not None and revenues[new] is not None and revenues[old] > 0:
        row["revenue_change_pct"] = compute("pct_change", revenues[old], revenues[new])
    if not row["problems"] and not units_match(old_side["units"], new_side["units"]):
        row["problems"].append(f"units differ between {old} ({old_side['units']}) and {new} ({new_side['units']})")
    if row["problems"]:
        return row
    v0, v1, p0, p1 = old_side["volume"], new_side["volume"], old_side["price"], new_side["price"]
    row.update({"volume_from": round(v0, 4), "volume_to": round(v1, 4), "price_from": round(p0, 4),
                "price_to": round(p1, 4), "volume_change_pct": compute("pct_change", v0, v1),
                "price_change_pct": compute("pct_change", p0, p1)})
    # midpoint split: each change is valued at the average of the other, so the two effects add up to the
    # whole change in volume x price whichever is taken first
    volume_effect = (v1 - v0) * (p0 + p1) / 2
    price_effect = (p1 - p0) * (v0 + v1) / 2
    total = v1 * p1 - v0 * p0
    if total != 0:
        row["volume_share"] = compute("share", volume_effect, total)
        row["price_share"] = compute("share", price_effect, total)
    return row


def company_sector(session, company: str) -> str | None:
    document = session.exec(select(Document).where(Document.company == company)).first()
    if document is None:
        return None
    return document.sector


def type_b(session, company: str, periods: list[str], items: list[dict]) -> dict:
    # was the revenue change from volume or price? split on volume x price, which is close to but not the
    # reported revenue (realisation can be net of freight, revenue includes spares); XBRL revenue is shown beside it
    document = session.exec(select(Document).where(Document.company == company)).first()
    result = {"company": company, "sector": "", "revenue_basis": "", "pairs": [], "problems": []}
    if document is None:
        result["problems"].append(f"no documents for {company}")
        return result
    result["sector"] = document.sector
    if document.sector not in config.SECTOR_FORMULAS:
        result["problems"].append(f"no volume x price formula for the {document.sector} sector")
        return result
    formula = config.SECTOR_FORMULAS[document.sector]
    basis = None
    if "revenue_basis" in formula:
        basis = formula["revenue_basis"]
    if company in config.TYPE_B_REVENUE_BASIS:
        basis = config.TYPE_B_REVENUE_BASIS[company]
    if basis is not None:
        # no fallback to the other basis: the volumes belong to this basis's company
        result["revenue_basis"] = basis
        revenues = {}
        for period in periods:
            revenues[period] = xbrl_value(session, company, REVENUE_METRIC, period, basis)
    else:
        result["revenue_basis"], revenues = company_values(session, company, REVENUE_METRIC, periods, PROFIT_BASIS)
    own_items = []
    for item in items:
        if item["company"] == company:
            own_items.append(item)
    sides = {}
    for period in periods:
        sides[period] = period_side(formula, own_items, period, revenues[period],
                                    period_days(period, document.fy_end))
    for old, new in period_pairs(periods):
        result["pairs"].append(type_b_pair(revenues, sides[old], sides[new], old, new))
    return result


def result_numbers(results: list[dict]) -> list[float]:
    numbers = []
    for result in results:
        for pair in result["pairs"]:
            for value in pair.values():
                if isinstance(value, float | int):
                    numbers.append(value)
    return numbers


def numbers_in(text: str) -> list[str]:
    return re.findall(r"\d+(?:,\d+)*(?:\.\d+)?", without_labels(text))


def is_supported(written: str, allowed: list[float]) -> bool:
    # a number counts when it is some allowed value rounded to the decimals written (within half a unit
    # of the last digit, so 2.675 may be written 2.67 or 2.68); the sign is not compared, because text
    # says "fell by 397" for a change of -397
    plain = written.replace(",", "")
    decimals = 0
    if "." in plain:
        decimals = len(plain.split(".")[1])
    number = float(plain)
    half_unit = 0.5 * 10 ** -decimals
    for value in allowed:
        if abs(abs(value) - number) <= half_unit + 1e-9:
            return True
    return False


def check_numbers(text: str, allowed: list[float]) -> list[str]:
    unsupported = []
    for written in numbers_in(text):
        if not is_supported(written, allowed) and written not in unsupported:
            unsupported.append(written)
    return unsupported


def remove_numbers(text: str, numbers: list[str]) -> str:
    # a number joined to letters (FY27, Q2) is a label and one after "claim" is a citation, so both stay;
    # 397 must not match the start of 397.5 or 397,50
    for written in numbers:
        text = re.sub(r"(?<![\w.,])(?<!claim )" + re.escape(written) + r"(?![\w]|[.,]\d)", "[number removed]",
                      text)
    return text
