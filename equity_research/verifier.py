import json
import re

from sqlmodel import select

from equity_research import config, db, normalise
from equity_research.agents import HEAD_START_PAGES, run_agent, save_trace
from equity_research.db import Claim, XbrlFact
from equity_research.tools import (
    close_retried,
    documents_period,
    find_pages,
    list_documents,
    make_tools,
    open_page,
    squash,
    without_labels,
)

# without the operating guide it looked for volumes and prices in the results and rarely found them
VERIFIER_SKILLS = ["reading_results_tables", "units_and_periods", "standalone_vs_consolidated",
                   "finding_operating_metrics"]
# v2: 4 was enough for Kimi, but the smaller verifier spends two calls on the document list and a cover page
# before it searches, then found reading closed (13 of 36 verifier runs)
BASE_CALLS = 8
CALLS_PER_QUESTION = 4
# the questions of a run share its calls. Searching for one hard figure used them up and left easy ones unanswered,
# so a company's questions are checked a few at a time
QUESTIONS_PER_RUN = 3
# opening a page stops once the pages shown at the start are longer than this
START_CHARS = 20000
ONE_CRORE = 10_000_000
MONEY_WORDS = ["rs", "inr", "rupee", "rupees"]
TONNE_WORDS = ["t", "mt", "ton", "tonne"]
KM_WORDS = ["km", "kms", "kilometre", "kilometer"]
GENERIC_COUNT_WORDS = ["count", "number", "no", "nos", "unit", "volume"]
FILLER_WORDS = ["in", "of", "q", "e", "per", "the"]
FIXED_FAMILIES = ["%", "money", "money per", "tonne", "km", "count", "scale", ""]
# claims the verifier re-derives; quote claims only need the citation check, computed claims their inputs
CHECKED_KINDS = ["numeric", "range", "categorical", "not_disclosed"]


def clean_label(label: str) -> str:
    # the label is the investigator's text, so remove anything that could give the value away:
    # period labels and years (the question gives the period separately), any other number, "nil" and "zero"
    label = without_labels(label)
    label = re.sub(r"\d[\d,]*(\.\d+)?", " ", label)
    label = re.sub(r"\b(nil|zero)\b", " ", label, flags=re.IGNORECASE)
    return " ".join(label.split())


def verification_question(claim: Claim) -> dict:
    # built by code from these fields only: never the statement, value, quote, page or reasoning
    if claim.kind == "categorical":
        form = "label"
    else:
        form = "figure"
    return {"company": claim.company, "period": claim.period, "basis": claim.basis,
            "metric": clean_label(claim.metric_label), "form": form}


def question_text(number: int, question: dict) -> str:
    basis = question["basis"]
    if not basis:
        basis = "basis not stated"
    if question["form"] == "label":
        wanted = "the label, as written"
    else:
        wanted = "the figure with its unit"
    return f"{number}. {question['metric']}: {question['period']}, {basis}. Give {wanted}."


def first_look(toolbox: dict, questions: dict) -> str:
    # searches made from the questions alone, so nothing of the investigator's work can leak in. The pages found
    # are opened here as well: the verifier often opened only the first of them, then searched in the wrong filings
    parts = [f"Documents of {toolbox['company']}:\n{list_documents(toolbox)}"]
    lines = []
    by_rank = {}
    for number, question in questions.items():
        period = documents_period(toolbox, question["period"])
        places = []
        for doc_type in ["results", "presentation"]:
            query = question["metric"]
            # a results filing has the standalone and the consolidated accounts on different pages. The basis is added
            # only if the figure's own words are found, or every page with the word "consolidated" would match
            if doc_type == "results" and question["basis"] and find_pages(toolbox, query, [doc_type], period, 1):
                query = f"{question['basis']} {query}"
            pages = find_pages(toolbox, query, [doc_type], period, HEAD_START_PAGES)
            for rank, page in enumerate(pages):
                places.append(f"doc {page['document_id']} page {page['page']} ({doc_type})")
                by_rank.setdefault(rank, []).append((page["document_id"], page["page"]))
        if places:
            lines.append(f"- question {number}: {', '.join(places)}")
    if lines:
        parts.append("Pages a first search found for each question, best first:\n" + "\n".join(lines))
    opened = open_best_pages(toolbox, by_rank)
    if opened:
        parts.append("The best of these pages, already open for you:\n\n" + "\n\n".join(opened))
    return "\n\n".join(parts)


def open_best_pages(toolbox: dict, by_rank: dict) -> list[str]:
    # the first page found for every question, always; then the second ones, until the start is long enough
    opened = []
    length = 0
    for rank in sorted(by_rank):
        for document_id, page in by_rank[rank]:
            if (document_id, page) in toolbox["pages_read"] or (rank > 0 and length > START_CHARS):
                continue
            text = open_page(toolbox, document_id, page)[1]
            opened.append(text)
            length += len(text)
    return opened


def verifier_prompt(company: str, questions: dict, start: str = "") -> str:
    template = (config.ROOT_DIR / "prompts" / "verifier.md").read_text(encoding="utf-8")
    lines = []
    for number, question in questions.items():
        lines.append(question_text(number, question))
    guides = []
    for name in VERIFIER_SKILLS:
        guides.append((config.ROOT_DIR / "skills" / f"{name}.md").read_text(encoding="utf-8").strip())
    prompt = template.replace("{company}", company).replace("{questions}", "\n".join(lines))
    prompt = prompt.replace("{start}", start)
    return prompt + "\n\n# Guides\n\n" + "\n\n".join(guides)


def singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s"):
        return word[:-1]
    return word


def unit_family(text: str, scaled: bool) -> str:
    # the same unit is written many ways ("Rs/t", "Rs per tonne"; "patients", "count"), so units are
    # compared by family; the values still have to agree, so a loose family cannot pass a wrong number
    words = re.findall(r"[a-z%]+", text.replace("/", " per ").replace("₹", " rs "))
    if "%" in text or re.search(r"per\s*cent", text):
        return "%"
    has_money = False
    for word in words:
        if word in MONEY_WORDS:
            has_money = True
    if has_money and "per" in words:
        return "money per"
    if has_money:
        return "money"
    kept = []
    for word in words:
        word = singular(word)
        if word in TONNE_WORDS:
            return "tonne"
        if word in KM_WORDS:
            return "km"
        if word in GENERIC_COUNT_WORDS:
            return "count"
        if word not in FILLER_WORDS:
            kept.append(word)
    if not kept and scaled:
        # a bare scale: write_claim stores "lakh" as crore, so it may be money or a count in lakh
        return "scale"
    return " ".join(sorted(set(kept)))


def same_family(a: str, b: str) -> bool:
    if a == b:
        return True
    pair = {a, b}
    if pair == {"money", "money per"}:
        return True
    if "%" in pair:
        return False
    if "scale" in pair:
        other = (pair - {"scale"}).pop()
        return other in ("money", "count") or other not in FIXED_FAMILIES
    if "count" in pair:
        other = (pair - {"count"}).pop()
        return other not in FIXED_FAMILIES
    if a == "" or b == "" or a in FIXED_FAMILIES or b in FIXED_FAMILIES:
        return False
    # specific words: "bed day" against "day"
    a_words = set(a.split())
    b_words = set(b.split())
    return a_words <= b_words or b_words <= a_words


def in_base_units(value: float, unit: str | None, precision: int | None) -> tuple[float, str, float]:
    # every figure is turned into plain units (rupees, tonnes, units) so that crore, lakh and million compare
    text = normalise.unit_words(unit, value)
    text = re.sub(r"\bcrs\b", " crore ", text)
    step = 0.0
    if precision is not None:
        step = 10.0 ** -precision
    for pattern, crore_factor in normalise.UNITS:
        if re.search(pattern, text):
            scale = crore_factor * ONE_CRORE
            family = unit_family(re.sub(pattern, " ", text), scaled=True)
            return value * scale, family, step * scale
    return value, unit_family(text, scaled=False), step


def values_agree(a: float, a_step: float, b: float, b_step: float) -> bool:
    # two readings agree if they differ by no more than the rounding of the coarser one
    allowed = max(a_step, b_step) / 2 + 1e-9 * max(1.0, abs(a))
    return abs(a - b) <= allowed


def describe(found: dict) -> str:
    where = f"(doc {found['document_id']} page {found['page']}"
    printed = found.get("printed_period")
    if printed and str(printed).lower() != "none":
        where += f", under '{printed}'"
    where += ")"
    if found["kind"] == "categorical":
        return f"'{found['label']}' {where}"
    unit = found["unit"]
    if unit is None:
        unit = ""
    if found["kind"] == "range":
        return f"{found['value_low']} to {found['value_high']} {unit} {where}"
    return f"{found['value']} {unit} {where}"


def same_figure(claim_value: float, claim: Claim, found_value: float, found: dict) -> str:
    mine, my_family, my_step = in_base_units(claim_value, claim.unit, claim.precision)
    theirs, their_family, their_step = in_base_units(found_value, found["unit"], found["precision"])
    if not same_family(my_family, their_family):
        return "different unit"
    if values_agree(mine, my_step, theirs, their_step):
        return "same"
    return "different value"


def compare(claim: Claim, found: dict | None) -> tuple[str, str]:
    if found is None:
        return "unconfirmed", "the verifier gave no answer"
    if not found["found"]:
        # the best pages found for every question were open from the start, so "not found" comes after a look
        if claim.kind == "not_disclosed":
            return "verified", "the verifier did not find it either"
        return "unconfirmed", "the verifier did not find it"
    seen = f"the verifier found {describe(found)}"
    if claim.kind == "not_disclosed" or claim.kind != found["kind"]:
        return "disagreed", seen
    if claim.kind == "categorical":
        claim_label = claim.label
        if claim_label is None:
            claim_label = ""
        found_label = found["label"]
        if found_label is None:
            found_label = ""
        if squash(claim_label) == squash(found_label):
            return "verified", seen
        return "disagreed", seen
    if claim.kind == "numeric":
        results = [same_figure(claim.value, claim, found["value"], found)]
    else:
        results = [same_figure(claim.value_low, claim, found["value_low"], found),
                   same_figure(claim.value_high, claim, found["value_high"], found)]
    if "different unit" in results:
        return "unconfirmed", f"{seen}, in a different unit"
    if "different value" in results:
        return "disagreed", seen
    return "verified", seen


def build_questions(session, claims: list[Claim]) -> tuple[dict, dict]:
    questions = {}
    # claims about the same metric share one question; asking twice makes the verifier look for two lines
    claims_for_question = {}
    for claim in claims:
        if claim.kind == "quote":
            claim.status = "verified"
            claim.verifier_note = "checked by the citation check only"
            session.add(claim)
            continue
        if claim.kind not in CHECKED_KINDS or claim.source != "pdf":
            continue
        question = verification_question(claim)
        number = None
        for existing, asked in questions.items():
            if asked == question:
                number = existing
        if number is None:
            number = len(questions) + 1
            questions[number] = question
            claims_for_question[number] = []
        claims_for_question[number].append(claim.id)
    return questions, claims_for_question


def save_results(toolbox: dict, claims_for_question: dict) -> dict:
    counts = {}
    with db.get_session() as session:
        for number, claim_ids in claims_for_question.items():
            found = toolbox["answers"].get(number)
            # if the provider failed, an unanswered claim was never really checked: leave it pending
            if found is None and toolbox["error"]:
                continue
            for claim_id in claim_ids:
                claim = session.get(Claim, claim_id)
                status, note = compare(claim, found)
                claim.status = status
                claim.verifier_note = note
                if found is not None and found["found"]:
                    if found["value"] is not None:
                        claim.verifier_value = found["value"]
                    else:
                        claim.verifier_value = found["value_low"]
                    claim.verifier_document_id = found["document_id"]
                    claim.verifier_page = found["page"]
                if status == "disagreed" and claim.replaces is not None:
                    original = session.get(Claim, claim.replaces)
                    if compare(original, found)[0] == "verified":
                        bring_back(original, claim)
                        session.add(original)
                        status = "verified"
                session.add(claim)
                counts[status] = counts.get(status, 0) + 1
        session.commit()
    return counts


def bring_back(original: Claim, revision: Claim) -> None:
    # the second check found the figure the retry had replaced. Two looks made without knowing any other answer
    # now agree on it, while the revision was written after seeing the verifier's first answer
    second_look = revision.verifier_note
    original.status = "verified"
    original.verifier_note = f"{original.verifier_note}; brought back, the second check agrees: {second_look}"
    original.verifier_value = revision.verifier_value
    original.verifier_document_id = revision.verifier_document_id
    original.verifier_page = revision.verifier_page
    revision.status = "superseded"
    revision.verifier_note = f"{second_look}; claim {original.id} was brought back"


def computed_inputs(claim: Claim) -> dict | None:
    # run_python saves the inputs as the code's first line: # inputs: {"q2": "claim 12"}
    prefix = "# inputs: "
    if not claim.code:
        return None
    first_line = claim.code.splitlines()[0]
    if not first_line.startswith(prefix):
        return None
    try:
        inputs = json.loads(first_line[len(prefix):])
    except json.JSONDecodeError:
        return None
    if not isinstance(inputs, dict):
        return None
    return inputs


def input_status(session, claim: Claim, reference: str) -> str:
    words = reference.split()
    if len(words) == 2 and words[0] == "claim" and words[1].isdigit():
        used = session.get(Claim, int(words[1]))
        if used is None or used.run_id != claim.run_id or used.company != claim.company:
            return "unconfirmed"
        return used.status
    if len(words) == 4 and words[0] == "xbrl":
        fact = session.exec(select(XbrlFact).where(XbrlFact.company == claim.company, XbrlFact.metric == words[1],
                                                   XbrlFact.period == words[2], XbrlFact.basis == words[3])).first()
        if fact is not None and fact.checks_passed:
            return "verified"
    return "unconfirmed"


def check_computed(session, claim: Claim) -> tuple[str, str]:
    # the stored inputs never change, so running the code again would give the same result;
    # what can go wrong is an input that failed verification
    inputs = computed_inputs(claim)
    if not inputs:
        return "unconfirmed", "the code has no inputs to check"
    waiting = False
    not_verified = []
    for reference in inputs.values():
        status = input_status(session, claim, str(reference))
        if status == "disagreed":
            return "disagreed", f"its input {reference} was disagreed by the verifier"
        if status == "pending":
            waiting = True
        elif status != "verified":
            not_verified.append(str(reference))
    if waiting:
        return "pending", "an input is still waiting for verification"
    if not_verified:
        return "unconfirmed", "inputs not verified: " + ", ".join(not_verified)
    return "verified", "every input is verified or checked XBRL"


def check_computed_claims(company: str, run_id: int) -> dict:
    counts = {}
    with db.get_session() as session:
        # in id order, so a claim computed from an earlier computed claim sees its final status
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.source == "computed", Claim.status == "pending")
                              .order_by(Claim.id)).all()
        for claim in claims:
            status, note = check_computed(session, claim)
            if status == "pending":
                continue
            claim.status = status
            claim.verifier_note = note
            session.add(claim)
            counts[status] = counts.get(status, 0) + 1
        session.commit()
    return counts


def add_counts(total: dict, more: dict) -> None:
    for status, count in more.items():
        total[status] = total.get(status, 0) + count


def question_groups(questions: dict, claims_for_question: dict) -> list[dict]:
    # each group is numbered from 1, as if its questions were the only ones
    groups = []
    for number, question in questions.items():
        if not groups or len(groups[-1]["questions"]) == QUESTIONS_PER_RUN:
            groups.append({"questions": {}, "claims": {}})
        group = groups[-1]
        place = len(group["questions"]) + 1
        group["questions"][place] = question
        group["claims"][place] = claims_for_question[number]
    return groups


def verify_company(company: str, run_id: int, trace_name: str = "verifier", repeat_id: int = 0) -> dict:
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.status == "pending")).all()
        questions, claims_for_question = build_questions(session, claims)
        session.commit()
    result = {"company": company, "questions": len(questions), "counts": {}, "calls_used": 0, "error": "",
              "trace_path": None}

    trace = []
    for group in question_groups(questions, claims_for_question):
        budget = BASE_CALLS + CALLS_PER_QUESTION * len(group["questions"])
        toolbox = make_tools(company, run_id, budget, role="verifier")
        toolbox["repeat_id"] = repeat_id
        for number, question in group["questions"].items():
            toolbox["questions"][number] = question["form"]
            toolbox["question_texts"][number] = question_text(number, question)
            toolbox["question_periods"][number] = question["period"]
        start = first_look(toolbox, group["questions"])
        trace += run_agent(toolbox, verifier_prompt(company, group["questions"], start), budget)
        result["trace_path"] = str(save_trace(run_id, f"{company}_{trace_name}", trace))
        result["calls_used"] += budget - toolbox["calls_left"]
        if toolbox["error"]:
            result["error"] = toolbox["error"]
        add_counts(result["counts"], save_results(toolbox, group["claims"]))

    # after the pdf claims, because computed claims depend on them
    add_counts(result["counts"], check_computed_claims(company, run_id))
    return result


def claims_to_retry(company: str, run_id: int, round_number: int = 1) -> list[int]:
    # each claim gets one retry: claims written in a retry, or already retried, have retries set.
    # only this round's claims, so a round run again on resume never changes an earlier round's claims
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.round == round_number, Claim.status == "disagreed",
                                                  Claim.retries == 0)
                              .order_by(Claim.id)).all()
    claim_ids = []
    for claim in claims:
        claim_ids.append(claim.id)
    return claim_ids


def settle_retry(retry: dict) -> None:
    # a claim the investigator looked at again but neither revised nor kept stays in dispute;
    # after a provider error it never had its look, so it stays disagreed and can be retried later
    if retry["error"]:
        return
    for claim_id in retry["claims"]:
        with db.get_session() as session:
            status = session.get(Claim, claim_id).status
        if status == "disagreed":
            close_retried(claim_id, "disputed", "no decision in the retry")


def mark_disputed(company: str, run_id: int) -> None:
    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id, Claim.company == company,
                                                  Claim.status == "disagreed", Claim.retries > 0)).all()
        for claim in claims:
            claim.status = "disputed"
            claim.verifier_note = f"{claim.verifier_note}; still disagreed after the retry"
            session.add(claim)
        session.commit()


def retry_outcomes(retry: dict) -> list[dict]:
    # one line per retried claim; whether a change fixed an error or broke a correct claim is judged
    # later against the gold labels, since nothing in the run knows the right answer
    outcomes = []
    with db.get_session() as session:
        for claim_id in retry["claims"]:
            old = session.get(Claim, claim_id)
            outcome = {"claim": claim_id, "action": "no decision", "old_value": old.value,
                       "verifier_value": old.verifier_value, "new_claim": None, "new_value": None,
                       "status": old.status}
            if claim_id in retry["kept"]:
                outcome["action"] = "kept"
            if claim_id in retry["revised"]:
                new = session.get(Claim, retry["revised"][claim_id])
                outcome.update({"action": "revised", "new_claim": new.id, "new_value": new.value,
                                "status": new.status})
                if old.status == "verified":
                    outcome.update({"action": "brought back", "status": "verified"})
            outcomes.append(outcome)
    return outcomes
