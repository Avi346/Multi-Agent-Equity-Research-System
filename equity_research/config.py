from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent.parent

load_dotenv(ROOT_DIR / ".env")

DATA_DIR = ROOT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
XBRL_DIR = DATA_DIR / "xbrl"
CACHE_DIR = ROOT_DIR / "cache"
LLM_LOG = ROOT_DIR / "llm_calls.jsonl"
DB_URL = f"sqlite:///{ROOT_DIR / 'equity.db'}"
CHECKPOINT_DB = ROOT_DIR / "checkpoints.db"

PROVIDERS = {
    "nvidia": {
        "base_url": "https://integrate.api.nvidia.com/v1",
        "key_env": "NVIDIA_API_KEY",
        "max_concurrent": 5,
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "key_env": "GROQ_API_KEY",
        "max_concurrent": 4,
    },
    # free tier: 15 calls a minute and 500 a day for Flash Lite
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "key_env": "GEMINI_API_KEY",
        "max_concurrent": 2,
    },
}

# the main model plans, reads and writes; the verifier is a different model, so the two do not share mistakes
MAIN_MODEL = ("gemini", "gemini-3.5-flash-lite")
VERIFIER_MODEL = ("nvidia", "nvidia/nemotron-3.5-lightning-30b-a3b")
SMALL_MODEL = ("groq", "openai/gpt-oss-20b")
VISION_MODEL = ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b")

# sent with every call to a model that gets no settings of its own; with thinking on, the main model takes
# minutes over a single tool call
MODEL_SETTINGS = {
    "nvidia/nemotron-3.5-super-vl-120b-a12b": {"chat_template_kwargs": {"enable_thinking": False}},
}

# how often a call is tried again when the provider is busy, and when a rate limit is reached
MAX_RETRIES = 5
MAX_LIMIT_WAITS = 5

# free tiers cost nothing, so cost is notional: each model's own published price in US$ per million tokens
# (input, output), taken on 2026-12-13 from public API price listings, and the rupee rate of early December 2026
PRICES_USD_PER_MILLION = {
    "moonshotai/kimi-k3.1-pro": (2.00, 10.00),
    "mistralai/mistral-large-4-1t-a52b": (0.70, 2.10),
    # NVIDIA endpoint listing, taken 2026-12-15
    "nvidia/nemotron-3-ultra-550b-a55b": (0.50, 2.50),
    # Google's paid-tier list price and the Azure listing, taken 2026-12-20
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "nvidia/nemotron-3.5-lightning-30b-a3b": (0.06, 0.22),
}
RUPEES_PER_DOLLAR = 92.9

# Type B: revenue = volume x price. "inputs" are the figures the lead picks per period. "bed_days" is census beds x
# occupancy % x days in the period; "revenue_per_unit" is XBRL revenue / units, on revenue_basis, because
# Hero does not disclose a selling price and its units are the standalone company's
SECTOR_FORMULAS = {
    "cement": {"inputs": {"volume": "cement sales volume in tonnes", "price": "realisation per tonne"},
               "volume": "volume", "price": "price"},
    "autos": {"inputs": {"volume": "vehicles sold (code works out the price from revenue)"},
              "volume": "volume", "price": "revenue_per_unit", "revenue_basis": "standalone"},
    "hospitals": {"inputs": {"beds": "census beds, or operational beds when the company says its occupancy "
                                     "is measured on operational beds",
                             "occupancy": "average occupancy rate in %",
                             "price": "ARPOB, average revenue per occupied bed per day"},
                  "volume": "bed_days", "price": "price"},
}
# the searches code runs before an agent starts, in the words the filings of each sector use
SECTOR_SEARCHES = {
    "cement": ["cement sales volume", "sales realisation per tonne NSR"],
    "autos": ["total vehicles sold sales volume units"],
    "hospitals": ["census beds operational beds", "occupancy rate", "ARPOB average revenue per occupied bed"],
}
ONE_OFF_SEARCHES = ["exceptional items", "one-time non-recurring exceptional"]
# companies whose volumes are on another basis than their sector's default (notes in data/candidates.csv)
TYPE_B_REVENUE_BASIS = {"ultratech": "standalone", "maruti": "consolidated", "mm": "standalone"}
