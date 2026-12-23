"""Interactive setup wizard (`python -m agents.iris init`) for creating config/iris.yml cleanly."""
from __future__ import annotations

from pathlib import Path


def write_initial_config(
    dest: Path,
    *,
    org: str = "your-org",
    repo: str = "",
    provider: str = "anthropic",
    voice: str = "default",
    language: str = "auto",
    engine: str = "native",
    post_reviews: bool = False,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    watched = f"watched_repos:\n  - {repo}\n" if repo else ""
    content = (
        "slug: iris\n"
        "env: dev\n"
        f"language: {language}\n"
        f"voice: {voice}\n"
        f"org: {org}\n"
        f"{watched}"
        "default_base_branch: main\n"
        "mention_scope: operator\n"
        "operator_ids: []\n"
        "llm:\n"
        f"  provider: {provider}\n"
        "  data_collection: deny\n"
        "review:\n"
        f"  post_reviews: {'true' if post_reviews else 'false'}\n"
        "  post_status: false\n"
        "  post_merge: true\n"
        f"  engine: {engine}\n"
        "  enable_claude_cli: true\n"
    )
    dest.write_text(content, encoding="utf-8")
    return dest


def run_wizard(dest: Path = Path("config/iris.yml"), *, use_defaults: bool = False) -> Path:
    if use_defaults:
        return write_initial_config(dest)
    org = input("GitHub org/user [your-org]: ").strip() or "your-org"
    repo = input("Repo to watch [every repo with the GitHub App]: ").strip()
    provider = input("LLM provider (anthropic/openrouter/fake) [anthropic]: ").strip() or "anthropic"
    voice = input("Voice (default/spicy) [default]: ").strip() or "default"
    language = input("Language (auto/en/pt-BR/es/...) [auto]: ").strip() or "auto"
    engine = input("Review engine (native/ocr) [native]: ").strip() or "native"
    post_raw = input("Post reviews directly on GitHub PRs? (y/N): ").strip().lower()
    return write_initial_config(
        dest,
        org=org,
        repo=repo,
        provider=provider,
        voice=voice,
        language=language,
        engine=engine,
        post_reviews=post_raw in ("y", "yes"),
    )
