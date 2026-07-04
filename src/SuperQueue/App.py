#!/usr/bin/env python3
from __future__ import annotations

import argparse
import curses
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
import threading
import textwrap
import time
import uuid
from pathlib import Path

try:
    from . import __version__
except ImportError:
    __version__ = "0.0.0"

HOME = Path.home()
CONFIG_DIR = HOME / ".config/superqueue"
DATA_DIR = HOME / ".local/share/superqueue"
LOG_DIR = DATA_DIR / "logs"
JOBS_DIR = DATA_DIR / "jobs"
CONFIG_FILE = CONFIG_DIR / "config.json"
STATE_FILE = DATA_DIR / "state.json"
ISSUES_FILE = DATA_DIR / "issues.json"
MARKER = "SUPERQUEUE"
ISSUE_JSON_FIELDS = "number,title,url,createdAt,updatedAt,labels,assignees,comments,projectItems"
COMMANDS = [
    ("/refresh 20m", "Set auto-refresh interval in minutes"),
    ("/refresh-now", "Refresh GitHub issues immediately"),
    ("/agent gpt", "Send future tasks to GPT/Codex"),
    ("/agent claude", "Send future tasks to Claude Code"),
    ("/scheduler on", "Allow cron job creation"),
    ("/scheduler off", "Block new cron job creation"),
    ("/clear-crons", "List and cancel SuperQueue cron jobs"),
    ("/add owner/repo", "Add a GitHub repository to the issue list"),
    ("/add repo-name", "Browse repos from the logged-in GitHub account"),
    ("/add-detected", "Add a detected local repo clone"),
    ("/remove owner/repo", "Hide a repository from the issue list"),
    ("/sort date", "Sort by recently updated date"),
    ("/sort repo", "Sort by repository and issue number"),
    ("/sort title", "Sort by title"),
    ("/sort created", "Sort by creation date"),
    ("/repos", "Show active repositories"),
]


def ensure_dirs() -> None:
    for path in (CONFIG_DIR, DATA_DIR, LOG_DIR, JOBS_DIR):
        path.mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def run(cmd: list[str], cwd: str | None = None, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, check=check)


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


def default_config() -> dict:
    return {
        "refresh_minutes": 20,
        "scheduler_enabled": True,
        "agent": "gpt",
        "sort": "date",
        "section_by_repo": True,
        "repos": [],
        "removed_repos": [],
        "last_refresh": None,
    }


def load_config() -> dict:
    ensure_dirs()
    cfg = default_config()
    cfg.update(load_json(CONFIG_FILE, {}))
    return cfg


def save_config(cfg: dict) -> None:
    save_json(CONFIG_FILE, cfg)


def load_state() -> dict:
    state = {"scheduled": {}, "runs": [], "last_message": ""}
    state.update(load_json(STATE_FILE, {}))
    return state


def save_state(state: dict) -> None:
    save_json(STATE_FILE, state)


def log(line: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with (LOG_DIR / "superqueue.log").open("a") as f:
        f.write(f"{now_iso()} {line}\n")


def parse_github_remote(url: str) -> str | None:
    url = url.strip()
    patterns = [
        r"github\.com[:/](?P<owner>[^/]+)/(?P<repo>[^/.]+)(?:\.git)?$",
        r"https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/.]+)(?:\.git)?$",
    ]
    for pattern in patterns:
        m = re.search(pattern, url)
        if m:
            return f"{m.group('owner')}/{m.group('repo')}"
    return None


def discover_git_repos(root: Path = HOME) -> list[dict]:
    skip = {".cache", ".local", ".npm", ".cargo", ".rustup", ".ollama", ".claude", ".codex", "node_modules", ".venv", "venv"}
    found: list[dict] = []
    for dirpath, dirnames, _files in os.walk(root):
        path = Path(dirpath)
        rel_parts = set(path.relative_to(root).parts) if path != root else set()
        if rel_parts & skip:
            dirnames[:] = []
            continue
        if len(path.relative_to(root).parts) > 4:
            dirnames[:] = []
            continue
        if ".git" in dirnames:
            remote = run(["git", "-C", str(path), "remote", "get-url", "origin"]).stdout.strip()
            slug = parse_github_remote(remote)
            if slug:
                found.append({"slug": slug, "path": str(path), "remote": remote})
            dirnames[:] = [d for d in dirnames if d != ".git"]
    return sorted({r["slug"]: r for r in found}.values(), key=lambda r: r["slug"].lower())


def initial_repos(cfg: dict) -> list[dict]:
    discovered = discover_git_repos()
    discovered_by_slug = {repo["slug"]: repo for repo in discovered}
    removed = set(cfg.get("removed_repos", []))
    manual = cfg.get("repos") or []
    merged: dict[str, dict] = {}
    for item in manual:
        if isinstance(item, str):
            if item not in removed:
                local = discovered_by_slug.get(item, {})
                merged.setdefault(item, {"slug": item, "path": local.get("path", "")})
        elif isinstance(item, dict) and item.get("slug") not in removed:
            local = discovered_by_slug.get(item["slug"], {})
            if not item.get("path") and local.get("path"):
                item = {**item, "path": local["path"]}
            merged[item["slug"]] = item
    cfg["repos"] = sorted(merged.values(), key=lambda r: r["slug"].lower())
    return cfg["repos"]


def refresh_issues(cfg: dict) -> list[dict]:
    repos = cfg.get("repos") or initial_repos(cfg)
    issues: list[dict] = []
    for repo in repos:
        path = repo.get("path")
        if path:
            # Fetch, do not merge. The UI needs fresh remote knowledge without surprising the worktree.
            run(["git", "-C", path, "fetch", "--all", "--prune"])
        p = run([
            "gh", "issue", "list",
            "--repo", repo["slug"],
            "--state", "open",
            "--limit", "100",
            "--json", ISSUE_JSON_FIELDS,
        ])
        if p.returncode != 0:
            log(f"issue-refresh-failed repo={repo['slug']} stderr={p.stderr.strip()}")
            continue
        for issue in json.loads(p.stdout or "[]"):
            issues.append(prepare_issue(issue, repo, path))
    cfg["last_refresh"] = now_iso()
    save_config(cfg)
    save_json(ISSUES_FILE, issues)
    return issues


def fetch_repo_issues(repo: dict) -> list[dict]:
    path = repo.get("path")
    if path:
        # Fetch, do not merge. The UI needs fresh remote knowledge without surprising the worktree.
        run(["git", "-C", path, "fetch", "--all", "--prune"])
    p = run([
        "gh", "issue", "list",
        "--repo", repo["slug"],
        "--state", "open",
        "--limit", "100",
        "--json", ISSUE_JSON_FIELDS,
    ])
    if p.returncode != 0:
        log(f"issue-refresh-failed repo={repo['slug']} stderr={p.stderr.strip()}")
        return []
    issues: list[dict] = []
    for issue in json.loads(p.stdout or "[]"):
        issues.append(prepare_issue(issue, repo, path))
    return issues


def normalize_project_status(name: str | None) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "", name or "").upper()


def issue_project_status(issue: dict) -> str:
    statuses = []
    for item in issue.get("projectItems") or []:
        status = normalize_project_status((item.get("status") or {}).get("name"))
        if status and status not in statuses:
            statuses.append(status)
    return "/".join(statuses)


def prepare_issue(issue: dict, repo: dict, path: str | None) -> dict:
    clean = dict(issue)
    comments = clean.pop("comments", []) or []
    clean["comment_count"] = len(comments)
    clean["project_status"] = issue_project_status(clean)
    clean.pop("projectItems", None)
    clean["repo"] = repo["slug"]
    clean["repo_path"] = path or ""
    clean["key"] = f"{repo['slug']}#{clean['number']}"
    return clean


def load_issues(cfg: dict, force: bool = False) -> list[dict]:
    cached = load_json(ISSUES_FILE, [])
    last = cfg.get("last_refresh")
    due = force or not cached or not last
    if last and not force:
        try:
            age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last)
            due = age.total_seconds() >= int(cfg.get("refresh_minutes", 20)) * 60
        except Exception:
            due = True
    return refresh_issues(cfg) if due else cached


def refresh_due(cfg: dict, cached: list[dict] | None = None) -> bool:
    if not cfg.get("repos"):
        return False
    last = cfg.get("last_refresh")
    if cached is not None and not cached:
        return True
    if not last:
        return True
    try:
        age = dt.datetime.now(dt.timezone.utc) - dt.datetime.fromisoformat(last)
        return age.total_seconds() >= int(cfg.get("refresh_minutes", 20)) * 60
    except Exception:
        return True


def sort_issues(issues: list[dict], mode: str) -> list[dict]:
    if mode == "title":
        return sorted(issues, key=lambda i: (i["repo"].lower(), i["title"].lower()))
    if mode == "created":
        return sorted(issues, key=lambda i: i.get("createdAt", ""), reverse=True)
    if mode == "repo":
        return sorted(issues, key=lambda i: (i["repo"].lower(), -int(i["number"])))
    return sorted(issues, key=lambda i: i.get("updatedAt") or i.get("createdAt") or "", reverse=True)


def sorted_for_view(issues: list[dict], cfg: dict) -> list[dict]:
    mode = cfg.get("sort", "date")
    if not cfg.get("section_by_repo", True):
        return sort_issues(issues, mode)
    repos = sorted({issue["repo"] for issue in issues}, key=str.lower)
    grouped: list[dict] = []
    for repo in repos:
        grouped.extend(sort_issues([issue for issue in issues if issue["repo"] == repo], mode))
    return grouped


def current_gh_user() -> str | None:
    try:
        p = run(["gh", "api", "user", "--jq", ".login"])
    except OSError:
        return None
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def parse_time_key(value: str | None) -> str:
    return value or ""


def open_issue_count(slug: str) -> str:
    p = run([
        "gh", "issue", "list",
        "--repo", slug,
        "--state", "open",
        "--limit", "100",
        "--json", "number",
    ])
    if p.returncode != 0:
        return "?"
    try:
        count = len(json.loads(p.stdout or "[]"))
    except Exception:
        return "?"
    return "100+" if count >= 100 else str(count)


def account_repos() -> list[dict]:
    user = current_gh_user()
    if not user:
        raise RuntimeError("GitHub is not logged in. Run: gh auth login")
    p = run([
        "gh", "repo", "list", user,
        "--limit", "200",
        "--no-archived",
        "--json", "nameWithOwner,pushedAt,updatedAt,hasIssuesEnabled,visibility,description,url,issues",
    ])
    if p.returncode != 0:
        raise RuntimeError(p.stderr.strip() or "Could not list GitHub repositories")
    local_by_slug = {repo["slug"]: repo for repo in discover_git_repos()}
    repos = []
    for item in json.loads(p.stdout or "[]"):
        slug = item.get("nameWithOwner")
        if not slug:
            continue
        has_issues = bool(item.get("hasIssuesEnabled"))
        local = local_by_slug.get(slug, {})
        issue_total = item.get("issues", {}).get("totalCount")
        repos.append({
            "slug": slug,
            "path": local.get("path", ""),
            "remote": local.get("remote", ""),
            "pushedAt": item.get("pushedAt") or "",
            "updatedAt": item.get("updatedAt") or "",
            "visibility": item.get("visibility") or "",
            "description": item.get("description") or "",
            "url": item.get("url") or "",
            "has_issues": has_issues,
            "open_issues": (
                str(issue_total)
                if has_issues and issue_total is not None
                else (open_issue_count(slug) if has_issues else "off")
            ),
        })
    return sorted(
        repos,
        key=lambda repo: (parse_time_key(repo.get("pushedAt")), parse_time_key(repo.get("updatedAt"))),
        reverse=True,
    )


def cron_lines() -> list[str]:
    p = run(["crontab", "-l"])
    return p.stdout.splitlines() if p.returncode == 0 else []


def install_cron_line(job_id: str, schedule: str, command: str) -> None:
    lines = [line for line in cron_lines() if f"# {MARKER}:{job_id}" not in line]
    lines.append(f"{schedule} {command} # {MARKER}:{job_id}")
    payload = "\n".join(lines).rstrip() + "\n"
    subprocess.run(["crontab", "-"], input=payload, text=True, check=True)


def remove_cron_line(job_id: str) -> None:
    lines = [line for line in cron_lines() if f"# {MARKER}:{job_id}" not in line]
    subprocess.run(["crontab", "-"], input=("\n".join(lines).rstrip() + "\n") if lines else "", text=True, check=True)


def runner_command(job_id: str) -> list[str]:
    return [sys.executable, "-m", "SuperQueue", "--run-job", job_id]


def superqueue_crons() -> list[dict]:
    jobs: list[dict] = []
    for line in cron_lines():
        if f"# {MARKER}:" not in line:
            continue
        job_id = line.rsplit(f"# {MARKER}:", 1)[-1].strip()
        job = load_json(JOBS_DIR / f"{job_id}.json", {})
        issue = job.get("issue", {})
        agent = job.get("agent", "gpt")
        jobs.append({
            "id": job_id,
            "agent": agent,
            "line": line,
            "cron": job.get("cron") or line.split(f"# {MARKER}:", 1)[0].strip(),
            "description": job.get("description", "scheduled"),
            "issue_key": issue.get("key", "unknown issue"),
            "title": issue.get("title", "(missing job file)"),
            "repo": issue.get("repo", ""),
            "job": job,
        })
    return sorted(jobs, key=lambda j: (j["agent"], j["issue_key"], j["id"]))


def cancel_cron_job(job_id: str) -> None:
    remove_cron_line(job_id)
    job_path = JOBS_DIR / f"{job_id}.json"
    job = load_json(job_path, {})
    job["status"] = "canceled"
    job["canceled_at"] = now_iso()
    save_json(job_path, job)
    state = load_state()
    scheduled = state.setdefault("scheduled", {})
    for issue_key, entry in list(scheduled.items()):
        if entry.get("job_id") == job_id:
            scheduled.pop(issue_key, None)
    state["last_message"] = f"Canceled cron {job_id}"
    save_state(state)
    log(f"canceled job={job_id}")


def parse_schedule(text: str) -> tuple[str, str]:
    raw = (text or "4h").strip().lower()
    now = dt.datetime.now()
    if raw in {"", "default"}:
        raw = "4h"
    m = re.fullmatch(r"(\d+)\s*([smhd])", raw)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        seconds = n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
        if seconds < 60:
            seconds = 60
        target = now + dt.timedelta(seconds=seconds)
        return f"{target.minute} {target.hour} {target.day} {target.month} *", f"one-shot at {target:%Y-%m-%d %H:%M}"
    m = re.fullmatch(r"daily\s+(\d{1,2}):(\d{2})", raw)
    if m:
        return f"{int(m.group(2))} {int(m.group(1))} * * *", f"daily at {int(m.group(1)):02d}:{int(m.group(2)):02d}"
    if raw == "hourly":
        return "0 * * * *", "hourly at minute 00"
    m = re.fullmatch(r"hourly\s+:?(\d{1,2})", raw)
    if m:
        return f"{int(m.group(1))} * * * *", f"hourly at minute {int(m.group(1)):02d}"
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})", raw)
    if m:
        target = dt.datetime.strptime(" ".join(m.groups()), "%Y-%m-%d %H %M")
        return f"{target.minute} {target.hour} {target.day} {target.month} *", f"one-shot at {target:%Y-%m-%d %H:%M}"
    if re.fullmatch(r"(\S+\s+){4}\S+", raw):
        return raw, "custom cron expression"
    raise ValueError("Use examples like 4h, 30m, 1d, daily 09:00, hourly :15, or a 5-field cron expression.")


def issue_prompt(issue: dict, agent: str) -> str:
    return textwrap.dedent(f"""
    Start working on this GitHub issue now.

    Repository: {issue['repo']}
    Local path: {issue.get('repo_path') or '(discover from repo name)'}
    Issue: #{issue['number']} {issue['title']}
    URL: {issue['url']}

    First inspect the repo status and issue details. Implement the task if it is actionable,
    run focused verification, and comment on or update the issue with what changed. Do not
    overwrite unrelated user work.
    """).strip()


def create_job(issue: dict, agent: str, schedule_text: str, recurring: bool = False) -> dict:
    cron_expr, desc = parse_schedule(schedule_text)
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "issue": issue,
        "agent": agent,
        "cron": cron_expr,
        "schedule_text": schedule_text or "4h",
        "description": desc,
        "recurring": recurring or desc.startswith(("daily", "hourly")) or desc == "custom cron expression",
        "created_at": now_iso(),
        "status": "scheduled",
    }
    save_json(JOBS_DIR / f"{job_id}.json", job)
    command = " ".join(shlex.quote(part) for part in runner_command(job_id))
    command = f"{command} >> {shlex.quote(str(LOG_DIR / 'jobs.log'))} 2>&1"
    install_cron_line(job_id, cron_expr, command)
    state = load_state()
    state.setdefault("scheduled", {})[issue["key"]] = {"job_id": job_id, "agent": agent, "description": desc, "created_at": now_iso()}
    state["last_message"] = f"Scheduled {issue['key']} for {desc}"
    save_state(state)
    log(f"scheduled job={job_id} issue={issue['key']} agent={agent} cron={cron_expr}")
    return job


def agent_command(agent: str, prompt: str, cwd: str | None) -> list[str]:
    if agent == "claude":
        return ["claude", "--dangerously-skip-permissions", "-p", prompt]
    # "GPT" means local Codex/GPT CLI on this machine; fall back to codex if no literal gpt command exists.
    if shutil_which("gpt"):
        return ["gpt", prompt]
    return ["codex", "exec", "--dangerously-bypass-approvals-and-sandbox", prompt]


def shutil_which(name: str) -> str | None:
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(directory) / name
        if candidate.exists() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def start_job_now(issue: dict, agent: str) -> dict:
    job_id = uuid.uuid4().hex[:12]
    job = {
        "id": job_id,
        "issue": issue,
        "agent": agent,
        "created_at": now_iso(),
        "status": "starting",
        "manual": True,
    }
    save_json(JOBS_DIR / f"{job_id}.json", job)
    subprocess.Popen(runner_command(job_id), start_new_session=True)
    state = load_state()
    state.setdefault("scheduled", {})[issue["key"]] = {"job_id": job_id, "agent": agent, "description": "started now", "created_at": now_iso()}
    state["last_message"] = f"Started {issue['key']} with {agent_label(agent)}"
    save_state(state)
    return job


def run_job(job_id: str) -> int:
    ensure_dirs()
    job_path = JOBS_DIR / f"{job_id}.json"
    job = load_json(job_path, None)
    if not job:
        print(f"SuperQueue: no job {job_id}", file=sys.stderr)
        return 2
    issue = job["issue"]
    agent = job.get("agent", "gpt")
    cwd = issue.get("repo_path") or str(HOME)
    prompt = issue_prompt(issue, agent)
    cmd = agent_command(agent, prompt, cwd)
    state = load_state()
    run_rec = {"job_id": job_id, "agent": agent, "issue": issue["key"], "title": issue["title"], "repo": issue["repo"], "status": "running", "started_at": now_iso()}
    state.setdefault("runs", []).insert(0, run_rec)
    state["runs"] = state["runs"][:30]
    save_state(state)
    job["status"] = "running"
    job["started_at"] = now_iso()
    job["command"] = cmd
    save_json(job_path, job)
    log(f"running job={job_id} issue={issue['key']} agent={agent} cwd={cwd}")
    try:
        with (LOG_DIR / f"{job_id}.log").open("a") as f:
            proc = subprocess.run(cmd, cwd=cwd if Path(cwd).exists() else None, text=True, stdout=f, stderr=subprocess.STDOUT)
        code = proc.returncode
    except Exception as exc:
        code = 99
        with (LOG_DIR / f"{job_id}.log").open("a") as f:
            f.write(f"SuperQueue runner failed: {exc}\n")
    job["status"] = "done" if code == 0 else "failed"
    job["exit_code"] = code
    job["finished_at"] = now_iso()
    save_json(job_path, job)
    state = load_state()
    for rec in state.get("runs", []):
        if rec.get("job_id") == job_id:
            rec["status"] = job["status"]
            rec["finished_at"] = job["finished_at"]
            rec["exit_code"] = code
            break
    save_state(state)
    if not job.get("recurring") and not job.get("manual"):
        remove_cron_line(job_id)
        scheduled = state.setdefault("scheduled", {})
        for issue_key, entry in list(scheduled.items()):
            if entry.get("job_id") == job_id:
                scheduled.pop(issue_key, None)
        save_state(state)
    log(f"finished job={job_id} status={job['status']} code={code}")
    return code


def agent_label(agent: str) -> str:
    return "Claude Code" if agent == "claude" else "GPT/Codex"


class App:
    def __init__(self, stdscr):
        self.stdscr = stdscr
        self.cfg = load_config()
        initial_repos(self.cfg)
        save_config(self.cfg)
        self.issues = load_json(ISSUES_FILE, [])
        self.state = load_state()
        self.rows = []
        self.selected = 0
        self.offset = 0
        self.message = self.state.get("last_message", "Ready")
        self.refreshing = False
        self.refresh_status = ""
        self.refresh_index = 0
        self.refresh_total = 0
        self.refresh_lock = threading.Lock()
        self.spinner = "|/-\\"
        self.gh_user = current_gh_user()
        if refresh_due(self.cfg, self.issues):
            self.start_refresh("Auto-refreshing")

    def start_refresh(self, reason: str = "Refreshing") -> None:
        if self.refreshing:
            self.message = f"Refresh already running: {self.refresh_status}"
            return
        repos = list(self.cfg.get("repos") or initial_repos(self.cfg))
        if not repos:
            self.message = "No repositories configured"
            return
        self.refreshing = True
        self.refresh_total = len(repos)
        self.refresh_index = 0
        self.refresh_status = f"{reason}: starting"
        self.message = self.refresh_status

        def worker() -> None:
            by_repo = {repo["slug"]: [issue for issue in self.issues if issue.get("repo") == repo["slug"]] for repo in repos}
            try:
                for idx, repo in enumerate(repos, start=1):
                    with self.refresh_lock:
                        self.refresh_index = idx
                        self.refresh_status = f"Refreshing {idx}/{len(repos)} {repo['slug']}"
                    repo_issues = fetch_repo_issues(repo)
                    by_repo[repo["slug"]] = repo_issues
                    merged: list[dict] = []
                    for configured in repos:
                        merged.extend(by_repo.get(configured["slug"], []))
                    with self.refresh_lock:
                        self.issues = merged
                    save_json(ISSUES_FILE, merged)
                self.cfg["last_refresh"] = now_iso()
                save_config(self.cfg)
                with self.refresh_lock:
                    self.refresh_status = f"Refresh complete: {sum(len(v) for v in by_repo.values())} open issues"
                    self.message = self.refresh_status
            finally:
                with self.refresh_lock:
                    self.refreshing = False

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def issue_positions(rows: list[dict]) -> list[int]:
        return [i for i, r in enumerate(rows) if r["type"] == "issue"]

    def clamp_issue_selection(self) -> None:
        positions = self.issue_positions(self.rows)
        if not positions:
            self.selected = 0
            self.offset = 0
            return
        if self.selected not in positions:
            candidates = [i for i in positions if i >= self.selected]
            self.selected = candidates[0] if candidates else positions[-1]
        self.selected = max(positions[0], min(self.selected, positions[-1]))

    @staticmethod
    def move_in_positions(current: int, positions: list[int], delta: int) -> int:
        if not positions:
            return 0
        if current not in positions:
            candidates = [i for i in positions if i >= current]
            return candidates[0] if candidates else positions[-1]
        idx = positions.index(current)
        idx = max(0, min(len(positions) - 1, idx + delta))
        return positions[idx]

    def rebuild_rows(self):
        self.state = load_state()
        scheduled = self.state.get("scheduled", {})
        rows = []
        last_repo = None
        for issue in sorted_for_view(self.issues, self.cfg):
            if self.cfg.get("section_by_repo", True) and issue["repo"] != last_repo:
                rows.append({"type": "section", "text": issue["repo"]})
                last_repo = issue["repo"]
            tag = " (Scheduled)" if issue["key"] in scheduled else ""
            status = f" ({issue['project_status']})" if issue.get("project_status") else ""
            comments = issue.get("comment_count")
            comment_tag = f" x{comments}" if isinstance(comments, int) else ""
            rows.append({"type": "issue", "issue": issue, "text": f"#{issue['number']} {issue['title']}{status}{comment_tag}{tag}"})
        self.rows = rows
        self.clamp_issue_selection()

    def draw(self):
        self.rebuild_rows()
        self.stdscr.erase()
        h, w = self.stdscr.getmaxyx()
        refresh_label = f"{self.cfg.get('refresh_minutes',20)}m"
        if self.refreshing:
            refresh_label = f"{self.spinner[int(time.time() * 4) % len(self.spinner)]} {self.refresh_status}"
        title = f"SuperQueue  |  Agent: {agent_label(self.cfg.get('agent','gpt'))}  |  Refresh: {refresh_label}  |  Sort: {self.cfg.get('sort','date')}"
        self.stdscr.addnstr(0, 0, title, w - 1, curses.A_REVERSE)
        help_line = "Navigate: Up/Down or j/k  Enter task menu  / command palette  r refresh  a agent  s sort  q quit"
        self.stdscr.addnstr(1, 0, help_line, w - 1)
        visible_h = max(1, h - 5)
        if self.selected < self.offset:
            self.offset = self.selected
        if self.selected >= self.offset + visible_h:
            self.offset = self.selected - visible_h + 1
        for rel_idx, row in enumerate(self.rows[self.offset:self.offset + visible_h]):
            y = rel_idx + 2
            abs_idx = self.offset + rel_idx
            attr = curses.A_NORMAL
            if row["type"] == "section":
                attr = curses.A_BOLD
                text = f"  [{row['text']}]"
            else:
                issue = row["issue"]
                scheduled = issue["key"] in self.state.get("scheduled", {})
                text = "  " + row["text"]
                if scheduled:
                    attr |= curses.A_DIM
                if abs_idx == self.selected:
                    attr |= curses.A_REVERSE
            self.stdscr.addnstr(y, 0, text, w - 1, attr)
        if not self.rows:
            visible_repos = self.cfg.get("repos") or []
            if not visible_repos:
                empty_lines = [
                    "No repositories are visible yet.",
                    "Press / then choose /add repo-name to browse repositories from the logged-in GitHub account.",
                    "Use /add-detected to restore a local clone found under your home directory.",
                    "If GitHub is not logged in, run gh auth login in a terminal, then reopen SuperQueue.",
                ]
                if self.gh_user:
                    empty_lines[-1] = f"Logged in as {self.gh_user}. Use /add repo-name to pick repos and show issue counts."
            else:
                empty_lines = [
                    "No open issues are cached for the configured repositories.",
                    "Press r or use /refresh-now to pull issues from GitHub.",
                    "Use /add repo-name for more account repos or /remove owner/repo to hide one.",
                ]
            for idx, line in enumerate(empty_lines[:visible_h]):
                self.stdscr.addnstr(3 + idx, 2, line, max(1, w - 4), curses.A_DIM if idx else curses.A_BOLD)
        runs = self.state.get("runs", [])[:2]
        run_text = "Status: " + (" | ".join(f"{agent_label(r.get('agent','gpt'))}: {r.get('issue')} {r.get('status')}" for r in runs) or "No active/recent tasks")
        self.stdscr.addnstr(h - 2, 0, run_text, w - 1, curses.A_REVERSE)
        bottom_msg = self.refresh_status if self.refreshing else self.message
        self.stdscr.addnstr(h - 1, 0, bottom_msg[:w - 1], w - 1)
        self.stdscr.refresh()

    def prompt(self, lines: list[str], default: str = "") -> str | None:
        h, w = self.stdscr.getmaxyx()
        box_h = min(h - 2, max(8, len(lines) + 4))
        box_w = min(w - 4, 92)
        y = max(1, (h - box_h) // 2)
        x = max(2, (w - box_w) // 2)
        win = curses.newwin(box_h, box_w, y, x)
        win.border()
        for i, line in enumerate(lines[:box_h - 4], start=1):
            win.addnstr(i, 2, line, box_w - 4)
        win.addnstr(box_h - 2, 2, "> " + default, box_w - 4, curses.A_REVERSE)
        curses.echo()
        win.move(box_h - 2, 4 + len(default))
        try:
            value = win.getstr().decode().strip()
        except KeyboardInterrupt:
            value = ""
        curses.noecho()
        return value or default

    def current_issue(self) -> dict | None:
        if not self.rows:
            return None
        row = self.rows[self.selected]
        return row.get("issue") if row["type"] == "issue" else None

    def item_menu(self):
        issue = self.current_issue()
        if not issue:
            return
        lines = [
            f"{issue['repo']}#{issue['number']}: {issue['title']}",
            "",
            "Enter action:",
            "  n = start now with current agent",
            "  s = schedule default one-shot for 4h from now",
            "  c = custom schedule",
            "  q = cancel",
            "",
            "Cron time examples: 4h, 30m, 1d, daily 09:00, hourly :15, or */20 * * * *.",
            "Seconds example: 90s works, but cron has minute granularity, so sub-minute times round up.",
        ]
        choice = (self.prompt(lines, "s") or "q").lower()
        if choice.startswith("n"):
            start_job_now(issue, self.cfg.get("agent", "gpt"))
            self.message = f"Started {issue['key']}"
        elif choice.startswith("s"):
            if not self.cfg.get("scheduler_enabled", True):
                self.message = "Scheduler is off. Use /scheduler on first."
                return
            job = create_job(issue, self.cfg.get("agent", "gpt"), "4h")
            self.message = f"Scheduled {issue['key']} for {job['description']}"
        elif choice.startswith("c"):
            if not self.cfg.get("scheduler_enabled", True):
                self.message = "Scheduler is off. Use /scheduler on first."
                return
            value = self.prompt(lines + ["", "Custom schedule:"], "4h")
            try:
                job = create_job(issue, self.cfg.get("agent", "gpt"), value or "4h")
                self.message = f"Scheduled {issue['key']} for {job['description']}"
            except Exception as exc:
                self.message = f"Schedule failed: {exc}"

    def command_palette(self):
        h, w = self.stdscr.getmaxyx()
        box_h = min(h - 2, 17)
        box_w = min(w - 4, 100)
        y = max(1, (h - box_h) // 2)
        x = max(2, (w - box_w) // 2)
        buffer = "/"
        selected = 0
        offset = 0

        def matches():
            needle = buffer.lower().strip()
            if needle in {"", "/"}:
                return COMMANDS
            return [cmd for cmd in COMMANDS if cmd[0].lower().startswith(needle) or needle in cmd[0].lower() or needle.lstrip("/") in cmd[1].lower()]

        while True:
            items = matches() or COMMANDS
            selected = max(0, min(selected, len(items) - 1))
            visible_h = box_h - 6
            if selected < offset:
                offset = selected
            if selected >= offset + visible_h:
                offset = selected - visible_h + 1
            win = curses.newwin(box_h, box_w, y, x)
            win.keypad(True)
            win.border()
            win.addnstr(1, 2, "Command Palette", box_w - 4, curses.A_BOLD)
            win.addnstr(2, 2, "Type to filter. Up/Down selects. Tab completes highlighted. Enter runs. Esc cancels.", box_w - 4)
            win.addnstr(3, 2, "> " + buffer, box_w - 4, curses.A_REVERSE)
            for rel_idx, (cmd, desc) in enumerate(items[offset:offset + visible_h]):
                row = rel_idx + 5
                abs_idx = offset + rel_idx
                attr = curses.A_REVERSE if abs_idx == selected else curses.A_NORMAL
                win.addnstr(row, 2, f"{cmd:<24} {desc}", box_w - 4, attr)
            win.refresh()
            ch = win.getch()
            if ch in (27,):
                self.message = "Command canceled"
                return
            if ch in (curses.KEY_UP,):
                selected = max(0, selected - 1)
            elif ch in (curses.KEY_DOWN,):
                selected = min(len(items) - 1, selected + 1)
            elif ch in (9,):
                buffer = items[selected][0]
            elif ch in (10, 13):
                value = buffer.strip()
                if value in {"", "/"}:
                    value = items[selected][0]
                self.execute_command(value)
                return
            elif ch in (curses.KEY_BACKSPACE, 127, 8):
                buffer = buffer[:-1] if len(buffer) > 1 else "/"
            elif 32 <= ch <= 126:
                buffer += chr(ch)

    def clear_crons_menu(self):
        selected = 0
        offset = 0
        while True:
            crons = superqueue_crons()
            rows: list[dict] = []
            for agent in ("gpt", "claude"):
                agent_jobs = [job for job in crons if job["agent"] == agent]
                if agent_jobs:
                    rows.append({"type": "section", "text": agent_label(agent)})
                    for job in agent_jobs:
                        rows.append({"type": "job", "job": job})
            job_positions = [i for i, row in enumerate(rows) if row["type"] == "job"]
            if not job_positions:
                rows = [{"type": "empty", "text": "No SuperQueue cron jobs are currently installed."}]
                selected = 0
            elif selected not in job_positions:
                selected = job_positions[0]
            h, w = self.stdscr.getmaxyx()
            box_h = min(h - 2, max(12, h - 4))
            box_w = min(w - 4, 112)
            y = max(1, (h - box_h) // 2)
            x = max(2, (w - box_w) // 2)
            visible_h = box_h - 6
            if selected < offset:
                offset = selected
            if selected >= offset + visible_h:
                offset = selected - visible_h + 1
            offset = max(0, min(offset, max(0, len(rows) - visible_h)))
            win = curses.newwin(box_h, box_w, y, x)
            win.keypad(True)
            win.border()
            win.addnstr(1, 2, "Clear SuperQueue Crons", box_w - 4, curses.A_BOLD)
            win.addnstr(2, 2, "Navigate with Up/Down. Press Enter to cancel/delete highlighted cron. q or Esc closes this menu.", box_w - 4)
            for rel_idx, row in enumerate(rows[offset:offset + visible_h]):
                screen_y = rel_idx + 4
                abs_idx = offset + rel_idx
                if row["type"] == "section":
                    win.addnstr(screen_y, 2, f"[{row['text']}]", box_w - 4, curses.A_BOLD)
                elif row["type"] == "empty":
                    win.addnstr(screen_y, 2, row["text"], box_w - 4)
                else:
                    job = row["job"]
                    attr = curses.A_REVERSE if abs_idx == selected else curses.A_NORMAL
                    text = f"{job['id']}  {job['issue_key']}  {job['description']}  {job['title']}"
                    win.addnstr(screen_y, 2, text, box_w - 4, attr)
            win.addnstr(box_h - 2, 2, "Enter cancels selected cron only. Other crontab lines are never touched.", box_w - 4, curses.A_REVERSE)
            win.refresh()
            ch = win.getch()
            if ch in (27, ord("q")):
                self.message = "Cron menu closed"
                return
            if not job_positions:
                continue
            if ch == curses.KEY_UP:
                selected = self.move_in_positions(selected, job_positions, -1)
            elif ch == curses.KEY_DOWN:
                selected = self.move_in_positions(selected, job_positions, 1)
            elif ch in (10, 13):
                row = rows[selected]
                job = row["job"]
                cancel_cron_job(job["id"])
                self.state = load_state()
                self.message = f"Canceled {job['issue_key']}"

    def repo_selector_menu(self, title: str, items: list[dict], empty: str) -> dict | None:
        selected = 0
        offset = 0
        while True:
            h, w = self.stdscr.getmaxyx()
            box_h = min(h - 2, max(12, h - 4))
            box_w = min(w - 4, 112)
            y = max(1, (h - box_h) // 2)
            x = max(2, (w - box_w) // 2)
            visible_h = box_h - 6
            selected = max(0, min(selected, max(0, len(items) - 1)))
            if selected < offset:
                offset = selected
            if selected >= offset + visible_h:
                offset = selected - visible_h + 1
            offset = max(0, min(offset, max(0, len(items) - visible_h)))
            win = curses.newwin(box_h, box_w, y, x)
            win.keypad(True)
            win.border()
            win.addnstr(1, 2, title, box_w - 4, curses.A_BOLD)
            win.addnstr(2, 2, "Navigate with Up/Down. Enter selects. q or Esc cancels. Selection does not affect the task list until Enter.", box_w - 4)
            if not items:
                win.addnstr(4, 2, empty, box_w - 4)
            for rel_idx, item in enumerate(items[offset:offset + visible_h]):
                row = rel_idx + 4
                abs_idx = offset + rel_idx
                attr = curses.A_REVERSE if abs_idx == selected else curses.A_NORMAL
                meta_parts = []
                if "open_issues" in item:
                    meta_parts.append(f"issues:{item.get('open_issues')}")
                if item.get("visibility"):
                    meta_parts.append(str(item["visibility"]).lower())
                if item.get("pushedAt"):
                    meta_parts.append("pushed:" + item["pushedAt"][:10])
                if item.get("path"):
                    meta_parts.append(item["path"])
                if not meta_parts:
                    meta_parts.append("manual/account repo")
                win.addnstr(row, 2, f"{item['slug']:<42} {'  '.join(meta_parts)}", box_w - 4, attr)
            win.addnstr(box_h - 2, 2, "Enter confirms highlighted repo. This popup owns input until it closes.", box_w - 4, curses.A_REVERSE)
            win.refresh()
            ch = win.getch()
            if ch in (27, ord("q")):
                return None
            if not items:
                continue
            if ch == curses.KEY_UP:
                selected = max(0, selected - 1)
            elif ch == curses.KEY_DOWN:
                selected = min(len(items) - 1, selected + 1)
            elif ch in (10, 13):
                return items[selected]

    def hidden_detected_repos(self) -> list[dict]:
        visible = {repo["slug"] for repo in self.cfg.get("repos", [])}
        discovered = discover_git_repos()
        return [repo for repo in discovered if repo["slug"] not in visible]

    def add_repo_menu(self) -> None:
        self.message = "Loading GitHub account repositories..."
        try:
            visible = {repo["slug"] for repo in self.cfg.get("repos", [])}
            repos = [repo for repo in account_repos() if repo["slug"] not in visible]
            self.gh_user = current_gh_user()
        except Exception as exc:
            self.message = str(exc)
            return
        picked = self.repo_selector_menu(
            "Add GitHub Account Repository",
            repos,
            "No account repositories are available to add. Use /add-detected for local clones or gh auth login if needed.",
        )
        if not picked:
            self.message = "Add repo canceled"
            return
        self.add_repo(picked)

    def add_detected_repo_menu(self) -> None:
        hidden = self.hidden_detected_repos()
        picked = self.repo_selector_menu(
            "Add Detected Repository",
            hidden,
            "No hidden detected local repositories. Use /add repo-name to browse GitHub account repos.",
        )
        if not picked:
            self.message = "Add repo canceled"
            return
        self.add_repo(picked)

    def add_repo(self, picked: dict) -> None:
        slug = picked["slug"]
        self.cfg.setdefault("removed_repos", [])
        self.cfg["removed_repos"] = [repo for repo in self.cfg["removed_repos"] if repo != slug]
        self.cfg.setdefault("repos", [])
        self.cfg["repos"] = [repo for repo in self.cfg["repos"] if repo.get("slug") != slug]
        self.cfg["repos"].append({
            "slug": slug,
            "path": picked.get("path", ""),
            "remote": picked.get("remote", ""),
        })
        self.cfg["repos"] = sorted(self.cfg["repos"], key=lambda repo: repo["slug"].lower())
        save_config(self.cfg)
        self.message = f"Added {slug}; refreshing that repo"
        self.start_refresh("Refreshing after add")

    def remove_repo_menu(self) -> None:
        repos = list(self.cfg.get("repos", []))
        picked = self.repo_selector_menu(
            "Remove/Hide Repository",
            repos,
            "No visible repositories are configured.",
        )
        if not picked:
            self.message = "Remove repo canceled"
            return
        self.remove_repo(picked["slug"])

    def remove_repo(self, slug: str) -> None:
        self.cfg["removed_repos"] = sorted(set(self.cfg.get("removed_repos", []) + [slug]))
        self.cfg["repos"] = [repo for repo in self.cfg.get("repos", []) if repo.get("slug") != slug]
        save_config(self.cfg)
        self.issues = [issue for issue in self.issues if issue["repo"] != slug]
        save_json(ISSUES_FILE, self.issues)
        self.rebuild_rows()
        self.message = f"Removed {slug}; use /add for account repos or /add-detected for local clones"

    def execute_command(self, value: str):
        if not value:
            return
        parts = value.strip().split()
        cmd = parts[0].lstrip("/")
        args = parts[1:]
        try:
            if cmd == "refresh":
                raw = args[0] if args else "20m"
                m = re.fullmatch(r"(\d+)\s*m?", raw)
                if not m:
                    raise ValueError("Use minutes, e.g. /refresh 20m")
                self.cfg["refresh_minutes"] = int(m.group(1))
                save_config(self.cfg)
                self.message = f"Refresh interval set to {self.cfg['refresh_minutes']}m"
            elif cmd == "refresh-now":
                self.start_refresh("Manual refresh")
            elif cmd == "agent":
                if not args or args[0] not in {"gpt", "claude"}:
                    raise ValueError("Use /agent gpt or /agent claude")
                self.cfg["agent"] = args[0]
                save_config(self.cfg)
                self.message = f"Agent set to {agent_label(args[0])}"
            elif cmd == "scheduler":
                if not args or args[0] not in {"on", "off"}:
                    raise ValueError("Use /scheduler on or /scheduler off")
                self.cfg["scheduler_enabled"] = args[0] == "on"
                save_config(self.cfg)
                self.message = f"Scheduler {args[0]}"
            elif cmd == "clear-crons":
                self.clear_crons_menu()
            elif cmd == "add":
                if not args or args[0] in {"owner/repo", "repo-name", "repo"}:
                    self.add_repo_menu()
                    return
                slug = args[0]
                if "/" not in slug:
                    user = current_gh_user()
                    if not user:
                        raise ValueError("Could not determine GitHub login; use /add owner/repo")
                    slug = f"{user}/{slug}"
                self.cfg.setdefault("removed_repos", [])
                self.cfg["removed_repos"] = [r for r in self.cfg["removed_repos"] if r != slug]
                self.cfg.setdefault("repos", [])
                if not any(r.get("slug") == slug for r in self.cfg["repos"] if isinstance(r, dict)):
                    local = {repo["slug"]: repo for repo in discover_git_repos()}.get(slug, {})
                    self.cfg["repos"].append({
                        "slug": slug,
                        "path": local.get("path", ""),
                        "remote": local.get("remote", ""),
                    })
                save_config(self.cfg)
                self.message = f"Added {slug}; refreshing"
                self.start_refresh("Refreshing after add")
            elif cmd in {"add-detected", "detected"}:
                self.add_detected_repo_menu()
            elif cmd == "remove":
                if not args or args[0] in {"owner/repo", "repo-name", "repo"}:
                    self.remove_repo_menu()
                    return
                slug = args[0]
                self.remove_repo(slug)
            elif cmd == "sort":
                if not args or args[0] not in {"date", "repo", "title", "created"}:
                    raise ValueError("Use /sort date|repo|title|created")
                self.cfg["sort"] = args[0]
                save_config(self.cfg)
                self.message = f"Sort set to {args[0]}"
            elif cmd == "repos":
                self.message = ", ".join(r["slug"] for r in self.cfg.get("repos", []))[:200]
            else:
                self.message = "Unknown command"
        except Exception as exc:
            self.message = str(exc)

    def loop(self):
        curses.curs_set(0)
        self.stdscr.keypad(True)
        self.stdscr.timeout(200)
        while True:
            if not self.refreshing and refresh_due(self.cfg, self.issues):
                self.start_refresh("Auto-refreshing")
            self.draw()
            ch = self.stdscr.getch()
            if ch == -1:
                continue
            issue_positions = self.issue_positions(self.rows)
            if ch in (ord("q"), 27):
                break
            if ch in (curses.KEY_DOWN, ord("j")) and issue_positions:
                self.selected = self.move_in_positions(self.selected, issue_positions, 1)
            elif ch in (curses.KEY_UP, ord("k")) and issue_positions:
                self.selected = self.move_in_positions(self.selected, issue_positions, -1)
            elif ch in (10, 13):
                self.item_menu()
            elif ch == ord("r"):
                self.start_refresh("Manual refresh")
            elif ch == ord("/"):
                self.command_palette()
            elif ch == ord("a"):
                self.cfg["agent"] = "claude" if self.cfg.get("agent") == "gpt" else "gpt"
                save_config(self.cfg)
                self.message = f"Agent set to {agent_label(self.cfg['agent'])}"
            elif ch == ord("s"):
                order = ["date", "repo", "title", "created"]
                self.cfg["sort"] = order[(order.index(self.cfg.get("sort", "date")) + 1) % len(order)]
                save_config(self.cfg)
                self.message = f"Sort set to {self.cfg['sort']}"


def main() -> int:
    parser = argparse.ArgumentParser(description="SuperQueue GitHub issue scheduler")
    parser.add_argument("--version", action="version", version=f"SuperQueue {__version__}")
    parser.add_argument("--run-job", help="Run a scheduled job id")
    parser.add_argument("--refresh", action="store_true", help="Refresh issue cache and exit")
    args = parser.parse_args()
    ensure_dirs()
    if args.run_job:
        return run_job(args.run_job)
    if args.refresh:
        cfg = load_config()
        initial_repos(cfg)
        refresh_issues(cfg)
        return 0
    curses.wrapper(lambda stdscr: App(stdscr).loop())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
