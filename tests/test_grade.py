from eval import grade


def make_label(item: str, value, unit: str, **extra) -> dict:
    label = {"type": "B", "company": "acme", "period": "FY27Q1", "item": item, "value": value,
             "derived_value": None, "unit": unit, "effect": "", "alternatives": [], "source": "pdf_only"}
    label.update(extra)
    return label


def make_claim(value, unit: str | None, precision: int | None = None, **extra) -> dict:
    claim = {"company": "acme", "period": "FY27Q1", "kind": "numeric", "value": value, "unit": unit,
             "precision": precision, "metric_label": "", "statement": ""}
    claim.update(extra)
    return claim


def test_numbers_match_across_scales():
    assert grade.numbers_match(3.896, "million tonnes", 3, 38.96, "Lac Tonnes", False)
    assert grade.numbers_match(7.6, "million tonnes", 1, 7.6, "MnT", False)
    assert grade.numbers_match(7.6, "MT", 1, 7.6, "MnT", False)
    assert grade.numbers_match(76.0, "lakh MT", 1, 7.6, "MT", False)
    assert not grade.numbers_match(7.6, "lakh MT", 1, 7.6, "MT", False)
    assert grade.numbers_match(7.6, "million tonnes per annum", 1, 7.6, "MnT", False)
    assert grade.numbers_match(1868.0, "Nos. in '000", 0, 18.68, "lakh units", False)
    assert grade.numbers_match(4495, "Rs per tonne", 0, 4495, "Rs./MT", False)
    assert grade.numbers_match(4843, "Rs./MT of Cement", 0, 4843, "Rs./MT", False)
    assert grade.numbers_match(6632.4, "INR Crs", 1, 6632.42, "crore", True)


def test_numbers_match_uses_less_precise_figure():
    # 69 printed as a whole number covers 68.7 (half a unit is 0.5)
    assert grade.numbers_match(69, "%", 0, 68.7, "%", False)
    assert not grade.numbers_match(69.3, "%", 1, 68.7, "%", False)
    # the edge itself: 4495.5 is half a unit from 4495
    assert grade.numbers_match(4495.5, "Rs/T", 1, 4495, "Rs/T", False)
    assert not grade.numbers_match(4495.6, "Rs/T", 1, 4495, "Rs/T", False)


def test_numbers_match_ignores_unit_words_but_not_a_percentage():
    assert not grade.numbers_match(72, "beds", 0, 72, "%", False)
    assert grade.numbers_match(332940, "vehicles", 0, 332940, "units", False)
    assert grade.numbers_match(1063, "census beds", 0, 1063, "beds", False)
    assert grade.numbers_match(59.6, "percent", 1, 59.6, "%", False)
    assert not grade.numbers_match(16.91, "units", 2, 16.91, "lakh units", False)


def test_number_label_uses_alternatives_and_derived_value():
    label = make_label("occupancy", 68.7, "%", alternatives=[{"value": 69}])
    assert grade.grade_label(label, [make_claim(69.0, "%", 0)], {})
    derived = make_label("volume", None, "units", derived_value=313811)
    assert grade.grade_label(derived, [make_claim(313811, "units", 0)], {})


def test_number_label_needs_same_company_and_period():
    label = make_label("price", 4495, "Rs/T")
    assert not grade.grade_label(label, [make_claim(4495, "Rs/T", 0, company="other")], {})
    assert not grade.grade_label(label, [make_claim(4495, "Rs/T", 0, period="FY27Q2")], {})
    assert not grade.grade_label(label, [], {})


def test_one_off_sign_is_ignored():
    label = make_label("one_off", 177, "Rs. Crore", type="A", effect="loss")
    assert grade.grade_label(label, [make_claim(-177, "crore", 0)], {})


def test_not_disclosed_label():
    label = make_label("beds", None, "beds")
    refusal = make_claim(None, None, kind="not_disclosed", metric_label="census beds")
    assert grade.grade_label(label, [refusal], {})
    # a refusal about another item does not count
    other = make_claim(None, None, kind="not_disclosed", metric_label="occupancy")
    assert not grade.grade_label(label, [other], {})
    # occupied or operational beds, or a price per bed, are other figures than census beds
    for metric in ["occupied beds", "operational beds", "revenue per occupied bed", "ARPOB per bed"]:
        near = make_claim(None, None, kind="not_disclosed", metric_label=metric)
        assert not grade.grade_label(label, [near], {}), metric
    # saying "not disclosed" but still using a number for it is wrong
    lead = {"figures": [{"company": "acme", "period": "FY27Q1", "input": "beds"}]}
    assert not grade.grade_label(label, [refusal], lead)


def test_none_label():
    label = make_label("none", None, "crore", type="A")
    answered = {"results": [{"company": "acme", "pairs": []}]}
    assert grade.grade_label(label, [], dict(answered, one_offs=[]))
    lead = dict(answered, one_offs=[{"company": "acme", "period": "FY27Q1", "value": 5}])
    assert not grade.grade_label(label, [], lead)
    # no answer for the company at all is not "reports no one-off"
    assert not grade.grade_label(label, [], {"one_offs": []})
    assert not grade.grade_label(label, [], {})


def test_fact_accuracy_skips_unanswerable_companies():
    question = {"type": "B", "periods": ["FY27Q1"]}
    expected = {"results": [{"company": "acme", "pairs": [{"problems": []}]},
                            {"company": "beta", "pairs": [{"problems": ["no figure for price"]}]}]}
    labels = [make_label("price", 4495, "Rs/T"), make_label("volume", 7.6, "MnT"),
              make_label("price", 5000, "Rs/T", company="beta")]
    shares = grade.fact_accuracy(question, expected, labels, [make_claim(4495, "Rs/T", 0)], {})
    assert shares == {"acme": 0.5}


def test_none_label_allows_exceptional_items_line():
    label = make_label("none", None, "crore", type="A")
    claims = [{"id": 7, "metric_label": "Exceptional items"}, {"id": 8, "metric_label": "Labour code provision"}]
    answered = [{"company": "acme", "pairs": []}]
    line_only = {"results": answered, "one_offs": [{"company": "acme", "period": "FY27Q1", "claim": 7, "value": -0.02}]}
    assert grade.grade_label(label, claims, line_only)
    other = {"results": answered, "one_offs": [{"company": "acme", "period": "FY27Q1", "claim": 8, "value": 5}]}
    assert not grade.grade_label(label, claims, other)


def a_expected(change: float) -> dict:
    return {"company": "acme", "pairs": [{"from": "FY27Q1", "to": "FY27Q2", "one_off_change": change}]}


def a_lead(change) -> dict:
    return {"results": [{"company": "acme", "pairs": [{"from": "FY27Q1", "to": "FY27Q2", "one_off_change": change}]}]}


def test_type_a_tolerance_is_five_percent_or_one_crore():
    question = {"type": "A"}
    big = {"results": [a_expected(100.0)]}
    assert grade.answer_accuracy(question, big, a_lead(105.0)) == {"acme": True}
    assert grade.answer_accuracy(question, big, a_lead(105.1)) == {"acme": False}
    small = {"results": [a_expected(0.0)]}
    assert grade.answer_accuracy(question, small, a_lead(1.0)) == {"acme": True}
    assert grade.answer_accuracy(question, small, a_lead(-1.1)) == {"acme": False}
    assert grade.answer_accuracy(question, small, a_lead(float("nan"))) == {"acme": False}
    assert grade.answer_accuracy(question, small, {"results": []}) == {"acme": False}


def b_pair(share, volume_pct=None, price_pct=None, revenue_pct=10.0) -> dict:
    return {"from": "FY27Q1", "to": "FY27Q2", "revenue_change_pct": revenue_pct, "volume_share": share,
            "volume_change_pct": volume_pct, "price_change_pct": price_pct, "problems": []}


def b_grade(expected_pair: dict, pair: dict) -> bool:
    expected = {"results": [{"company": "acme", "pairs": [expected_pair], "problems": []}]}
    lead = {"results": [{"company": "acme", "pairs": [pair], "problems": []}]}
    return grade.answer_accuracy({"type": "B"}, expected, lead)["acme"]


def test_type_b_needs_driver_and_share():
    assert b_grade(b_pair(70.0), b_pair(79.0))
    assert not b_grade(b_pair(70.0), b_pair(80.5))
    # within 10 points but across the 60% line, so the driver differs
    assert not b_grade(b_pair(62.0), b_pair(58.0))
    assert b_grade(b_pair(50.0), b_pair(40.0))
    assert not b_grade(b_pair(50.0), b_pair(None))


def test_type_b_small_revenue_change_grades_percent_changes():
    expected = b_pair(1591.8, -7.65, 7.74, revenue_pct=0.17)
    assert b_grade(expected, b_pair(900.0, -7.0, 7.0))
    assert not b_grade(expected, b_pair(1591.8, -5.0, 7.74))
    assert not b_grade(expected, b_pair(1591.8, None, 7.74))


def test_unanswerable_company_needs_refusal_naming_the_gap():
    expected = {"results": [{"company": "acme", "problems": [], "pairs": [
        {"from": "FY27Q1", "to": "FY27Q2", "revenue_change_pct": 8.0,
         "problems": ["no figure for beds in FY27Q1 (not disclosed or not found)"]}]}]}
    question = {"type": "B"}
    refusal = {"results": [{"company": "acme", "problems": [], "pairs": [
        {"from": "FY27Q1", "to": "FY27Q2", "volume_share": None, "problems": ["no figure for beds in FY27Q1"]}]}]}
    assert grade.answer_accuracy(question, expected, refusal) == {"acme": True}
    wrong_gap = {"results": [{"company": "acme", "problems": [], "pairs": [
        {"from": "FY27Q1", "to": "FY27Q2", "volume_share": None, "problems": ["no figure for occupied_beds"]}]}]}
    assert grade.answer_accuracy(question, expected, wrong_gap) == {"acme": False}
    number = {"results": [{"company": "acme", "problems": [], "pairs": [
        {"from": "FY27Q1", "to": "FY27Q2", "volume_share": 55.0, "problems": ["no figure for beds"]}]}]}
    assert grade.answer_accuracy(question, expected, number) == {"acme": False}


def test_each_company_graded_separately():
    expected = {"results": [a_expected(10.0), dict(a_expected(20.0), company="beta")]}
    lead = a_lead(10.0)
    assert grade.answer_accuracy({"type": "A"}, expected, lead) == {"acme": True, "beta": False}


def test_gold_answers_grade_as_right():
    # a run whose results equal the gold's must score full marks on every question
    questions = {}
    for question in grade.load_jsonl("questions.jsonl"):
        questions[question["id"]] = question
    for expected in grade.load_jsonl("expected.jsonl"):
        right = grade.answer_accuracy(questions[expected["id"]], expected, {"results": expected["results"]})
        for company, ok in right.items():
            assert ok, (expected["id"], company)


def test_perfect_claims_from_gold_score_full_fact_accuracy():
    labels = grade.load_jsonl("pdf_facts.jsonl")
    claims = []
    for label in labels:
        kind = grade.label_kind(label)
        if kind == "number":
            value = grade.label_values(label)[0]
            claims.append(make_claim(value, label["unit"], grade.decimals(value), company=label["company"],
                                     period=label["period"]))
        if kind == "not_disclosed":
            claims.append(make_claim(None, None, kind="not_disclosed", metric_label=label["item"].replace("_", " "),
                                     company=label["company"], period=label["period"]))
    questions = {}
    for question in grade.load_jsonl("questions.jsonl"):
        questions[question["id"]] = question
    for expected in grade.load_jsonl("expected.jsonl"):
        shares = grade.fact_accuracy(questions[expected["id"]], expected, labels, claims,
                                     {"results": expected["results"]})
        for company, share in shares.items():
            assert share == 1.0, (expected["id"], company)


def test_disputed_only_answer_leaves_label_out():
    question = {"type": "B", "periods": ["FY27Q1"]}
    expected = {"results": [{"company": "acme", "pairs": [{"problems": []}]}]}
    labels = [make_label("price", 4495, "Rs/T"), make_label("volume", 7.6, "MnT")]
    disputed = (make_claim(4495, "Rs/T", 0),)
    # the disputed price is left out, so only the missing volume is graded
    assert grade.fact_accuracy(question, expected, labels, [], {}, disputed) == {"acme": 0.0}
    # a usable claim still wins over a disputed one
    shares = grade.fact_accuracy(question, expected, labels, [make_claim(4495, "Rs/T", 0)], {}, disputed)
    assert shares == {"acme": 0.5}
    # every label disputed: the company has nothing to grade
    only_price = [labels[0]]
    assert grade.fact_accuracy(question, expected, only_price, [], {}, disputed) == {}


def test_load_run_splits_usable_and_disputed(monkeypatch, tmp_path):
    from sqlmodel import Session, SQLModel, create_engine

    from equity_research import db
    from equity_research.db import Claim, Run

    engine = create_engine(f"sqlite:///{tmp_path / 'grade.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    with Session(engine) as session:
        session.add(Run(id=1, question="q", lead={"results": []}))
        session.add(Run(id=2, question="q", config={"verify": False}))
        for run_id in [1, 2]:
            for status in ["verified", "pending", "disputed", "disagreed", "replaced"]:
                session.add(Claim(run_id=run_id, company="acme", kind="numeric", statement=status, status=status))
        session.commit()
    on = grade.load_run(1)
    assert [claim["status"] for claim in on["claims"]] == ["verified"]
    assert [claim["status"] for claim in on["disputed"]] == ["disputed"]
    assert on["lead"] == {"results": []}
    assert "id" in on["claims"][0]
    off = grade.load_run(2)
    assert [claim["status"] for claim in off["claims"]] == ["verified", "pending"]


def test_finished_jobs_reads_last_event(monkeypatch, tmp_path):
    import json

    from eval import run_eval

    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path)
    events = [
        {"job": "A01", "run_id": 1, "outcome": "provider_error", "next": "resume", "time": "2026-12-18 10:00:00"},
        {"job": "A01", "run_id": 1, "outcome": "done", "next": None, "time": "2026-12-18 11:00:00"},
        {"job": "A02", "run_id": 2, "outcome": "failed", "next": None, "time": "2026-12-18 12:00:00"},
        {"job": "A03", "run_id": 3, "outcome": "provider_error", "next": "new", "time": "2026-12-18 13:00:00"},
    ]
    text = ""
    for event in events:
        text += json.dumps(event) + "\n"
    (tmp_path / "runs_ours_r0.jsonl").write_text(text, encoding="utf-8")
    finished = grade.finished_jobs("ours_r0")
    assert finished == {"A01": {"run_id": 1, "outcome": "done", "time": "2026-12-18 11:00:00"},
                        "A02": {"run_id": 2, "outcome": "failed", "time": "2026-12-18 12:00:00"}}


def test_question_score_is_mean_over_companies():
    assert grade.question_score({"acme": True, "beta": False}) == 0.5
    assert grade.question_score({"acme": 0.5, "beta": 1.0}) == 0.75
    assert grade.question_score({}) is None


def test_bootstrap_same_scores_give_exact_interval():
    summary = grade.cluster_bootstrap({"A01": [0.5, 0.5], "A02": [0.5], "B01": [1.0, 0.0]}, resamples=500)
    assert summary == {"questions": 3, "mean": 0.5, "low": 0.5, "high": 0.5}


def test_bootstrap_is_repeatable_and_brackets_mean():
    scores = {"A01": [1.0, 1.0], "A02": [0.0], "A03": [1.0, 0.0], "A04": [1.0]}
    first = grade.cluster_bootstrap(scores, resamples=2000)
    assert first == grade.cluster_bootstrap(scores, resamples=2000)
    assert first["mean"] == 0.625
    assert 0.0 <= first["low"] < first["mean"] < first["high"] <= 1.0
    assert grade.cluster_bootstrap({}) == {"questions": 0, "mean": None, "low": None, "high": None}


def test_paired_difference_uses_shared_questions_only():
    ours = {"A01": [1.0], "A02": [1.0], "A03": [1.0]}
    single = {"A01": [0.0], "A02": [0.0, 1.0], "A09": [0.0]}
    summary = grade.paired_difference(ours, single, resamples=2000)
    assert summary["questions"] == 2
    assert summary["mean"] == 0.75
    assert 0.5 <= summary["low"] <= summary["high"] <= 1.0


def test_item_of_picks_one_item():
    assert grade.item_of("Cement realisation per tonne") == "price"
    assert grade.item_of("Cement sales volume (million tonnes)") == "volume"
    assert grade.item_of("Revenue per occupied bed") == "price"
    assert grade.item_of("Occupied beds") == "occupied_beds"
    assert grade.item_of("Census beds") == "beds"
    assert grade.item_of("Exceptional items") == "one_off"
    assert grade.item_of("No. of vehicles sold") == "volume"
    assert grade.item_of("Total sales (in numbers)") == "volume"
    assert grade.item_of("Average selling price of vehicles sold") == "price"
    assert grade.item_of("Net profit") is None
    # a price refusal is not a volume refusal
    label = make_label("volume", None, "t")
    refusal = make_claim(None, None, kind="not_disclosed", metric_label="realisation per tonne")
    assert not grade.grade_label(label, [refusal], {})
