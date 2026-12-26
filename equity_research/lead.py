import re

import openai
from sqlmodel import select

from equity_research import compute, config, db, llm, normalise
from equity_research.agents import (
    PLAN_ATTEMPTS,
    is_whole_number,
    parse_plan,
    xbrl_value,
)
from equity_research.db import Claim, Run, XbrlFact
from equity_research.report import incomplete_names, usable_statuses, value_text

EFFECTS = ["gain", "loss"]
LINES = ["exceptional", "other"]
# a filed exceptional items total smaller than this (in crore) cannot change an answer
SMALL_TOTAL = 1


def fill(name: str, values: dict) -> str:
    prompt = (config.ROOT_DIR / "prompts" / name).read_text(encoding="utf-8")
    for placeholder, value in values.items():
        prompt = prompt.replace(placeholder, value)
    return prompt


def ask(messages: list[dict], run_id: int) -> str:
    provider, model = config.MAIN_MODEL
    content = llm.call_llm(provider, model, messages, run_id=str(run_id), agent="lead")["content"]
    if content is None:
        return ""
    return content


def with_feedback(messages: list[dict], reply: str, feedback: str) -> list[dict]:
    return messages + [{"role": "assistant", "content": reply}, {"role": "user", "content": feedback}]


def usable_claims(session, run: Run) -> list[Claim]:
    return session.exec(select(Claim).where(Claim.run_id == run.id, Claim.status.in_(usable_statuses(run)))
                        .order_by(Claim.company, Claim.id)).all()


def findings_text(claims: list[Claim]) -> str:
    lines = []
    for claim in claims:
        basis = claim.basis
        if not basis:
            basis = "basis not given"
        # the quote shows the line's heading ("Expense/(Income)"), which the statement alone may not,
        # and without it the lead has to guess whether an item raised or lowered profit
        quote = ""
        if claim.quote:
            quote = f' [quote: "{" ".join(claim.quote.split())[:200]}"]'
        lines.append(f"- claim {claim.id} ({claim.company}, {claim.period}, {basis}): {claim.statement} "
                     f"-> {value_text(claim)}{quote}")
    if not lines:
        return "- none"
    return "\n".join(lines)


def item_errors(number: int, item, claims_by_id: dict, bases: dict, periods: list[str]) -> list[str]:
    where = f"Item {number}"
    if not isinstance(item, dict):
        return [f"{where} must be an object with claim and effect."]
    claim_id = item.get("claim")
    if not is_whole_number(claim_id) or claim_id not in claims_by_id:
        return [f"{where}: claim {claim_id} is not one of the findings listed."]
    claim = claims_by_id[claim_id]
    errors = []
    if item.get("effect") not in EFFECTS:
        errors.append(f'{where}: effect must be "gain" or "loss".')
    if item.get("line") not in LINES:
        errors.append(f'{where}: line must be "exceptional" or "other".')
    if claim.kind != "numeric" or claim.unit != "crore":
        errors.append(f"{where}: claim {claim_id} is not an amount in crore.")
    # a computed claim (like profit without a gain) is worked out from other claims, so picking it counts twice
    if claim.source == "computed":
        errors.append(f"{where}: claim {claim_id} is a calculation, not an item reported in the filings.")
    if claim.period not in periods:
        errors.append(f"{where}: claim {claim_id} is for {claim.period}, not one of the periods asked about.")
    if claim.basis and claim.basis != bases[claim.company]:
        errors.append(f"{where}: claim {claim_id} is {claim.basis}, but {claim.company}'s net profit is "
                      f"{bases[claim.company]}.")
    return errors


def pick_errors(picks: dict | None, claims_by_id: dict, bases: dict, periods: list[str]) -> list[str]:
    if picks is None or not isinstance(picks.get("one_offs"), list):
        return ['The reply must be JSON with a "one_offs" list (it may be empty).']
    errors = []
    picked = []
    signed = []
    for number, item in enumerate(picks["one_offs"], start=1):
        problems_found = item_errors(number, item, claims_by_id, bases, periods)
        if problems_found:
            errors += problems_found
            continue
        claim = claims_by_id[item["claim"]]
        for earlier in picked:
            errors += double_count_errors(number, earlier, claim)
        picked.append(claim)
        signed.append({"number": number, "claim": claim, "amount": signed_amount(claim.value, item["effect"])})
    return errors + total_and_parts_errors(signed)


def signed_amount(value: float, effect: str) -> float:
    if effect == "gain":
        return abs(value)
    return -abs(value)


def total_and_parts_errors(signed: list[dict]) -> list[str]:
    # a total picked with the items inside it counts them twice: 177 + 5 + the 182 crore line
    errors = []
    for pick in signed:
        others = 0.0
        count = 0
        for other in signed:
            same_place = (other["claim"].company == pick["claim"].company
                          and other["claim"].period == pick["claim"].period)
            if other is not pick and same_place:
                others += other["amount"]
                count += 1
        total = abs(pick["amount"])
        if count >= 2 and abs(abs(others) - total) <= max(0.05, 0.005 * total):
            errors.append(f"Item {pick['number']}: claim {pick['claim'].id} ({total} crore) equals the other items "
                          f"for {pick['claim'].company} in {pick['claim'].period} added up, so it is their total; "
                          "pick the items or the total, not both.")
    return errors


def double_count_errors(number: int, earlier: Claim, claim: Claim) -> list[str]:
    # the same item is often found twice (the results line and the note explaining it); adding both
    # would count it twice, so two picks with the same amount for one company and period are refused
    if earlier.id == claim.id:
        return [f"Item {number}: claim {claim.id} is picked twice."]
    same_place = earlier.company == claim.company and earlier.period == claim.period
    if same_place and abs(earlier.value) == abs(claim.value):
        message = (f"Item {number}: claims {earlier.id} and {claim.id} are both {abs(claim.value)} crore for "
                   f"{claim.company} in {claim.period}, so they are the same item; pick it once.")
        return [message]
    return []


def is_exceptional_line(claim: Claim, bases: dict, periods: list[str]) -> bool:
    # only a plain exceptional-items amount the lead could pick; "Profit before exceptional items" and the like
    # are other figures, so any of these words leaves the claim out
    label = claim.metric_label.lower()
    if "exceptional" not in label:
        return False
    for word in ["before", "after", "excluding", "change", "profit", "tax", "growth", "share"]:
        if word in label:
            return False
    if claim.kind != "numeric" or claim.unit != "crore" or claim.source == "computed" or not claim.value:
        return False
    if claim.company not in bases or claim.period not in periods:
        return False
    return not claim.basis or claim.basis == bases[claim.company]


def missed_line_errors(picks: dict, claims_by_id: dict, bases: dict, periods: list[str]) -> list[str]:
    # a pick once left out a whole period's exceptional line (tmpv FY27Q1), which reads as "no one-offs"
    covered = []
    for item in picks["one_offs"]:
        claim = claims_by_id[item["claim"]]
        covered.append((claim.company, claim.period))
    errors = []
    for claim in claims_by_id.values():
        place = (claim.company, claim.period)
        if place in covered or not is_exceptional_line(claim, bases, periods):
            continue
        covered.append(place)
        errors.append(f"Nothing was picked for {claim.company} in {claim.period}, but claim {claim.id} "
                      f"({claim.metric_label}) is an exceptional items line for that period. Pick it, or the "
                      "items inside it.")
    return errors


def picked_items(picks: dict, claims_by_id: dict) -> list[dict]:
    items = []
    for item in picks["one_offs"]:
        claim = claims_by_id[item["claim"]]
        items.append({"claim": claim.id, "company": claim.company, "period": claim.period, "value": claim.value,
                      "effect": item["effect"], "line": item["line"]})
    return items


def use_filed_totals(session, run: Run, items: list[dict], bases: dict) -> list[dict]:
    # the filed exceptional items total is checked data, so it decides that line's amount; the findings say what
    # the line is made of and add the one-offs outside it. Without this, one missed item changed the answer.
    settled = []
    for company, basis in bases.items():
        for period in run.periods:
            total = xbrl_value(session, company, "exceptional_items", period, basis)
            inside = []
            for item in items:
                if item["company"] != company or item["period"] != period:
                    continue
                if item["line"] == "exceptional" and total:
                    inside.append(item)
                else:
                    settled.append(item)
            if not total:
                continue
            found = compute.one_off_total(inside, period)
            if inside and abs(found - total) <= max(0.05, 0.01 * abs(total)):
                settled += inside
            elif abs(total) >= SMALL_TOTAL:
                effect = "gain"
                if total < 0:
                    effect = "loss"
                settled.append({"claim": None, "company": company, "period": period, "value": abs(total),
                                "effect": effect, "line": "exceptional", "source": "filed total"})
    return settled


def pick_one_offs(run: Run, claims: list[Claim], bases: dict) -> tuple[list[dict], list[str]]:
    # the model only says which findings are one-offs and which way they moved profit; code checks the pick
    claims_by_id = {}
    for claim in claims:
        claims_by_id[claim.id] = claim
    base_lines = []
    for company, basis in bases.items():
        base_lines.append(f"- {company}: {basis}")
    messages = [{"role": "system", "content": fill("one_offs.md", {
                    "{question}": run.question, "{periods}": ", ".join(run.periods),
                    "{bases}": "\n".join(base_lines), "{findings}": findings_text(claims)})},
                {"role": "user", "content": "Pick the one-off items."}]
    errors = []
    # a valid pick that left out an exceptional line is asked again once, but kept if the retry is no better
    fallback = None
    for attempt in range(PLAN_ATTEMPTS):
        reply = ask(messages, run.id)
        picks = parse_plan(reply)
        errors = pick_errors(picks, claims_by_id, bases, run.periods)
        if not errors:
            errors = missed_line_errors(picks, claims_by_id, bases, run.periods)
            if not errors:
                return picked_items(picks, claims_by_id), []
            fallback = picked_items(picks, claims_by_id)
        messages = rejected(messages, reply, errors)
    if fallback is not None:
        return fallback, []
    return [], errors


def rejected(messages: list[dict], reply: str, errors: list[str]) -> list[dict]:
    return with_feedback(messages, reply, "The pick was rejected:\n- " + "\n- ".join(errors)
                         + "\nReply with the whole corrected pick as JSON only.")


def company_inputs(session, companies: list[str]) -> dict:
    # the figures each company's sector formula needs, with a description for the prompt
    inputs = {}
    for company in companies:
        inputs[company] = {}
        sector = compute.company_sector(session, company)
        if sector in config.SECTOR_FORMULAS:
            inputs[company] = config.SECTOR_FORMULAS[sector]["inputs"]
    return inputs


def unit_problem(claim: Claim, name: str) -> str:
    # the unit shows what a figure is: only a price is money, and only an occupancy rate is a %
    unit = compute.unit_parts(claim.unit)[1]
    if name != "price" and claim.unit == "crore":
        return f"is an amount in crore, not a {name} figure"
    if name != "price" and unit.startswith("rs"):
        return f"is an amount in rupees, not a {name} figure"
    if name != "occupancy" and "%" in unit:
        return f"is a %, not the {name} itself"
    if name == "occupancy" and "%" not in unit:
        return "is not a %, as an occupancy rate is"
    return ""


def figure_item_errors(number: int, item, claims_by_id: dict, inputs: dict, periods: list[str]) -> list[str]:
    where = f"Item {number}"
    if not isinstance(item, dict):
        return [f"{where} must be an object with claim and input."]
    claim_id = item.get("claim")
    if not is_whole_number(claim_id) or claim_id not in claims_by_id:
        return [f"{where}: claim {claim_id} is not one of the findings listed."]
    claim = claims_by_id[claim_id]
    names = list(inputs[claim.company])
    if not names:
        return [f"{where}: {claim.company} has no volume x price formula, so pick nothing for it."]
    errors = []
    name = item.get("input")
    if name not in names:
        errors.append(f"{where}: input for {claim.company} must be one of: {', '.join(names)}.")
    problem = ""
    if claim.kind != "numeric" or claim.value is None:
        problem = "is not a single figure"
    elif name in names:
        problem = unit_problem(claim, name)
    if problem:
        errors.append(f"{where}: claim {claim_id} {problem}.")
    # a figure worked out from revenue would be split against revenue again
    if claim.source == "computed":
        errors.append(f"{where}: claim {claim_id} is a calculation, not a figure reported in the filings.")
    if claim.period not in periods:
        errors.append(f"{where}: claim {claim_id} is for {claim.period}, not one of the periods asked about.")
    return errors


def basis_errors(number: int, claim: Claim, name: str, earlier: list[tuple[Claim, str]]) -> list[str]:
    # a figure on another basis in the other period would show the change of basis as volume or price
    for other, other_name in earlier:
        same_figure = other.company == claim.company and other_name == name
        if same_figure and other.basis and claim.basis and other.basis != claim.basis:
            message = (f"Item {number}: claim {claim.id} is {claim.basis} but claim {other.id} ({name} for "
                       f"{claim.company} in {other.period}) is {other.basis}; pick figures on one basis.")
            return [message]
    return []


def repeat_errors(number: int, claim: Claim, name: str, earlier: list[tuple[Claim, str]]) -> list[str]:
    for other, other_name in earlier:
        if other.id == claim.id:
            return [f"Item {number}: claim {claim.id} is picked twice."]
        if (other.company, other.period, other_name) == (claim.company, claim.period, name):
            message = (f"Item {number}: {name} for {claim.company} in {claim.period} is already picked; pick one "
                       "finding for each figure.")
            return [message]
    return []


def check_figures(picks: dict | None, claims_by_id: dict, inputs: dict, periods: list[str]) -> tuple[list[dict], list[str]]:
    # the picks that pass every check, and what is wrong with the others
    if picks is None or not isinstance(picks.get("figures"), list):
        return [], ['The reply must be JSON with a "figures" list (it may be empty).']
    figures = []
    errors = []
    earlier = []
    for number, item in enumerate(picks["figures"], start=1):
        found = figure_item_errors(number, item, claims_by_id, inputs, periods)
        if not found:
            found = basis_errors(number, claims_by_id[item["claim"]], item["input"], earlier)
        if found:
            errors += found
            continue
        claim = claims_by_id[item["claim"]]
        # a figure picked twice stays in: if the two differ, the calculator gives that company no answer
        errors += repeat_errors(number, claim, item["input"], earlier)
        earlier.append((claim, item["input"]))
        figures.append({"claim": claim.id, "company": claim.company, "period": claim.period, "input": item["input"],
                        "value": claim.value, "unit": claim.unit, "basis": claim.basis})
    return figures, errors


def picked_places(figures: list[dict]) -> list[tuple]:
    places = []
    for figure in figures:
        place = (figure["company"], figure["period"], figure["input"])
        if place not in places:
            places.append(place)
    return places


def findings_for(place: tuple, claims_by_id: dict, inputs: dict, periods: list[str]) -> list[str]:
    # the findings whose label names this figure and which would pass as a pick for it
    found = []
    for claim in claims_by_id.values():
        if (claim.company, claim.period, normalise.input_of(claim.metric_label)) != place:
            continue
        pick = {"claim": claim.id, "input": place[2]}
        if not figure_item_errors(0, pick, claims_by_id, inputs, periods):
            found.append(f"claim {claim.id} ({claim.metric_label})")
    return found


def left_out(figures: list[dict], claims_by_id: dict, inputs: dict, periods: list[str]) -> list[str]:
    # a confirmed figure the lead passes over costs that company its answer. It is asked about it once, and may
    # leave it out again
    picked = picked_places(figures)
    missed = []
    for company, names in inputs.items():
        for period in periods:
            for name in names:
                if (company, period, name) in picked:
                    continue
                found = findings_for((company, period, name), claims_by_id, inputs, periods)
                if found:
                    missed.append(f"Nothing is picked as {name} for {company} in {period}, but {', '.join(found)} may be "
                                  "it. Add it if it fits the rules and is the same measure as in the other period; "
                                  "otherwise leave it out.")
    return missed


def inputs_text(session, inputs: dict) -> str:
    lines = []
    for company, needed in inputs.items():
        sector = compute.company_sector(session, company)
        if not needed:
            lines.append(f"- {company} ({sector}): no volume x price formula; pick nothing for it")
            continue
        described = []
        for name, description in needed.items():
            described.append(f'"{name}" = {description}')
        lines.append(f"- {company} ({sector}): " + "; ".join(described))
    return "\n".join(lines)


def pick_figures(session, run: Run, claims: list[Claim], inputs: dict) -> tuple[list[dict], list[str]]:
    # the model only says which finding is which figure; code checks the pick and does the maths
    claims_by_id = {}
    for claim in claims:
        claims_by_id[claim.id] = claim
    messages = [{"role": "system", "content": fill("volume_price.md", {
                    "{question}": run.question, "{periods}": ", ".join(run.periods),
                    "{inputs}": inputs_text(session, inputs), "{findings}": findings_text(claims)})},
                {"role": "user", "content": "Pick the figures."}]
    best = []
    best_errors = []
    for attempt in range(PLAN_ATTEMPTS):
        reply = ask(messages, run.id)
        figures, errors = check_figures(parse_plan(reply), claims_by_id, inputs, run.periods)
        # a pick that stays wrong is left out on its own, so it costs the other companies nothing
        if len(picked_places(figures)) >= len(picked_places(best)):
            best = figures
            best_errors = errors
        missed = left_out(figures, claims_by_id, inputs, run.periods)
        if not errors and not missed:
            break
        messages = rejected(messages, reply, errors + missed)
    return best, best_errors


def allowed_values(session, run: Run, claims: list[Claim], results: list[dict]) -> list[float]:
    # numbers the conclusion may use: usable claims, checked XBRL facts of this run, and code's results
    values = compute.result_numbers(results)
    for claim in claims:
        for value in [claim.value, claim.value_low, claim.value_high]:
            if value is not None:
                values.append(value)
    facts = session.exec(select(XbrlFact).where(XbrlFact.company.in_(run.companies),
                                                XbrlFact.period.in_(run.periods))).all()
    for fact in facts:
        if fact.checks_passed:
            values.append(fact.value_crore)
    return values


def cited_ids(text: str) -> list[int]:
    ids = []
    for number in re.findall(r"\bclaim\s+(\d+)", text, flags=re.IGNORECASE):
        ids.append(int(number))
    return ids


def bad_citations(text: str, usable_ids: list[int]) -> list[int]:
    bad = []
    for claim_id in cited_ids(text):
        if claim_id not in usable_ids and claim_id not in bad:
            bad.append(claim_id)
    return bad


def problems(text: str, allowed: list[float], usable_ids: list[int]) -> list[str]:
    if not text.strip():
        return ["The conclusion is empty."]
    found = []
    for written in compute.check_numbers(text, allowed):
        found.append(f"{written} is not in the findings or the calculations.")
    for claim_id in bad_citations(text, usable_ids):
        found.append(f"claim {claim_id} is not one of the findings listed.")
    return found


def shown(value: float | None) -> str:
    if value is None:
        return "n/a"
    return str(value)


def type_a_text(results: list[dict]) -> list[str]:
    lines = []
    for result in results:
        for pair in result["pairs"]:
            lines.append(
                f"- {result['company']} ({result['basis']}), {pair['from']} to {pair['to']}: net profit "
                f"{shown(pair['profit_from'])} to {shown(pair['profit_to'])} crore, change "
                f"{shown(pair['profit_change'])} crore ({shown(pair['profit_change_pct'])} %); one-offs "
                f"{shown(pair['one_offs_from'])} to {shown(pair['one_offs_to'])} crore, change "
                f"{shown(pair['one_off_change'])} crore; change without one-offs "
                f"{shown(pair['underlying_change'])} crore; share of the profit change from one-offs "
                f"{shown(pair['one_off_share'])} %.")
    return lines


def type_b_line(result: dict, pair: dict) -> str:
    where = f"- {result['company']} ({result['sector']}), {pair['from']} to {pair['to']}: "
    revenue = (f"reported revenue ({result['revenue_basis']}) {shown(pair['revenue_from'])} to "
               f"{shown(pair['revenue_to'])} crore ({shown(pair['revenue_change_pct'])} %)")
    if pair["problems"]:
        return where + "no volume x price split, because " + "; ".join(pair["problems"]) + f"; {revenue}."
    return (where + f"volume {shown(pair['volume_from'])} to {shown(pair['volume_to'])} {pair['volume_unit']} "
            f"({shown(pair['volume_change_pct'])} %); price {shown(pair['price_from'])} to {shown(pair['price_to'])} "
            f"{pair['price_unit']} ({shown(pair['price_change_pct'])} %); of the change in volume x price, "
            f"{shown(pair['volume_share'])} % came from volume and {shown(pair['price_share'])} % from price; "
            f"{revenue}.")


def type_b_text(results: list[dict]) -> list[str]:
    lines = []
    for result in results:
        for problem in result["problems"]:
            lines.append(f"- {result['company']}: {problem}.")
        for pair in result["pairs"]:
            lines.append(type_b_line(result, pair))
    return lines


def results_text(question_type: str | None, results: list[dict]) -> str:
    if question_type == "B":
        lines = type_b_text(results)
    else:
        lines = type_a_text(results)
    if not lines:
        return "- none"
    return "\n".join(lines)


def not_settled_text(session, run: Run) -> str:
    lines = []
    disputed = session.exec(select(Claim).where(Claim.run_id == run.id, Claim.status == "disputed")).all()
    for claim in disputed:
        lines.append(f"- {claim.company}: {claim.metric_label} for {claim.period} is disputed (no figure).")
    # without this an unconfirmed one-off reads as "there were no one-offs" (fortis FY27Q1)
    unconfirmed = session.exec(select(Claim).where(Claim.run_id == run.id, Claim.status == "unconfirmed")
                               .order_by(Claim.company, Claim.id)).all()
    for claim in unconfirmed:
        lines.append(f"- {claim.company}: {claim.metric_label} for {claim.period} was found but the check could "
                     "not confirm it, so it is left out (no figure).")
    for name in incomplete_names(run):
        lines.append(f"- {name}: stopped by an error, so its findings may be incomplete.")
    if not lines:
        return "- nothing"
    return "\n".join(lines)


def write_conclusion(session, run: Run, claims: list[Claim], question_type: str | None, results: list[dict]) -> dict:
    allowed = allowed_values(session, run, claims, results)
    usable_ids = []
    for claim in claims:
        usable_ids.append(claim.id)
    messages = [{"role": "system", "content": fill("lead.md", {
                    "{question}": run.question, "{periods}": ", ".join(run.periods),
                    "{findings}": findings_text(claims), "{calculations}": results_text(question_type, results),
                    "{not_settled}": not_settled_text(session, run)})},
                {"role": "user", "content": "Write the conclusion."}]
    text = ask(messages, run.id)
    first_problems = problems(text, allowed, usable_ids)
    if first_problems:
        # one rewrite; whatever is still wrong after it is taken out by code
        text = ask(with_feedback(messages, text, "The conclusion was rejected:\n- " + "\n- ".join(first_problems)
                                 + "\nWrite the whole conclusion again."), run.id)
    removed_numbers = compute.check_numbers(text, allowed)
    text = compute.remove_numbers(text, removed_numbers)
    removed_citations = bad_citations(text, usable_ids)
    for claim_id in removed_citations:
        text = re.sub(rf"\[?\bclaim\s+{claim_id}\b\]?", "[citation removed]", text, flags=re.IGNORECASE)
    return {"conclusion": text.strip(), "first_draft_problems": first_problems,
            "removed_numbers": removed_numbers, "removed_citations": removed_citations}


def pick_and_compute(session, run: Run, claims: list[Claim], question_type: str | None, lead: dict) -> None:
    if question_type == "A":
        bases = {}
        for company in run.companies:
            bases[company] = compute.profit_basis(session, company, run.periods)
        lead["one_offs"], lead["pick_errors"] = pick_one_offs(run, claims, bases)
        lead["picked"] = lead["one_offs"]
        lead["one_offs"] = use_filed_totals(session, run, lead["one_offs"], bases)
    if question_type == "B":
        lead["figures"], lead["pick_errors"] = pick_figures(session, run, claims, company_inputs(session, run.companies))
    # without a one-off that was refused, the total would read as smaller than it is
    if question_type == "A" and lead["pick_errors"]:
        return
    for company in run.companies:
        if question_type == "A":
            lead["results"].append(compute.type_a(session, company, run.periods, lead["one_offs"]))
        if question_type == "B":
            lead["results"].append(type_b_result(session, run, company, lead["figures"]))


def type_b_result(session, run: Run, company: str, figures: list[dict]) -> dict:
    # bad data for one company (an odd year end, say) must not stop the conclusion for the others
    try:
        return compute.type_b(session, company, run.periods, figures)
    except ValueError as error:
        return {"company": company, "sector": "", "revenue_basis": "", "pairs": [],
                "problems": [f"the volume x price maths stopped: {error}"]}


def run_lead(run_id: int, question_type: str | None) -> dict:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        claims = usable_claims(session, run)
        lead = {"question_type": question_type, "one_offs": [], "figures": [], "pick_errors": [], "results": [],
                "conclusion": "", "error": ""}
        try:
            pick_and_compute(session, run, claims, question_type, lead)
            lead.update(write_conclusion(session, run, claims, question_type, lead["results"]))
        except openai.APIError as error:
            # the findings are saved and checked; the report is still made, without a conclusion
            lead["error"] = f"{type(error).__name__}: {error}"
        run.lead = lead
        session.add(run)
        session.commit()
    return lead
