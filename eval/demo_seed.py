import json

from sqlmodel import select

from equity_research import config, db
from equity_research.db import Claim, Document, Run
from eval import grade, results

DEMO_DIR = config.ROOT_DIR / "data" / "demo_seed"


def pick_demo_jobs(graded: list[dict], questions: dict) -> list[str]:
    # hand-picked showcase runs, not typical ones: the best answerable type A, type B and 5-company questions
    wanted = [("main", "A", 1), ("main", "B", 1), ("scaling", "A", 5), ("scaling", "B", 5)]
    chosen = []
    for question_set, question_type, size in wanted:
        best = None
        for row in graded:
            question = questions[row["question"]]
            if question["set"] != question_set or question["type"] != question_type:
                continue
            if len(question["companies"]) != size or row["answer"] is None or not question["answerable"]:
                continue
            score = row["answer"]
            if row["fact"] is not None:
                score += row["fact"]
            if best is None or score > best[0]:
                best = (score, row["question"])
        if best is not None:
            chosen.append(best[1])
    return chosen


def claim_export(claim: Claim, paths: dict) -> dict:
    return {"id": claim.id, "company": claim.company, "round": claim.round, "kind": claim.kind,
            "statement": claim.statement, "metric_label": claim.metric_label, "value": claim.value,
            "unit": claim.unit, "period": claim.period, "basis": claim.basis, "source": claim.source,
            "document": paths.get(claim.document_id), "page": claim.page, "quote": claim.quote,
            "status": claim.status, "verifier_note": claim.verifier_note}


def export_run(run_id: int, label: str) -> dict:
    with db.get_session() as session:
        run = session.get(Run, run_id)
        paths = {}
        for document in session.exec(select(Document)).all():
            paths[document.id] = document.path
        claims = []
        for claim in session.exec(select(Claim).where(Claim.run_id == run_id).order_by(Claim.id)).all():
            claims.append(claim_export(claim, paths))
        return {"label": label, "question": run.question, "companies": run.companies, "periods": run.periods,
                "plan": run.plan, "rounds": run.rounds, "leads": run.leads, "conclusion": run.lead.get("conclusion"),
                "results": run.lead.get("results"), "report": run.report, "claims": claims,
                "seconds": run.seconds_total, "cost_inr": run.cost_inr}


def main() -> None:
    questions = results.by_id(grade.load_jsonl("questions.jsonl"))
    expected = results.by_id(grade.load_jsonl("expected.jsonl"))
    labels = grade.load_jsonl("pdf_facts.jsonl")
    finished = {}
    for lanes in results.SYSTEMS.values():
        for lane in lanes:
            finished[lane] = grade.finished_jobs(lane)
    ours = results.collect("ours", questions, expected, labels, finished)
    jobs = finished["ours_r0"]
    picks = []
    for question_id in pick_demo_jobs(ours["graded"], questions):
        picks.append((question_id, jobs[question_id]["run_id"]))
    for question_id, job in grade.finished_jobs("freeform").items():
        picks.append((question_id, job["run_id"]))
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    for question_id, run_id in picks:
        data = export_run(run_id, f"{question_id}: hand-picked example, not a typical run")
        path = DEMO_DIR / f"{question_id}.json"
        path.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"written {path}")


if __name__ == "__main__":
    main()
