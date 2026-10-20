"""Environment-based settings. No production secrets belong in source control."""
from __future__ import annotations
import os
from pathlib import Path
from dotenv import load_dotenv

# Read local .env for development; production should inject environment variables directly.
load_dotenv()

APP_ENV = os.getenv("APP_ENV", "development")
SIMULATION_MODE = os.getenv("SIMULATION_MODE", "true").strip().lower() in {"1", "true", "yes", "on"}
MOCK_PROVIDER_MODE = os.getenv("MOCK_PROVIDER_MODE", "false").strip().lower() in {"1", "true", "yes", "on"}
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", "./data/ps4.db"))
WEBHOOK_SHARED_SECRET = os.getenv("WEBHOOK_SHARED_SECRET", "")
APP_ENCRYPTION_KEY = os.getenv("APP_ENCRYPTION_KEY", "")
API_BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
