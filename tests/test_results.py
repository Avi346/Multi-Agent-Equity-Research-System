from eval import grade, results


def job(run_id: int, time: str, outcome: str = "done") -> dict:
    return {"run_id": run_id, "outcome": outcome, "time": time}


def test_repeat_one_needs_both_systems_by_deadline():
    finished = {"ours_r1": {"A01": job(1, "2026-12-21 10:00:00"), "A02": job(2, "2026-12-21 10:00:00"),
                            "A03": job(3, "2026-12-22 00:00:01")},
                "single_r1": {"A01": job(4, "2026-12-21 23:59:59"), "A03": job(5, "2026-12-20 10:00:00")}}
    assert results.repeat_one_questions(finished) == ["A01"]


def label(company: str, item: str, value, period: str = "FY27Q1") -> dict:
    return {"type": "B", "company": company, "period": period, "item": item, "value": value, "derived_value": None,
            "unit": "Rs/T", "effect": "", "alternatives": [], "source": "pdf_only"}


def claim(company: str, value, metric: str, kind: str = "numeric", period: str = "FY27Q1") -> dict:
    return {"company": company, "period": period, "kind": kind, "value": value, "unit": "Rs/T", "precision": 0,
            "metric_label": metric, "statement": ""}


def test_wrong_company_claims():
    question = {"type": "B", "companies": ["acme", "beta"], "periods": ["FY27Q1"]}
    labels = [label("acme", "price", 4495), label("beta", "price", 5100)]
    # acme quoting beta's price is a wrong-company claim; its own price is not
    claims = [claim("acme", 5100, "Realisation per tonne"), claim("acme", 4495, "Realisation per tonne")]
    assert results.wrong_company_claims(question, labels, claims) == 1
    # the same figure under another item is not checked
    assert results.wrong_company_claims(question, labels, [claim("acme", 5100, "Occupancy")]) == 0


def test_coverage_counts_answered_labels_right_or_wrong():
    question = {"type": "B", "companies": ["acme"], "periods": ["FY27Q1"]}
    labels = [label("acme", "price", 4495), label("acme", "volume", 7.6), label("acme", "beds", None),
              label("acme", "none", None)]
    claims = [claim("acme", 4400, "Realisation per tonne"),
              claim("acme", None, "census beds", kind="not_disclosed")]
    # price answered (wrongly), volume missing, beds correctly not disclosed; the "none" label is not counted
    assert results.coverage(question, labels, claims, {}) == 2 / 3
    assert results.coverage({"type": "A", "companies": ["acme"], "periods": ["FY27Q1"]}, labels, [], {}) is None


def test_number_share():
    question = {"type": "B", "companies": ["acme", "beta"]}
    lead = {"results": [{"company": "acme", "pairs": [{"volume_share": 50.0}]},
                        {"company": "beta", "pairs": [{"volume_share": None}]}]}
    assert results.number_share(question, lead) == 0.5


def test_verdict():
    assert results.verdict({"mean": 0.2, "low": 0.05, "high": 0.3}).startswith("supported")
    assert "includes 0" in results.verdict({"mean": 0.1, "low": -0.05, "high": 0.3})
    assert "below 0" in results.verdict({"mean": -0.2, "low": -0.3, "high": -0.1})
    assert results.verdict({"mean": None}).startswith("not tested")


def perfect_record(question_id: str, expected: dict, labels: list[dict]) -> dict:
    claims = []
    for item in labels:
        kind = grade.label_kind(item)
        if kind == "number":
            value = grade.label_values(item)[0]
            claims.append({"id": len(claims) + 1, "company": item["company"], "period": item["period"],
                           "kind": "numeric", "value": value, "unit": item["unit"],
                           "precision": grade.decimals(value), "metric_label": item["item"].replace("_", " "),
                           "statement": ""})
        if kind == "not_disclosed":
            claims.append({"id": len(claims) + 1, "company": item["company"], "period": item["period"],
                           "kind": "not_disclosed", "value": None, "unit": None, "precision": None,
                           "metric_label": item["item"].replace("_", " "), "statement": ""})
    return {"claims": claims, "disputed": [], "lead": {"results": expected[question_id]["results"]}}


def test_make_results_end_to_end(monkeypatch):
    # ours is perfect on every question it ran, the single agent gives nothing; one ours job was never run
    expected = results.by_id(grade.load_jsonl("expected.jsonl"))
    labels = grade.load_jsonl("pdf_facts.jsonl")
    runs = {}
    finished = {}
    for system, lanes in results.SYSTEMS.items():
        for lane in lanes:
            finished[lane] = {}
            if lane.endswith("_r1"):
                continue
            for job_info in results.run_eval.load_jobs(lane):
                if lane == "ours_r0" and job_info["id"] == "B05":
                    continue
                run_id = len(runs) + 1
                if system == "ours":
                    runs[run_id] = perfect_record(job_info["id"], expected, labels)
                else:
                    runs[run_id] = {"claims": [], "disputed": [], "lead": {}}
                finished[lane][job_info["id"]] = job(run_id, "2026-12-18 10:00:00")

    def fake_finished(lane: str) -> dict:
        return finished[lane]

    def fake_load(run_id: int) -> dict:
        return runs[run_id]

    monkeypatch.setattr(grade, "finished_jobs", fake_finished)
    text = results.make_results(load=fake_load, more=False)
    assert "| Ours | 27 | 0 | B05 |" in text
    assert "| Single agent | 28 | 0 | none |" in text
    assert "| 5 | 100% (100 to 100), n=4 | 0% (0 to 0), n=4 | +100 points (+100 to +100), n=4 |" in text
    assert "supported: the interval lies above 0" in text
    assert "| Ours | 100% (100 to 100), n=15 | 100% (100 to 100), n=" in text
    assert "Closed-book gave a number instead of saying it does not know for 0% (0 to 0), n=16" in text


def test_job_without_run_id_is_an_empty_answer():
    def no_load(run_id: int) -> dict:
        raise AssertionError("must not load")
    record = results.job_record({"run_id": None, "outcome": "failed", "time": ""}, no_load)
    assert record == {"claims": [], "disputed": [], "lead": {}}


def test_route_matches():
    expected = {"route": "INVESTIGATE", "question_type": "free-form", "companies": ["maxhealth"],
                "periods": ["FY27Q1"], "stopped": True}
    routing = {"route": "INVESTIGATE", "question_type": "free-form", "companies": ["maxhealth"], "periods": ["FY27Q1"],
               "problems": ["not in the data: Apollo Hospitals"]}
    assert results.route_matches(expected, routing)
    assert not results.route_matches(expected, dict(routing, problems=[]))
    assert not results.route_matches(expected, None)
    two = {"route": "STRUCTURED", "question_type": None, "companies": ["maruti", "tvsmotor"], "periods": ["FY26Q4"],
           "stopped": False}
    assert results.route_matches(two, {"route": "STRUCTURED", "question_type": None, "companies": ["tvsmotor", "maruti"],
                                       "periods": ["FY26Q4"], "problems": []})
    assert not results.route_matches(two, {"route": "STRUCTURED", "question_type": None, "companies": ["maruti"],
                                           "periods": ["FY26Q4"], "problems": []})


def test_router_section_counts_not_run():
    gold = [{"id": "R01", "expected": {"route": "OUT_OF_SCOPE", "question_type": None, "companies": [], "periods": [],
                                       "stopped": False}},
            {"id": "R02", "expected": {"route": "OUT_OF_SCOPE", "question_type": None, "companies": [], "periods": [],
                                       "stopped": False}}]
    events = {"R01": {"outcome": "done", "routing": {"route": "OUT_OF_SCOPE", "question_type": None, "companies": [],
                                                    "periods": [], "problems": []}}}
    text = "\n".join(results.router_section(gold, events))
    assert "1 of 2 (1 run)" in text and "| R02 | not run |" in text


def test_verifier_section_waits_for_verifier():
    checks = [{"id": "1", "error": "wrong_year", "layer": "passed"}, {"id": "2", "error": "wrong_page",
                                                                       "layer": "citation"},
              {"id": "3", "error": "none", "layer": "passed"}]
    real = {"wrong": 0, "wrong_caught": 0, "right": 10, "right_rejected": 1, "fixed": 0, "broke": 0, "retried_same": 0}
    text = "\n".join(results.verifier_section(checks, [], real))
    assert "waiting for the verifier" in text and "0% of 1 | waiting" in text
    assert "all wrong-page and off-by-10% claims were stopped" in text
    leaked = checks + [{"id": "4", "error": "off_by_10_percent", "layer": "passed"}]
    assert "NOT all stopped" in "\n".join(results.verifier_section(leaked, [], real))
    text = "\n".join(results.verifier_section(checks, [{"id": "1", "status": "disagreed"},
                                                        {"id": "3", "status": "verified"}], real))
    assert "100% of 1 |" in text and "1 of 10 (10%)" in text


def test_freeform_draft_and_review(monkeypatch, tmp_path):
    monkeypatch.setattr(results, "FREEFORM_REVIEW_PATH", tmp_path / "ff.csv")
    gold = [{"id": "FF01", "not_disclosed": False, "key_facts": [
                {"text": "provision of about 8 crore", "value": 8, "unit": "INR crores"},
                {"text": "two oncology programmes", "value": None, "unit": ""}]},
            {"id": "FF09", "not_disclosed": True, "key_facts": []}]
    record = {"claims": [{"kind": "numeric", "value": 8.0, "unit": "crore", "precision": 0,
                          "metric_label": "doubtful debt provision"}], "disputed": [],
              "lead": {"first_draft_problems": ["2 is not in the findings or the calculations."],
                       "removed_numbers": []}}
    finished = {"FF01": {"run_id": 1, "outcome": "done", "time": ""}}

    def fake_load(run_id):
        return record

    rows = results.freeform_rows(gold, finished, fake_load)
    assert [row["draft"] for row in rows] == ["yes", ""]
    results.write_freeform_review(rows)
    text = (tmp_path / "ff.csv").read_text(encoding="utf-8").splitlines()
    text[1] = text[1] + "yes"
    text[2] = text[2] + "no"
    (tmp_path / "ff.csv").write_text("\n".join(text) + "\n", encoding="utf-8")
    marks = results.read_freeform_marks()
    section = "\n".join(results.freeform_section(gold, finished, rows, marks, fake_load))
    assert "not run: FF09" in section and "1 of 2 (50%)" in section and "1 in first drafts, 0 left" in section
    results.write_freeform_review(rows)
    assert results.read_freeform_marks() == marks


class FakeRun:
    def __init__(self, rounds, leads):
        self.rounds = rounds
        self.leads = leads


def test_supervisor_counts_and_recovered_facts():
    run = FakeRun([{"round": 1, "decision": "follow_up", "leads_followed": [1, 2]},
                   {"round": 2, "decision": "finish", "leads_followed": []}], [{"id": 1}, {"id": 2}, {"id": 3}])
    assert results.supervisor_counts(run) == {"follow_ups": 1, "leads": 3, "followed": 2}
    question = {"type": "B", "companies": ["acme"], "periods": ["FY27Q1"]}
    labels = [label("acme", "price", 4495), dict(label("acme", "volume", 7.6), unit="MnT")]
    early = dict(claim("acme", 4495, "Realisation per tonne"), round=1)
    late = dict(claim("acme", 7.6, "Sales volume"), round=2, unit="MnT", precision=1)
    record = {"claims": [early, late], "lead": {}}
    assert results.recovered_labels(question, labels, record) == 1
