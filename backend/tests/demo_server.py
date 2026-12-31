"""Try the whole platform without touching a real site.

    .venv/bin/python -m backend.tests.demo_server

Starts two fake Drupal sites on localhost ("dev" and "live" of a made-up brand), points a
temporary config at them and serves the dashboard on http://127.0.0.1:8000 .
"""
import os
import tempfile
from pathlib import Path

import yaml

from backend.tests.fake_drupal import ADMIN_PASS, ADMIN_USER, FakeSite


def main() -> None:
    dev = FakeSite(variant="dev", core="11.3.2").start()
    live = FakeSite(variant="live", core="11.3.1", webform_version="6.3.0").start()
    tmp = Path(tempfile.mkdtemp(prefix="robroy-qa-demo-"))
    (tmp / "config").mkdir()
    site = {"name": "Demo Brand (fake site)", "git_repo_ssh": "git@github.com:EncoreMultimedia/demo.git",
            "dev_branch": "dev", "live_branch": "main", "dev_url": dev.url, "live_url": live.url,
            "subsystems": ["rr_catalog", "webform"],
            "admin_routes": ["/admin/content", "/admin/reports/status", "/admin/modules"],
            "routes": {"smoke": ["/", "/products"], "catalog": "/products", "search_url": "/search/{term}",
                       "search_term": "conduit", "forms": ["/contact", "/contact-captcha"], "pdf": ["/datasheet.pdf"],
                       "visual": ["/", "/products", "/overflow"]}}
    (tmp / "config/sites.yaml").write_text(yaml.safe_dump({"sites": {"demo": site}}))
    (tmp / "config/credentials.yaml").write_text(yaml.safe_dump(
        {"demo": {env: {"username": ADMIN_USER, "password": ADMIN_PASS} for env in ("dev", "live")}}))
    os.environ["QA_CONFIG_DIR"] = str(tmp / "config")
    os.environ["QA_DATA_DIR"] = str(tmp / "data")
    print(f"Demo sites: dev {dev.url}  live {live.url}\nDashboard:  http://127.0.0.1:{os.getenv('PORT', '8000')}")

    import uvicorn

    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=int(os.getenv("PORT", "8000")), log_level="warning")


if __name__ == "__main__":
    main()
