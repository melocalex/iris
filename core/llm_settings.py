"""LLM provider chain settings (`llm.providers`): ordered fallback list, per-provider on/off, model and base URL.

`core.config` imports this module, so helpers from `config` are imported lazily inside functions.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class ProviderSettings:
    """One entry of the ordered LLM provider fallback chain."""

    name: str
    model: str = ""
    base_url: str = ""
    enabled: bool = True

    def __post_init__(self) -> None:
        self.name = self.name.strip().lower()
        if not self.model:
            from .config import DEFAULT_MODELS

            self.model = DEFAULT_MODELS.get(self.name, "")


def parse_providers(
    yaml_list: Any,
    env_map: Any,
    prefix: str,
    *,
    legacy_provider: str,
    legacy_model: str,
    model_from_env: bool,
) -> tuple[ProviderSettings, ...]:
    """Build the ordered provider chain from `llm.providers` YAML and `<PREFIX>_LLM_*` env vars."""
    from .config import parse_bool, parse_list

    entries: dict[str, dict[str, Any]] = {}
    for item in yaml_list or []:
        entry = {"name": item} if isinstance(item, str) else dict(item or {})
        name = str(entry.get("name") or "").strip().lower()
        if not name:
            raise ValueError("Every llm.providers entry needs a name")
        entries[name] = entry

    def env(key: str) -> str:
        return str(env_map.get(f"{prefix}_{key}") or "")

    if env("LLM_PROVIDERS"):
        order = [n.lower() for n in parse_list(env("LLM_PROVIDERS"))]
    elif env("LLM_PROVIDER") or not entries:
        order = [legacy_provider.strip().lower()]
    else:
        order = list(entries)
    disabled = {n.lower() for n in parse_list(env("LLM_DISABLED"))}

    out: list[ProviderSettings] = []
    for i, name in enumerate(order):
        entry = entries.get(name, {})
        upper = name.upper().replace("-", "_")
        model = env(f"{upper}_MODEL") or str(entry.get("model") or "")
        # `IRIS_LLM_MODEL` names the primary's model. A YAML `llm.model` belongs to `llm.provider` and is
        # never handed to a different provider that env reordering put first.
        if i == 0 and legacy_model and (
            model_from_env or (name == legacy_provider.strip().lower() and not model)
        ):
            model = legacy_model
        out.append(
            ProviderSettings(
                name=name,
                model=model,
                base_url=env(f"{upper}_BASE_URL") or str(entry.get("base_url") or ""),
                enabled=parse_bool(entry.get("enabled"), key=f"llm.providers.{name}.enabled", default=True)
                and name not in disabled,
            )
        )
    return tuple(out)
