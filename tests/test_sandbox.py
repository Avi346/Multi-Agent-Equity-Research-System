import shutil
import subprocess

import pytest
from sqlmodel import select

from equity_research import db, sandbox
from equity_research.db import Claim
from equity_research.tools import run_tool


def docker_running() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], check=False, capture_output=True).returncode == 0


needs_docker = pytest.mark.skipif(not docker_running(), reason="docker is not running")


@pytest.fixture(scope="module")
def image():
    sandbox.build_image()


@needs_docker
def test_a_script_that_sums_segment_revenues_works(image):
    code = "import pandas as pd\nresult = float(pd.Series(inputs).sum())\nprint('segments', len(inputs))"
    outcome = sandbox.run_python(code, {"cement": 9000.5, "rmc": 1200.25, "other": 99.25})
    assert outcome["ok"]
    assert outcome["result"] == 10300.0
    assert "segments 3" in outcome["stdout"]


@needs_docker
def test_network_access_fails(image):
    code = "import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=3)\nresult = 1"
    outcome = sandbox.run_python(code, {})
    assert not outcome["ok"]
    assert "Network is unreachable" in outcome["error"]


@needs_docker
def test_using_too_much_memory_gets_the_script_killed(image):
    outcome = sandbox.run_python("data = bytearray(600 * 1024 * 1024)\nresult = 1", {})
    assert outcome["error"].startswith("killed")


@needs_docker
def test_an_infinite_loop_times_out(image, monkeypatch):
    monkeypatch.setattr(sandbox, "TIMEOUT_SECONDS", 5)
    outcome = sandbox.run_python("while True:\n    pass", {})
    assert outcome["error"] == "timed out after 5 s"


@needs_docker
def test_the_script_cannot_see_the_repo_or_write_files(image):
    reads = sandbox.run_python("import os\nresult = len(os.listdir('/'))\nprint(os.listdir('.'))", {})
    assert reads["ok"]
    assert ".env" not in reads["stdout"] and "equity_research" not in reads["stdout"]
    writes = sandbox.run_python("open('notes.txt', 'w').write('x')\nresult = 1", {})
    assert "Read-only file system" in writes["error"]


def test_inputs_must_be_saved_claims_or_checked_xbrl(toolbox, monkeypatch):
    def fake_sandbox(code, inputs):
        return {"ok": True, "stdout": "", "result": inputs["revenue"] / 2, "error": ""}
    monkeypatch.setattr(sandbox, "run_python", fake_sandbox)
    args = {"code": "result = inputs['revenue'] / 2", "statement": "half of revenue",
            "metric_label": "half revenue", "period": "FY27Q2", "unit": "crore"}

    made_up = run_tool(toolbox, "run_python", args | {"inputs": {"revenue": "14687.43"}})
    assert made_up.startswith("Not run")
    missing = run_tool(toolbox, "run_python", args | {"inputs": {"revenue": "claim 99"}})
    assert "not one of this investigation's claims" in missing

    result = run_tool(toolbox, "run_python", args | {"inputs": {"revenue": "xbrl revenue FY27Q2 standalone"}})
    assert "Saved as computed claim 1" in result
    with db.get_session() as session:
        claim = session.exec(select(Claim)).one()
    assert (claim.source, claim.value, claim.period) == ("computed", 7343.715, "FY27Q2")
    assert claim.code.startswith('# inputs: {"revenue": "xbrl revenue FY27Q2 standalone"}')


def test_a_result_that_is_not_one_number_is_not_saved(toolbox, monkeypatch):
    def fake_sandbox(code, inputs):
        return {"ok": True, "stdout": "a table", "result": [1, 2], "error": ""}
    monkeypatch.setattr(sandbox, "run_python", fake_sandbox)
    result = run_tool(toolbox, "run_python", {"code": "result = [1, 2]", "inputs": {}, "statement": "s",
                                              "metric_label": "m", "period": "FY27Q2"})
    assert "Set result to one number" in result
    with db.get_session() as session:
        assert session.exec(select(Claim)).all() == []


def test_numbers_typed_into_the_code_are_refused(toolbox):
    args = {"inputs": {"revenue": "xbrl revenue FY27Q2 standalone"}, "statement": "s", "metric_label": "m",
            "period": "FY27Q2"}
    typed = run_tool(toolbox, "run_python", args | {"code": "result = inputs['revenue'] - 1234.5"})
    assert "pass numbers through inputs" in typed
    assert "syntax error" in run_tool(toolbox, "run_python", args | {"code": "result = ("})
