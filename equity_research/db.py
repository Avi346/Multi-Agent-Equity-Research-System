import time

from sqlmodel import JSON, Column, Field, Session, SQLModel, create_engine

from equity_research import config


class Document(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    company: str = Field(index=True)
    sector: str
    fy_end: str
    period: str = Field(index=True)
    doc_type: str
    path: str = Field(unique=True)
    num_pages: int = 0
    tree_method: str | None = None


class Page(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="document.id", index=True)
    page_number: int
    text: str = ""
    tables_md: str = ""
    near_empty: bool = False
    from_image: bool = False


class TreeNode(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    document_id: int = Field(foreign_key="document.id", index=True)
    parent_id: int | None = Field(default=None, foreign_key="treenode.id")
    title: str
    level: int
    page_start: int
    page_end: int
    summary: str = ""


class XbrlFact(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    company: str = Field(index=True)
    period: str = Field(index=True)
    basis: str
    metric: str
    value_crore: float
    checks_passed: bool = True


class Claim(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="run.id", index=True)
    company: str
    round: int = 1
    kind: str
    statement: str
    metric_label: str = ""
    value: float | None = None
    value_low: float | None = None
    value_high: float | None = None
    label: str | None = None
    unit: str | None = None
    precision: int | None = None
    period: str | None = None
    basis: str | None = None
    source: str = "pdf"
    document_id: int | None = Field(default=None, foreign_key="document.id")
    page: int | None = None
    quote: str | None = None
    quote_found: bool = False
    found_with: str | None = None
    code: str | None = None
    verifier_value: float | None = None
    verifier_document_id: int | None = None
    verifier_page: int | None = None
    verifier_note: str | None = None
    retries: int = 0
    # set on a claim written in a retry: the id of the disagreed claim it corrects
    replaces: int | None = None
    status: str = "pending"


def now_text() -> str:
    # the same format as the lines in llm_calls.jsonl, so the two can be compared as text
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Run(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    question: str
    created: str = Field(default_factory=now_text)
    route: str | None = None
    companies: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    periods: list[str] = Field(default_factory=list, sa_column=Column(JSON))
    plan: dict = Field(default_factory=dict, sa_column=Column(JSON))
    # one entry per round: calls used, then the supervisor's decision, reason and follow-up tasks
    rounds: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    leads: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    # companies whose investigator, verifier or retry stopped with an error: company, stage, error
    incomplete: list[dict] = Field(default_factory=list, sa_column=Column(JSON))
    config: dict = Field(default_factory=dict, sa_column=Column(JSON))
    repeat_id: int = 0
    status: str = "pending"
    # the lead's one-off picks, the Type A results, the conclusion and what its number check found
    lead: dict = Field(default_factory=dict, sa_column=Column(JSON))
    report: str = ""
    report_data: dict = Field(default_factory=dict, sa_column=Column(JSON))
    tokens: int = 0
    cost_inr: float = 0.0
    seconds_total: float = 0.0
    seconds_by_stage: dict = Field(default_factory=dict, sa_column=Column(JSON))
    seconds_rate_limited: float = 0.0


engine = create_engine(config.DB_URL)


def create_db() -> None:
    SQLModel.metadata.create_all(engine)


def get_session() -> Session:
    return Session(engine)
