"""Server settings, read from the environment (.env). Nothing here is sent to the dashboard."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
load_dotenv(ROOT / ".env")


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    root: Path
    data_dir: Path
    config_dir: Path
    headless: bool
    max_parallel_agents: int
    git_ssh_key: str
    dashboard_user: str
    dashboard_password: str
    model_fast: str
    model_smart: str
    model_vision: str
    model_fallback: list[str]
    key_file: Path
    wait_ms: int                    # how long a test waits for something on a page (the Dev servers are slow)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "qa.db"

    @property
    def mirrors_dir(self) -> Path:
        return self.data_dir / "mirrors"

    @property
    def runs_dir(self) -> Path:
        return self.data_dir / "runs"


def load_settings() -> Settings:
    data_dir = Path(os.getenv("QA_DATA_DIR", "data"))
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    config_dir = Path(os.getenv("QA_CONFIG_DIR", str(ROOT / "config")))
    return Settings(
        root=ROOT,
        data_dir=data_dir,
        config_dir=config_dir,
        headless=_bool("QA_HEADLESS", True),
        max_parallel_agents=int(os.getenv("QA_MAX_PARALLEL_AGENTS", "5")),
        git_ssh_key=os.getenv("GIT_SSH_KEY", ""),
        dashboard_user=os.getenv("DASHBOARD_USER", "qa"),
        dashboard_password=os.getenv("DASHBOARD_PASSWORD", ""),
        model_fast=os.getenv("LLM_MODEL_FAST", ""),
        model_smart=os.getenv("LLM_MODEL_SMART", ""),
        model_vision=os.getenv("LLM_MODEL_VISION", ""),
        model_fallback=[m.strip() for m in os.getenv("LLM_MODEL_FALLBACK", "").split(",") if m.strip()],
        wait_ms=int(os.getenv("QA_WAIT_MS") or 300_000),  # 5 minutes default for slow Dev servers & PDF generation
        key_file=Path(os.getenv("QA_KEY_FILE") or Path.home() / ".config" / "robroy-qa" / "logins.key"),
    )


settings = load_settings()
