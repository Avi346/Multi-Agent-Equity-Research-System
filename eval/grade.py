import json
import math
import random
import re
from pathlib import Path

from sqlmodel import select

from equity_research import compute, db, report
from equity_research.db import Claim, Run
from eval import run_eval

GOLD_DIR = Path(__file__).parent / "gold"

# a metric label maps to one item: the first in this order whose words it contains, so "realisation per
# tonne" is a price (not a volume) and "occupied beds" or "revenue per occupied bed" are not census beds
ITEM_ORDER = [
    ("price", ["price", "realisation", "realization", "arpob", "revenue per", "per bed", "per patient", "asp"]),
    ("occupied_beds", ["occupied"]),
    ("operational_beds", ["operational"]),
    ("occupancy", ["occupancy"]),
    ("beds", ["bed"]),
    ("one_off", ["one-off", "one off", "one-time", "one time", "exceptional"]),
    ("volume", ["volume", "units", "despatch", "dispatch", "tonne"]),
]
COUNT_WORDS = ["units", "unit", "vehicles", "vehicle", "motorcycles", "nos", "numbers"]


def load_jsonl(name: str) -> list[dict]:
    rows = []
    with open(GOLD_DIR / name, encoding="utf-8") as file:
        for line in file:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def decimals(value: float) -> int:
    text = repr(float(value))
    if "e" in text:
        return 0
    fraction = text.split(".")[1]
    if fraction == "0":
        return 0
    return len(fraction)


def unit_scale(unit: str | None, money: bool) -> tuple[int, str]:
    # "MnT" and "MMT" are million tonnes in these filings; compute.unit_parts leaves them alone
    words = ""
    if unit is not None:
        words = unit.lower().strip()
    words = re.sub(r"^(mnt|mmt)$", "million tonnes", words)
    words = re.sub(r"\bcrs\b", "crore", words)
    # "Rs./MT of Cement" is a price per tonne; the product named after "of" is not part of the unit
    words = re.sub(r"\s+of\s+[a-z ]+$", "", words)
    multiplier, rest = compute.unit_parts(words, money)
    if rest in COUNT_WORDS:
        rest = "units"
    return multiplier, rest


def numbers_match(claim_value: float, claim_unit: str | None, claim_precision: int | None,
                  label_value: float, label_unit: str, money: bool) -> bool:
    claim_multiplier, claim_rest = unit_scale(claim_unit, money)
    label_multiplier, label_rest = unit_scale(label_unit, money)
    # a bare scale word ("in lakh") leaves no unit word, so only two different unit words are a mismatch
    if claim_rest != "" and label_rest != "" and claim_rest != label_rest:
        return False
    if claim_precision is None:
        claim_precision = decimals(claim_value)
    # half a unit of the last printed digit of the less precise figure
    claim_step = 0.5 * 10**-claim_precision * claim_multiplier
    label_step = 0.5 * 10 ** -decimals(label_value) * label_multiplier
    gap = abs(claim_value * claim_multiplier - label_value * label_multiplier)
    return gap <= max(claim_step, label_step) + 1e-9 * abs(label_value * label_multiplier)


def label_kind(label: dict) -> str:
    if label["item"] == "none":
        return "none"
    if label["value"] is None and label["derived_value"] is None:
        return "not_disclosed"
    return "number"


def label_values(label: dict) -> list[float]:
    values = []
    if label["value"] is not None:
        values.append(label["value"])
    if label["derived_value"] is not None:
        values.append(label["derived_value"])
    for alternative in label["alternatives"]:
        values.append(alternative["value"])
    return values


def same_slot(record: dict, label: dict) -> bool:
    return record["company"] == label["company"] and record["period"] == label["period"]


def claim_matches(claim: dict, label: dict) -> bool:
    if claim["kind"] != "numeric" or claim["value"] is None or not same_slot(claim, label):
        return False
    money = label["item"] == "one_off"
    claim_value = claim["value"]
    # a one-off's sign follows its gain/loss effect, which the claim may or may not carry in the number
    if money:
        claim_value = abs(claim_value)
    for value in label_values(label):
        if money:
            value = abs(value)
        if numbers_match(claim_value, claim["unit"], claim["precision"], value, label["unit"], money):
            return True
    return False


def item_of(metric_label: str) -> str | None:
    words = metric_label.lower()
    for item, item_words in ITEM_ORDER:
        for word in item_words:
            if word in words:
                return item
    return None


def says_not_disclosed(claims: list[dict], label: dict) -> bool:
    for claim in claims:
        if claim["kind"] != "not_disclosed" or not same_slot(claim, label):
            continue
        if item_of(claim["metric_label"]) == label["item"]:
            return True
    return False


def lead_uses_number(lead: dict, label: dict) -> bool:
    if label["item"] == "one_off":
        for item in lead.get("one_offs", []):
            if same_slot(item, label):
                return True
        return False
    for item in lead.get("figures", []):
        if same_slot(item, label) and item["input"] == label["item"]:
            return True
    return False


def grade_label(label: dict, claims: list[dict], lead: dict, disputed: tuple = ()) -> bool | None:
    # claims are the run's usable ones (verified, or passed write_claim when the verifier is off);
    # None means the label is left out: its only answer is a claim the verifier still disputes
    kind = label_kind(label)
    if kind == "number":
        for claim in claims:
            if claim_matches(claim, label):
                return True
        for claim in disputed:
            if claim_matches(claim, label):
                return None
        return False
    if kind == "not_disclosed":
        if says_not_disclosed(claims, label):
            return not lead_uses_number(lead, label)
        if says_not_disclosed(list(disputed), label):
            return None
        return False
    # "none": the run reports no one-off for that quarter outside the exceptional-items line. It must report on
    # that company at all: a run that gave no answer would otherwise earn every "none" label
    if result_for(lead, label["company"]) is None:
        return False
    for item in lead.get("one_offs", []):
        if same_slot(item, label) and not is_exceptional_line(item, claims):
            return False
    return True


def is_exceptional_line(item: dict, claims: list[dict]) -> bool:
    for claim in claims:
        if claim.get("id") == item.get("claim"):
            return "exceptional" in claim["metric_label"].lower()
    return False


def all_problems(result: dict) -> list[str]:
    texts = list(result.get("problems", []))
    for pair in result.get("pairs", []):
        texts += pair.get("problems", [])
    return texts


def answerable_companies(expected: dict) -> list[str]:
    companies = []
    for result in expected["results"]:
        if not all_problems(result):
            companies.append(result["company"])
    return companies


def question_labels(question: dict, labels: list[dict], company: str) -> list[dict]:
    chosen = []
    for label in labels:
        if label["source"] != "pdf_only" or label["type"] != question["type"]:
            continue
        if label["company"] == company and label["period"] in question["periods"]:
            chosen.append(label)
    return chosen


def fact_accuracy(question: dict, expected: dict, labels: list[dict], claims: list[dict], lead: dict,
                  disputed: tuple = ()) -> dict:
    # share of right labels for each answerable company; a company with no gradeable labels is left out
    shares = {}
    for company in answerable_companies(expected):
        graded = 0
        right = 0
        for label in question_labels(question, labels, company):
            outcome = grade_label(label, claims, lead, disputed)
            if outcome is None:
                continue
            graded += 1
            if outcome:
                right += 1
        if graded > 0:
            shares[company] = right / graded
    return shares


def missing_inputs(expected_result: dict) -> list[str]:
    # the gold's own problems, e.g. "no figure for price in FY27Q2 (not disclosed or not found)"
    names = []
    for text in all_problems(expected_result):
        match = re.search(r"no figure for (\w+)", text)
        if match is not None and match.group(1) not in names:
            names.append(match.group(1))
    return names


def result_for(lead: dict, company: str) -> dict | None:
    for result in lead.get("results", []):
        if result.get("company") == company:
            return result
    return None


def pair_for(result: dict, expected_pair: dict) -> dict | None:
    for pair in result.get("pairs", []):
        if pair.get("from") == expected_pair["from"] and pair.get("to") == expected_pair["to"]:
            return pair
    return None


def is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def gives_number(question_type: str, result: dict) -> bool:
    for pair in result.get("pairs", []):
        if question_type == "A" and pair.get("one_off_change") is not None:
            return True
        if question_type == "B" and pair.get("volume_share") is not None:
            return True
    return False


def names_missing(result: dict, names: list[str]) -> bool:
    texts = all_problems(result)
    # a gold problem that names no figure only asks that the run says why it stopped
    if not names:
        return len(texts) > 0
    joined = " ".join(texts).lower()
    for name in names:
        if re.search(rf"\b{re.escape(name)}\b", joined):
            return True
    return False


def driver(volume_share: float) -> str:
    if volume_share > 60:
        return "volume"
    if volume_share < 40:
        return "price"
    return "both"


def type_a_pair_right(expected_pair: dict, pair: dict) -> bool:
    change = pair.get("one_off_change")
    if not is_number(change):
        return False
    target = expected_pair["one_off_change"]
    return abs(change - target) <= max(0.05 * abs(target), 1)


def type_b_pair_right(expected_pair: dict, pair: dict) -> bool:
    # when revenue barely moved the shares blow up, so the two % changes are graded instead
    if abs(expected_pair["revenue_change_pct"]) < 2:
        volume_change = pair.get("volume_change_pct")
        price_change = pair.get("price_change_pct")
        if not is_number(volume_change) or not is_number(price_change):
            return False
        volume_close = abs(volume_change - expected_pair["volume_change_pct"]) <= 1
        price_close = abs(price_change - expected_pair["price_change_pct"]) <= 1
        return volume_close and price_close
    share = pair.get("volume_share")
    if not is_number(share):
        return False
    target = expected_pair["volume_share"]
    return driver(share) == driver(target) and abs(share - target) <= 10


def company_answer_right(question_type: str, expected_result: dict, result: dict | None) -> bool:
    if result is None:
        return False
    if all_problems(expected_result):
        # unanswerable: no number, and the run names at least one figure the gold says is missing
        names = missing_inputs(expected_result)
        return not gives_number(question_type, result) and names_missing(result, names)
    for expected_pair in expected_result["pairs"]:
        pair = pair_for(result, expected_pair)
        if pair is None:
            return False
        if question_type == "A" and not type_a_pair_right(expected_pair, pair):
            return False
        if question_type == "B" and not type_b_pair_right(expected_pair, pair):
            return False
    return True


def answer_accuracy(question: dict, expected: dict, lead: dict) -> dict:
    # each company is graded on its own, so one missing company does not void the others
    right = {}
    for expected_result in expected["results"]:
        company = expected_result["company"]
        result = result_for(lead, company)
        right[company] = company_answer_right(question["type"], expected_result, result)
    return right


def claim_dict(claim: Claim) -> dict:
    return {"id": claim.id, "company": claim.company, "period": claim.period, "kind": claim.kind,
            "value": claim.value, "unit": claim.unit, "precision": claim.precision,
            "metric_label": claim.metric_label, "statement": claim.statement, "status": claim.status,
            "round": claim.round}


def load_run(run_id: int) -> dict:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        usable = report.usable_statuses(run)
        claims = []
        disputed = []
        for claim in session.exec(select(Claim).where(Claim.run_id == run_id).order_by(Claim.id)).all():
            if claim.status in usable:
                claims.append(claim_dict(claim))
            elif claim.status == "disputed":
                disputed.append(claim_dict(claim))
        return {"run_id": run_id, "claims": claims, "disputed": disputed, "lead": dict(run.lead)}


def finished_jobs(lane: str) -> dict:
    # a failed job is graded as it is; a job still waiting on the provider, or never started, is not run
    events = run_eval.read_jsonl(run_eval.ledger_path(lane))
    finished = {}
    for job in run_eval.load_jobs(lane):
        state = run_eval.job_state(events, job["id"])
        if state["outcome"] not in ["done", "failed"]:
            continue
        finish_time = ""
        for event in events:
            if event["job"] == job["id"]:
                finish_time = event["time"]
        finished[job["id"]] = {"run_id": state["run_id"], "outcome": state["outcome"], "time": finish_time}
    return finished


def question_score(shares: dict) -> float | None:
    # one number per question: the mean over its graded companies
    if not shares:
        return None
    total = 0.0
    for value in shares.values():
        total += float(value)
    return total / len(shares)


def mean(values: list[float]) -> float:
    total = 0.0
    for value in values:
        total += value
    return total / len(values)


def percentile_interval(values: list[float]) -> tuple[float, float]:
    ordered = sorted(values)
    low = ordered[int(0.025 * len(ordered))]
    high = ordered[int(0.975 * len(ordered)) - 1]
    return low, high


def question_means(scores: dict) -> dict:
    # scores: question id -> one score per repeat; repeats are averaged before resampling
    means = {}
    for question_id, repeats in scores.items():
        if repeats:
            means[question_id] = mean(repeats)
    return means


def resampled_summary(values: dict, resamples: int, seed: int) -> dict:
    # values: question id -> one number; questions are drawn with replacement, all repeats moving together
    ids = sorted(values)
    if not ids:
        return {"questions": 0, "mean": None, "low": None, "high": None}
    rng = random.Random(seed)
    estimates = []
    for _ in range(resamples):
        picked = []
        for _ in range(len(ids)):
            picked.append(values[rng.choice(ids)])
        estimates.append(mean(picked))
    low, high = percentile_interval(estimates)
    return {"questions": len(ids), "mean": mean(list(values.values())), "low": low, "high": high}


def cluster_bootstrap(scores: dict, resamples: int = 10000, seed: int = 2813) -> dict:
    return resampled_summary(question_means(scores), resamples, seed)


def paired_difference(first: dict, second: dict, resamples: int = 10000, seed: int = 2813) -> dict:
    # first minus second, only on the questions both have, so each resample uses the same questions for both
    first_means = question_means(first)
    second_means = question_means(second)
    differences = {}
    for question_id in first_means:
        if question_id in second_means:
            differences[question_id] = first_means[question_id] - second_means[question_id]
    return resampled_summary(differences, resamples, seed)
