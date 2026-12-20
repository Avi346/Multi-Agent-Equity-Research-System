import json

import httpx
import openai
import pytest

from equity_research import config, db
from equity_research.db import Run
from eval import run_eval


@pytest.fixture
def lane_dir(toolbox, tmp_path, monkeypatch):
    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(config, "MAX_RETRIES", config.MAX_RETRIES)
    monkeypatch.setattr(run_eval, "WAIT_SECONDS", 0)
    monkeypatch.setattr(run_eval.time, "sleep", no_sleep)
    return tmp_path


def no_sleep(seconds):
    return None


def make_run(status: str = "done", report: str = "", incomplete: list | None = None, lead: dict | None = None,
             config_values: dict | None = None) -> int:
    if incomplete is None:
        incomplete = []
    if config_values is None:
        config_values = {"question_type": "A"}
    with db.get_session() as session:
        run = Run(question="q", status=status, report=report, incomplete=incomplete, lead=lead, config=config_values)
        session.add(run)
        session.commit()
        return run.id


def test_lanes_hold_the_preregistered_jobs():
    counts = {}
    for lane in run_eval.LANES:
        counts[lane] = len(run_eval.load_jobs(lane))
    assert counts == {"ours_r0": 28, "ours_r1": 28, "single_r0": 28, "single_r1": 28, "rag": 16, "full": 16,
                      "closed": 16, "freeform": 10, "router": 10}
    company_runs = 0
    for job in run_eval.load_jobs("ours_r0"):
        company_runs += len(job["companies"])
        assert job["type"] in ["A", "B"] and job["periods"]
    # 52 company-investigations per repeat, so about 210 for two systems and two repeats
    assert company_runs == 52
    for job in run_eval.load_jobs("freeform"):
        assert job["type"] is None and job["companies"]


def test_provider_errors_are_recognised_and_bugs_are_not():
    assert run_eval.is_provider_error("Stopped: InternalServerError: Error code: 503")
    assert run_eval.is_provider_error("APITimeoutError: Request timed out.")
    assert run_eval.is_provider_error("OperationalError: (sqlite3.OperationalError) database is locked")
    assert not run_eval.is_provider_error("Stopped: BadRequestError: Error code: 400")
    assert not run_eval.is_provider_error("Stopped: ValueError: the plan named no company")
    assert not run_eval.is_provider_error(None)


def test_each_kind_of_provider_failure_gets_its_own_next_step(toolbox):
    stopped = make_run("failed", "Stopped: InternalServerError: Error code: 503")
    company = make_run("partial", incomplete=[{"company": "hero", "round": 1, "stage": "verifier",
                                               "error": "APITimeoutError: Request timed out."}])
    lead_only = make_run("done", lead={"error": "InternalServerError: Error code: 503"})
    bug = make_run("failed", "Stopped: KeyError: 'value'")
    clean = make_run("done", lead={"error": ""})

    assert run_eval.classify("ours", stopped)[:2] == ("provider_error", "resume")
    assert run_eval.classify("rag", stopped)[:2] == ("provider_error", "new")
    assert run_eval.classify("ours", company)[:2] == ("provider_error", "new")
    assert run_eval.classify("single_agent", lead_only)[:2] == ("provider_error", "lead")
    assert run_eval.classify("ours", bug)[:2] == ("failed", None)
    assert run_eval.classify("ours", clean) == ("done", None, "")


def test_a_lane_retries_provider_errors_and_skips_finished_jobs_when_restarted(lane_dir, monkeypatch):
    monkeypatch.setattr(run_eval, "load_jobs", two_jobs)
    started = []
    resumed = []

    def fake_start(system, job):
        started.append(job["id"])
        if job["id"] == "A01" and started.count("A01") == 1:
            return make_run("failed", "Stopped: InternalServerError: Error code: 503")
        return make_run("done")

    def fake_resume(run_id):
        resumed.append(run_id)
        with db.get_session() as session:
            run = session.get(Run, run_id)
            run.status = "done"
            session.add(run)
            session.commit()
    monkeypatch.setattr(run_eval, "start_new", fake_start)
    monkeypatch.setattr(run_eval, "resume", fake_resume)

    run_eval.run_lane("ours_r0")
    run_eval.run_lane("ours_r0")

    events = run_eval.read_jsonl(run_eval.ledger_path("ours_r0"))
    outcomes = []
    for event in events:
        outcomes.append((event["job"], event["action"], event["outcome"]))
    # A01 stopped on a busy provider, went on from its checkpoint once its wait was over, before B01
    assert outcomes == [("A01", "new", "provider_error"), ("A01", "resume", "done"), ("B01", "new", "done")]
    assert started == ["A01", "B01"] and len(resumed) == 1
    assert config.CACHE_DIR == config.ROOT_DIR / "cache" / "eval" / "ours_r0"
    assert config.MAX_RETRIES == run_eval.PATIENT_RETRIES


def two_jobs(lane):
    return [{"id": "A01", "question": "q", "companies": ["hero"], "periods": ["FY27Q2"], "type": "A",
             "picked_companies": [], "picked_periods": []},
            {"id": "B01", "question": "q", "companies": ["hero"], "periods": ["FY27Q2"], "type": "B",
             "picked_companies": [], "picked_periods": []}]


def test_a_bug_counts_as_it_is_and_a_busy_provider_is_left_for_the_next_sitting(lane_dir, monkeypatch):
    monkeypatch.setattr(run_eval, "load_jobs", two_jobs)
    calls = []

    def fake_start(system, job):
        calls.append(job["id"])
        if job["id"] == "A01":
            raise KeyError("value")
        raise openai.APIConnectionError(request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(run_eval, "start_new", fake_start)

    run_eval.run_lane("rag")

    states = {}
    events = run_eval.read_jsonl(run_eval.ledger_path("rag"))
    for job_id in ["A01", "B01"]:
        states[job_id] = run_eval.job_state(events, job_id)["outcome"]
    assert states == {"A01": "failed", "B01": "provider_error"}
    assert calls.count("A01") == 1 and calls.count("B01") == run_eval.MAX_ATTEMPTS
    assert "B01" in json.dumps(events) and "waiting to retry" in run_eval.lane_summary("rag")


def test_only_the_lead_is_run_again_when_only_the_lead_failed(lane_dir, monkeypatch):
    monkeypatch.setattr(run_eval, "load_jobs", two_jobs)
    run_ids = []
    leads = []

    def fake_start(system, job):
        run_ids.append(make_run("done", lead={"error": "APITimeoutError: Request timed out."}))
        return run_ids[-1]

    def fake_lead(run_id, question_type):
        leads.append((run_id, question_type))
        return {"error": ""}
    monkeypatch.setattr(run_eval, "start_new", fake_start)
    monkeypatch.setattr(run_eval.lead, "run_lead", fake_lead)
    monkeypatch.setattr(run_eval.report, "make_report", no_sleep)

    run_eval.run_lane("single_r0")

    # the first try is the fresh start; the fake lead does not save, so the lead is asked again
    # on every later try, and never is the whole run started again
    assert len(run_ids) == 2 and leads[0] == (run_ids[0], "A")
    assert len(leads) == 2 * (run_eval.MAX_ATTEMPTS - 1)


def test_a_chain_goes_on_until_no_job_is_left_and_survives_a_crashed_lane(lane_dir, monkeypatch):
    monkeypatch.setattr(run_eval, "load_jobs", two_jobs)
    ran = []

    def fake_lane(lane):
        ran.append(lane)
        if len(ran) == 1:
            raise RuntimeError("database is locked")
        # each lane finishes one more job per pass, so the chain needs a few passes
        events = run_eval.read_jsonl(run_eval.ledger_path(lane))
        for job in two_jobs(lane):
            if run_eval.job_state(events, job["id"])["outcome"] == "new":
                with run_eval.ledger_path(lane).open("a", encoding="utf-8") as ledger:
                    ledger.write(json.dumps({"job": job["id"], "outcome": "done", "next": None, "run_id": 1,
                                             "seconds": 1.0}) + "\n")
                break
        return []
    monkeypatch.setattr(run_eval, "run_lane", fake_lane)
    run_eval.RESULTS_DIR.mkdir()

    run_eval.run_chain(["rag", "closed"])

    assert ran == ["rag", "closed", "rag", "closed", "rag", "closed"]
    assert run_eval.unfinished_jobs("rag") == 0 and run_eval.unfinished_jobs("closed") == 0
