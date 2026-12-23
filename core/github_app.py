"""GitHub App client using `openssl` CLI for RS256 JWT signing (zero crypto Python dependencies).

Read-first by design. Exposes PR commenting, review posting, issue creation, commit statuses,
and release PR opening — intentionally exposes NO merge method.
"""
from __future__ import annotations

import base64
import json
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import secrets, shield

GITHUB_API = "https://api.github.com"

READ_ONLY_PERMS = {"metadata": "read", "contents": "read", "pull_requests": "read"}
READ_CI_PERMS = {**READ_ONLY_PERMS, "actions": "read", "checks": "read", "statuses": "read"}


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def sign_app_jwt(app_id: str, pem_path: str | Path) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode("utf-8"))
    payload = _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode("utf-8"))
    signing_input = f"{header}.{payload}".encode("ascii")
    proc = subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(pem_path)],
        input=signing_input,
        capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"openssl RS256 sign failed: {proc.stderr.decode('utf-8', 'ignore')[:200]}")
    return f"{header}.{payload}.{_b64url(proc.stdout)}"


def _sanitize_payload(data: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in data.items():
        if k in ("body", "title", "message") and isinstance(v, str):
            out[k] = shield.sanitize_output(v, "github")
        elif k == "comments" and isinstance(v, list):
            cleaned = []
            for item in v:
                if isinstance(item, dict) and isinstance(item.get("body"), str):
                    cleaned.append({**item, "body": shield.sanitize_output(item["body"], "github")})
                else:
                    cleaned.append(item)
            out[k] = cleaned
        else:
            out[k] = v
    return out


def is_repo_name(name: str) -> bool:
    """Whether this is `owner/name`. The name becomes a path and a URL."""
    return bool(re.fullmatch(r"[\w.-]+/[\w.-]+", name)) and not {".", ".."} & set(name.split("/"))


class GitHubApp:
    """Least-privilege GitHub App REST/GraphQL client (never merges PRs)."""

    def __init__(
        self,
        app_id: str | None = None,
        installation_id: str | None = None,
        pem_path: str | Path | None = None,
        *,
        user_agent: str = "iris-agent/0.1",
        permissions: dict[str, str] | None = None,
    ) -> None:
        self.app_id = app_id or secrets.get_secret("GITHUB_APP_ID", required=True)
        self.installation_id = installation_id or secrets.get_secret("GITHUB_APP_INSTALLATION_ID", required=True)
        self.pem_path = Path(pem_path or secrets.get_secret("GITHUB_APP_PRIVATE_KEY_PATH", required=True))
        self.user_agent = user_agent
        self.permissions = permissions
        self._cached_token: str = ""
        self._login: str = ""
        self._token_expires_at: float = 0.0

    def token(self) -> str:
        if self._cached_token and time.time() < self._token_expires_at - 120:
            return self._cached_token
        jwt = sign_app_jwt(self.app_id, self.pem_path)
        body = json.dumps({"permissions": self.permissions}).encode("utf-8") if self.permissions else b"{}"
        req = urllib.request.Request(
            f"{GITHUB_API}/app/installations/{self.installation_id}/access_tokens",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {jwt}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": self.user_agent,
            },
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        self._cached_token = data["token"]
        self._token_expires_at = time.time() + 3300
        return self._cached_token

    def login(self) -> str:
        """Login that GitHub shows on comments of this App. An installation token cannot read it."""
        if not self._login:
            req = urllib.request.Request(
                f"{GITHUB_API}/app",
                headers={
                    "Authorization": f"Bearer {sign_app_jwt(self.app_id, self.pem_path)}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                    "User-Agent": self.user_agent,
                },
            )
            with urllib.request.urlopen(req, timeout=20) as resp:
                self._login = f"{json.loads(resp.read().decode('utf-8'))['slug']}[bot]"
        return self._login

    def request(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        *,
        accept: str = "application/vnd.github+json",
    ) -> Any:
        payload = _sanitize_payload(data) if data is not None and method != "GET" else data
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(
            f"{GITHUB_API}{path}",
            data=body,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token()}",
                "Accept": accept,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": self.user_agent,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                if accept == "application/vnd.github+json":
                    return json.loads(raw) if raw else None
                return raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            err_snippet = secrets.redact(exc.read().decode("utf-8", "ignore")[:240])
            raise RuntimeError(f"GitHub API HTTP {exc.code}: {err_snippet}") from exc

    def get_pr(self, repo: str, number: int) -> dict[str, Any]:
        return self.request("GET", f"/repos/{repo}/pulls/{number}")

    def list_open_prs(self, repo: str, *, per_page: int = 30) -> list[dict[str, Any]]:
        return self._get_all_pages(f"/repos/{repo}/pulls?state=open", per_page=per_page, max_pages=100)

    def list_recent_merges(self, repo: str) -> list[dict[str, Any]]:
        from datetime import datetime, timedelta, timezone

        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        rows = self.request("GET", f"/repos/{repo}/pulls?state=closed&sort=updated&direction=desc&per_page=100")
        return [pr for pr in rows if pr.get("merged_at") and datetime.fromisoformat(pr["merged_at"]) >= cutoff]

    def get_source(self, repo: str, sha: str, path: str) -> str:
        encoded = urllib.parse.quote(path, safe="/")
        data = self.request("GET", f"/repos/{repo}/contents/{encoded}?ref={urllib.parse.quote(sha, safe='')}")
        if data.get("type") != "file" or data.get("encoding") != "base64":
            raise ValueError("Source unavailable or too large")
        return base64.b64decode(data["content"]).decode("utf-8-sig")

    def get_pr_diff(self, repo: str, number: int) -> str:
        return self.request("GET", f"/repos/{repo}/pulls/{number}", accept="application/vnd.github.v3.diff")

    def get_pr_files(self, repo: str, number: int, *, per_page: int = 100) -> list[dict[str, Any]]:
        # GitHub lists at most 3000 files per PR (30 pages of 100).
        return self._get_all_pages(f"/repos/{repo}/pulls/{number}/files", per_page=per_page, max_pages=30)

    def get_pr_commits(self, repo: str, number: int, *, per_page: int = 100) -> list[dict[str, Any]]:
        # GitHub lists at most 250 commits per PR.
        return self._get_all_pages(f"/repos/{repo}/pulls/{number}/commits", per_page=per_page, max_pages=3)

    def list_comments_since(self, repo: str, kind: str, since: str) -> list[dict[str, Any]]:
        """Newest comments of all PRs in one call: kind "issues" (conversation) or "pulls" (inline)."""
        if kind not in ("issues", "pulls"):
            raise ValueError(f"Invalid comment kind: {kind!r}")
        query = f"sort=created&direction=desc&since={urllib.parse.quote(since, safe='')}"
        return self._get_all_pages(f"/repos/{repo}/{kind}/comments?{query}", per_page=100, max_pages=5)

    def list_review_comments(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self._get_all_pages(f"/repos/{repo}/pulls/{number}/comments", per_page=100, max_pages=10)

    def _get_all_pages(self, path: str, *, per_page: int, max_pages: int) -> list[dict[str, Any]]:
        """Follow page numbers until a short page, so large PRs are not silently read in part."""
        sep = "&" if "?" in path else "?"
        items: list[dict[str, Any]] = []
        for page in range(1, max_pages + 1):
            batch = self.request("GET", f"{path}{sep}per_page={per_page}&page={page}") or []
            items.extend(batch)
            if len(batch) < per_page:
                break
        return items

    def merge_base(self, repo: str, base: str, head: str) -> str:
        # The second page has the merge base without the list of files.
        return self.request("GET", f"/repos/{repo}/compare/{base}...{head}?per_page=1&page=2")["merge_base_commit"]["sha"]

    def list_installed_repos(self) -> list[dict[str, Any]]:
        """Return each repository of this installation. The person who installs the App chooses them."""
        repos: list[dict[str, Any]] = []
        for page in range(1, 31):
            data = self.request("GET", f"/installation/repositories?per_page=100&page={page}")
            repos.extend(data["repositories"])
            if len(repos) >= data["total_count"]:
                return repos
            if not data["repositories"]:
                break
        raise RuntimeError("Incomplete list of installed repositories")

    def get_checks(self, repo: str, ref: str) -> list[dict[str, Any]]:
        checks = []
        for page in range(1, 31):
            path = f"/repos/{repo}/commits/{urllib.parse.quote(ref, safe='')}/check-runs?per_page=100&page={page}"
            data = self.request("GET", path)
            checks.extend(data["check_runs"])
            if len(checks) >= data["total_count"]:
                return checks
        raise RuntimeError("Incomplete check run pagination")

    def post_review(
        self,
        repo: str,
        number: int,
        *,
        commit_id: str,
        event: str,
        body: str,
        comments: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if event not in ("APPROVE", "REQUEST_CHANGES", "COMMENT"):
            raise ValueError(f"Invalid review event: {event!r}")
        payload: dict[str, Any] = {"commit_id": commit_id, "event": event, "body": body}
        if comments:
            payload["comments"] = comments
        return self.request("POST", f"/repos/{repo}/pulls/{number}/reviews", payload)

    def set_commit_status(
        self,
        repo: str,
        sha: str,
        *,
        context: str,
        state: str,
        description: str,
        target_url: str = "",
    ) -> dict[str, Any]:
        if state not in ("pending", "success", "failure", "error"):
            raise ValueError(f"Invalid commit status state: {state!r}")
        payload: dict[str, Any] = {
            "context": context,
            "state": state,
            "description": description[:140],
        }
        if target_url:
            payload["target_url"] = target_url
        return self.request("POST", f"/repos/{repo}/statuses/{sha}", payload)

    def create_issue(self, repo: str, *, title: str, body: str, labels: list[str] | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        return self.request("POST", f"/repos/{repo}/issues", payload)

    def open_release_pr(self, repo: str, *, head: str, base: str, title: str, body: str) -> dict[str, Any]:
        return self.request("POST", f"/repos/{repo}/pulls", {"head": head, "base": base, "title": title, "body": body})
