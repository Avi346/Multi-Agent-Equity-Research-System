import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from equity_research import db
from equity_research.db import Claim, Document, Page
from eval import planted

PAGE_ONE = "Statement of results for the quarter\nRevenue from operations 14,687.43 12,500.10\nOther income 50.00"


@pytest.fixture
def planted_db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'planted.db'}")
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    with Session(engine) as session:
        session.add(Document(id=1, company="acme", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="results", path="data/raw/acme/FY27Q2/results.pdf", num_pages=2))
        session.add(Page(document_id=1, page_number=1, text=PAGE_ONE))
        session.add(Page(document_id=1, page_number=2, text="Notes to the results"))
        session.commit()
    return engine


def planted_row(error: str, value: float, page: int = 1, document: str = "data/raw/acme/FY27Q2/results.pdf") -> dict:
    return {"id": f"P-{error}", "error": error, "company": "acme", "period": "FY27Q2", "basis": "consolidated",
            "metric_label": "Revenue from operations", "statement": "Consolidated revenue from operations",
            "value": value, "unit": "crore", "document": document, "page": page,
            "quote": "Revenue from operations 14,687.43 12,500.10"}


def test_layers(planted_db):
    rows = [planted_row("none", 14687.43), planted_row("wrong_page", 14687.43, page=2),
            planted_row("off_by_10_percent", 16156.17), planted_row("wrong_year", 14687.43, document="missing.pdf")]
    run_id, results = planted.check_company("acme", rows, save=True)
    layers = {}
    for result in results:
        layers[result["error"]] = result["layer"]
    assert layers == {"none": "passed", "wrong_page": "citation", "off_by_10_percent": "write_claim",
                      "wrong_year": "citation"}
    with Session(planted_db) as session:
        saved = session.get(Claim, results[0]["claim_id"])
        assert saved.run_id == run_id and saved.status == "pending"
    assert results[1]["claim_id"] is None


def test_checks_only_mode_saves_nothing(planted_db):
    _, results = planted.check_company("acme", [planted_row("none", 14687.43)], save=False)
    assert results[0]["layer"] == "passed" and results[0]["claim_id"] is None


def fake_verify(status_by_value: dict, error: str = ""):
    def verify(company, run_id):
        with Session(db.engine) as session:
            for claim in session.exec(select(Claim).where(Claim.run_id == run_id)).all():
                if claim.value in status_by_value:
                    claim.status = status_by_value[claim.value]
                    session.add(claim)
            session.commit()
        return {"error": error}
    return verify


def test_verifier_rows_need_every_claim_answered(planted_db, monkeypatch):
    rows = [planted_row("none", 14687.43), planted_row("wrong_basis", 12500.10)]
    rows[1]["id"] = "P-two"
    rows[1]["quote"] = "Revenue from operations 14,687.43 12,500.10"
    _, results = planted.check_company("acme", rows, save=True)
    monkeypatch.setattr(planted.verifier, "verify_company", fake_verify({14687.43: "verified", 12500.1: "disagreed"}))
    found = planted.verifier_rows("acme", results)
    assert [row["status"] for row in found] == ["verified", "disagreed"]

    _, results = planted.check_company("acme", rows, save=True)
    monkeypatch.setattr(planted.verifier, "verify_company", fake_verify({14687.43: "verified"}))
    assert planted.verifier_rows("acme", results) is None

    _, results = planted.check_company("acme", rows, save=True)
    monkeypatch.setattr(planted.verifier, "verify_company",
                        fake_verify({14687.43: "verified", 12500.1: "unconfirmed"}, error="BadRequestError: 400"))
    assert planted.verifier_rows("acme", results) is None


def check_row(row_id: str, error: str, layer: str) -> dict:
    return {"id": row_id, "error": error, "layer": layer}


def test_summary_and_rates():
    checks = [check_row("1", "wrong_year", "passed"), check_row("2", "wrong_year", "passed"),
              check_row("3", "wrong_year", "citation"), check_row("4", "unit_scale", "passed"),
              check_row("5", "none", "passed"), check_row("6", "none", "passed"),
              check_row("7", "wrong_page", "citation"), check_row("8", "off_by_10_percent", "passed")]
    found = [{"id": "1", "status": "disagreed"}, {"id": "2", "status": "verified"},
             {"id": "5", "status": "verified"}, {"id": "6", "status": "unconfirmed"}, {"id": "8", "status": "verified"}]
    summary = planted.planted_summary(checks, found)
    assert summary["wrong_year"] == {"total": 3, "citation": 1, "write_claim": 0, "verifier": 1, "passed": 1,
                                     "not_verified_yet": 0}
    assert summary["unit_scale"]["not_verified_yet"] == 1
    result = planted.rates(summary)
    # off: 1 of 4 stopped by code; on: 2 of the 3 with a final answer
    assert result["catch_off"] == 0.25
    assert result["catch_on"] == 2 / 3
    assert result["wrongly_rejected_off"] == 0.0
    assert result["wrongly_rejected_on"] == 0.5
    assert planted.code_layer_problems(summary) == ["off_by_10_percent: 1 of 1 got past write_claim"]


def test_rates_with_nothing_graded():
    result = planted.rates({})
    assert result["catch_on"] is None and result["wrongly_rejected_on"] is None


def test_real_summary_counts_catches_and_retries():
    rows = [{"claim_id": 1, "replaces": None, "status": "replaced", "right": False},
            {"claim_id": 2, "replaces": 1, "status": "verified", "right": True},
            {"claim_id": 3, "replaces": None, "status": "replaced", "right": True},
            {"claim_id": 4, "replaces": 3, "status": "verified", "right": False},
            {"claim_id": 5, "replaces": None, "status": "verified", "right": False},
            {"claim_id": 6, "replaces": None, "status": "disputed", "right": True}]
    assert planted.real_summary(rows) == {"wrong": 3, "wrong_caught": 1, "right": 3, "right_rejected": 2,
                                          "fixed": 1, "broke": 1, "retried_same": 0}


def test_xbrl_item_of_skips_other_figures():
    assert planted.xbrl_item_of("Exceptional items") == "exceptional_items"
    assert planted.xbrl_item_of("exceptional_items") == "exceptional_items"
    assert planted.xbrl_item_of("Net profit for the period") == "net_profit"
    assert planted.xbrl_item_of("Revenue from operations") == "revenue"
    assert planted.xbrl_item_of("Revenue from operations growth YoY") is None
    assert planted.xbrl_item_of("Net profit attributable to owners") is None
    assert planted.xbrl_item_of("Exceptional Items Loss / (Gain) - Others") is None
    assert planted.xbrl_item_of("Profit before exceptional items") is None
    assert planted.xbrl_item_of("Census beds") is None
    assert planted.xbrl_item_of("Exceptional item: profit on sale of assets") is None
    assert planted.xbrl_item_of("Adjusted profit after tax") is None
    assert planted.xbrl_item_of("vecv_dividend_in_other_income") is None
    assert planted.xbrl_item_of("Consolidated revenue from operations (Rs crore)") == "revenue"
    assert planted.xbrl_item_of("Total other income") == "other_income"


def test_xbrl_fact_needs_same_basis_and_period():
    facts = [{"item": "revenue", "company": "acme", "period": "FY27Q1", "basis": "consolidated", "value": 100.0},
             {"item": "revenue", "company": "acme", "period": "FY27Q1", "basis": "standalone", "value": 80.0}]
    claim = {"company": "acme", "period": "FY27Q1", "basis": "standalone", "metric_label": "Revenue from operations"}
    assert planted.xbrl_fact_for(claim, facts) == facts[1]
    claim["basis"] = None
    assert planted.xbrl_fact_for(claim, facts) is None
    claim["basis"] = "consolidated"
    claim["period"] = "FY27Q2"
    assert planted.xbrl_fact_for(claim, facts) is None


def test_real_claim_rows_compare_with_xbrl(planted_db):
    with Session(planted_db) as session:
        for value, basis, source in [(-10.9, "consolidated", "pdf"), (-12.0, "consolidated", "pdf"),
                                     (-10.9, "consolidated", "computed"), (-10.9, None, "pdf")]:
            session.add(Claim(run_id=1, company="acme", period="FY27Q1", kind="numeric", statement="s",
                              metric_label="Exceptional items", value=value, unit="crore", precision=1,
                              basis=basis, source=source, status="verified"))
        session.commit()
    facts = [{"item": "exceptional_items", "company": "acme", "period": "FY27Q1", "basis": "consolidated",
              "value": -10.9, "unit": "crore"}]
    rows = planted.real_claim_rows(1, facts)
    assert [row["right"] for row in rows] == [True, False]


def test_review_marks_round_trip(monkeypatch, tmp_path):
    monkeypatch.setattr(planted, "REVIEW_PATH", tmp_path / "review.csv")
    rows = [{"claim_id": 1, "right": False, "company": "acme"}, {"claim_id": 2, "right": False, "company": "acme"},
            {"claim_id": 3, "right": True, "company": "acme"}]
    planted.write_review(rows)
    text = (tmp_path / "review.csv").read_text(encoding="utf-8")
    text = text.splitlines()
    assert len(text) == 3
    # the author marks claim 1 as not an error and claim 2 as an error
    lines = [text[0], text[1] + "no", text[2] + "yes"]
    (tmp_path / "review.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    marks = planted.read_review_marks()
    assert marks == {1: "no", 2: "yes"}
    reviewed = planted.apply_review(rows, marks)
    assert [row["right"] for row in reviewed] == [True, False, True]
    assert rows[0]["right"] is False
    # writing again from the automatic result keeps both rows and both marks
    planted.write_review(rows)
    assert planted.read_review_marks() == {1: "no", 2: "yes"}


def test_grouped_pass_sends_four_claims_per_run_and_resumes(planted_db, monkeypatch, tmp_path):
    rows = []
    checks = []
    for number in range(6):
        row = planted_row("none", 14687.43)
        row["id"] = f"P-{number}"
        rows.append(row)
        checks.append({"id": row["id"], "error": "none", "company": "acme", "layer": "passed"})
    stopped = planted_row("wrong_page", 14687.43, page=2)
    rows.append(stopped)
    checks.append({"id": stopped["id"], "error": "wrong_page", "company": "acme", "layer": "citation"})
    monkeypatch.setattr(planted, "planted_by_company", lambda: {"acme": rows})
    monkeypatch.setattr(planted, "CHECKS_PATH", tmp_path / "checks.jsonl")
    monkeypatch.setattr(planted, "GROUPED_PATH", tmp_path / "grouped.jsonl")
    planted.append_rows(planted.CHECKS_PATH, checks)

    sizes = []

    def verify(company, run_id):
        with Session(db.engine) as session:
            claims = session.exec(select(Claim).where(Claim.run_id == run_id)).all()
            sizes.append(len(claims))
            for claim in claims:
                claim.status = "verified"
                session.add(claim)
            session.commit()
        return {"error": ""}

    monkeypatch.setattr(planted.verifier, "verify_company", fake_verify({}, error="APITimeoutError"))
    assert planted.run_grouped_pass(planted.GROUPED_PATH, planted.CHECKS_PATH) == 2
    assert not planted.GROUPED_PATH.exists()

    monkeypatch.setattr(planted.verifier, "verify_company", verify)
    assert planted.run_grouped_pass(planted.GROUPED_PATH, planted.CHECKS_PATH) == 0
    assert sorted(sizes) == [2, 4]
    found = planted.run_eval.read_jsonl(planted.GROUPED_PATH)
    assert [row["group"] for row in found] == ["acme-0"] * 4 + ["acme-1"] * 2
    assert planted.run_grouped_pass(planted.GROUPED_PATH, planted.CHECKS_PATH) == 0
    assert sorted(sizes) == [2, 4]
