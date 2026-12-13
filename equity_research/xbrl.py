import csv
import re
from datetime import date
from pathlib import Path

from sqlmodel import select

from equity_research import config, db
from equity_research.db import XbrlFact

TOLERANCE_CRORE = 0.05
MIN_REVENUE_CRORE = 10
MAX_REVENUE_CRORE = 1_000_000

METRICS = {
    "RevenueFromOperations": "revenue",
    "OtherIncome": "other_income",
    "Expenses": "total_expenses",
    "ProfitBeforeExceptionalItemsAndTax": "profit_before_exceptional",
    "ExceptionalItemsBeforeTax": "exceptional_items",
    "ProfitBeforeTax": "profit_before_tax",
    "TaxExpense": "tax",
    "ProfitLossForPeriodFromContinuingOperations": "profit_continuing",
    "ProfitLossFromDiscontinuedOperationsAfterTax": "profit_discontinued",
    "ShareOfProfitLossOfAssociatesAndJointVenturesAccountedForUsingEquityMethod": "share_of_associates",
    "ProfitLossForPeriod": "net_profit",
}


def attribute(tag: str, name: str) -> str | None:
    match = re.search(rf"\b{name}=['\"]([^'\"]*)['\"]", tag)
    if not match:
        return None
    return match.group(1)


def quarter_end(period: str) -> date:
    # periods like FY27Q2, for a year ending in March: FY27 runs April 2026 to March 2027
    year = 2000 + int(period[2:4])
    quarter = int(period[5])
    ends = {1: date(year - 1, 6, 30), 2: date(year - 1, 9, 30), 3: date(year - 1, 12, 31), 4: date(year, 3, 31)}
    return ends[quarter]


def quarter_contexts(html: str, end: date) -> set[str]:
    pattern = r"<xbrli:context\s+id=['\"]([^'\"]+)['\"][^>]*>(.*?)</xbrli:context>"
    found = set()
    for context_id, body in re.findall(pattern, html, re.DOTALL):
        if "xbrldi:" in body:
            continue
        start_match = re.search(r"<xbrli:startDate>([\d-]+)", body)
        end_match = re.search(r"<xbrli:endDate>([\d-]+)", body)
        if not start_match or not end_match:
            continue
        start = date.fromisoformat(start_match.group(1))
        stop = date.fromisoformat(end_match.group(1))
        if stop == end and 80 <= (stop - start).days <= 100:
            found.add(context_id)
    return found


def to_crore(text: str, scale: str | None, sign: str | None) -> float | None:
    number = text.replace(",", "").strip()
    if not re.fullmatch(r"\d+(\.\d+)?", number):
        return None
    power = 0
    if scale:
        power = int(scale)
    value = float(number) * 10**power / 10**7
    if sign == "-":
        value = -value
    return round(value, 4)


def read_facts(path: Path, period: str) -> dict[str, float]:
    html = path.read_text(encoding="utf-8", errors="ignore")
    contexts = quarter_contexts(html, quarter_end(period))
    facts = {}
    for tag, text in re.findall(r"<ix:nonFraction([^>]*)>(.*?)</ix:nonFraction>", html, re.DOTALL):
        name = attribute(tag, "name")
        if name is None:
            continue
        name = name.split(":")[-1]
        if name not in METRICS or attribute(tag, "contextRef") not in contexts:
            continue
        text = re.sub(r"<[^>]+>", "", text)
        value = to_crore(text, attribute(tag, "scale"), attribute(tag, "sign"))
        if value is not None:
            facts[METRICS[name]] = value
    return facts


def is_close(a: float, b: float) -> bool:
    return abs(a - b) <= TOLERANCE_CRORE


def has_all(facts: dict[str, float], *names: str) -> bool:
    for name in names:
        if name not in facts:
            return False
    return True


def failed_checks(facts: dict[str, float]) -> list[str]:
    failed = []
    if has_all(facts, "revenue", "other_income", "total_expenses", "profit_before_exceptional"):
        income_minus_expenses = facts["revenue"] + facts["other_income"] - facts["total_expenses"]
        if not is_close(income_minus_expenses, facts["profit_before_exceptional"]):
            failed.append("income minus expenses")

    if has_all(facts, "profit_before_exceptional", "exceptional_items", "profit_before_tax"):
        after_exceptional = facts["profit_before_exceptional"] + facts["exceptional_items"]
        if not is_close(after_exceptional, facts["profit_before_tax"]):
            failed.append("exceptional items")

    if has_all(facts, "profit_before_tax", "tax", "profit_continuing"):
        after_tax = facts["profit_before_tax"] - facts["tax"]
        if not is_close(after_tax, facts["profit_continuing"]):
            failed.append("tax")

    if has_all(facts, "profit_continuing", "net_profit"):
        # the sebi format adds the share of associates after tax, unlike most results pdfs
        parts = facts["profit_continuing"] + facts.get("profit_discontinued", 0) + facts.get("share_of_associates", 0)
        if not is_close(parts, facts["net_profit"]):
            failed.append("net profit")

    revenue = facts.get("revenue", 0)
    if revenue < MIN_REVENUE_CRORE or revenue > MAX_REVENUE_CRORE:
        failed.append("revenue scale")
    return failed


def adjust_for_associates(facts: dict[str, float]) -> dict[str, float]:
    # results pdfs add the share of associates before tax, the sebi xbrl format adds it after tax
    share = facts.get("share_of_associates", 0)
    if not share or "profit_before_tax" not in facts:
        return facts
    adjusted = dict(facts)
    adjusted["profit_before_tax_xbrl"] = facts["profit_before_tax"]
    adjusted["profit_before_tax"] = round(facts["profit_before_tax"] + share, 4)
    return adjusted


def load_all() -> None:
    db.create_db()
    with open(config.DATA_DIR / "manifest.csv", encoding="utf-8") as f:
        rows = []
        for row in csv.DictReader(f):
            if row["doc_type"] == "xbrl" and row["downloaded_on"]:
                rows.append(row)

    with db.get_session() as session:
        done = set()
        for fact in session.exec(select(XbrlFact)).all():
            done.add((fact.company, fact.period, fact.basis))
        for row in rows:
            key = (row["company"], row["period"], row["basis"])
            if key in done:
                continue
            facts = read_facts(config.ROOT_DIR / row["path"], row["period"])
            failed = failed_checks(facts)
            facts = adjust_for_associates(facts)
            for metric, value in facts.items():
                session.add(XbrlFact(company=row["company"], period=row["period"], basis=row["basis"],
                                     metric=metric, value_crore=value, checks_passed=not failed))
            session.commit()
            failed_text = "none"
            if failed:
                failed_text = ", ".join(failed)
            print(f"{row['path']}: {len(facts)} facts, failed checks: {failed_text}")


if __name__ == "__main__":
    load_all()
