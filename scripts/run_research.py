import sys

from sqlmodel import select

from equity_research import db
from equity_research.db import Claim, Run
from equity_research.graph import resume_research, run_research

QUESTIONS = {
    "A": "How much of the change in net profit in FY27Q2 came from one-off items?",
    "B": "Was revenue growth in FY27Q2 compared with FY26Q2 driven by volume or by price?",
}
COMPANIES = ["hero", "indiacem", "jupiter"]
PERIODS = ["FY26Q2", "FY27Q2"]


def print_retry(retry: dict) -> None:
    print(f"  retry: {len(retry['claims'])} claims, calls={retry['calls_used']}/{retry['budget']}")
    for outcome in retry["outcomes"]:
        print(f"    claim {outcome['claim']}: {outcome['action']}, was {outcome['old_value']}, verifier read "
              f"{outcome['verifier_value']}, new claim {outcome['new_claim']} = {outcome['new_value']}, "
              f"now {outcome['status']}")
    checked = retry["verification"]
    print(f"  second check: {checked['questions']} questions, results={checked['counts']}")


def main(total_budget: int, question_type: str, resume_id: int | None) -> None:
    db.create_db()
    if resume_id is None:
        result = run_research(QUESTIONS[question_type], COMPANIES, PERIODS, total_budget, question_type=question_type)
    else:
        result = resume_research(resume_id)
    print_run(result)


def print_run(result: dict) -> None:
    print(f"run {result['run_id']}")
    if result["error"]:
        print(f"stopped: {result['error']}")
        return
    for company, entry in result["plan"]["companies"].items():
        print(f"plan {company}: budget {entry['budget']}, {len(entry['tasks'])} tasks")
    for item in result["results"]:
        print(f"{item['company']} round {item['round']}: finished={item['finished']} "
              f"calls={item['calls_used']}/{item['budget']}")
        for problem in item["errors"]:
            print(f"  error in {problem['stage']}: {problem['error'].splitlines()[0]}")
        checked = item["verification"]
        if checked is not None:
            print(f"  verifier: {checked['questions']} questions, calls={checked['calls_used']}, "
                  f"results={checked['counts']}")
        retry = item["retry"]
        if retry is not None:
            print_retry(retry)
    with db.get_session() as session:
        run = session.get(Run, result["run_id"])
        print("status:", run.status, "incomplete:", run.incomplete)
        for entry in run.rounds:
            print(f"round {entry['round']}: calls {entry['calls_used']}, then {entry['decision']} "
                  f"({entry['budget_left']} calls left): {entry['reason']}")
            if "follow_up" in entry:
                print(f"  follow-up: {entry['follow_up']}")
        for number, lead in enumerate(run.leads, start=1):
            print(f"lead {number} {lead['company']} round {lead['round']} [{lead['status']}]: {lead['description']}")
        claims = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).all()
        for claim in claims:
            unit = ""
            if claim.unit:
                unit = claim.unit
            print(f"- claim {claim.id} {claim.company} round {claim.round} [{claim.kind}, {claim.status}] "
                  f"{claim.metric_label} "
                  f"{claim.period} {claim.basis}: {claim.value} {unit} (doc {claim.document_id} page {claim.page})")
            if claim.verifier_note:
                print(f"    {claim.verifier_note}")
        print(f"lead: one-offs {run.lead.get('one_offs')}, figures {run.lead.get('figures')}, pick errors {run.lead.get('pick_errors')}, "
              f"first draft problems {run.lead.get('first_draft_problems')}, "
              f"removed {run.lead.get('removed_numbers')} {run.lead.get('removed_citations')}")
        print(f"seconds by stage {run.seconds_by_stage}, rate limited {run.seconds_rate_limited} s, "
              f"tokens {run.tokens}")
        print()
        print(run.report)


if __name__ == "__main__":
    usage = "usage: python scripts/run_research.py [total_budget] [A|B]   or   --resume RUN_ID"
    total_budget = 60
    question_type = "A"
    resume_id = None
    arguments = sys.argv[1:]
    if len(arguments) == 2 and arguments[0] == "--resume" and arguments[1].isdigit():
        resume_id = int(arguments[1])
        arguments = []
    for argument in arguments:
        if argument.isdigit():
            total_budget = int(argument)
        elif argument.upper() in QUESTIONS:
            question_type = argument.upper()
        else:
            sys.exit(usage)
    main(total_budget, question_type, resume_id)
