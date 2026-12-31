"""Runs only the tests again that failed in an earlier run, and says what is fixed now."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import dsl
from .agents.base import AGENT_NAMES, AgentResult, case_findings, record_case, run_and_learn
from .config import get_credentials
from .executor import CaseResult

WHOLE = ("custom", "repdata", "health", "forms", "catalog", "features", "rewards", "content")  # these areas cannot test a single page only


@dataclass
class RerunPlan:
    issues: list[dict] = field(default_factory=list)
    cases: list[dict] = field(default_factory=list)          # tests with saved steps: exactly the same steps run again
    areas: dict[str, list[str]] = field(default_factory=dict)  # checks without saved steps: the area runs again on these pages
    envs: list[str] = field(default_factory=list)
    git: bool = False
    without_steps: int = 0


def make(rep: dict, only_issue_id: str | None = None) -> RerunPlan:
    """`rep` has the decisions of the testers in it: known issues and false positives are not repeated.
    When `only_issue_id` is given, only that single issue is re-tested."""
    view = rep["view"]
    candidates = [i for i in view["issues"] if i["severity"] != "info"] + list(view.get("tests_to_review") or [])
    if only_issue_id:
        candidates = [i for i in candidates if i.get("id") == only_issue_id]
    plan = RerunPlan(issues=candidates)
    plan.envs = [e for e in rep["envs"] if any(e in i["envs"] for i in plan.issues)]
    for issue in plan.issues:
        for agent, title in issue["sources"]:
            if agent not in AGENT_NAMES:
                continue
            found = [c for c in rep["cases"] if title and c["agent"] == agent and c["title"] == title and c["status"] in ("failed", "inconclusive")]
            if found and all(c.get("replay") for c in found):
                plan.cases += [c for c in found if c not in plan.cases]
            elif found and all(c["source"] == "ai" for c in found):
                plan.without_steps += 1  # written by the AI in a run before the steps were saved
            else:
                pages = plan.areas.setdefault(agent, [])
                pages += [p for p in issue["pages"] if p.startswith("/") and p not in pages]
    if "visual" in plan.areas or any(t.endswith("the same on Dev and Live") for i in plan.issues for _, t in i["sources"]):
        plan.envs = list(rep["envs"])  # these checks compare the two sites
    plan.issues = [i for i in plan.issues if any(a in AGENT_NAMES for a, _ in i["sources"])]
    plan.git = bool(rep.get("changes")) and bool({"changes", "health", "http"} & set(plan.areas))
    return plan


async def replay(site, bm, cases: list[dict], emit) -> list[AgentResult]:
    results: dict[str, AgentResult] = {}
    for env, admin in dict.fromkeys((c["env"], bool(c["replay"]["admin"])) for c in cases):
        session = await bm.session(site, env, label="rerun-admin" if admin else "rerun")
        try:
            problem = ""
            if admin:
                login = await session.login(get_credentials(site.key, env))
                problem = "" if login.ok else login.reason
            for old in (c for c in cases if c["env"] == env and bool(c["replay"]["admin"]) == admin):
                if problem:
                    new = CaseResult(id=old["id"], title=old["title"], kind=old["kind"], env=env, agent=old["agent"], source=old["source"],
                                     status="skipped", reason=problem, expected=old["expected"], severity=old["severity"])
                else:
                    new = await run_and_learn(session, dsl.TestCase.model_validate(old["replay"]["case"]), emit.child(old["agent"], "agents"), agent=old["agent"], source=old["source"])
                res = results.setdefault(old["agent"], AgentResult(agent=old["agent"]))
                res.cases.append(new)
                res.seconds = round(res.seconds + new.seconds, 1)
                if problem:
                    await record_case(emit.child(old["agent"], "agents"), new)
        finally:
            await session.close()
    for res in results.values():
        res.findings = case_findings(res.cases)
        res.summary = f"{len(res.cases)} failed test(s) repeated"
    return list(results.values())


def merge(results: list[AgentResult]) -> list[AgentResult]:
    """The repeated tests and the repeated area belong together in the report."""
    out: dict[str, AgentResult] = {}
    for r in results:
        first = out.setdefault(r.agent, r)
        if first is not r:
            first.cases += r.cases
            first.findings += r.findings
            first.extra |= r.extra
            first.seconds = round(first.seconds + r.seconds, 1)
            first.status = r.status if r.status != "done" else first.status
            first.summary = f"{first.summary}, {r.summary}"
    return list(out.values())


def compare(before: list[dict], rep: dict) -> list[dict]:
    """fixed | still | unclear for every old problem, on Dev and on Live."""
    from .triage import all_issues

    now = {i["key"]: i for i in all_issues(rep["view"])}
    agents = {a["agent"]: a["status"] for a in rep["agents"]}
    out = []
    for issue in before:
        states = {}
        for env in issue["envs"]:
            tests, wanted = [], [(a, t) for a, t in issue["sources"] if t]
            for agent, title in wanted:
                found = [c["status"] for c in rep["cases"] if (c["agent"], c["title"], c["env"]) == (agent, title, env)]
                tests += found or ["skipped"] * (len(wanted) == 1 or not any(c["title"] == title for c in rep["cases"]))
            if env in now.get(issue["key"], {}).get("envs", []) or "failed" in tests:
                states[env] = "still"
            elif any(agents.get(a) != "done" for a, _ in issue["sources"] if a in AGENT_NAMES) or any(t != "passed" for t in tests):
                states[env] = "unclear"  # not tested this time, so nobody can say that it is fixed
            elif any(f["env"] == env and f["category"] == "skipped" and f["agent"] in issue["agents"] for f in rep["findings"]) and not tests:
                states[env] = "unclear"
            else:
                states[env] = "fixed"
        out.append({"title": issue["title"], "priority": issue["priority"], "states": states})
    rank = {"still": 0, "unclear": 1, "fixed": 2}
    return sorted(out, key=lambda x: min(rank[s] for s in x["states"].values()))
