"""Opt-in daemon integrations. No external writes unless explicitly enabled."""

from contextlib import closing
from fnmatch import fnmatchcase
from pathlib import Path
import time

from core import db, repo_reader, scheduler, secrets
from core.github_app import GitHubApp, is_repo_name
from core.memory import Memory
from core.review.diff import parse_patches
from core.transports.slack import SlackAdapter
from core.webhook import start_webhook_server
from . import chat
from .analyzers.linters import check_linters
from .review_engines import LLMEngine, build_engines
from .status import STATUS_CONTEXT
from .watcher import WatchSweepError, run_watch_sweep
from .watcher.conversation import collect
from .watcher.layers import plan_layers
from .watcher.usage import MeteredAdapter
from .watcher.routing import configured_router


def validate_runtime(cfg):
    if cfg.scheduler_transport not in ("off", "slack"):
        raise ValueError("scheduler_transport must be off or slack")
    if cfg.chat_transport not in ("off", "telegram"):
        raise ValueError("chat_transport must be off or telegram")
    if cfg.chat_transport != "off" and not (cfg.watch_enabled and cfg.llm.active_providers):
        raise ValueError("chat_transport requires review.watch_enabled and an enabled provider")
    if cfg.max_batches < 1:
        raise ValueError("review.max_batches must be positive")
    if cfg.diff_limit <= 0:
        raise ValueError("review.diff_limit must be positive")
    if cfg.repo_context and not cfg.clones_dir:
        raise ValueError("review.repo_context requires clones_dir")
    if cfg.repo_context and cfg.llm.max_tool_steps < 2:
        raise ValueError("review.repo_context requires llm.max_tool_steps of 2 or more")
    if cfg.pr_comments and not cfg.post_reviews:
        raise ValueError("review.pr_comments requires review.post_reviews")
    if cfg.webhook and not cfg.watch_enabled:
        raise ValueError("review.webhook requires review.watch_enabled")
    check_linters(cfg.linters)
    if cfg.economy_model and not (cfg.cost_routing and cfg.llm.active_providers):
        raise ValueError("economy_model requires cost_routing and an enabled provider")
    if not cfg.watch_enabled:
        return
    if not all(map(is_repo_name, cfg.watched_repos)):
        raise ValueError("Set watched_repos to owner/repo names")
    if (cfg.post_status or cfg.post_reviews) and any(p.name == "fake" for p in cfg.llm.active_providers):
        raise ValueError("Fake providers cannot publish reviews or statuses")


def deliver_due(path, transport, metrics):
    def send(item):
        try:
            result = transport.send_text(item["channel_id"], item["message"])
        except Exception:
            raise RuntimeError("Transport error") from None
        if result.get("ok") is not True:
            raise RuntimeError("Message delivery unconfirmed")

    with closing(db.connect(path)) as conn:
        sent, failed = scheduler.dispatch_due(conn, send)
    metrics.inc("iris_scheduler_sent_total", sent)
    metrics.inc("iris_scheduler_failed_total", failed)
    if failed:
        raise RuntimeError("Scheduled delivery failed")


def watched_repos(cfg, github):
    """Return the operator's list. Without a list, return each repository where the App is installed."""
    if cfg.watched_repos:
        return list(dict.fromkeys(cfg.watched_repos))
    day_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 86_400))
    names = [
        repo["full_name"]
        for repo in github.list_installed_repos()
        if not repo["archived"] and not repo["disabled"]
        # The count has the open pull requests. A quiet repository costs no request to GitHub.
        and (repo["open_issues_count"] or (cfg.review_post_merge and (repo["pushed_at"] or "") >= day_ago))
    ]
    if not all(map(is_repo_name, names)):
        raise ValueError("GitHub returned a wrong repository name")
    return list(dict.fromkeys(names))  # a new installation can move a repository to the next page


def watch_once(cfg, path, github, engines, metrics, rules):
    clones = Path(cfg.clones_dir or Path(path).parent / "clones")
    from_git = {}  # (repo, number) -> the commit of a diff that Iris made herself

    def get_diff(repo, number):
        try:
            return github.get_pr_diff(repo, number)
        except RuntimeError as exc:
            if "HTTP 406" not in str(exc):
                raise
        # GitHub makes no diff above 300 files or 20,000 lines. Iris makes it from the two commits.
        pull = github.get_pr(repo, number)
        head = pull["head"]["sha"]
        base = github.merge_base(repo, pull["base"]["sha"], head)
        open_repo(repo, base)
        diff = "".join(change.block for change in open_repo(repo, head).changes(base))
        from_git[repo, number] = head
        return diff

    def verify(repo, number, sha):
        current = github.get_pr(repo, number)
        if not sha or current["head"]["sha"] != sha or from_git.get((repo, number), sha) != sha:
            raise RuntimeError("PR head changed during review")
        # The diff from git has every file. GitHub can pair the renames in another way, so its count can differ.
        return None if (repo, number) in from_git else current.get("changed_files")

    def may_start(repo, number):
        with closing(db.connect(path)) as conn:
            if Memory(conn).spend_today_usd() < cfg.budget.day_usd:
                return True
        # Only an override with paths needs the files. A pull request that waits is seen again in each sweep.
        paths = next((ov.paths for ov in cfg.review_layers.overrides if fnmatchcase(repo, ov.repo)), ())
        files = list(parse_patches(get_diff(repo, number))) if paths else []
        if "llm" not in plan_layers(cfg.review_layers, repo=repo, touched_files=files, risk_reasons=[]).layers:
            return True
        metrics.inc("iris_review_budget_waits_total")
        return False

    def publish(repo, number, sha, event, body, comments):
        verify(repo, number, sha)
        github.post_review(repo, number, commit_id=sha, event=event, body=body, comments=comments)

    def status(repo, sha, context, state, description):
        github.set_commit_status(repo, sha, context=context, state=state, description=description)

    def open_repo(repo, sha):
        cache = clones / "_context" / f"{repo}.git"
        return repo_reader.open_commit(cache, f"https://github.com/{repo}.git", sha, token=github.token())

    def release(repo, sha, description):
        status(repo, sha, STATUS_CONTEXT, "success", description)

    def comments(repo, prs, last_reviews):
        try:
            counts = collect(
                path, repo, prs, last_reviews,
                github=github, handle=cfg.slug, release_logins=cfg.release_logins,
                release=release if cfg.post_status else None,
            )
        except Exception as exc:
            # Reviews of new commits go on. The task still reports the failure.
            failures.append(f"{repo} comments ({type(exc).__name__})")
            return
        metrics.inc("iris_comment_requests_total", counts["requests"])
        metrics.inc("iris_releases_total", counts["releases"])
        metrics.inc("iris_dismissals_total", counts["dismissals"])
        metrics.inc("iris_preferences_total", counts["preferences"])

    prompt = Path(__file__).with_name("reviewer.md").read_text(encoding="utf-8")
    failures = []
    for repo in watched_repos(cfg, github):
        clone = Path(cfg.clones_dir) / repo if cfg.clones_dir else None
        error: Exception | None = None
        try:
            results = run_watch_sweep(
                db_path=path,
                repos=[repo],
                list_open_prs=github.list_open_prs,
                list_merged_prs=github.list_recent_merges if cfg.review_post_merge else None,
                review_drafts=cfg.review_drafts,
                review_post_merge=cfg.review_post_merge,
                get_diff=get_diff,
                get_checks=github.get_checks,
                may_start=may_start,
                verify_head=verify,
                load_source=github.get_source,
                open_repo=open_repo if cfg.repo_context else None,
                collect_comments=comments if cfg.pr_comments else None,
                reviewer_prompt=prompt,
                layers_config=cfg.review_layers,
                engines=engines,
                diff_limit=cfg.diff_limit,
                max_batches=cfg.max_batches,
                clone=clone,
                custom_rules_path=rules,
                linters=cfg.linters,
                walkthrough=cfg.walkthrough,
                post_review_fn=publish,
                set_status_fn=status,
                post_reviews=cfg.post_reviews,
                post_status=cfg.post_status,
            )
        except WatchSweepError as exc:
            # Sibling PRs that completed still count; the failed ones are reported below.
            results, error = exc.results, exc
        except Exception as exc:
            results, error = [], exc
        for result in results:
            if result.get("status_withheld"):
                # Review already recorded; only the green status is held back (CI turned red).
                metrics.inc("iris_status_withheld_total")
                continue
            metrics.inc(f"iris_reviews_{result['verdict']}_total")
            metrics.inc("iris_stage0_alerts_total", result["stage0_alerts"])
            for state in result.get("prior_states", ()):
                metrics.inc(f"iris_prior_findings_{state}_total")
            if result.get("hidden_advisories"):
                metrics.inc("iris_advisories_hidden_total", result["hidden_advisories"])
            if result.get("native_batches"):
                metrics.inc("iris_reviews_batched_total")
            if result.get("status_recovered"):
                metrics.inc("iris_status_recovered_total")
        if error is not None:
            failures.append(f"{repo} ({type(error).__name__})")
    if failures:
        raise RuntimeError("Watcher failed for " + ", ".join(failures))
    metrics.set_gauge("iris_watch_last_success_timestamp_seconds", time.time())


def start_webhook(sup, cfg):
    """Let GitHub wake the watcher. A delivery only says when to look: the sweep reads the facts from GitHub."""
    watched = {repo.lower() for repo in cfg.watched_repos}

    def on_action(action):
        mentioned = f"@{cfg.slug}".lower() in action.get("body", "").lower()
        if (not watched or action["repo"].lower() in watched) and (mentioned or action["kind"] != "pr_comment"):
            sup.metrics.inc("iris_webhook_wakes_total")
            sup.wake("watcher")

    secret = secrets.get_secret(f"{cfg.prefix}_WEBHOOK_SECRET", required=True)
    server, _ = start_webhook_server(
        secret=secret, on_action=on_action, host=cfg.webhook_host, port=cfg.webhook_port
    )
    sup.servers.append(server)


def configure_tasks(sup, cfg, path, adapter, rules):
    validate_runtime(cfg)
    if cfg.scheduler_transport == "slack":
        import slack_sdk  # noqa: F401 - fail at startup if the selected extra is missing

        slack = SlackAdapter(secrets.get_secret("SLACK_BOT_TOKEN", required=True))
        sup.add_periodic("scheduler", 60, lambda: deliver_due(path, slack, sup.metrics))
    if cfg.watch_enabled:
        github = GitHubApp()
        engines = build_engines(cfg)
        if adapter is not None:
            if cfg.cost_routing:
                engines["llm"] = configured_router(cfg, adapter, path, sup.metrics)
            else:
                metered = MeteredAdapter(adapter, path, sup.metrics, cfg.budget.day_usd)
                engines["llm"] = LLMEngine(metered, max_steps=cfg.llm.max_tool_steps)
        sup.add_periodic("watcher", 120, lambda: watch_once(cfg, path, github, engines, sup.metrics, rules))
        if cfg.webhook:
            start_webhook(sup, cfg)
        if cfg.chat_transport == "telegram":
            chat.start(sup, cfg, path, github, adapter)
