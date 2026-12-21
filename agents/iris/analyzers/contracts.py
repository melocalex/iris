"""Compare provider snapshots with consumer requirements from the operator's manifest."""

from __future__ import annotations

import json
import re
from pathlib import Path

from core.config import load_yaml_file, parse_bool
from .flow import LANGUAGES, language


def settings(data):
    semantic = parse_bool(data.get("semantic"), key="semantic", default=False)
    rules = data.get("contracts", [])
    if not isinstance(rules, list):
        raise ValueError("contracts must be a list")
    for rule in rules:
        if not isinstance(rule, dict) or not all(
            isinstance(rule.get(k), str) and rule[k]
            for k in ("provider", "path", "consumer", "consumer_path", "pointer")
        ):
            raise ValueError("Each contract requires provider, path, consumer, consumer_path and pointer")
        if not rule["pointer"].startswith("/") or re.search(r"~(?![01])", rule["pointer"]):
            raise ValueError("Use a JSON Pointer for contract requirements")
        if not rule["path"].lower().endswith((".json", ".yaml", ".yml")):
            raise ValueError("Contract files must be JSON or YAML")
    return semantic, rules


def validate_rules(path):
    semantic, _ = settings(load_yaml_file(path))
    if semantic:
        try:
            for name in set(LANGUAGES.values()):
                language(name)
        except ImportError as exc:
            raise ValueError("Install iris-agent[semantic] for semantic analysis") from exc


def evaluate(path, source, rules):
    if source is None:
        doc = None
    elif Path(path).suffix.lower() == ".json":
        doc = json.loads(source)
    else:
        import yaml

        doc = yaml.safe_load(source)
    for rule in rules:
        value = doc
        for part in rule["pointer"][1:].split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(value, dict) and key in value:
                value = value[key]
            elif isinstance(value, list) and re.fullmatch("0|[1-9][0-9]*", key) and int(key) < len(value):
                value = value[int(key)]
            else:
                reason = "missing"
                break
        else:
            if "equals" not in rule or (type(value) is type(rule["equals"]) and value == rule["equals"]):
                continue
            reason = "incompatible"
        yield dict(
            path=path,
            severity="fix",
            category="cross-repo",
            message=(
                f"Contract {rule['pointer']} is {reason}. Check consumer {rule['consumer']} at {rule['consumer_path']}."
            ),
        )
