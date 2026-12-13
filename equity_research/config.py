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
}

MAIN_MODEL = ("nvidia", "moonshotai/kimi-k3.1-pro")
VERIFIER_MODEL = ("nvidia", "mistralai/mistral-large-4-1t-a52b")
SMALL_MODEL = ("groq", "openai/gpt-oss-20b")
VISION_MODEL = ("nvidia", "nvidia/nemotron-3.5-super-vl-120b-a12b")

MAX_RETRIES = 5
