import csv
import re

import openai
from sqlmodel import select

from equity_research import config, db, llm, normalise
from equity_research.agents import parse_plan, structured_answer
from equity_research.db import Document, XbrlFact
from equity_research.graph import run_research

ROUTES = ["STRUCTURED", "INVESTIGATE", "OUT_OF_SCOPE"]
QUESTION_TYPES = ["A", "B", "free-form"]
# reported lines the structured path answers from checked XBRL alone
STRUCTURED_METRICS = {"revenue": "revenue from operations", "net_profit": "net profit for the period",
                      "profit_before_tax": "profit before tax", "total_expenses": "total expenses",
                      "other_income": "other income", "exceptional_items": "exceptional items",
                      "tax": "tax expense"}
BASES = ["standalone", "consolidated"]
QUARTER_ON_QUARTER = r"quarter[- ]on[- ]quarter|\bq-?o-?q\b|sequential|(previous|preceding|last) quarter"
ROUTE_ATTEMPTS = 2
# only investigations are limited: each company and period adds reading, while a structured table costs nothing
MAX_COMPANIES = 5
MAX_PERIODS = 4
MAX_QUESTION_CHARS = 1000
OUT_OF_SCOPE_REPLY = ("This system answers questions about what Indian listed companies' filings say: results, "
                      "investor presentations, earnings call transcripts and annual reports. It does not make "
                      "predictions, give investment advice or cover news outside the filings.")


def manifest_companies() -> dict:
    companies = {}
    with open(config.DATA_DIR / "manifest.csv", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            companies[row["company"]] = f"{row['name']} ({row['sector']})"
    return companies


def period_key(period: str) -> tuple[int, int]:
    # a full year sorts after its fourth quarter
    match = re.fullmatch(r"FY(\d{2})(Q([1-4]))?", period)
    quarter = 5
    if match.group(3):
        quarter = int(match.group(3))
    return int(match.group(1)), quarter


def is_period(text: str) -> bool:
    return re.fullmatch(r"FY\d{2}(Q[1-4])?", text) is not None


def all_periods(texts: list[str]) -> bool:
    for text in texts:
        if not is_period(text):
            return False
    return True


def periods_in_data(session) -> list[str]:
    periods = []
    for period in session.exec(select(Document.period)).all() + session.exec(select(XbrlFact.period)).all():
        if is_period(period) and period not in periods:
            periods.append(period)
    return sorted(periods, key=period_key)


def router_prompt(session, companies: dict) -> str:
    company_lines = []
    for company, description in companies.items():
        company_lines.append(f"- {company}: {description}")
    metric_lines = []
    for metric, description in STRUCTURED_METRICS.items():
        metric_lines.append(f"{metric} ({description})")
    template = (config.ROOT_DIR / "prompts" / "router.md").read_text(encoding="utf-8")
    return (template.replace("{metrics}", ", ".join(metric_lines))
            .replace("{companies}", "\n".join(company_lines))
            .replace("{periods}", ", ".join(periods_in_data(session))))


def text_list(value) -> list[str] | None:
    # a list of strings, trimmed, without blanks or repeats; None if it is not a list of strings
    if value is None:
        return []
    if not isinstance(value, list):
        return None
    items = []
    for item in value:
        if not isinstance(item, str):
            return None
        item = item.strip()
        if item and item not in items:
            items.append(item)
    return items


def reply_errors(reply: dict | None, companies: dict) -> list[str]:
    if reply is None:
        return ["The reply was not a JSON object."]
    if reply.get("route") not in ROUTES:
        return [f"route must be one of: {', '.join(ROUTES)}."]
    if reply["route"] == "OUT_OF_SCOPE":
        return []
    errors = []
    named = text_list(reply.get("companies"))
    if named is None:
        errors.append("companies must be a list of company ids.")
        named = []
    for company in named:
        if company.lower() not in companies:
            errors.append(f"{company} is not a company id from the list; put a company that is not in the list "
                          "in not_covered.")
    if text_list(reply.get("not_covered")) is None:
        errors.append("not_covered must be a list of names.")
    periods = text_list(reply.get("periods"))
    if periods is None:
        errors.append("periods must be a list.")
        periods = []
    for period in periods:
        if not is_period(period.upper()):
            errors.append(f"{period} is not a period like FY27Q2 or FY26.")
    if reply["route"] == "INVESTIGATE" and reply.get("type") not in QUESTION_TYPES:
        errors.append(f"type must be one of: {', '.join(QUESTION_TYPES)}.")
    metric = reply.get("metric")
    # a list or other non-text value cannot be looked up in a dict, so it is refused before the lookup
    if reply["route"] == "STRUCTURED" and (not isinstance(metric, str) or metric not in STRUCTURED_METRICS):
        errors.append(f"metric must be one of: {', '.join(STRUCTURED_METRICS)}.")
    if reply.get("basis") is not None and reply.get("basis") not in BASES:
        errors.append("basis must be standalone, consolidated or null.")
    return errors


def ask_router(session, question: str, companies: dict) -> tuple[dict | None, list[str]]:
    provider, model = config.SMALL_MODEL
    settings = {"reasoning_effort": "medium", "max_completion_tokens": 4000}
    messages = [{"role": "system", "content": router_prompt(session, companies)},
                {"role": "user", "content": question}]
    for attempt in range(ROUTE_ATTEMPTS):
        content = llm.call_llm(provider, model, messages, agent="router", extra_body=settings)["content"]
        if content is None:
            content = ""
        reply = parse_plan(content)
        errors = reply_errors(reply, companies)
        if not errors:
            return reply, []
        feedback = ("The answer was rejected:\n- " + "\n- ".join(errors)
                    + "\nReply with the whole corrected answer as JSON only.")
        messages = messages + [{"role": "assistant", "content": content}, {"role": "user", "content": feedback}]
    return None, errors


def has_data(session, route: str, company: str, period: str, metric: str | None) -> bool:
    if route == "STRUCTURED":
        fact = session.exec(select(XbrlFact).where(XbrlFact.company == company, XbrlFact.period == period,
                                                   XbrlFact.metric == metric, XbrlFact.checks_passed)).first()
        return fact is not None
    # an investigation can read a period from its own documents or from a later filing's comparison column
    document = session.exec(select(Document).where(Document.company == company, Document.period == period)).first()
    fact = session.exec(select(XbrlFact).where(XbrlFact.company == company, XbrlFact.period == period)).first()
    return document is not None or fact is not None


def scope_problems(session, routed: dict, not_covered: list[str], companies: dict) -> list[str]:
    problems = []
    if not_covered:
        problems.append("not in the data: " + ", ".join(not_covered))
    for company in routed["companies"]:
        if company not in companies:
            problems.append(f"{company} is not a company in the data")
    for period in routed["periods"]:
        if not is_period(period):
            problems.append(f"{period} is not a period like FY27Q2 or FY26")
    if not routed["companies"]:
        problems.append("no company was named in the question or picked")
    if not routed["periods"]:
        problems.append("no period was named in the question or picked")
    if routed["route"] == "INVESTIGATE" and len(routed["companies"]) > MAX_COMPANIES:
        problems.append(f"at most {MAX_COMPANIES} companies can be investigated at once")
    if routed["route"] == "INVESTIGATE" and len(routed["periods"]) > MAX_PERIODS:
        problems.append(f"at most {MAX_PERIODS} periods can be investigated at once")
    if routed["question_type"] in ["A", "B"] and len(routed["periods"]) < 2:
        problems.append("a question about a change needs two periods")
    if problems:
        return problems
    for company in routed["companies"]:
        for period in routed["periods"]:
            if not has_data(session, routed["route"], company, period, routed["metric"]):
                problems.append(f"no data for {company} in {period}")
    return problems


def compared_period(question: str, period: str) -> str:
    # a change named with one period is year on year unless the question says otherwise; code, not the LLM,
    # reads that from the words and does the date arithmetic
    if "Q" not in period:
        return f"FY{int(period[2:4]) - 1:02d}"
    if re.search(QUARTER_ON_QUARTER, question.lower()):
        return normalise.shift_quarter(period, -1)
    return normalise.shift_quarter(period, -4)


def chosen(named: list[str], picked: list[str]) -> list[str]:
    # what the question names comes first; the pickers fill a gap, never add to what was named
    if named:
        return named
    return text_list(picked)


def cleaned(items: list[str] | None, upper: bool) -> list[str]:
    result = []
    if items is None:
        return result
    for item in items:
        if upper:
            item = item.upper()
        else:
            item = item.lower()
        if item not in result:
            result.append(item)
    return result


def route(question: str, picked_companies: list[str], picked_periods: list[str]) -> dict:
    # the LLM sorts the question; code checks what it says against the manifest and the data
    companies = manifest_companies()
    routed = {"route": None, "question_type": None, "metric": None, "basis": "consolidated", "companies": [],
              "periods": [], "problems": []}
    if not question.strip():
        routed["problems"] = ["the question is empty"]
        return routed
    if len(question) > MAX_QUESTION_CHARS:
        routed["problems"] = [f"the question is longer than {MAX_QUESTION_CHARS} characters"]
        return routed
    with db.get_session() as session:
        reply, errors = ask_router(session, question, companies)
        if errors:
            routed["problems"] = ["the router's answer was rejected: " + " ".join(errors)]
            return routed
        routed["route"] = reply["route"]
        if reply["route"] == "OUT_OF_SCOPE":
            return routed
        if reply["route"] == "INVESTIGATE":
            routed["question_type"] = reply["type"]
        if reply["route"] == "STRUCTURED":
            routed["metric"] = reply["metric"]
        if reply.get("basis") is not None:
            routed["basis"] = reply["basis"]
        routed["companies"] = cleaned(chosen(text_list(reply.get("companies")), picked_companies), upper=False)
        periods = cleaned(chosen(text_list(reply.get("periods")), picked_periods), upper=True)
        # a change needs two periods; a question naming one is compared year on year unless it says otherwise
        if routed["question_type"] in ["A", "B"] and len(periods) == 1 and is_period(periods[0]):
            periods.append(compared_period(question, periods[0]))
        if all_periods(periods):
            periods = sorted(periods, key=period_key)
        routed["periods"] = periods
        routed["problems"] = scope_problems(session, routed, text_list(reply.get("not_covered")), companies)
    return routed


def answer(question: str, picked_companies: list[str], picked_periods: list[str], total_budget: int) -> dict:
    result = {"routing": None, "reply": "", "table": "", "run": None}
    try:
        routed = route(question, picked_companies, picked_periods)
    except openai.APIError as error:
        result["reply"] = f"The router could not be reached ({type(error).__name__}), so nothing was run."
        return result
    result["routing"] = routed
    if routed["problems"]:
        result["reply"] = "The question was not run: " + "; ".join(routed["problems"]) + "."
        return result
    if routed["route"] == "OUT_OF_SCOPE":
        result["reply"] = OUT_OF_SCOPE_REPLY
    if routed["route"] == "STRUCTURED":
        table = structured_answer(routed["companies"], routed["metric"], routed["periods"], routed["basis"])
        result["table"] = table["table"]
    if routed["route"] == "INVESTIGATE":
        question_type = routed["question_type"]
        if question_type == "free-form":
            question_type = None
        result["run"] = run_research(question, routed["companies"], routed["periods"], total_budget,
                                     question_type=question_type)
    return result
