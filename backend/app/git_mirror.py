"""Server-side Git mirror: fetches the site repositories over SSH and works out what changed.

Testers never need the code: the server keeps a bare mirror per site under data/mirrors/ and
only ever runs read-only git commands (clone --mirror, fetch, log, diff, show).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import Site
from .settings import settings


class GitError(Exception):
    pass


def _git_env() -> dict[str, str]:
    env = dict(os.environ)
    ssh = "ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20"
    if settings.git_ssh_key:
        ssh += f" -i {settings.git_ssh_key} -o IdentitiesOnly=yes"
    env["GIT_SSH_COMMAND"] = ssh
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


async def _git(*args: str, cwd: Path | None = None, timeout: int = 300, check: bool = True) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, env=_git_env(),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise GitError(f"git {args[0]} timed out after {timeout}s")
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])} failed: {err.decode(errors='replace').strip()[:500]}")
    return out.decode(errors="replace")


# ---------------------------------------------------------------------------- change model

BUCKETS = ("core_update", "contrib_update", "custom_code", "theme_ui", "routing_config", "other")


@dataclass
class PackageChange:
    name: str            # composer name, e.g. drupal/webform
    old: str | None      # None = newly added
    new: str | None      # None = removed
    kind: str            # core | contrib | library

    @property
    def project(self) -> str:
        """drupal.org project machine name."""
        return "drupal" if self.kind == "core" else self.name.split("/", 1)[-1]


@dataclass
class ChangeSet:
    site: str
    base_ref: str
    head_ref: str
    head_commit: str = ""
    commits: list[dict] = field(default_factory=list)
    files: list[dict] = field(default_factory=list)          # {path, status, bucket}
    buckets: dict[str, list[str]] = field(default_factory=dict)
    packages: list[PackageChange] = field(default_factory=list)
    expected_core: str | None = None                          # core version in head composer.lock
    base_core: str | None = None                              # core version in base (live) composer.lock
    locked_versions: dict[str, str] = field(default_factory=dict)  # every drupal/* version at head
    diff_excerpt: str = ""
    day: str = ""                                             # set when only one commit day is tested
    day_reason: str = ""

    @property
    def core_changed(self) -> bool:
        return any(p.kind == "core" for p in self.packages)

    @property
    def contrib_changes(self) -> list[PackageChange]:
        return [p for p in self.packages if p.kind == "contrib"]

    def summary(self) -> dict:
        d = asdict(self)
        d["packages"] = [asdict(p) | {"project": p.project} for p in self.packages]
        for c in d["commits"]:
            c.pop("diff", None)
        d["locked_versions"] = {}  # too large for reports; kept in memory only
        d["counts"] = {b: len(v) for b, v in self.buckets.items()}
        return d


CORE_PACKAGES = ("drupal/core", "drupal/core-recommended")
_IGNORED_CORE_HELPERS = re.compile(r"^drupal/core-(composer-scaffold|project-message|dev|dev-pinned|vendor-hardening)$")


def classify_file(path: str) -> str:
    p = path.lower()
    name = p.rsplit("/", 1)[-1]
    if name in ("composer.lock", "composer.json"):
        return "other"  # composer changes are classified per package instead
    if p.endswith(".routing.yml") or "/config/" in f"/{p}" or name.startswith("views.view.") \
            or p.endswith((".links.menu.yml", ".permissions.yml", ".services.yml")) and "/custom/" in p:
        return "routing_config"
    if "/themes/custom/" in f"/{p}" or p.endswith((".twig", ".css", ".scss", ".sass", ".less")) \
            or (p.endswith((".js", ".vue", ".ts")) and "/modules/custom/" in f"/{p}"):
        return "theme_ui"
    if "/modules/custom/" in f"/{p}" or "/profiles/custom/" in f"/{p}":
        return "custom_code"
    return "other"


def parse_lock(text: str) -> dict[str, str]:
    """composer.lock text -> {package name: version} (dev packages included)."""
    if not text.strip():
        return {}
    data = json.loads(text)
    out: dict[str, str] = {}
    for section in ("packages", "packages-dev"):
        for pkg in data.get(section) or []:
            out[pkg["name"]] = str(pkg.get("version", "")).lstrip("v")
    return out


def package_kind(name: str) -> str:
    if name in CORE_PACKAGES:
        return "core"
    if name.startswith("drupal/") and not name.startswith("drupal/core-"):
        return "contrib"
    return "library"


def diff_locks(old: dict[str, str], new: dict[str, str]) -> list[PackageChange]:
    changes: list[PackageChange] = []
    seen_core = False
    for name in sorted(set(old) | set(new)):
        o, n = old.get(name), new.get(name)
        if o == n or _IGNORED_CORE_HELPERS.match(name):
            continue
        kind = package_kind(name)
        if kind == "core":
            if seen_core:
                continue  # drupal/core and core-recommended move together: report once
            seen_core = True
        changes.append(PackageChange(name=name, old=o, new=n, kind=kind))
    order = {"core": 0, "contrib": 1, "library": 2}
    return sorted(changes, key=lambda c: (order[c.kind], c.name))


def core_version(lock: dict[str, str]) -> str | None:
    for name in CORE_PACKAGES:
        if lock.get(name):
            return lock[name]
    return None


# ---------------------------------------------------------------------------- mirror service

class GitMirror:
    def __init__(self, site: Site, mirrors_dir: Path | None = None):
        self.site = site
        self.path = (mirrors_dir or settings.mirrors_dir) / f"{site.key}.git"

    async def sync(self) -> str:
        """Clone the mirror on first use, otherwise fetch. Returns 'cloned' or 'fetched'."""
        if not (self.path / "HEAD").exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            await _git("clone", "--mirror", self.site.git_repo_ssh, str(self.path), timeout=1800)
            return "cloned"
        await _git("remote", "set-url", "origin", self.site.git_repo_ssh, cwd=self.path)
        await _git("fetch", "--all", "--prune", cwd=self.path, timeout=900)
        return "fetched"

    async def _show(self, ref: str, path: str) -> str:
        return await _git("show", f"{ref}:{path}", cwd=self.path, check=False)

    async def _resolve(self, ref: str) -> str:
        out = await _git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", cwd=self.path, check=False)
        if not out.strip():
            raise GitError(f"Branch or commit '{ref}' does not exist in the {self.site.key} repository")
        return out.strip()

    async def read(self, env: str, path: str) -> str:
        """A file as it is on the branch deployed to `env` ('' when it is not there)."""
        return await self._show(self.site.dev_branch if env == "dev" else self.site.live_branch, path)

    async def files_mentioning(self, text: str, folder: str) -> list[str]:
        out = await _git("grep", "-l", "-F", text, self.site.dev_branch, "--", folder, cwd=self.path, check=False)
        return [line.split(":", 1)[-1] for line in out.splitlines()]

    async def commit_days(self, limit: int = 12) -> list[dict]:
        """Newest first: [{day, commits: [{hash, author, date, time, subject, branches}]}] over the dev
        and live branches. Merge commits are left out: they carry no change of their own."""
        found: dict[str, dict] = {}
        for label, ref in (("dev", self.site.dev_branch), ("live", self.site.live_branch)):
            await self._resolve(ref)
            log = await _git("log", "--no-merges", "-n", "300", "--pretty=format:%H%x1f%an%x1f%cs%x1f%cI%x1f%s", ref, cwd=self.path)
            for line in log.splitlines():
                sha, author, date, when, subject = line.split("\x1f", 4)
                c = found.setdefault(sha, {"hash": sha[:10], "author": author, "date": date, "time": when,
                                           "subject": subject, "branches": []})
                c["branches"].append(label)
        days: dict[str, list[dict]] = {}
        for c in sorted(found.values(), key=lambda c: c["time"], reverse=True):
            days.setdefault(c["date"], []).append(c)
        return [{"day": d, "commits": days[d]} for d in sorted(days, reverse=True)[:limit]]

    async def changes_on(self, entry: dict, reason: str = "") -> ChangeSet:
        """Exactly what the commits of one day changed (`entry` comes from commit_days)."""
        cs = ChangeSet(site=self.site.key, base_ref=f"commits of {entry['day']}", head_ref=self.site.dev_branch,
                       day=entry["day"], day_reason=reason, buckets={b: [] for b in BUCKETS})
        cs.head_commit = (await self._resolve(self.site.dev_branch))[:10]
        seen: dict[str, dict] = {}
        merged: dict[str, PackageChange] = {}
        for commit in reversed(entry["commits"]):  # oldest first
            commit = dict(commit, files=[], packages=[])
            sha = commit["hash"]
            names = await _git("diff-tree", "--root", "--no-commit-id", "--name-status", "-r", "--no-renames", sha, cwd=self.path)
            for line in names.splitlines():
                status, _, path = line.partition("\t")
                if not path:
                    continue
                commit["files"].append(path)
                seen[path] = {"path": path, "status": status.strip(), "bucket": classify_file(path)}
            if "composer.lock" in commit["files"]:
                for p in diff_locks(parse_lock(await self._show(f"{sha}~1", "composer.lock")), parse_lock(await self._show(sha, "composer.lock"))):
                    commit["packages"].append(p.name)
                    merged[p.name] = PackageChange(p.name, merged[p.name].old if p.name in merged else p.old, p.new, p.kind)
            code = [f for f in commit["files"] if classify_file(f) != "other" and not f.endswith((".min.js", ".min.css", ".map"))][:20]
            commit["diff"] = (await _git("show", "--format=", "--unified=3", "--no-color", sha, "--", *code, cwd=self.path, check=False))[:8000] if code else ""
            cs.commits.insert(0, commit)
        cs.files = list(seen.values())
        for f in cs.files:
            cs.buckets[f["bucket"]].append(f["path"])
        order = {"core": 0, "contrib": 1, "library": 2}
        cs.packages = sorted(merged.values(), key=lambda p: (order[p.kind], p.name))
        dev_lock, live_lock = parse_lock(await self.read("dev", "composer.lock")), parse_lock(await self.read("live", "composer.lock"))
        cs.expected_core, cs.base_core = core_version(dev_lock), core_version(live_lock)
        cs.locked_versions = {k: v for k, v in dev_lock.items() if k.startswith("drupal/")}
        cs.buckets["core_update"] = [p.name for p in cs.packages if p.kind == "core"]
        cs.buckets["contrib_update"] = [p.name for p in cs.contrib_changes]
        cs.diff_excerpt = "\n".join(c["diff"] for c in cs.commits)[:12000]
        return cs

    async def changes(self, *, last_n: int | None = None, since: str | None = None,
                      base: str | None = None, head: str | None = None) -> ChangeSet:
        """What changed. Default: live_branch..dev_branch. `last_n` = last N commits on the
        head branch; `since` = commits on head since a date (e.g. '2026-12-01')."""
        head = head or self.site.dev_branch
        head_sha = await self._resolve(head)
        if last_n:
            count = int((await _git("rev-list", "--count", head_sha, cwd=self.path)).strip())
            n = max(1, min(int(last_n), count - 1)) if count > 1 else 0
            base_ref = f"{head_sha}~{n}" if n else head_sha
        elif since:
            first = (await _git("rev-list", f"--since={since}", "--reverse", head_sha, cwd=self.path)).split()
            base_ref = f"{first[0]}~1" if first else head_sha
            if first and not (await _git("rev-parse", "--verify", "--quiet", base_ref, cwd=self.path, check=False)).strip():
                base_ref = first[0]
        else:
            base_ref = base or self.site.live_branch
        base_sha = await self._resolve(base_ref)

        cs = ChangeSet(site=self.site.key, base_ref=base_ref if not (last_n or since) else base_sha[:10],
                       head_ref=head, head_commit=head_sha[:10])
        log = await _git("log", "--no-merges", "--pretty=format:%h%x1f%an%x1f%ad%x1f%s", "--date=short",
                         "-n", "200", f"{base_sha}..{head_sha}", cwd=self.path)
        for line in log.splitlines():
            parts = line.split("\x1f")
            if len(parts) == 4:
                cs.commits.append(dict(zip(("hash", "author", "date", "subject"), parts)))

        names = await _git("diff", "--name-status", "--no-renames", base_sha, head_sha, cwd=self.path)
        cs.buckets = {b: [] for b in BUCKETS}
        for line in names.splitlines():
            status, _, path = line.partition("\t")
            if not path:
                continue
            bucket = classify_file(path)
            cs.files.append({"path": path, "status": status.strip(), "bucket": bucket})
            cs.buckets[bucket].append(path)

        old_lock = parse_lock(await self._show(base_sha, "composer.lock"))
        new_lock = parse_lock(await self._show(head_sha, "composer.lock"))
        cs.packages = diff_locks(old_lock, new_lock)
        cs.expected_core = core_version(new_lock)
        cs.base_core = core_version(old_lock)
        cs.locked_versions = {k: v for k, v in new_lock.items() if k.startswith("drupal/")}
        if cs.core_changed:
            cs.buckets["core_update"] = [p.name for p in cs.packages if p.kind == "core"]
        cs.buckets["contrib_update"] = [p.name for p in cs.contrib_changes]

        # A short, code-only diff for the AI (lock files and vendored assets are noise).
        interesting = [f["path"] for f in cs.files
                       if f["bucket"] in ("custom_code", "theme_ui", "routing_config")
                       and not f["path"].endswith((".min.js", ".min.css", ".map", ".lock"))][:40]
        if interesting:
            diff = await _git("diff", "--unified=2", "--no-color", base_sha, head_sha, "--", *interesting,
                              cwd=self.path, check=False)
            cs.diff_excerpt = diff[:12000]
        return cs
