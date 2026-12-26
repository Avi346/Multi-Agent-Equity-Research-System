import json

from sqlmodel import select

from equity_research import config, db
from equity_research.db import Claim, Document, Run

STAGES = {"supervisor": "plan", "investigator": "investigate", "verifier": "verify", "retry": "retry",
          "supervisor_review": "review", "lead": "lead"}


def recovered(entry: dict, rounds: list[dict], incomplete: list[dict]) -> bool:
    # an error is covered when the same company ran again in a later round without an error
    for later in rounds:
        if later["round"] <= entry["round"] or entry["company"] not in later["calls_used"]:
            continue
        failed_again = False
        for other in incomplete:
            if other["company"] == entry["company"] and other["round"] == later["round"]:
                failed_again = True
        if not failed_again:
            return True
    return False


def unresolved_errors(run: Run) -> list[dict]:
    # Run.incomplete keeps every error as a log; the status and report only count what was never made up
    unresolved = []
    for entry in run.incomplete:
        if not recovered(entry, run.rounds, run.incomplete):
            unresolved.append(entry)
    return unresolved


def incomplete_names(run: Run) -> list[str]:
    names = []
    for entry in unresolved_errors(run):
        name = entry["company"]
        if entry["stage"] != "investigator":
            name = f"{name} {entry['stage']}"
        if entry["round"] > 1:
            name = f"{name} in round {entry['round']}"
        names.append(name)
    return sorted(names)


def usable_statuses(run: Run) -> list[str]:
    # with the verifier off (Experiment 2) nothing is verified, so claims that passed write_claim are used
    if run.config.get("verify", True):
        return ["verified"]
    return ["pending", "verified"]


def log_lines(run: Run) -> list[dict]:
    # run ids come back after runs are deleted, so only lines written since this run was created count
    lines = []
    if not config.LLM_LOG.exists():
        return lines
    with open(config.LLM_LOG, encoding="utf-8") as f:
        for text in f:
            line = json.loads(text)
            if line["run_id"] == str(run.id) and line["time"] >= run.created:
                lines.append(line)
    return lines


def stage_of(agent: str | None) -> str:
    if agent is None:
        return "other"
    name = agent.split(":")[0]
    if name in STAGES:
        return STAGES[name]
    return name


def call_cost(line: dict) -> float | None:
    if line["model"] not in config.PRICES_USD_PER_MILLION:
        return None
    price_in, price_out = config.PRICES_USD_PER_MILLION[line["model"]]
    dollars = (line["prompt_tokens"] * price_in + line["completion_tokens"] * price_out) / 1_000_000
    return dollars * config.RUPEES_PER_DOLLAR


def run_metrics(run: Run) -> dict:
    # stage seconds are model time added up over all calls; companies run in parallel,
    # so the stages add up to more than the run's clock time. A cached reply keeps its tokens and cost,
    # so a run's cost does not depend on which runs came before it
    metrics = {"tokens": 0, "cost_inr": 0.0, "seconds_by_stage": {}, "seconds_rate_limited": 0.0,
               "unpriced_models": []}
    for line in log_lines(run):
        metrics["tokens"] += line["prompt_tokens"] + line["completion_tokens"]
        metrics["seconds_rate_limited"] += line["seconds_rate_limited"]
        stage = stage_of(line["agent"])
        if stage not in metrics["seconds_by_stage"]:
            metrics["seconds_by_stage"][stage] = 0.0
        metrics["seconds_by_stage"][stage] = round(metrics["seconds_by_stage"][stage] + line["seconds"], 2)
        rupees = call_cost(line)
        if rupees is None:
            if line["model"] not in metrics["unpriced_models"]:
                metrics["unpriced_models"].append(line["model"])
            continue
        metrics["cost_inr"] += rupees
    metrics["cost_inr"] = round(metrics["cost_inr"], 2)
    metrics["seconds_rate_limited"] = round(metrics["seconds_rate_limited"], 2)
    return metrics


def save_metrics(run_id: int, seconds: float) -> None:
    # seconds is the clock time of this sitting; a resumed run adds the time of each sitting
    with db.get_session() as session:
        run = session.get(Run, run_id)
        metrics = run_metrics(run)
        run.seconds_total = round(run.seconds_total + seconds, 1)
        run.tokens = metrics["tokens"]
        run.cost_inr = metrics["cost_inr"]
        run.seconds_by_stage = metrics["seconds_by_stage"]
        run.seconds_rate_limited = metrics["seconds_rate_limited"]
        session.add(run)
        session.commit()


def number_text(value: float, precision: int | None) -> str:
    if precision is None:
        return f"{value:,}"
    # "Rs 5 bn" kept in crore is exact to the hundreds, a precision of -2; a format needs 0 or more decimals
    if precision < 0:
        return f"{round(value, precision):,.0f}"
    return f"{value:,.{precision}f}"


def value_text(claim: Claim) -> str:
    unit = ""
    if claim.unit:
        unit = f" {claim.unit}"
    if claim.kind == "numeric":
        return number_text(claim.value, claim.precision) + unit
    if claim.kind == "range":
        return f"{number_text(claim.value_low, claim.precision)} to {number_text(claim.value_high, claim.precision)}{unit}"
    if claim.kind == "categorical":
        return str(claim.label)
    if claim.kind == "not_disclosed":
        return "not disclosed"
    return f'"{claim.quote}"'


def claim_entry(claim: Claim, document: Document | None) -> dict:
    entry = claim.model_dump()
    entry["value_text"] = value_text(claim)
    entry["document"] = None
    if document is not None:
        entry["document"] = {"path": document.path, "doc_type": document.doc_type, "period": document.period}
    return entry


def source_markdown(entry: dict) -> str:
    if entry["source"] == "computed":
        inputs = entry["code"].splitlines()[0].replace("# inputs: ", "")
        return f"computed in the sandbox from {inputs}"
    document = entry["document"]
    if document is None:
        return "no source"
    link = f"[{document['doc_type']} {document['period']}, page {entry['page']}](<{document['path']}#page={entry['page']}>)"
    return f'{link}: "{entry["quote"]}"'


def claim_markdown(entry: dict) -> str:
    basis = entry["basis"]
    if not basis:
        basis = "basis not given"
    line = (f"- [claim {entry['id']}] {entry['statement'].rstrip('.')}: **{entry['value_text']}** "
            f"({entry['period']}, {basis}). {source_markdown(entry)}")
    if entry["status"] == "pending":
        line += " (not verified)"
    return line


def disputed_markdown(entry: dict) -> str:
    line = f"- [claim {entry['id']}] {entry['company']}: {entry['statement']} ({entry['period']})."
    if entry["verifier_note"]:
        line += f" {entry['verifier_note']}"
    return line


def change_text(value: float | None, suffix: str = "") -> str:
    if value is None:
        return "n/a"
    if value == 0:
        # 0 / -1.12 gives -0.0, which would print as "-0.00"
        value = 0.0
    return f"{value:+,.2f}{suffix}"


def amount_text(value: float | None) -> str:
    if value is None:
        return "n/a"
    return f"{value:,.2f}"


def type_a_lines(lead: dict) -> list[str]:
    header = ("| Company | Basis | Periods | Net profit | Change | One-offs | Change in one-offs | "
              "Change without one-offs | Share from one-offs |")
    lines = ["## One-off items", "", header, "|---|---|---|---|---|---|---|---|---|"]
    for result in lead["results"]:
        for pair in result["pairs"]:
            lines.append(f"| {result['company']} | {result['basis']} | {pair['from']} to {pair['to']} | "
                         f"{amount_text(pair['profit_from'])} to {amount_text(pair['profit_to'])} | "
                         f"{change_text(pair['profit_change'])} | {amount_text(pair['one_offs_from'])} to "
                         f"{amount_text(pair['one_offs_to'])} | {change_text(pair['one_off_change'])} | "
                         f"{change_text(pair['underlying_change'])} | {change_text(pair['one_off_share'], '%')} |")
    picked = []
    for item in lead["one_offs"]:
        if item["claim"] is None:
            picked.append(f"filed exceptional items total of {item['company']} for {item['period']} ({item['effect']})")
        else:
            picked.append(f"claim {item['claim']} ({item['effect']})")
    if not picked:
        picked.append("none")
    lines += ["", "Rs crore. Net profit is from XBRL; one-offs are verified claims, or the filed total, at their reported amounts "
              "(exceptional items are before tax), picked by the lead and added up by code. "
              "One-offs used: " + ", ".join(picked) + "."]
    if lead["pick_errors"]:
        lines.append("The lead's pick of one-offs was rejected, so none were used: "
                     + "; ".join(lead["pick_errors"]))
    return lines


def quantity_text(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value == int(value):
        return f"{value:,.0f}"
    return f"{value:,.2f}"


def range_text(start: float | None, end: float | None, unit: str) -> str:
    text = f"{quantity_text(start)} to {quantity_text(end)}"
    if unit:
        text += " " + unit
    return text


def type_b_row(result: dict, pair: dict) -> str:
    return (f"| {result['company']} | {pair['from']} to {pair['to']} | "
            f"{range_text(pair['volume_from'], pair['volume_to'], pair['volume_unit'])} | "
            f"{change_text(pair['volume_change_pct'], '%')} | "
            f"{range_text(pair['price_from'], pair['price_to'], pair['price_unit'])} | "
            f"{change_text(pair['price_change_pct'], '%')} | {change_text(pair['volume_share'], '%')} | "
            f"{change_text(pair['price_share'], '%')} | {amount_text(pair['revenue_from'])} to "
            f"{amount_text(pair['revenue_to'])} ({change_text(pair['revenue_change_pct'], '%')}, "
            f"{result['revenue_basis']}) |")


def type_b_notes(lead: dict) -> list[str]:
    notes = []
    for result in lead["results"]:
        for problem in result["problems"]:
            notes.append(f"- {result['company']}: {problem}.")
        for pair in result["pairs"]:
            if pair["problems"]:
                notes.append(f"- {result['company']}, {pair['from']} to {pair['to']}: no split, because "
                             + "; ".join(pair["problems"]) + ".")
    return notes


def figure_in_split(lead: dict, item: dict) -> bool:
    for result in lead["results"]:
        if result["company"] != item["company"]:
            continue
        for pair in result["pairs"]:
            if not pair["problems"] and item["period"] in [pair["from"], pair["to"]]:
                return True
    return False


def type_b_lines(lead: dict) -> list[str]:
    header = ("| Company | Periods | Volume | Change | Price | Change | Share from volume | Share from price | "
              "Reported revenue, Rs crore |")
    lines = ["## Volume and price", "", header, "|---|---|---|---|---|---|---|---|---|"]
    for result in lead["results"]:
        for pair in result["pairs"]:
            lines.append(type_b_row(result, pair))
    used = []
    not_used = []
    for item in lead["figures"]:
        text = f"claim {item['claim']} ({item['company']} {item['period']} {item['input']})"
        if figure_in_split(lead, item):
            used.append(text)
        else:
            not_used.append(text)
    if not used:
        used.append("none")
    method = ("The split is of volume x price, which is close to but not the same as reported revenue "
              "(realisation can be net of freight, revenue includes other income streams), so reported revenue is "
              "shown beside it. Each change is valued at the average of the other, so the two shares add up to 100%. "
              "Autos price is revenue / units; hospital volume is census beds x occupancy x days. "
              "Figures used: " + ", ".join(used) + ".")
    if not_used:
        method += " Picked but not used, as their pair had no split: " + ", ".join(not_used) + "."
    lines += ["", method]
    notes = type_b_notes(lead)
    if notes:
        lines += [""] + notes
    if lead["pick_errors"]:
        lines.append("Some of the lead's picks were refused: " + "; ".join(lead["pick_errors"]))
    return lines


def calculation_lines(lead: dict) -> list[str]:
    if not lead.get("results") and not lead.get("pick_errors"):
        return []
    if lead.get("question_type") == "B":
        return [""] + type_b_lines(lead)
    return [""] + type_a_lines(lead)


def rounds_lines(run: Run) -> list[str]:
    lines = ["## Supervisor rounds", ""]
    for entry in run.rounds:
        calls = []
        for company, used in entry["calls_used"].items():
            calls.append(f"{company} {used}")
        line = f"- Round {entry['round']}: tool calls used: {', '.join(calls)}."
        if "decision" in entry:
            line += f" Then {entry['decision']}: {entry['reason']}"
        lines.append(line)
    return lines


def footer(run: Run, verified: int, unpriced: list[str]) -> str:
    text = f"Took {run.seconds_total:,.0f} s · ₹{run.cost_inr:,.2f} · {verified} claims verified"
    if unpriced:
        text += f" (no price for {', '.join(unpriced)})"
    return text


def claim_entries(session, run: Run) -> list[dict]:
    claims = session.exec(select(Claim).where(Claim.run_id == run.id).order_by(Claim.company, Claim.id)).all()
    entries = []
    for claim in claims:
        document = None
        if claim.document_id is not None:
            document = session.get(Document, claim.document_id)
        entries.append(claim_entry(claim, document))
    return entries


def sort_claims(entries: list[dict], usable: list[str]) -> dict:
    groups = {"findings": [], "not_disclosed": [], "disputed": [], "unconfirmed": []}
    for entry in entries:
        if entry["status"] == "disputed":
            groups["disputed"].append(entry)
        elif entry["status"] == "unconfirmed" and entry["status"] not in usable:
            groups["unconfirmed"].append(entry)
        elif entry["status"] in usable and entry["kind"] == "not_disclosed":
            groups["not_disclosed"].append(entry)
        elif entry["status"] in usable:
            groups["findings"].append(entry)
    return groups


def conclusion_lines(lead: dict) -> list[str]:
    lines = ["## Conclusion", ""]
    if lead.get("error"):
        lines.append(f"No conclusion: the lead stopped with an error ({lead['error']}).")
    elif not lead.get("conclusion"):
        lines.append("No conclusion was written.")
    else:
        lines.append(lead["conclusion"])
    return lines


def findings_lines(groups: dict, companies: list[str]) -> list[str]:
    lines = ["## Findings"]
    for company in companies:
        lines += ["", f"### {company}"]
        found = False
        for entry in groups["findings"]:
            if entry["company"] == company:
                lines.append(claim_markdown(entry))
                found = True
        if not found:
            lines.append("- no verified findings")
    if groups["not_disclosed"]:
        lines += ["", "## Not disclosed", ""]
        for entry in groups["not_disclosed"]:
            lines.append(f"- [claim {entry['id']}] {entry['company']}: {entry['statement']} ({entry['period']})")
    if groups["disputed"]:
        lines += ["", "## Disputed (not used in the conclusion)", ""]
        for entry in groups["disputed"]:
            lines.append(disputed_markdown(entry))
    if groups["unconfirmed"]:
        # listed without a value: only checked figures may appear as numbers in a report
        lines += ["", "## Found but not confirmed (not used in the conclusion)", ""]
        for entry in groups["unconfirmed"]:
            lines.append(f"- [claim {entry['id']}] {entry['company']}: {entry['metric_label']} ({entry['period']})")
    return lines


def make_report(run_id: int) -> None:
    # built only from what the database holds, so it can be made again at any time
    with db.get_session() as session:
        run = session.get(Run, run_id)
        groups = sort_claims(claim_entries(session, run), usable_statuses(run))
        verified = 0
        for entry in groups["findings"] + groups["not_disclosed"]:
            if entry["status"] == "verified":
                verified += 1
        incomplete = incomplete_names(run)
        unpriced = run_metrics(run)["unpriced_models"]
        lines = [f"# {run.question}", "",
                 f"Companies: {', '.join(run.companies)} · Periods: {', '.join(run.periods)}", ""]
        lines += conclusion_lines(run.lead)
        lines += calculation_lines(run.lead)
        lines += [""] + findings_lines(groups, run.companies)
        if incomplete:
            lines += ["", "## Incomplete", "", "Stopped by an error: " + ", ".join(incomplete)]
        lines += [""] + rounds_lines(run)
        lines += ["", "---", footer(run, verified, unpriced)]
        run.report = "\n".join(lines)
        run.report_data = {"question": run.question, "companies": run.companies, "periods": run.periods,
                           "conclusion": run.lead.get("conclusion", ""), "question_type": run.lead.get("question_type"), "results": run.lead.get("results", []),
                           "one_offs": run.lead.get("one_offs", []), "figures": run.lead.get("figures", []), "pick_errors": run.lead.get("pick_errors", []),
                           "lead_error": run.lead.get("error", ""), "findings": groups["findings"],
                           "not_disclosed": groups["not_disclosed"], "disputed": groups["disputed"],
                           "unconfirmed": groups["unconfirmed"], "incomplete": incomplete, "rounds": run.rounds, "verified": verified,
                           "seconds_total": run.seconds_total, "cost_inr": run.cost_inr, "tokens": run.tokens,
                           "seconds_by_stage": run.seconds_by_stage,
                           "seconds_rate_limited": run.seconds_rate_limited, "unpriced_models": unpriced}
        session.add(run)
        session.commit()
