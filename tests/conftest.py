import shutil

import pytest
from sqlmodel import Session, SQLModel, create_engine

from equity_research import config, db
from equity_research.db import Document, Page, Run, TreeNode, XbrlFact
from equity_research.tools import make_tools

RESULTS_PAGE = ("Statement of standalone financial results for the quarter ended 30.09.2026\n"
                "Revenue from operations 14,687.43 12,500.10\n"
                "Net profit for the period (1,203.50) 980.00\n"
                "Exceptional items - -\n"
                "Basic EPS (Rs) 12.50 10.10\n"
                "Vehicles sold 64.69 lakh units")


@pytest.fixture
def toolbox(monkeypatch, tmp_path):
    # a database file like the real one, so each thread (parallel investigator) gets its own connection;
    # a single shared in-memory connection lets one thread's rollback undo another thread's write
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(config, "CHECKPOINT_DB", tmp_path / "checkpoints.db")
    monkeypatch.setattr(config, "LLM_LOG", tmp_path / "llm_calls.jsonl")
    with Session(engine) as session:
        session.add(Run(id=1, question="q"))
        session.add(Document(id=1, company="hero", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="results", path="hero.pdf", num_pages=1))
        session.add(Document(id=2, company="tvsmotor", sector="autos", fy_end="March", period="FY27Q2",
                             doc_type="results", path="tvs.pdf", num_pages=1))
        session.add(Page(document_id=1, page_number=1, text=RESULTS_PAGE))
        session.add(Page(document_id=2, page_number=1, text="Revenue from operations 9,999.00 secret tvs ebitda"))
        session.add(Document(id=3, company="hero", sector="autos", fy_end="March", period="FY27Q1",
                             doc_type="transcript", path="hero_q1_call.pdf", num_pages=1))
        session.add(Page(document_id=3, page_number=1, text="Management called the associate gain a one-off."))
        session.add(TreeNode(id=1, document_id=1, title="Results", level=1, page_start=1, page_end=1))
        session.add(XbrlFact(company="hero", period="FY27Q2", basis="standalone", metric="revenue",
                             value_crore=14687.43))
        session.add(XbrlFact(company="hero", period="FY27Q1", basis="standalone", metric="revenue",
                             value_crore=12000.0))
        session.commit()
    return make_tools("hero", run_id=1, budget=20)


@pytest.fixture
def project_dir(tmp_path, monkeypatch):
    shutil.copytree(config.ROOT_DIR / "prompts", tmp_path / "prompts")
    shutil.copytree(config.ROOT_DIR / "skills", tmp_path / "skills")
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    return tmp_path
