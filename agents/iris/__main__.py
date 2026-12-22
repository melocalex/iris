"""CLI entrypoint for Iris (`python -m agents.iris`)."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from core import db, engine, onboarding
from .runtime import configure_tasks, validate_runtime
from core.agent import use
from core.config import AgentConfig
from core.daemon import Supervisor
from core.logging import configure_logging
from core.shield import prod_boot_check

from .analyzers.contracts import validate_rules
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
    parser.add_argument("--repo", default="", help="owner/repository for contract checks")
    parser.add_argument("--source-repo", type=Path, help="Local Git repository for full source checks")
    parser.add_argument("--head", help="Full Git commit SHA for --source-repo")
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

    rules = args.config.with_name("preflight.yml")
    validate_rules(rules)
    if args.preflight:
        from .analyzers.linters import check_linters
        from .preflight import analyze_pr

        from core.clones import read_object_file
        check_linters(cfg.linters)
        loader = None
        if args.source_repo or args.head:
            if not args.source_repo or not re.fullmatch(r"[a-fA-F0-9]{40}(?:[a-fA-F0-9]{24})?",args.head or ""):
                parser.error("Provide --source-repo and --head with a full commit SHA")
            def loader(path):
                return read_object_file(args.source_repo,path,args.head)
        # `read_text` turns a lone CR into a new line. That line has no diff prefix, so Stage 0 would skip it.
        diff = args.preflight.read_bytes().decode("utf-8").replace("\r\n", "\n")
        result = analyze_pr(diff,repo=args.repo,
                            load_source=loader,custom_rules_path=rules,diff_limit=cfg.diff_limit,
                            linters=cfg.linters)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0

    if cfg.is_prod:
        errors = prod_boot_check(agent, cfg)
        if errors:
            print("Refusing prod boot:\n- " + "\n- ".join(errors), file=sys.stderr)
            return 1

    validate_runtime(cfg)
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
        adapter = engine.build_adapter(cfg) if cfg.llm.active_providers else None
        sup = Supervisor(
            health_enabled=cfg.health.enabled,
            health_host=cfg.health.host,
            health_port=cfg.health.port,
        )

        configure_tasks(sup, cfg, db_path, adapter, args.config.with_name("preflight.yml"))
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
