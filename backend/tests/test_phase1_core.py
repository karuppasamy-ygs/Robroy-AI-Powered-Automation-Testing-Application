import json
import subprocess

import pytest

from backend.app import config, drupal_org, git_mirror, llm
from backend.app.config import Site
from backend.app.git_mirror import GitMirror, PackageChange, classify_file, diff_locks


def test_sites_registry_has_the_nine_sites_and_no_permacote():
    sites = config.load_sites()
    assert set(sites) == {"plastibond", "stainless", "ecn-korns", "rocketrack", "stahlin",
                          "attabox", "corporate", "loyalty", "corrosion"}
    for s in sites.values():
        assert "EncoreMultimedia/" in s.git_repo_ssh and s.dev_branch and s.live_branch
        assert "/admin/reports/status" in s.admin_routes


def test_missing_url_gives_clear_error():
    site = Site(key="x", name="X", git_repo_ssh="g", dev_branch="dev", live_branch="main")
    with pytest.raises(config.ConfigError, match="live URL of 'x' is not configured"):
        site.base_url("live")


def test_credentials_and_redaction(tmp_path):
    f = tmp_path / "credentials.yaml"
    f.write_text("stahlin:\n  dev: {username: qa, password: 'S3cret!pw'}\n")
    assert config.get_credentials("stahlin", "dev", f).usable
    assert not config.get_credentials("stahlin", "live", f).usable
    assert config.redact("login with S3cret!pw now", f) == "login with [REDACTED] now"


@pytest.mark.parametrize("path,bucket", [
    ("web/modules/custom/robroy_products/src/Foo.php", "custom_code"),
    ("web/modules/custom/robroy_products/robroy_products.routing.yml", "routing_config"),
    ("config/sync/views.view.products.yml", "routing_config"),
    ("web/themes/custom/main/src/scss/app.scss", "theme_ui"),
    ("web/modules/custom/robroy_products/templates/x.html.twig", "theme_ui"),
    ("composer.lock", "other"),
    ("README.md", "other"),
])
def test_classify_file(path, bucket):
    assert classify_file(path) == bucket


def test_diff_locks_reports_core_once_and_contrib():
    old = {"drupal/core": "11.3.1", "drupal/core-recommended": "11.3.1", "drupal/webform": "6.3.0",
           "drupal/core-composer-scaffold": "11.3.1", "symfony/console": "7.1.0", "drupal/gone": "1.0.0"}
    new = {"drupal/core": "11.3.2", "drupal/core-recommended": "11.3.2", "drupal/webform": "6.3.2",
           "drupal/core-composer-scaffold": "11.3.2", "symfony/console": "7.1.1", "drupal/added": "2.0.0"}
    changes = diff_locks(old, new)
    assert [(c.name, c.kind) for c in changes] == [
        ("drupal/core", "core"), ("drupal/added", "contrib"), ("drupal/gone", "contrib"),
        ("drupal/webform", "contrib"), ("symfony/console", "library")]
    assert changes[0].project == "drupal" and changes[3].project == "webform"


def _git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd,
                   check=True, capture_output=True)


def _lock(core, webform):
    return json.dumps({"packages": [{"name": "drupal/core", "version": core},
                                    {"name": "drupal/webform", "version": webform}]})


@pytest.fixture
def origin(tmp_path):
    repo = tmp_path / "origin"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "composer.lock").write_text(_lock("11.3.1", "6.3.0"))
    (repo / "web/themes/custom/main").mkdir(parents=True)
    (repo / "web/themes/custom/main/app.scss").write_text("a{}\n")
    _git(repo, "add", "."); _git(repo, "commit", "-qm", "live state")
    _git(repo, "checkout", "-qb", "dev")
    (repo / "composer.lock").write_text(_lock("11.3.2", "6.3.2"))
    _git(repo, "commit", "-qam", "Update core to 11.3.2 and webform")
    (repo / "web/themes/custom/main/app.scss").write_text("a{color:red}\n")
    (repo / "web/modules/custom/robroy_products").mkdir(parents=True)
    (repo / "web/modules/custom/robroy_products/robroy_products.module").write_text("<?php\n")
    _git(repo, "add", "."); _git(repo, "commit", "-qm", "Restyle links")
    return repo


async def test_mirror_clone_fetch_and_branch_diff(origin, tmp_path):
    site = Site(key="demo", name="Demo", git_repo_ssh=str(origin), dev_branch="dev", live_branch="main")
    mirror = GitMirror(site, tmp_path / "mirrors")
    assert await mirror.sync() == "cloned"
    assert await mirror.sync() == "fetched"
    cs = await mirror.changes()
    assert cs.expected_core == "11.3.2" and cs.core_changed
    assert [(p.name, p.old, p.new) for p in cs.packages] == [
        ("drupal/core", "11.3.1", "11.3.2"), ("drupal/webform", "6.3.0", "6.3.2")]
    assert cs.buckets["theme_ui"] == ["web/themes/custom/main/app.scss"]
    assert cs.buckets["custom_code"] == ["web/modules/custom/robroy_products/robroy_products.module"]
    assert cs.buckets["contrib_update"] == ["drupal/webform"]
    assert len(cs.commits) == 2 and "color:red" in cs.diff_excerpt
    assert cs.summary()["counts"]["theme_ui"] == 1


async def test_mirror_last_n_commits_only_sees_recent_change(origin, tmp_path):
    site = Site(key="demo", name="Demo", git_repo_ssh=str(origin), dev_branch="dev", live_branch="main")
    mirror = GitMirror(site, tmp_path / "mirrors")
    await mirror.sync()
    cs = await mirror.changes(last_n=1)
    assert not cs.packages and len(cs.commits) == 1 and cs.buckets["theme_ui"]


async def test_mirror_unknown_branch_is_a_clear_error(origin, tmp_path):
    site = Site(key="demo", name="Demo", git_repo_ssh=str(origin), dev_branch="nope", live_branch="main")
    mirror = GitMirror(site, tmp_path / "mirrors")
    await mirror.sync()
    with pytest.raises(git_mirror.GitError, match="'nope' does not exist"):
        await mirror.changes()


FEED = """<project><releases>
<release><version>6.3.2</version><release_link>https://www.drupal.org/project/webform/releases/6.3.2</release_link>
 <date>1767225600</date><terms><term><name>Release type</name><value>Bug fixes</value></term></terms></release>
<release><version>6.3.1</version><terms><term><name>Release type</name><value>Security update</value></term></terms></release>
<release><version>6.3.0</version><terms><term><name>Release type</name><value>New features</value></term></terms></release>
</releases></project>"""


def test_release_feed_flags_security_release_skipped_over():
    info = drupal_org.parse_release_feed(FEED, PackageChange("drupal/webform", "6.3.0", "6.3.2", "contrib"))
    assert info.found and info.release_types == ["Bug fixes"] and info.date
    assert info.security and info.skipped_security_releases == ["6.3.1"]
    drupal_org._rule_summary(info)
    assert "1 security release(s)" in info.summary and "6.3.1" in info.summary


def test_version_normalisation():
    assert drupal_org.versions_match("8.x-1.5", "1.5.0")
    assert drupal_org.versions_match("11.3.2", "11.3.2")
    assert not drupal_org.versions_match("11.3.1", "11.3.2")
    assert not drupal_org.versions_match(None, "1.0")


def test_extract_notes_strips_markup():
    html = "<html><body><nav>menu</nav><div class='field--name-body'><p>Fixes SA-CORE-2026-001</p><script>x()</script></div></body></html>"
    assert drupal_org.extract_notes(html) == "Fixes SA-CORE-2026-001"


def test_llm_extract_json_and_unavailable():
    assert llm.extract_json('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}
    assert llm.extract_json('prefix {"a": {"b": 2}} trailing') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        llm.extract_json("no json here")
    assert not llm.available("smart")


async def test_llm_complete_json_retries_on_bad_reply(monkeypatch):
    from pydantic import BaseModel

    class Out(BaseModel):
        n: int

    monkeypatch.setattr(llm.settings, "model_smart", "openai/gpt-test")
    monkeypatch.setenv("OPENAI_API_KEY", "x")
    replies = iter(['{"n": "not a number"}', '{"n": 7}'])

    async def fake(model, messages):
        return next(replies)

    monkeypatch.setattr(llm, "_complete", fake)
    assert (await llm.complete_json(Out, "sys", "user")).n == 7
