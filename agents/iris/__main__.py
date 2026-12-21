"""CLI entrypoint for Iris (`python -m agents.iris`)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.agent import use
from core.config import AgentConfig
from core.logging import configure_logging
from core.shield import prod_boot_check

from .agent import IRIS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="iris", description="Iris code reviewer & agent harness")
    parser.add_argument("--config", type=Path, default=Path("config/iris.yml"), help="Path to YAML config file")
    parser.add_argument("--check", action="store_true", help="Validate config & prod boot checks, then exit")
    parser.add_argument("--preflight", type=Path, help="Run Stage 0 structural preflight on a unified diff file")
    args = parser.parse_args(argv)

    use(IRIS)
    cfg = AgentConfig.from_sources(slug="iris", yaml_path=args.config if args.config.exists() else None)
    configure_logging(
        level=cfg.logging.level,
        json_format=cfg.logging.json_format,
        file_path=cfg.logging.file_path or None,
        max_bytes=cfg.logging.max_bytes,
        backup_count=cfg.logging.backup_count,
    )

    if args.preflight:
        from .preflight import analyze_pr

        result = analyze_pr(args.preflight.read_text(encoding="utf-8"))
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if cfg.is_prod:
        errors = prod_boot_check(IRIS, cfg)
        if errors:
            print(f"Refusing prod boot:\n- " + "\n- ".join(errors), file=sys.stderr)
            return 1

    if args.check:
        print(f"Iris config OK (env={cfg.env}, provider={cfg.llm.provider}, voice={cfg.voice}, engine={cfg.review_engine})")
        return 0

    print(
        f"Iris ready (env={cfg.env}, provider={cfg.llm.provider}, model={cfg.llm.model}, "
        f"voice={cfg.voice}, engine={cfg.review_engine}). Start a transport adapter or MCP server (`iris-mcp`)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
