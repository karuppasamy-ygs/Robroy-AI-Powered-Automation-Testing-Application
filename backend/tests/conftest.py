"""Test setup: isolated data dir, no real AI keys, fresh database per test."""
import os
import tempfile

_tmp = tempfile.mkdtemp(prefix="robroy-qa-test-")
os.environ["QA_DATA_DIR"] = _tmp
os.environ["QA_WAIT_MS"] = "8000"
os.environ["QA_KEY_FILE"] = _tmp + "/key/logins.key"
for _k in ("GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "DASHBOARD_PASSWORD",
           "LLM_MODEL_FAST", "LLM_MODEL_SMART", "LLM_MODEL_VISION"):
    os.environ[_k] = ""

import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from backend.app import db  # noqa: E402


@pytest_asyncio.fixture
async def database(tmp_path):
    await db.init_db(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    yield
    await db.close_db()


@pytest.fixture
def client():
    from fastapi.testclient import TestClient

    from backend.app.main import app
    with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 5000)) as c:
        yield c
