import sys

from sqlmodel import select

from equity_research import db
from equity_research.agents import investigator
from equity_research.db import Claim, Run

COMPANY = "hero"
TASK_LISTS = {
    "one_offs": {
        "question": "Type A: how much of Hero's FY27Q2 profit change came from one-off items?",
        "type": "A",
        "tasks": [
            ("Find consolidated net profit for FY27Q2 and for the same quarter last year (FY26Q2) in the FY27Q2 "
             "results."),
            ("Find consolidated exceptional items for the same two quarters. If there are none, say so with a "
             "not_disclosed claim or a quote showing nil."),
            ("Check the FY27Q2 transcript and the notes to the results for one-off items management mentions that "
             "may not be in the exceptional items line, and find their amounts in the filings."),
        ],
    },
    "revenue_mix": {
        "question": "Type B: was Hero's FY27Q2 revenue growth driven by volume or by price?",
        "type": "B",
        "tasks": [
            "Find standalone revenue from operations for FY27Q2 and FY26Q2.",
            "Find total two-wheeler sales volume (units) for FY27Q2 and FY26Q2.",
            "Work out revenue per vehicle for both quarters with run_python, using your saved claims.",
            "Find what management says drove revenue growth this quarter (volume, price, mix) in the transcript.",
        ],
    },
    "annual_report": {
        "question": "What does Hero's FY26 annual report say about its people, research and dividends?",
        "type": None,
        "tasks": [
            "From the FY26 annual report, find the total number of permanent employees.",
            "Find research and development spending for FY26 and the dividend per share declared for FY26.",
            "Find how many manufacturing plants the company has and where, and save it as a quote claim.",
        ],
    },
}


def main(task_name: str, budget: int) -> None:
    task_list = TASK_LISTS[task_name]
    db.create_db()
    with db.get_session() as session:
        run = Run(question=task_list["question"], companies=[COMPANY], periods=["FY27Q2"])
        session.add(run)
        session.commit()
        run_id = run.id

    result = investigator(COMPANY, task_list["tasks"], run_id, budget=budget, question_type=task_list["type"])
    print(f"run {run_id}: finished={result['finished']} calls used={result['calls_used']}")
    print(f"summary: {result['summary']}")
    if result["error"]:
        print(f"stopped by an error: {result['error']}")
    print(f"trace: {result['trace_path']}")

    with db.get_session() as session:
        claims = session.exec(select(Claim).where(Claim.run_id == run_id)).all()
        for claim in claims:
            unit = ""
            if claim.unit:
                unit = claim.unit
            print(f"- claim {claim.id} [{claim.kind}, {claim.source}] {claim.metric_label} {claim.period} "
                  f"{claim.basis}: {claim.value} {unit} (doc {claim.document_id} page {claim.page}, "
                  f"found with {claim.found_with})")


if __name__ == "__main__":
    task_name = "one_offs"
    if len(sys.argv) > 1:
        task_name = sys.argv[1]
    budget = 20
    if len(sys.argv) > 2:
        budget = int(sys.argv[2])
    main(task_name, budget)
