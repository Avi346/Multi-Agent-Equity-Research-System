import re

from equity_research.agents import company_values, period_pairs
from equity_research.tools import compute, without_labels

PROFIT_METRIC = "net_profit"
PROFIT_BASIS = "consolidated"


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
