"""Typed configuration with a single strict boolean parser and unified YAML/env loading."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .llm_settings import ProviderSettings, parse_providers
from .review_config import (
    LinterConfig, ReviewLayersConfig, normalize_layers, parse_layer_overrides, parse_linters,
)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off"})

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-4-5",
    "openrouter": "anthropic/claude-sonnet-4.5",
    "openai": "gpt-6.2-sol",
    "gemini": "gemini-3.8-flash",
    "ollama": "qwen2.5-coder",
    "fake": "fake-deterministic",
}


# USD per million tokens: (input, cache_write, cache_read, output)
DEFAULT_PRICING: dict[str, tuple[float, float, float, float]] = {
    "claude-haiku-4-5": (0.80, 1.00, 0.08, 4.00),
    "claude-sonnet-4-5": (3.00, 3.75, 0.30, 15.00),
    "claude-opus-4-5": (15.00, 18.75, 1.50, 75.00),
}

EFFORT_LEVELS = frozenset({"low", "medium", "high", "xhigh", "max"})


def parse_bool(value: Any, *, key: str = "flag", default: bool = False) -> bool:
    """Single strict boolean parser. Rejects ambiguous strings loudly instead of silently disabling controls."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw == "":
        return default
    if raw in _TRUE_VALUES:
        return True
    if raw in _FALSE_VALUES:
        return False
    raise ValueError(
        f"Invalid boolean for {key!r}: {value!r} (expected one of true/false/yes/no/on/off/1/0)"
    )


def parse_list(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(str(x).strip() for x in value if str(x).strip())
    return tuple(item.strip() for item in str(value).split(",") if item.strip())


def parse_effort(value: str | None) -> str | None:
    if not value:
        return None
    norm = value.strip().lower()
    if norm in ("none", "minimal"):
        return "low"
    return norm if norm in EFFORT_LEVELS else None


def load_yaml_file(path: Path | None) -> dict[str, Any]:
    """Load a YAML config file if present. Falls back cleanly with a clear error if PyYAML is missing."""
    if path is None or not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            f"Config file {path} exists, but PyYAML is not installed. Run: pip install 'iris-agent[yaml]'"
        ) from exc
    data = yaml.safe_load(raw) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config file {path} must contain a top-level mapping")
    return data


def model_pricing(model: str, prefix: str = "IRIS") -> tuple[float, float, float, float]:
    base = next((m for m in DEFAULT_PRICING if (model or "").startswith(m)), None)
    key_name = (base or model or "UNKNOWN").upper().replace("-", "_").replace(".", "_")
    override = os.environ.get(f"{prefix}_PRICE_{key_name}")
    if override:
        parts = tuple(float(p.strip()) for p in override.split(","))
        if len(parts) == 4 and min(parts) >= 0:
            return parts  # type: ignore[return-value]
    if base is not None:
        return DEFAULT_PRICING[base]
    return max(DEFAULT_PRICING.values(), key=lambda p: p[3])


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    cache_write_tokens: int,
    cache_read_tokens: int,
    output_tokens: int,
    *,
    prefix: str = "IRIS",
) -> float:
    p_in, p_cw, p_cr, p_out = model_pricing(model, prefix=prefix)
    billable_in = max(0, input_tokens - cache_write_tokens - cache_read_tokens)
    return (
        billable_in * p_in
        + cache_write_tokens * p_cw
        + cache_read_tokens * p_cr
        + output_tokens * p_out
    ) / 1_000_000.0


@dataclass
class LLMConfig:
    provider: str = "fake"
    model: str = ""
    review_model: str = ""
    effort: str = "medium"
    review_effort: str = "high"
    max_tool_steps: int = 8
    max_output_tokens: int = 60_000
    turn_token_cap: int = 2_000_000
    data_collection: str = "deny"
    enabled: bool = True
    providers: tuple[ProviderSettings, ...] = ()

    def __post_init__(self) -> None:
        self.provider = self.provider.strip().lower()
        if not self.providers:
            # Legacy single-provider config is a chain of one.
            self.providers = (ProviderSettings(self.provider, self.model),)
        active = self.active_providers
        if active:
            self.provider, self.model = active[0].name, active[0].model
        else:
            self.provider = "none"
        if not self.model:
            self.model = DEFAULT_MODELS.get(self.provider, DEFAULT_MODELS["anthropic"])
        if not self.review_model:
            self.review_model = self.model

    @property
    def active_providers(self) -> tuple[ProviderSettings, ...]:
        """Enabled providers in fallback order; empty when LLMs are switched off (`enabled: false`).

        `providers` keeps the configured entries even then: OCR still needs a model key in OCR-only mode.
        """
        if not self.enabled:
            return ()
        return tuple(p for p in self.providers if p.enabled)

    def api_key_env(self, prefix: str, provider: str | None = None) -> str:
        """Prefixed key names prevent subprocess CLIs from inheriting provider keys automatically."""
        name = (provider or self.provider).strip().lower()
        if name in ("fake", "none", ""):
            return ""
        return f"{prefix}_{name.upper().replace('-', '_')}_API_KEY"


@dataclass
class BudgetConfig:
    day_usd: float = 5.0
    person_day_usd: float = 1.0
    max_turns_person_day: int = 150
    audit_day_count: int = 10
    audit_per_head: int = 1
    audit_max_usd: float = 10.0


@dataclass
class HealthConfig:
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 9108


@dataclass
class LoggingConfig:
    level: str = "INFO"
    json_format: bool = True
    file_path: str = ""
    max_bytes: int = 10 * 1024 * 1024
    backup_count: int = 5


@dataclass
class AgentConfig:
    slug: str = "iris"
    env: str = "dev"
    default_language: str = "auto"
    voice: str = "default"
    db_path: str = ""
    workspace_dir: str = ""
    clones_dir: str = ""
    org: str = ""
    watched_repos: tuple[str, ...] = ()
    default_base_branch: str = "main"
    safe_link_hosts: tuple[str, ...] = ("github.com",)
    retention_days: int = 0
    mention_scope: str = "operator"  # operator | team | all
    operator_ids: tuple[str, ...] = ()
    release_logins: tuple[str, ...] = ()
    cost_routing: bool = False
    economy_model: str = ""
    max_batches: int = 1
    diff_limit: int = 12_000
    repo_context: bool = False
    pr_comments: bool = False
    walkthrough: bool = False
    webhook: bool = False
    webhook_host: str = "127.0.0.1"
    webhook_port: int = 9109
    linters: tuple[LinterConfig, ...] = ()
    watch_enabled: bool = False
    scheduler_transport: str = "off"
    chat_transport: str = "off"
    post_reviews: bool = False
    post_status: bool = False
    review_drafts: bool = False
    review_post_merge: bool = True
    require_approval_dm: bool = False
    review_engine: str = "native"  # native | ocr
    enable_claude_cli: bool = True
    auto_update_ocr: bool = True
    auto_update_claude: bool = True
    ocr_soak_days: int = 3
    ocr_max_failures: int = 3
    llm: LLMConfig = field(default_factory=LLMConfig)
    review_layers: ReviewLayersConfig = field(default_factory=ReviewLayersConfig)
    budget: BudgetConfig = field(default_factory=BudgetConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    @property
    def prefix(self) -> str:
        return self.slug.upper().replace("-", "_")

    @property
    def is_prod(self) -> bool:
        return self.env.strip().lower().startswith("prod")


    @classmethod
    def from_sources(
        cls,
        *,
        slug: str = "iris",
        yaml_path: Path | None = None,
        environ: dict[str, str] | None = None,
    ) -> "AgentConfig":
        """Load configuration from optional YAML file, then override cleanly with <PREFIX>_* env vars."""
        data = load_yaml_file(yaml_path)
        env_map = os.environ if environ is None else environ
        prefix = slug.upper().replace("-", "_")

        def g(env_key: str, yaml_val: Any = None, default: Any = None) -> Any:
            full = f"{prefix}_{env_key}"
            if full in env_map and env_map[full] != "":
                return env_map[full]
            return yaml_val if yaml_val is not None else default

        llm_y = data.get("llm") or {}
        budget_y = data.get("budget") or {}
        health_y = data.get("health") or {}
        log_y = data.get("logging") or {}
        rev_y = data.get("review") or {}
        upd_y = data.get("updates") or {}
        deep_y = rev_y.get("deep") or {}

        review_engine = str(g("REVIEW_ENGINE", rev_y.get("engine"), "native")).lower()
        raw_layers = g("REVIEW_LAYERS", rev_y.get("layers"), None)
        if raw_layers is None:
            # Back-compat: `review.engine: native|ocr` maps onto a single optional layer.
            raw_layers = ("ocr",) if review_engine == "ocr" else ("llm",)

        legacy_model_env = f"{prefix}_LLM_MODEL"
        providers = parse_providers(
            llm_y.get("providers"),
            env_map,
            prefix,
            legacy_provider=str(g("LLM_PROVIDER", llm_y.get("provider"), "fake")),
            legacy_model=str(g("LLM_MODEL", llm_y.get("model"), "")),
            model_from_env=bool(env_map.get(legacy_model_env)),
        )

        return cls(
            slug=slug,
            env=str(g("ENV", data.get("env"), "dev")),
            default_language=str(g("LANGUAGE", data.get("language"), "auto")),
            voice=str(g("VOICE", data.get("voice"), "default")),
            db_path=str(g("DB_PATH", data.get("db_path"), "")),
            workspace_dir=str(g("WORKSPACE_DIR", data.get("workspace_dir"), "")),
            clones_dir=str(g("CLONES_DIR", data.get("clones_dir"), "")),
            org=str(g("ORG", data.get("org"), "")),
            watched_repos=parse_list(g("WATCHED_REPOS", data.get("watched_repos"), ())),
            default_base_branch=str(g("BASE_BRANCH", data.get("default_base_branch"), "main")),
            safe_link_hosts=parse_list(g("SAFE_LINK_HOSTS", data.get("safe_link_hosts"), ("github.com",))),
            retention_days=int(g("RETENTION_DAYS", data.get("retention_days"), 0)),
            mention_scope=str(g("MENTION_SCOPE", data.get("mention_scope"), "operator")).lower(),
            operator_ids=parse_list(g("OPERATOR_IDS", data.get("operator_ids"), ())),
            release_logins=parse_list(g("RELEASE_LOGINS", data.get("release_logins"), ())),
            cost_routing=parse_bool(g("COST_ROUTING", rev_y.get("cost_routing"), False), key="COST_ROUTING"),
            economy_model=str(g("ECONOMY_MODEL", rev_y.get("economy_model"), "")).strip(),
            max_batches=int(g("MAX_BATCHES", rev_y.get("max_batches"), 1)),
            diff_limit=int(g("DIFF_LIMIT", rev_y.get("diff_limit"), 12_000)),
            repo_context=parse_bool(g("REPO_CONTEXT", rev_y.get("repo_context"), False), key="REPO_CONTEXT"),
            pr_comments=parse_bool(g("PR_COMMENTS", rev_y.get("pr_comments"), False), key="PR_COMMENTS"),
            walkthrough=parse_bool(g("WALKTHROUGH", rev_y.get("walkthrough"), False), key="WALKTHROUGH"),
            webhook=parse_bool(g("WEBHOOK", rev_y.get("webhook"), False), key="WEBHOOK"),
            webhook_host=str(g("WEBHOOK_HOST", rev_y.get("webhook_host"), "127.0.0.1")),
            webhook_port=int(g("WEBHOOK_PORT", rev_y.get("webhook_port"), 9109)),
            linters=parse_linters(g("LINTERS", rev_y.get("linters"), ())),
            watch_enabled=parse_bool(g("WATCH_ENABLED", rev_y.get("watch_enabled"), False), key="WATCH_ENABLED"),
            scheduler_transport=str(g("SCHEDULER_TRANSPORT", data.get("scheduler_transport"), "off")).lower(),
            chat_transport=str(g("CHAT_TRANSPORT", data.get("chat_transport"), "off")).lower(),
            post_reviews=parse_bool(g("POST_REVIEWS", rev_y.get("post_reviews"), False), key="POST_REVIEWS"),
            post_status=parse_bool(g("POST_STATUS", rev_y.get("post_status"), False), key="POST_STATUS"),
            review_drafts=parse_bool(g("REVIEW_DRAFTS", rev_y.get("review_drafts"), False), key="REVIEW_DRAFTS"),
            review_post_merge=parse_bool(
                g("REVIEW_POST_MERGE", rev_y.get("post_merge"), True), key="REVIEW_POST_MERGE"
            ),
            require_approval_dm=parse_bool(
                g("REQUIRE_APPROVAL_DM", rev_y.get("require_approval_dm"), False), key="REQUIRE_APPROVAL_DM"
            ),
            review_engine=review_engine,
            enable_claude_cli=parse_bool(
                g("CLAUDE_CLI", rev_y.get("enable_claude_cli"), True), key="CLAUDE_CLI"
            ),
            auto_update_ocr=parse_bool(
                g("AUTO_UPDATE_OCR", upd_y.get("ocr"), True), key="AUTO_UPDATE_OCR"
            ),
            auto_update_claude=parse_bool(
                g("AUTO_UPDATE_CLAUDE", upd_y.get("claude"), True), key="AUTO_UPDATE_CLAUDE"
            ),
            ocr_soak_days=int(g("OCR_SOAK_DAYS", upd_y.get("ocr_soak_days"), 3)),
            ocr_max_failures=int(g("OCR_MAX_FAILURES", upd_y.get("ocr_max_failures"), 3)),
            llm=LLMConfig(
                provider=str(g("LLM_PROVIDER", llm_y.get("provider"), "fake")),
                model=str(g("LLM_MODEL", llm_y.get("model"), "")),
                review_model=str(g("REVIEW_MODEL", llm_y.get("review_model"), "")),
                effort=str(g("LLM_EFFORT", llm_y.get("effort"), "medium")),
                review_effort=str(g("REVIEW_EFFORT", llm_y.get("review_effort"), "high")),
                max_tool_steps=int(g("LLM_TOOL_STEPS", llm_y.get("max_tool_steps"), 8)),
                max_output_tokens=int(g("LLM_MAX_TOKENS", llm_y.get("max_output_tokens"), 60_000)),
                turn_token_cap=int(g("LLM_TURN_TOKENS", llm_y.get("turn_token_cap"), 2_000_000)),
                data_collection=str(g("LLM_DATA_COLLECTION", llm_y.get("data_collection"), "deny")).lower(),
                enabled=parse_bool(g("LLM_ENABLED", llm_y.get("enabled"), True), key="LLM_ENABLED"),
                providers=providers,
            ),
            review_layers=ReviewLayersConfig(
                layers=normalize_layers(raw_layers),
                deep_engines=parse_list(
                    g("REVIEW_DEEP_ENGINES", deep_y.get("engines"), ("claude_cli", "antigravity"))
                ),
                deep_when=str(g("REVIEW_DEEP_WHEN", deep_y.get("when"), "risk")),
                overrides=parse_layer_overrides(rev_y.get("overrides")),
            ),
            budget=BudgetConfig(
                day_usd=float(g("BUDGET_DAY_USD", budget_y.get("day_usd"), 5.0)),
                person_day_usd=float(g("BUDGET_PERSON_DAY_USD", budget_y.get("person_day_usd"), 1.0)),
                max_turns_person_day=int(g("MAX_TURNS_PERSON_DAY", budget_y.get("max_turns_person_day"), 150)),
                audit_day_count=int(g("AUDIT_DAY_COUNT", budget_y.get("audit_day_count"), 10)),
                audit_per_head=int(g("AUDIT_PER_HEAD", budget_y.get("audit_per_head"), 1)),
                audit_max_usd=float(g("AUDIT_MAX_USD", budget_y.get("audit_max_usd"), 10.0)),
            ),
            health=HealthConfig(
                enabled=parse_bool(g("HEALTH_ENABLED", health_y.get("enabled"), True), key="HEALTH_ENABLED"),
                host=str(g("HEALTH_HOST", health_y.get("host"), "127.0.0.1")),
                port=int(g("HEALTH_PORT", health_y.get("port"), 9108)),
            ),
            logging=LoggingConfig(
                level=str(g("LOG_LEVEL", log_y.get("level"), "INFO")).upper(),
                json_format=parse_bool(g("LOG_JSON", log_y.get("json"), True), key="LOG_JSON"),
                file_path=str(g("LOG_FILE", log_y.get("file"), "")),
                max_bytes=int(g("LOG_MAX_BYTES", log_y.get("max_bytes"), 10 * 1024 * 1024)),
                backup_count=int(g("LOG_BACKUP_COUNT", log_y.get("backup_count"), 5)),
            ),
        )
