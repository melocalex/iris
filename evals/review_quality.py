"""Measure review quality with a live model: the native `llm` layer without and with `review.repo_context`.

This is opt-in. It calls a model provider and costs money. `evals.runner` stays offline and does not use it.

    python -m evals.review_quality --provider <name> --model <model> --price <in,write,read,out> --max-usd 5
    python -m evals.review_quality --summary store/review-quality.jsonl
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import statistics
import subprocess
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from agents.iris.review_engines import LLMEngine
from agents.iris.watcher import execute_pr_review
from core import db, repo_reader, secrets
from core.config import AgentConfig
from core.llm_adapters import CreditExhaustedError, ModelAdapter, ProviderUnavailableError, build_adapter
from core.memory import Memory
from core.review.diff import parse_patches
from core.review.schema import as_list

from .review_quality_cases import QUALITY_CASES, QualityCase

ROOT = Path(__file__).resolve().parent.parent
ARMS = ("off", "on")  # `review.repo_context`
REPO = "example/shop"


class SpendLimit(BaseException):
    """Not an `Exception`: the review pipeline turns those into a coverage gap and continues."""


class Meter:
    """Counts each model call, and refuses a call that could pass the spend limit."""

    def __init__(self, adapter: ModelAdapter, price: tuple[float, ...], max_usd: float, spent: float = 0.0) -> None:
        self.adapter, self.price, self.max_usd, self.spent = adapter, price, max_usd, spent
        self.calls: list[dict[str, Any]] = []
        self.outage = ""

    @property
    def provider(self) -> str:
        return self.adapter.provider

    @property
    def model(self) -> str:
        return self.adapter.model

    def cost(self, fresh: int, cache_write: int, cache_read: int, output: int) -> float:
        # Anthropic reports `input_tokens` without the cached tokens. The other adapters report no cached
        # tokens, so their cost is an upper bound.
        return sum(n * p for n, p in zip((fresh, cache_write, cache_read, output), self.price)) / 1_000_000

    def call(self, system_prompt, messages, tools, *, max_tokens, **options):
        # Two characters for each token is more tokens than real text has.
        tokens = (len(system_prompt) + len(json.dumps(messages)) + len(json.dumps(tools))) // 2
        worst = (tokens * max(self.price[:3]) + max_tokens * self.price[3]) / 1_000_000
        if self.spent + worst > self.max_usd:
            raise SpendLimit
        try:
            response = self.adapter.call(system_prompt, messages, tools, max_tokens=max_tokens, **options)
        except (CreditExhaustedError, ProviderUnavailableError) as exc:
            self.outage = secrets.redact(str(exc))[:300]
            raise
        used = (response.input_tokens, response.cache_write_tokens, response.cache_read_tokens, response.output_tokens)
        self.spent += self.cost(*used)
        # An engine can keep the tool list and forbid its use (`allow_tools=False`).
        may_use_tools = bool(tools) and options.get("allow_tools", True)
        self.calls.append({"tools": may_use_tools, "tool_calls": len(response.tool_calls), "usage": used})
        return response


class Engine(LLMEngine):
    """The native engine. It also keeps the raw answer, or the reason why there is none."""

    raw: dict[str, Any] | None = None
    error = ""

    def review(self, ctx):
        try:
            self.raw = super().review(ctx)
        except Exception as exc:
            self.error = secrets.redact(str(exc))[:300]
            raise
        return self.raw


def _git(root: Path, *args: str) -> str:
    env = secrets.scrubbed_env(
        extra={
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            **{f"GIT_{who}_{key}": value for who in ("AUTHOR", "COMMITTER") for key, value in (
                ("NAME", "Example"), ("EMAIL", "dev@example.com"), ("DATE", "2026-01-01T00:00:00Z"),
            )},
        }
    )
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True, env=env).stdout


def build_pr(case: QualityCase, root: Path) -> tuple[str, str]:
    """Create the repository of one case below `root`. Return the diff and the head commit."""
    _git(root, "init", "-q", ".")
    commits = []
    for files in (case.base, case.head):
        for name, text in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", case.title)
        commits.append(_git(root, "rev-parse", "HEAD").strip())
    return _git(root, "diff", "--no-ext-diff", *commits), commits[1]


def anchor_lines(case: QualityCase, diff: str) -> set[tuple[str, int]]:
    """Resolve the labels to RIGHT-side lines. A deletion sits before its key or after the line above it."""
    found: set[tuple[str, int]] = set()
    for path, text in case.anchors:
        patch = parse_patches(diff)[path]
        added = {(path, n) for n in patch.added if patch.lines[n] == text}
        removed = {(path, n - shift) for n, texts in patch.removed.items() if text in texts for shift in (0, 1)}
        if not added and not removed:
            raise ValueError(f"{case.id}: label is not a changed line: {text}")
        found |= added or removed
    return found


def score(case: QualityCase, anchors: set[tuple[str, int]], findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare the validated findings with the label.

    `found`: on a labelled line and, for a hidden defect, it names the file that proves the defect.
    `elsewhere`: it names that file (or sits in the labelled file) but cites a different line.
    """
    def names_proof(finding: dict[str, Any]) -> bool:
        return not case.proof or Path(case.proof).name in f"{finding['path']} {finding['text']}"

    hits = [f for f in findings if (f["path"], f["line"]) in anchors and names_proof(f)]
    files = {path for path, _ in anchors}
    near = [f for f in findings if anchors and names_proof(f) and (case.proof or f["path"] in files)]
    blockers = [f for f in findings if f["severity"] == "blocker"]
    return {
        "found": bool(hits),
        "blocked": any(f["severity"] == "blocker" for f in hits),
        "elsewhere": bool(near) and not hits,
        "on_line": any((f["path"], f["line"]) in anchors for f in findings),
        "false_blocker": case.kind == "clean" and bool(blockers),
    }


def run_case(case: QualityCase, arm: str, meter: Meter, *, max_steps: int) -> dict[str, Any]:
    """Review one case once. The record says `failed` when the layer gave no review: that is not a miss."""
    meter.calls, meter.outage = [], ""
    before, start = meter.spent, time.monotonic()
    engine = Engine(meter, max_steps=max_steps)
    record: dict[str, Any] = {"case": case.id, "kind": case.kind, "arm": arm, "stopped": False}
    out: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as tmp, closing(db.connect(":memory:")) as conn:
        source = Path(tmp) / "source"
        source.mkdir()
        diff, head = build_pr(case, source)

        def open_repo(_repo: str, sha: str) -> repo_reader.RepoReader:
            return repo_reader.open_commit(Path(tmp) / "cache.git", f"file://{source}", sha)

        try:
            out = execute_pr_review(
                mem=Memory(conn),
                repo=REPO,
                pr={"number": 1, "head": {"sha": head}, "title": case.title, "body": case.body},
                diff=diff,
                checks=[],
                reviewer_prompt=(ROOT / "agents/iris/reviewer.md").read_text(encoding="utf-8"),
                engines={"llm": engine},
                layers_config=AgentConfig().review_layers,
                load_source=lambda _repo, _sha, path: (source / path).read_text(encoding="utf-8"),
                open_repo=open_repo if arm == "on" else None,
            )
        except SpendLimit:
            record["stopped"] = True
        except Exception as exc:  # a crash of the pipeline is a result too, and the calls before it cost money
            engine.error = secrets.redact(f"{type(exc).__name__}: {exc}")[:300]
        rows = conn.execute(
            "SELECT severity, category, path, line, claim FROM review_findings ORDER BY id LIMIT 200"
        ).fetchall()
        anchors = anchor_lines(case, diff)

    raw_findings = as_list((engine.raw or {}).get("findings"))
    details = {
        str(f.get("claim") or "").strip()[:500]: " ".join(str(f.get(k) or "") for k in ("mechanism", "scenario", "fix"))
        for f in raw_findings
        if isinstance(f, dict)
    }
    findings = [
        {"severity": sev, "category": cat, "path": path, "line": line, "text": f"{claim} {details.get(claim, '')}"}
        for sev, cat, path, line, claim in rows
    ]
    usage = [c["usage"] for c in meter.calls]
    return {
        **record,
        **score(case, anchors, findings),
        "failed": engine.raw is None or not out,
        "error": engine.error,
        "outage": meter.outage,
        "verdict": out.get("verdict", ""),
        "coverage": out.get("coverage", ""),
        "findings": findings,
        "steps": len(usage),
        "tool_calls": sum(c["tool_calls"] for c in meter.calls),
        "forced_answer": arm == "on" and len(usage) == max_steps and not meter.calls[-1]["tools"],
        "input_tokens": sum(sum(u[:3]) for u in usage),
        "cache_read_tokens": sum(u[2] for u in usage),
        "output_tokens": sum(u[3] for u in usage),
        "cost_usd": round(meter.spent - before, 6),
        "seconds": round(time.monotonic() - start, 1),
    }


def load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def finished(records: list[dict[str, Any]]) -> dict[tuple[str, str, int], dict[str, Any]]:
    """Reviews that count. An outage of the provider or a stop at the spend limit says nothing about quality."""
    return {(r["case"], r["arm"], r["run"]): r for r in records if not r["stopped"] and not r["outage"]}


def _rate(rows: list[dict[str, Any]], key: str) -> str:
    """`hits/reviews (lowest-highest hits of one run)`."""
    if not rows:
        return "none"
    per_run = [sum(r[key] for r in rows if r["run"] == n) for n in sorted({r["run"] for r in rows})]
    return f"{sum(per_run)}/{len(rows)} ({min(per_run)}-{max(per_run)})"


def _middle(rows: list[dict[str, Any]], key: str, form: str) -> str:
    values = [r[key] for r in rows]
    return f"{form} ({form}-{form})".format(statistics.median(values), min(values), max(values)) if values else "none"


def summarize(records: list[dict[str, Any]]) -> str:
    """Two Markdown tables: totals for each arm, then the result of each case."""
    done = list(finished(records).values())
    arms = {arm: [r for r in done if r["arm"] == arm] for arm in ARMS}

    def pick(arm: str, *kinds: str) -> list[dict[str, Any]]:
        return [r for r in arms[arm] if r["kind"] in kinds and not r["failed"]]

    measures = {
        "Hidden defects found": lambda a: _rate(pick(a, "hidden"), "found"),
        "Hidden defects found as a blocker": lambda a: _rate(pick(a, "hidden"), "blocked"),
        "Hidden defects with any finding on the right line": lambda a: _rate(pick(a, "hidden"), "on_line"),
        "Hidden defects named on a different line": lambda a: _rate(pick(a, "hidden"), "elsewhere"),
        "Visible defects found": lambda a: _rate(pick(a, "visible"), "found"),
        "Visible defects found as a blocker": lambda a: _rate(pick(a, "visible"), "blocked"),
        "Clean cases with a false blocker": lambda a: _rate(pick(a, "clean"), "false_blocker"),
        "Clean cases with the verdict `inconclusive`": lambda a: _rate(
            [{**r, "open": r["verdict"] == "inconclusive"} for r in pick(a, "clean")], "open"
        ),
        "Clean cases with a finding": lambda a: _rate(
            [{**r, "noise": bool(r["findings"])} for r in pick(a, "clean")], "noise"
        ),
        "Reviews without an answer": lambda a: _rate(arms[a], "failed"),
        "Reviews that used the last step": lambda a: _rate(arms[a], "forced_answer"),
        "Model steps, median (range)": lambda a: _middle(arms[a], "steps", "{:g}"),
        "Input tokens, median (range)": lambda a: _middle(arms[a], "input_tokens", "{:,.0f}"),
        "Output tokens, median (range)": lambda a: _middle(arms[a], "output_tokens", "{:,.0f}"),
        "Cost in USD, median (range)": lambda a: _middle(arms[a], "cost_usd", "{:.4f}"),
        "Seconds, median (range)": lambda a: _middle(arms[a], "seconds", "{:.0f}"),
    }
    lines = ["| Measure | `repo_context` off | `repo_context` on |", "| --- | ---: | ---: |"]
    lines += [f"| {name} | {show('off')} | {show('on')} |" for name, show in measures.items()]
    lines += ["", "| Case | Kind | Measure | Off | On |", "| --- | --- | --- | ---: | ---: |"]
    for case in dict.fromkeys(r["case"] for r in done):
        rows = {arm: [r for r in arms[arm] if r["case"] == case and not r["failed"]] for arm in ARMS}
        kind = next(r["kind"] for r in done if r["case"] == case)
        key, label = ("false_blocker", "false blocker") if kind == "clean" else ("found", "found")
        counts = [f"{sum(r[key] for r in rows[arm])}/{len(rows[arm])}" for arm in ARMS]
        lines.append(f"| `{case}` | {kind} | {label} | {counts[0]} | {counts[1]} |")
    models = ", ".join(sorted({f"{r['provider']} {r['model']}" for r in records}))
    lines += ["", f"{len(done)} reviews counted, {len(records) - len(done)} not counted. Models: {models}. "
              f"Total cost: ${sum(r['cost_usd'] for r in records):.2f}."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--summary", type=Path, help="print the tables of an earlier run and stop")
    parser.add_argument("--provider")
    parser.add_argument("--model")
    parser.add_argument("--price", help="USD per million tokens: input,cache write,cache read,output")
    parser.add_argument("--max-usd", type=float, help="spend limit for all records in --out")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--max-steps", type=int, default=AgentConfig().llm.max_tool_steps)
    parser.add_argument("--cases", help="comma-separated case IDs (default: all)")
    parser.add_argument("--out", type=Path, default=ROOT / "store" / "review-quality.jsonl")
    args = parser.parse_args(argv)
    if args.summary:
        print(summarize(load(args.summary)))
        return 0
    if None in (args.provider, args.model, args.price, args.max_usd):
        parser.error("--provider, --model, --price and --max-usd are required")
    price = tuple(float(p) for p in args.price.split(","))
    if len(price) != 4 or not all(math.isfinite(p) and p >= 0 for p in price):
        parser.error("--price needs four numbers")
    if not math.isfinite(args.max_usd) or args.max_usd < 0:  # `nan` would switch the spend limit off
        parser.error("--max-usd needs a number")
    if args.runs < 1 or args.max_steps < 1:
        parser.error("--runs and --max-steps must be 1 or more")
    cases = {c.id: c for c in QUALITY_CASES}
    wanted = args.cases.split(",") if args.cases else list(cases)
    if unknown := [name for name in wanted if name not in cases]:
        parser.error(f"unknown case: {', '.join(unknown)}")

    records = load(args.out)
    setup = {"provider": args.provider, "model": args.model, "max_steps": args.max_steps}
    if any({k: r[k] for k in setup} != setup for r in records):
        parser.error("--out holds records of another provider, model or step limit: use a new file")
    environ = {**os.environ, "IRIS_LLM_PROVIDERS": args.provider, "IRIS_LLM_MODEL": args.model}
    adapter = build_adapter(AgentConfig.from_sources(environ=environ), environ=environ)
    meter = Meter(adapter, price, args.max_usd, sum(r["cost_usd"] for r in records))
    done = finished(records)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Alternate the arms, so a change at the provider during the measurement affects both.
    todo = [(n, name, arm) for n in range(1, args.runs + 1) for name in wanted for arm in ARMS]
    for run, name, arm in todo:
        if (name, arm, run) in done:
            continue
        record = {
            **setup, "run": run, "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            **run_case(cases[name], arm, meter, max_steps=args.max_steps),
        }
        records.append(record)
        with args.out.open("a", encoding="utf-8") as sink:
            sink.write(json.dumps(record) + "\n")
        state = "failed" if record["failed"] else record["verdict"]
        print(f"run {run} {name} {arm}: {state}, {record['steps']} steps, ${meter.spent:.4f} spent", flush=True)
        if record["stopped"]:
            print("Stopped before a call that could pass --max-usd.")
            break
    print(summarize(records))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
