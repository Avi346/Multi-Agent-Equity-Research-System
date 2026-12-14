import re

import openai
from sqlmodel import select

from equity_research import compute, config, db, llm
from equity_research.agents import PLAN_ATTEMPTS, is_whole_number, parse_plan
from equity_research.db import Claim, Run, XbrlFact
from equity_research.report import incomplete_names, usable_statuses, value_text

EFFECTS = ["gain", "loss"]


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
        lines.append(f"- claim {claim.id} ({claim.company}, {claim.period}, {basis}): {claim.statement} "
                     f"-> {value_text(claim)}")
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
    for number, item in enumerate(picks["one_offs"], start=1):
        problems_found = item_errors(number, item, claims_by_id, bases, periods)
        if problems_found:
            errors += problems_found
            continue
        claim = claims_by_id[item["claim"]]
        for earlier in picked:
            errors += double_count_errors(number, earlier, claim)
        picked.append(claim)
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


def picked_items(picks: dict, claims_by_id: dict) -> list[dict]:
    items = []
    for item in picks["one_offs"]:
        claim = claims_by_id[item["claim"]]
        items.append({"claim": claim.id, "company": claim.company, "period": claim.period, "value": claim.value,
                      "effect": item["effect"]})
    return items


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
    for attempt in range(PLAN_ATTEMPTS):
        reply = ask(messages, run.id)
        picks = parse_plan(reply)
        errors = pick_errors(picks, claims_by_id, bases, run.periods)
        if not errors:
            return picked_items(picks, claims_by_id), []
        messages = with_feedback(messages, reply, "The pick was rejected:\n- " + "\n- ".join(errors)
                                 + "\nReply with the whole corrected pick as JSON only.")
    return [], errors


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


def results_text(results: list[dict]) -> str:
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
    if not lines:
        return "- none"
    return "\n".join(lines)


def not_settled_text(session, run: Run) -> str:
    lines = []
    disputed = session.exec(select(Claim).where(Claim.run_id == run.id, Claim.status == "disputed")).all()
    for claim in disputed:
        lines.append(f"- {claim.company}: {claim.metric_label} for {claim.period} is disputed (no figure).")
    for name in incomplete_names(run):
        lines.append(f"- {name}: stopped by an error, so its findings may be incomplete.")
    if not lines:
        return "- nothing"
    return "\n".join(lines)


def write_conclusion(session, run: Run, claims: list[Claim], results: list[dict]) -> dict:
    allowed = allowed_values(session, run, claims, results)
    usable_ids = []
    for claim in claims:
        usable_ids.append(claim.id)
    messages = [{"role": "system", "content": fill("lead.md", {
                    "{question}": run.question, "{periods}": ", ".join(run.periods),
                    "{findings}": findings_text(claims), "{calculations}": results_text(results),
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


def run_lead(run_id: int, question_type: str | None) -> dict:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        claims = usable_claims(session, run)
        lead = {"one_offs": [], "pick_errors": [], "results": [], "conclusion": "", "error": ""}
        try:
            if question_type == "A":
                bases = {}
                for company in run.companies:
                    bases[company] = compute.profit_basis(session, company, run.periods)
                lead["one_offs"], lead["pick_errors"] = pick_one_offs(run, claims, bases)
            # a rejected pick would read as "no one-offs", so no shares are worked out from it
            if question_type == "A" and not lead["pick_errors"]:
                for company in run.companies:
                    lead["results"].append(compute.type_a(session, company, run.periods, lead["one_offs"]))
            lead.update(write_conclusion(session, run, claims, lead["results"]))
        except openai.APIError as error:
            # the findings are saved and checked; the report is still made, without a conclusion
            lead["error"] = f"{type(error).__name__}: {error}"
        run.lead = lead
        session.add(run)
        session.commit()
    return lead
