from pathlib import Path
import os
from dotenv import load_dotenv
ROOT_DIR = Path(__file__).resolve().parents[1]
load_dotenv(ROOT_DIR / ".env")
DATASET_DIR = Path(os.getenv("SMARTERP_DATA_DIR", ROOT_DIR / "dataset")).resolve()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
