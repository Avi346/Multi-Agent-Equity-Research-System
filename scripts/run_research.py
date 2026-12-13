import sys

from sqlmodel import select

from equity_research import db
from equity_research.db import Claim, Run
from equity_research.graph import run_research

QUESTION = "How much of the change in net profit in FY27Q2 came from one-off items?"
COMPANIES = ["hero", "indiacem", "jupiter"]
PERIODS = ["FY26Q2", "FY27Q2"]


def main(total_budget: int) -> None:
    db.create_db()
    result = run_research(QUESTION, COMPANIES, PERIODS, total_budget, question_type="A")
    print(f"run {result['run_id']}")
    if result["error"]:
        print(f"stopped: {result['error']}")
        return
    for company, entry in result["plan"]["companies"].items():
        print(f"plan {company}: budget {entry['budget']}, {len(entry['tasks'])} tasks")
    for item in result["results"]:
        error = "none"
        if item["error"]:
            error = item["error"]
        print(f"{item['company']}: finished={item['finished']} calls={item['calls_used']}/{item['budget']} "
              f"error={error}")
        checked = item["verification"]
        if checked is not None:
            verifier_error = "none"
            if checked["error"]:
                verifier_error = checked["error"]
            print(f"  verifier: {checked['questions']} questions, calls={checked['calls_used']}, "
                  f"results={checked['counts']}, error={verifier_error}")
    with db.get_session() as session:
        print("status:", session.get(Run, result["run_id"]).status)
        claims = session.exec(select(Claim).where(Claim.run_id == result["run_id"])).all()
        for claim in claims:
            unit = ""
            if claim.unit:
                unit = claim.unit
            print(f"- claim {claim.id} {claim.company} [{claim.kind}, {claim.status}] {claim.metric_label} "
                  f"{claim.period} {claim.basis}: {claim.value} {unit} (doc {claim.document_id} page {claim.page})")
            if claim.verifier_note:
                print(f"    {claim.verifier_note}")


if __name__ == "__main__":
    total_budget = 60
    if len(sys.argv) > 1:
        total_budget = int(sys.argv[1])
    main(total_budget)
