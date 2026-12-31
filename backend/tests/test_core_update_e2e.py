"""Primary workflow end to end: Git diff -> release lookup -> targeted agents -> health verification."""
import asyncio

import pytest
import yaml

from backend.app import db, drupal_org, orchestrator
from backend.app.config import Routes, Site
from backend.tests.fake_drupal import ADMIN_PASS, ADMIN_USER, FakeSite
from backend.tests.test_phase1_core import origin  # noqa: F401  (git repo: main=11.3.1, dev=11.3.2 + webform + theme)

pytestmark = pytest.mark.browser


async def test_core_update_audit(origin, tmp_path, monkeypatch):  # noqa: F811
    from httpx import ASGITransport, AsyncClient

    from backend.app import main
    from backend.app.settings import settings

    # Dev was deployed correctly; live still runs the old core but an unexpected webform version.
    dev = FakeSite(variant="dev", core="11.3.2", webform_version="6.3.0").start()
    live = FakeSite(variant="live", core="11.3.1").start()
    site = Site(key="fake", name="Fake Brand", git_repo_ssh=str(origin), dev_branch="dev", live_branch="main",
                dev_url=dev.url, live_url=live.url, admin_routes=["/admin/content"],
                routes=Routes(smoke=["/"], catalog="/products", forms=["/contact"], visual=["/"]))
    cfg = tmp_path / "config"; cfg.mkdir()
    (cfg / "sites.yaml").write_text(yaml.safe_dump({"sites": {"fake": site.model_dump(exclude={"key"})}}))
    (cfg / "credentials.yaml").write_text(yaml.safe_dump({"fake": {e: {"username": ADMIN_USER, "password": ADMIN_PASS} for e in ("dev", "live")}}))
    monkeypatch.setattr(settings, "config_dir", cfg)
    monkeypatch.setattr(settings, "data_dir", tmp_path / "data")

    async def fake_releases(changes, limit=25):
        return [drupal_org.ReleaseInfo(project=c.project, package=c.name, old=c.old, new=c.new, found=True, security=c.kind == "core",
                                       summary=f"{c.project} {c.old} → {c.new}: Security update.") for c in changes if c.kind != "library"]

    monkeypatch.setattr(drupal_org, "fetch_releases", fake_releases)
    orchestrator._run_slots = None
    await db.init_db(f"sqlite+aiosqlite:///{tmp_path / 'e2e.db'}")
    try:
        async with AsyncClient(transport=ASGITransport(app=main.app), base_url="http://127.0.0.1") as client:
            r = await client.post("/api/runs", json={"sites": ["fake"], "mode": "core_update", "env": "both", "max_routes": 6})
            run_id = r.json()["runs"][0]["id"]
            await asyncio.wait_for(orchestrator._tasks[run_id], timeout=560)
            rep = (await client.get(f"/api/runs/{run_id}")).json()["report"]
        assert rep["changes"], rep["findings"][:3]
        assert rep["changes"]["base_ref"] == "main" and rep["changes"]["head_ref"] == "dev"
        assert [(p["name"], p["old"], p["new"]) for p in rep["changes"]["packages"]] == [
            ("drupal/core", "11.3.1", "11.3.2"), ("drupal/webform", "6.3.0", "6.3.2")]
        assert [x["project"] for x in rep["releases"]] == ["drupal", "webform"] and rep["releases"][0]["security"]
        # Theme changed too, so the visual agent joins; all five are justified by this diff.
        assert [a["agent"] for a in rep["plan"]["assignments"]] == ["health", "routing", "catalog", "forms", "visual"]
        h = rep["health"]
        assert h["dev"]["core_match"] is True and h["dev"]["expected_core"] == "11.3.2"
        assert h["live"]["core_match"] is True and h["live"]["expected_core"] == "11.3.1"   # live is checked against the live branch
        assert h["dev"]["modules"] == [{"name": "webform", "expected": "6.3.2", "installed": "6.3.0", "enabled": True, "ok": False, "note": ""}]
        assert any(f["title"] == "Module webform is 6.3.0, expected 6.3.2" and f["env"] == "dev" for f in rep["findings"])
        assert rep["verdict"] == "FAIL" and "Drupal core 11.3.1 → 11.3.2" in rep["summary"]
        assert set(live.app.state.writes) == {"POST /user/login"}
    finally:
        await db.close_db()
        dev.stop(); live.stop()
