from sqlmodel import select

from equity_research import db
from equity_research.db import XbrlFact
from equity_research.tools import compute

OTHER_BASIS = {"consolidated": "standalone", "standalone": "consolidated"}


def xbrl_value(session, company: str, metric: str, period: str, basis: str) -> float | None:
    fact = session.exec(select(XbrlFact).where(XbrlFact.company == company, XbrlFact.metric == metric,
                                               XbrlFact.period == period, XbrlFact.basis == basis)).first()
    if fact is None or not fact.checks_passed:
        return None
    return fact.value_crore


def company_values(session, company: str, metric: str, periods: list[str], basis: str) -> tuple[str, dict]:
    for try_basis in [basis, OTHER_BASIS[basis]]:
        values = {}
        found = False
        for period in periods:
            values[period] = xbrl_value(session, company, metric, period, try_basis)
            if values[period] is not None:
                found = True
        if found:
            return try_basis, values
    return basis, values


def period_pairs(periods: list[str]) -> list[tuple[str, str]]:
    pairs = []
    for i in range(1, len(periods)):
        pairs.append((periods[i - 1], periods[i]))
    return pairs


def changes_between(values: dict, periods: list[str]) -> dict:
    changes = {}
    for old, new in period_pairs(periods):
        changes[f"{old}->{new}"] = None
        if values[old] is None or values[new] is None:
            continue
        try:
            changes[f"{old}->{new}"] = compute("pct_change", values[old], values[new])
        except ValueError:
            pass
    return changes


def format_number(value: float | None) -> str:
    if value is None:
        return "not available"
    return f"{value:,.2f}"


def format_change(change: float | None) -> str:
    if change is None:
        return "not available"
    return f"{change:+.1f}%"


def answer_table(rows: list[dict], metric: str, periods: list[str]) -> str:
    header = ["Company", "Basis"] + periods
    for old, new in period_pairs(periods):
        header.append(f"Change {old} to {new}")
    lines = [f"{metric} (Rs crore, from XBRL)", "", "| " + " | ".join(header) + " |",
             "|" + "---|" * len(header)]
    for row in rows:
        cells = [row["company"], row["basis"]]
        for period in periods:
            cells.append(format_number(row["values"][period]))
        for change in row["changes"].values():
            cells.append(format_change(change))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def structured_answer(companies: list[str], metric: str, periods: list[str],
                      basis: str = "consolidated") -> dict:
    rows = []
    with db.get_session() as session:
        for company in companies:
            used_basis, values = company_values(session, company, metric, periods, basis)
            rows.append({"company": company, "basis": used_basis, "values": values,
                         "changes": changes_between(values, periods)})
    return {"rows": rows, "table": answer_table(rows, metric, periods)}
