import json

from eval import demo_seed, error_breakdown, plots, run_eval, speed_cost


def write_ledger(tmp_path, lane: str, events: list[dict]) -> None:
    text = ""
    for event in events:
        text += json.dumps(event) + "\n"
    (tmp_path / f"runs_{lane}.jsonl").write_text(text, encoding="utf-8")


def event(job: str, outcome: str = "done", action: str = "new", run_id: int | None = 1) -> dict:
    return {"job": job, "action": action, "run_id": run_id, "outcome": outcome, "seconds": 600.0,
            "time": "2026-12-18 10:00:00"}


def test_first_try_jobs(monkeypatch, tmp_path):
    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path)
    write_ledger(tmp_path, "ours_r0", [event("A01"), event("A02", "provider_error"), event("A02", action="resume"),
                                       event("A03", "failed"), event("A08"), event("A04", run_id=None)])
    # A02 took two sittings, A03 failed, A08 ran while the laptop slept, A04 has no run
    assert list(speed_cost.first_try_jobs("ours_r0")) == ["A01"]


def test_percentile_90():
    assert speed_cost.percentile_90([5.0]) == 5.0
    assert speed_cost.percentile_90(list(range(1, 11))) == 9
    assert speed_cost.percentile_90(list(range(1, 12))) == 10


def test_speed_rows_by_size():
    runs = [{"seconds": 600.0, "rate_limited": 120.0, "cost": 10.0, "companies": 1},
            {"seconds": 1200.0, "rate_limited": 0.0, "cost": 20.0, "companies": 1},
            {"seconds": 3000.0, "rate_limited": 4000.0, "cost": 50.0, "companies": 5}]
    lines = speed_cost.speed_rows({"ours": runs})
    assert lines[2] == "| Ours | 1 | 2 | 15.0 | 20.0 | 1.0 | 15.00 |"
    assert lines[3] == "| Ours | 5 | 1 | 50.0 | 50.0 | 66.7 | 50.00 |"
    assert len(lines) == 4


def gold(item: str, value, company: str = "acme", period: str = "FY27Q1", unit: str = "crore") -> dict:
    return {"id": f"F-{item}-{value}", "type": "A", "company": company, "period": period, "item": item,
            "value": value, "derived_value": None, "unit": unit, "effect": "", "alternatives": [], "source": "pdf_only"}


def made_claim(value, metric: str = "Exceptional items", period: str = "FY27Q1", status: str = "verified",
               kind: str = "numeric", unit: str = "crore") -> dict:
    return {"company": "acme", "period": period, "kind": kind, "value": value, "unit": unit, "precision": 0,
            "metric_label": metric, "statement": "", "status": status}


def test_number_causes():
    loss = gold("one_off", 177)
    labels = [loss, gold("one_off", 5)]
    companies = ["acme"]
    assert error_breakdown.number_cause(loss, labels, [], [], companies) == ("missed", "")
    total = made_claim(-182)
    assert error_breakdown.number_cause(loss, labels, [total], [total], companies) == ("total instead of items",
                                                                                        "verified")
    rejected = made_claim(177, status="unconfirmed")
    assert error_breakdown.number_cause(loss, labels, [], [rejected], companies) == ("right value, not accepted",
                                                                                     "unconfirmed")
    other_quarter = made_claim(177, period="FY27Q2")
    assert error_breakdown.number_cause(loss, labels, [other_quarter], [other_quarter], companies)[0] == "wrong period"
    scaled = made_claim(17700)
    assert error_breakdown.number_cause(loss, [loss], [scaled], [scaled], companies)[0] == "unit or scale"
    other = made_claim(40)
    assert error_breakdown.number_cause(loss, labels, [other], [other], companies)[0] == "different value"


def test_signed_total_counts():
    labels = [gold("one_off", 43.23), gold("one_off", -29.98)]
    assert error_breakdown.is_total(13.25, error_breakdown.items_totals(labels[0], labels))
    assert error_breakdown.is_total(-73.21, error_breakdown.items_totals(labels[0], labels))
    assert not error_breakdown.is_total(40.0, error_breakdown.items_totals(labels[0], labels))


def test_label_cause_for_an_empty_run():
    record = {"claims": [], "disputed": [], "lead": {}}
    assert error_breakdown.label_cause(gold("one_off", 5), [], record, [], ["acme"]) == ("no answer for the company",
                                                                                         "")


def test_errors_table_counts():
    rows = [{"system": "ours", "question": "A01", "label": "F1", "company": "acme", "period": "FY27Q1",
             "item": "one_off", "gold": 5, "cause": "missed", "verifier": ""},
            {"system": "ours", "question": "A02", "label": "F2", "company": "acme", "period": "FY27Q1",
             "item": "one_off", "gold": 6, "cause": "missed", "verifier": ""}]
    text = error_breakdown.make_errors(rows)
    assert "| missed | 2 | 0 | 0 | 0 |" in text and "| Ours | A02 | F2 |" in text


def test_scaling_points_skip_missing_sizes():
    questions = {"S1-1": {"id": "S1-1", "set": "scaling", "companies": ["a"]},
                 "S1-5": {"id": "S1-5", "set": "scaling", "companies": ["a", "b", "c", "d", "e"]}}
    collected = {"ours": {"graded": [{"question": "S1-1", "fact": 0.5}, {"question": "S1-5", "fact": 1.0}]},
                 "single": {"graded": [{"question": "S1-1", "fact": 0.25}]}}
    points = plots.scaling_points(collected, questions)
    assert [point["size"] for point in points["ours"]] == [1, 5]
    assert points["single"] == [{"size": 1, "mean": 0.25, "low": 0.25, "high": 0.25}]


def test_layer_counts_cover_every_type():
    counts = plots.layer_counts({"wrong_page": {"total": 2, "citation": 2, "write_claim": 0, "verifier": 0,
                                                "passed": 0, "not_verified_yet": 0}})
    assert counts["wrong_page"]["citation"] == 2 and counts["none"]["passed"] == 0
    assert len(counts) == 7


def test_demo_picks_best_answerable():
    questions = {"A01": {"set": "main", "type": "A", "companies": ["a"], "answerable": True},
                 "A02": {"set": "main", "type": "A", "companies": ["b"], "answerable": True},
                 "B01": {"set": "main", "type": "B", "companies": ["c"], "answerable": False},
                 "B02": {"set": "main", "type": "B", "companies": ["d"], "answerable": True}}
    graded = [{"question": "A01", "answer": 0.0, "fact": 1.0}, {"question": "A02", "answer": 1.0, "fact": 0.5},
              {"question": "B01", "answer": 1.0, "fact": 1.0}, {"question": "B02", "answer": 0.0, "fact": None}]
    assert demo_seed.pick_demo_jobs(graded, questions) == ["A02", "B02"]
