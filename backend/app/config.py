"""Site registry (config/sites.yaml) and admin credentials (config/credentials.yaml).

Credentials are only ever handed to the browser login helper. `redact()` scrubs them from any
text that is about to be logged, stored or sent to an AI model.
"""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from . import vault
from .settings import settings

Env = Literal["dev", "live"]
EXCLUDED_SITES = {"permacote", "perma-cote", "robroy-perma-cote"}


class Routes(BaseModel):
    smoke: list[str] = Field(default_factory=lambda: ["/"])
    catalog: str = ""
    search_url: str = ""
    search_term: str = ""
    forms: list[str] = Field(default_factory=list)
    pdf: list[str] = Field(default_factory=list)
    pdf_link: str = ""        # selector of a generated-PDF link on a product page
    cad_product: str = ""     # product page with the 3D CAD request form
    revit: str = ""           # Revit download page
    rep_locator: str = ""     # page where visitors search their sales rep
    advisor_locator: str = "" # page where visitors search an advisor
    literature: str = ""      # library with documents to download
    gated_video: str = ""     # page with a video that is locked behind a form
    gift: str = ""            # Rewards site: page where staff send a gift
    gift_brand: str = "Robroy"      # brand that has products with enough stock
    gift_office_ok: bool = False    # True = test gifts may email the real office address of the client
    search_result: str = ""   # selector of a result link on the site search page
    product_search: str = ""  # catalog address with a search that has results
    visual: list[str] = Field(default_factory=lambda: ["/"])


class Site(BaseModel):
    key: str
    name: str
    aliases: list[str] = Field(default_factory=list)   # other names testers use in prompts
    git_repo_ssh: str
    dev_branch: str
    live_branch: str
    dev_url: str = ""
    live_url: str = ""
    subsystems: list[str] = Field(default_factory=list)
    rep_brand: str = ""                                # brand code in the shared rep locator service
    routes: Routes = Field(default_factory=Routes)
    admin_routes: list[str] = Field(default_factory=list)
    expected_status: dict[str, int] = Field(default_factory=dict)

    def base_url(self, env: Env) -> str:
        url = (self.dev_url if env == "dev" else self.live_url).rstrip("/")
        if not url:
            raise ConfigError(
                f"The {env} URL of '{self.key}' is not configured. Set {env}_url in config/sites.yaml."
            )
        return url

    def has_url(self, env: Env) -> bool:
        return bool(self.dev_url if env == "dev" else self.live_url)

    def public(self) -> dict:
        """What the dashboard may see (no secrets live here, but keep it explicit)."""
        return {
            "key": self.key,
            "name": self.name,
            "dev_url": self.dev_url,
            "live_url": self.live_url,
            "dev_branch": self.dev_branch,
            "live_branch": self.live_branch,
            "subsystems": self.subsystems,
        }


class ConfigError(Exception):
    pass


class Credentials(BaseModel):
    username: str = ""
    password: str = ""

    @property
    def usable(self) -> bool:
        return bool(self.username and self.password)


def load_sites(path: Path | None = None) -> dict[str, Site]:
    path = path or settings.config_dir / "sites.yaml"
    raw = yaml.safe_load(path.read_text()) or {}
    defaults = raw.get("defaults") or {}
    sites: dict[str, Site] = {}
    for key, body in (raw.get("sites") or {}).items():
        if key.lower() in EXCLUDED_SITES:
            continue  # Permacote is out of scope by client decision
        body = dict(body)
        body.setdefault("admin_routes", defaults.get("admin_routes", []))
        sites[key] = Site(key=key, **body)
    return sites


def get_site(key: str) -> Site:
    sites = load_sites()
    if key not in sites:
        raise ConfigError(f"Unknown site '{key}'. Known sites: {', '.join(sites)}")
    return sites[key]


def _load_credentials_file(path: Path | None = None) -> dict:
    path = path or settings.config_dir / "credentials.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def get_credentials(site_key: str, env: Env, path: Path | None = None) -> Credentials:
    entry = ((_load_credentials_file(path).get(site_key) or {}).get(env)) or {}
    return _read_entry(entry)


def _read_entry(entry: dict) -> Credentials:
    if entry.get("locked"):
        username, password = vault.unlock(str(entry["locked"]))
        return Credentials(username=username, password=password)
    return Credentials(username=str(entry.get("username") or ""), password=str(entry.get("password") or ""))


def _write_credentials_file(data: dict, path: Path) -> None:
    """Replaces the file in one go. Only the server user can read it."""
    import os

    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        yaml.safe_dump(data, f, sort_keys=False)
    os.replace(tmp, path)


def lock_plain_credentials(path: Path | None = None) -> int:
    """Encrypts logins that somebody typed into the file by hand. Runs when the server starts."""
    path = path or settings.config_dir / "credentials.yaml"
    data, changed = _load_credentials_file(path), 0
    for envs in data.values():
        for env, entry in (envs or {}).items():
            if entry and entry.get("password") and not entry.get("locked"):
                envs[env] = {"locked": vault.lock(str(entry.get("username") or ""), str(entry["password"]))}
                changed += 1
    if changed:
        _write_credentials_file(data, path)
    return changed


def save_credentials(site_key: str, env: Env, creds: Credentials | None, path: Path | None = None) -> None:
    """Write (or with None remove) one login. It is encrypted before it is written."""
    get_site(site_key)
    path = path or settings.config_dir / "credentials.yaml"
    data = _load_credentials_file(path)
    entry = data.get(site_key) or {}
    if creds:
        entry[env] = {"locked": vault.lock(creds.username, creds.password)}
    else:
        entry.pop(env, None)
    data[site_key] = entry
    if not entry:
        del data[site_key]
    _write_credentials_file(data, path)


def _all_secrets(path: Path | None = None) -> list[str]:
    secrets = []
    for site in _load_credentials_file(path).values():
        for entry in (site or {}).values():
            pw = _read_entry(entry or {}).password
            if len(pw) >= 4:
                secrets.append(pw)
    return sorted(set(secrets), key=len, reverse=True)


def redact(text: str, path: Path | None = None) -> str:
    """Remove every configured password from a piece of text."""
    if not text:
        return text
    for secret in _all_secrets(path):
        text = text.replace(secret, "[REDACTED]")
    return text
