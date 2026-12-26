from equity_research.tools import TOOLS_BY_ROLE


def spec(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function",
            "function": {"name": name, "description": description,
                         "parameters": {"type": "object", "properties": properties, "required": required}}}


TEXT = {"type": "string"}
INTEGER = {"type": "integer"}
NUMBER = {"type": "number"}
PRINTED_PERIOD = {"type": "string", "description": "The period printed over or beside this value on the page, copied "
                  "with its length and its date, such as 'Quarter ended 30.09.2026', 'Half year ended 30.09.2026' or "
                  "'H1 FY27'. Write 'none' if the page prints no period for it."}

TOOL_SPECS = [
    spec("list_documents", "List this company's documents with their ids, types, periods and page counts.", {}, []),
    spec("navigate_tree", "Show the sections of a document, or the sub-sections of one section, with page ranges "
         "and short summaries. Leave node_id out to see the top level.",
         {"document_id": INTEGER, "node_id": INTEGER}, ["document_id"]),
    spec("read_page", "Read one page of a document. Tables are shown row by row.",
         {"document_id": INTEGER, "page": INTEGER}, ["document_id", "page"]),
    spec("search_pages", "Keyword search over this company's pages. Returns the best pages with a snippet. "
         "doc_type can be results, presentation, transcript or annual_report. period, like FY27Q2, keeps only "
         "that period's documents.",
         {"query": TEXT, "doc_type": TEXT, "period": TEXT}, ["query"]),
    spec("get_xbrl_fact", "Get a checked figure from the company's XBRL filing, in crore. Metrics: revenue, "
         "other_income, total_expenses, profit_before_exceptional, exceptional_items, profit_before_tax, tax, "
         "profit_continuing, profit_discontinued, share_of_associates, net_profit.",
         {"metric": TEXT, "period": TEXT, "basis": TEXT}, ["metric", "period", "basis"]),
    spec("calculate", "Do one calculation in code on saved facts. a and b must each be a saved claim ('claim 12') "
         "or a checked XBRL fact ('xbrl net_profit FY27Q2 consolidated'). pct_change: change from a (old) to b "
         "(new) in %. diff: a - b. ratio: a / b. margin and share: a / b in %. sum: a + b.",
         {"op": {"type": "string", "enum": ["pct_change", "diff", "ratio", "margin", "share", "sum"]},
          "a": TEXT, "b": TEXT}, ["op", "a", "b"]),
    spec("write_claim", "Save a fact you found. The quote must be copied exactly from the cited page, and a "
         "numeric value must appear in the quote as written. Use not_disclosed when the filings do not say.",
         {"kind": {"type": "string", "enum": ["numeric", "range", "categorical", "quote", "not_disclosed"]},
          "statement": TEXT, "metric_label": TEXT, "period": TEXT, "printed_period": PRINTED_PERIOD, "basis": TEXT,
          "document_id": INTEGER, "page": INTEGER, "quote": TEXT,
          "value": NUMBER, "value_low": NUMBER, "value_high": NUMBER, "unit": TEXT, "label": TEXT},
         ["kind", "statement", "metric_label", "period", "printed_period"]),
    spec("run_python", "Run Python for an analysis that needs more than one calculation. Your code gets a dict "
         "called inputs and must set result to one number. Each input must be a saved claim ('claim 12') or a "
         "checked XBRL fact ('xbrl revenue FY27Q2 consolidated'). No network or files. The result is saved as a "
         "computed claim.",
         {"code": TEXT, "inputs": {"type": "object", "additionalProperties": TEXT}, "statement": TEXT,
          "metric_label": TEXT, "period": TEXT, "unit": TEXT, "basis": TEXT},
         ["code", "inputs", "statement", "metric_label", "period"]),
    spec("revise_claim", "Replace one of the claims you were asked to recheck with the right reading. The metric, "
         "period and basis stay those of the old claim. The quote must be copied exactly from the cited page, and "
         "a numeric value must appear in it as written.",
         {"claim_id": INTEGER,
          "kind": {"type": "string", "enum": ["numeric", "range", "categorical", "quote", "not_disclosed"]},
          "statement": TEXT, "printed_period": PRINTED_PERIOD, "document_id": INTEGER, "page": INTEGER,
          "quote": TEXT, "value": NUMBER, "value_low": NUMBER, "value_high": NUMBER, "unit": TEXT, "label": TEXT},
         ["claim_id", "kind", "statement", "printed_period"]),
    spec("recompute_claim", "Run the code of a computed claim again on corrected inputs, and save the result in "
         "place of the old claim. Same rules as run_python: inputs are saved claims or checked XBRL facts, and "
         "the code sets result to one number.",
         {"claim_id": INTEGER, "code": TEXT, "inputs": {"type": "object", "additionalProperties": TEXT},
          "statement": TEXT},
         ["claim_id", "code", "inputs", "statement"]),
    spec("keep_claim", "Keep one of the claims you were asked to recheck, because you are sure it is right. It "
         "will be reported as disputed, with both readings. Put no numbers in the reason.",
         {"claim_id": INTEGER, "reason": TEXT}, ["claim_id", "reason"]),
    spec("add_lead", "Note something worth following up, and where to look for it.",
         {"description": TEXT, "where_to_look": TEXT}, ["description", "where_to_look"]),
    spec("answer", "Answer one of your questions with what you found. The quote must be copied exactly from "
         "the cited page, and the value must appear in it as written. Give value_low and value_high instead of "
         "value if the filing gives a range. If the filings do not give it, set found to false.",
         {"question": INTEGER, "found": {"type": "boolean"}, "printed_period": PRINTED_PERIOD,
          "value": NUMBER, "value_low": NUMBER,
          "value_high": NUMBER, "label": TEXT, "unit": TEXT, "document_id": INTEGER, "page": INTEGER,
          "quote": {"type": "string", "description": "One continuous passage copied exactly from the page, with nothing added and no parts joined with '...'."}},
         ["question", "found", "printed_period"]),
    spec("finish", "End the investigation with a short summary of what you found. Put no numbers in it; refer "
         "to your claims instead, like 'see claim 3'.", {"summary": TEXT}, ["summary"]),
]


def specs_for(role: str) -> list[dict]:
    specs = []
    for item in TOOL_SPECS:
        if item["function"]["name"] in TOOLS_BY_ROLE[role]:
            specs.append(item)
    return specs
