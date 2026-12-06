from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).parent.parent

load_dotenv(ROOT_DIR / ".env")

DATA_DIR = ROOT_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
XBRL_DIR = DATA_DIR / "xbrl"
CACHE_DIR = ROOT_DIR / "cache"
