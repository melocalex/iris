"""CLI entrypoint for Iris (`python -m agents.iris`)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core import db, engine, onboarding, scheduler
from core.agent import use
from core.config import AgentConfig
from core.daemon import Supervisor
from core.logging import configure_logging
from core.shield import prod_boot_check

from .agent import IRIS, build_iris
from .init_wizard import run_wizard


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="iris", description="Iris code reviewer & agent harness")
    parser.add_argument("--config", type=Path, default=Path("config/iris.yml"), help="Path to YAML config file")
    parser.add_argument("--check", action="store_true", help="Validate config & prod boot checks, then exit")
    parser.add_argument("--init", action="store_true", help="Generate config/iris.yml via setup wizard")
    parser.add_argument("--defaults", action="store_true", help="Use defaults with --init (non-interactive)")
    parser.add_argument("--run", action="store_true", help="Start live supervisor (health + scheduler + loops)")
    parser.add_argument("--preflight", type=Path, help="Run Stage 0 structural preflight on a unified diff file")
    parser.add_argument("--onboard", metavar="PERSON_ID", help="Run consent-first teammate onboarding into SQLite")
    parser.add_argument("--input", dest="inputs", action="append", default=[], help="Source file for --onboard (repeatable)")
    parser.add_argument("--confirm", action="store_true", help="Confirm and activate the pending onboarding profile")
    args = parser.parse_args(argv)

    if args.init:
        path = run_wizard(args.config, use_defaults=args.defaults)
        print(f"Wrote initial config to {path}")
        return 0

    cfg = AgentConfig.from_sources(slug="iris", yaml_path=args.config if args.config.exists() else None)
    agent = build_iris(cfg.voice) if cfg.voice != "default" else IRIS
    use(agent)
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
        errors = prod_boot_check(agent, cfg) + cfg.prod_errors()
        if errors:
            print("Refusing prod boot:\n- " + "\n- ".join(errors), file=sys.stderr)
            return 1

    if args.check:
        chain = ",".join(p.name for p in cfg.llm.active_providers) or "off"
        layers = ",".join(("stage0", *cfg.review_layers.layers))
        print(f"Iris config OK (env={cfg.env}, providers={chain}, voice={cfg.voice}, layers={layers})")
        return 0

    if args.onboard:
        db_path = cfg.db_path or str(agent.db_path)
        sources = []
        for raw_path in args.inputs:
            p = Path(raw_path)
            kind = "cv" if "cv" in p.name.lower() or "resume" in p.name.lower() else (
                "linkedin" if "linkedin" in p.name.lower() else "writing_sample"
            )
            sources.append({"kind": kind, "text": p.read_text(encoding="utf-8")})
        conn = db.connect(db_path)
        try:
            res = onboarding.submit_onboarding(conn, person_id=args.onboard, sources=sources)
            if args.confirm:
                onboarding.confirm_profile(conn, person_id=args.onboard, requester_id=args.onboard)
                res["status"] = "active"
            print(json.dumps(res, indent=2, ensure_ascii=False))
        finally:
            conn.close()
        return 0

    if args.run:
        db_path = cfg.db_path or str(agent.db_path)
        if cfg.llm.active_providers:
            _ = engine.build_adapter(cfg)  # Fail fast on missing API key before spawning loops
        sup = Supervisor(
            health_enabled=cfg.health.enabled,
            health_host=cfg.health.host,
            health_port=cfg.health.port,
        )

        def _tick_scheduler() -> None:
            conn = db.connect(db_path)
            try:
                scheduler.dispatch_due(conn, lambda item: None)
            finally:
                conn.close()

        sup.add_periodic("scheduler", 60.0, _tick_scheduler)
        print(f"Iris daemon running (health={cfg.health.host}:{cfg.health.port}, env={cfg.env})")
        sup.run_forever()
        return 0

    print(
        f"Iris ready (env={cfg.env}, provider={cfg.llm.provider}, model={cfg.llm.model}, "
        f"voice={cfg.voice}, engine={cfg.review_engine}). Use `--run`, `--init`, `--check`, or `iris-mcp`."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
