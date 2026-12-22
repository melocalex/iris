"""Full-source checks, operator feedback and risk-based routing, without external models."""

from contextlib import closing
import json

import pytest
from agents.iris import feedback
from agents.iris.preflight import analyze_pr
from agents.iris.watcher import execute_pr_review
from agents.iris.watcher.routing import RoutedEngine
from core import db
from core.health import MetricsRegistry
from core.llm_adapters import FakeAdapter, FallbackAdapter
from core.llm_types import ModelResponse, ProviderUnavailableError
from core.memory import Memory
from core.review.schema import validate_review_dict
from core.review_config import ReviewLayersConfig


def patch(path, source, changed=None):
    return f"diff --git a/{path} b/{path}\n@@ -1 +1,{len(source.splitlines())} @@\n" + "".join(
        ("+" if not changed or n in changed else " ") + line + "\n"
        for n, line in enumerate(source.splitlines(), 1)
    )


def analyze(tmp_path, path, source, changed=None, snapshot=None):
    pytest.importorskip("tree_sitter_kotlin")
    rules = tmp_path / "preflight.yml"
    rules.write_text("semantic: true")
    return analyze_pr(
        patch(path, source, changed),
        custom_rules_path=rules,
        load_source=lambda _: source if snapshot is None else snapshot,
    )


@pytest.mark.parametrize(
    "path,source",
    [
        ("Sample.kt", 'fun f() {\n val a = user.cvv\n val b = a\n Log.d("x", b)\n}'),
        ("Sample.java", 'class A { void f() {\n String a = user.cvv;\n String b = a;\n Log.i("x", b);\n}}'),
        ("sample.ts", "function f() {\n const a = user.cvv;\n const b = a;\n console.log(b);\n}"),
        ("sample.tsx", "function f() {\n const a = user.cvv;\n const b = a;\n console.log(b);\n}"),
    ],
)
def test_alias_across_context(tmp_path, path, source):
    out = analyze(tmp_path, path, source, {4})
    assert not out["coverage_gaps"]
    assert [(a["category"], a["file_line"]) for a in out["alerts"]] == [("security", 4)]
    assert not analyze(tmp_path, path, source.replace("user.cvv", "user.name"), {4})["alerts"]
    assert not analyze(tmp_path, path, source, {1})["alerts"]
    assert analyze(tmp_path, path, source, {4}, snapshot="stale")["coverage_gaps"]


@pytest.mark.parametrize(
    "path,source",
    [
        ("Sample.kt", "fun f() {\n val a = invoice.amount.toDouble()\n val b = BigDecimal(a)\n}"),
        (
            "Sample.java",
            "class A { void f() {\n double a = invoice.amount.doubleValue();\n BigDecimal b = new BigDecimal(a);\n}}",
        ),
        ("sample.ts", "function f() {\n const a = parseFloat(invoice.amount);\n charge(a);\n}"),
    ],
)
def test_floating_alias(tmp_path, path, source):
    assert any(
        a["category"] == "integrity" and a.get("file_line") == 3
        for a in analyze(tmp_path, path, source, {3})["alerts"]
    )


def test_no_tracking_after_reassignment_or_shadow(tmp_path):
    for statement in [
        'a = "safe"; console.log(a);',
        "{ const a = user.name; console.log(a); }",
        "console.log(mask(a));",
    ]:
        source = "function f() {\n let a = user.cvv;\n " + statement + "\n}"
        assert not analyze(tmp_path, "sample.ts", source, {3})["alerts"]


def test_consumer_requirements(tmp_path):
    rules = tmp_path / "preflight.yml"
    rules.write_text("""contracts:
  - provider: org/api
    path: openapi.json
    pointer: /paths/~1orders/get/parameters/0/schema/type
    equals: string
    consumer: org/client
    consumer_path: api.ts
""")

    def run(kind, repo="org/api"):
        data = json.dumps({"paths": {"/orders": {"get": {"parameters": [{"schema": {"type": kind}}]}}}})
        return analyze_pr(
            patch("openapi.json", data), repo=repo, custom_rules_path=rules, load_source=lambda _: data
        )

    assert not run("string")["alerts"]
    assert not run("integer", "org/unrelated")["alerts"]
    (alert,) = run("integer")["alerts"]
    assert alert["category"] == "cross-repo" and "org/client" in alert["message"]
    removed = "diff --git a/openapi.json b/openapi.json\ndeleted file mode 100644\n--- a/openapi.json\n+++ /dev/null\n@@ -1 +0,0 @@\n-{}\n"
    assert analyze_pr(removed, repo="org/api", custom_rules_path=rules)["alerts"]
    assert analyze_pr(patch("openapi.json", "{}"), repo="org/api", custom_rules_path=rules)["coverage_gaps"]


def run_review(
    conn, *, head="1", repo="org/test", source="value = 42", path="main.py", engine=None, number=1, **kwargs
):
    finding = dict(
        path=path, line=1, claim="Prefer named constant", category="pattern", severity="fix", evidence=source
    )
    finding.update(kwargs)
    return execute_pr_review(
        mem=Memory(conn),
        repo=repo,
        pr={"number": number, "head": {"sha": head}},
        diff=patch(path, source),
        checks=[],
        reviewer_prompt="",
        layers_config=ReviewLayersConfig(),
        engines={"llm": engine} if engine else None,
        review_fn=None if engine else lambda *_: {"coverage": "complete", "findings": [finding]},
    )


def test_feedback_is_local_reversible_and_does_not_change_verdict(tmp_path):
    path = tmp_path / "db"
    with closing(db.connect(path)) as conn:
        assert run_review(conn)["inline_count"] == 1
        feedback.main([str(path), "--false-positive", "1"])
        repeat = run_review(conn, head="2")
        assert repeat["hidden_advisories"] == 1 and repeat["inline_count"] == 0
        assert repeat["verdict"] == "nonblocking" and not repeat["approval_prompt"]
        for options in [
            dict(repo="org/other"),
            dict(source="value = 43"),
            dict(severity="blocker"),
            dict(category="security"),
        ]:
            assert run_review(conn, **options)["inline_count"] == 1
        feedback.decide(conn, 1, restore=True)
        assert run_review(conn, number=2)["inline_count"] == 1
        feedback.decide(conn, 1)
        conn.execute("UPDATE finding_feedback SET expires_at='2000-01-01'")
        assert run_review(conn, number=3)["inline_count"] == 1


def test_feedback_is_read_with_one_query():
    lines = [f"value{n} = {n}" for n in range(1, 21)]
    diff = "diff --git a/a.py b/a.py\n@@ -0,0 +1,20 @@\n" + "".join(f"+{x}\n" for x in lines)
    raw = {"coverage": "complete", "findings": [
        {"severity": "fix", "category": "pattern", "claim": "Name it", "path": "a.py", "line": n, "evidence": x}
        for n, x in enumerate(lines, 1)
    ]}
    with closing(db.connect(":memory:")) as conn:
        execute_pr_review(
            mem=Memory(conn), repo="org/repo", pr={"number": 1, "head": {"sha": "1"}}, diff=diff, checks=[],
            reviewer_prompt="", review_fn=lambda *_: raw,
        )
        for number in (2, 9):
            finding = conn.execute("SELECT id FROM review_findings WHERE line=?", (number,)).fetchone()[0]
            feedback.decide(conn, finding)
        queries = []
        conn.set_trace_callback(queries.append)
        review = validate_review_dict(raw, touched_files={"a.py"}, diff=diff)
        visible, fingerprints = feedback.apply_feedback(conn, "org/repo", review, diff, 1)
        assert len(queries) == 1 and len(fingerprints) == 20
        assert [f.line for f in visible] == [n for n in range(1, 21) if n not in (2, 9)]


def test_no_operator_mute_for_blocker():
    with closing(db.connect(":memory:")) as conn:
        assert run_review(conn, severity="blocker")["verdict"] == "blocker"
        with pytest.raises(ValueError):
            feedback.decide(conn, 1)


def test_migration_preserves_previous_findings(tmp_path):
    path = tmp_path / "db"
    with closing(db.connect(path)) as conn:
        Memory(conn).record_findings("a/b", 1, "abc", [{"claim": "prior"}])
        conn.executescript("DROP TABLE finding_feedback; UPDATE schema_meta SET value='1';")
    with closing(db.connect(path)) as conn:
        assert conn.execute("SELECT claim FROM review_findings").fetchone()[0] == "prior"
        assert conn.execute("SELECT count(*) FROM finding_feedback").fetchone()[0] == 0
        assert list(tmp_path.glob("db.bak-pre-migrate-*"))


def test_risk_cost_and_fallback(tmp_path):
    result = ModelResponse(text='{"coverage":"complete","findings":[]}', input_tokens=500, output_tokens=100)
    strong = FakeAdapter([result], model="claude-sonnet-4-5")
    cheap = FakeAdapter([result, ProviderUnavailableError("offline")], model="claude-haiku-4-5")
    metrics = MetricsRegistry()
    path = tmp_path / "db"
    engine = RoutedEngine(FallbackAdapter([strong, cheap]), path, metrics, 5)
    with closing(db.connect(path)) as conn:
        assert run_review(conn, engine=engine)["risk"] == "routine"
        assert (strong.calls, cheap.calls) == (0, 1)
        assert run_review(conn, engine=engine, path="refund.py")["risk"] == "elevated"
        assert (strong.calls, cheap.calls) == (1, 1)
        assert run_review(conn, engine=engine)["verdict"] == "clean"
        assert (strong.calls, cheap.calls) == (2, 2)
        assert [r[0] for r in conn.execute("SELECT model FROM llm_usage ORDER BY rowid")] == [
            cheap.model,
            strong.model,
            strong.model,
        ]
        assert metrics.snapshot()["iris_route_economy_total"] == 2


def test_broken_tree_discloses_line(tmp_path):
    result = analyze(tmp_path, "demo.kt", "fun x( {")
    assert "semantic parse incomplete at line" in result["coverage_gaps"][0]


def test_rename_and_yaml_consumer(tmp_path):
    rules = tmp_path / "preflight.yml"
    rules.write_text("""contracts:
  - provider: org/api
    path: spec.yaml
    pointer: /paths/~1orders/get
    consumer: org/client
    consumer_path: client.ts
""")
    source = "paths:\n  /orders:\n    get: {}"
    opts = dict(repo="org/api", custom_rules_path=rules)
    assert not analyze_pr(patch("spec.yaml", source), load_source=lambda _: source, **opts)["alerts"]
    diff = (
        "diff --git a/spec.yaml b/v2.yaml\nsimilarity index 100%\nrename from spec.yaml\nrename to v2.yaml\n"
    )
    assert analyze_pr(diff, **opts)["alerts"][0]["category"] == "cross-repo"


def test_unknown_cost_preserves_configured_order(tmp_path):
    response = ModelResponse(text='{"coverage":"complete","findings":[]}')
    primary = FakeAdapter([response], model="unknown-model")
    cheap = FakeAdapter([response], model="claude-haiku-4-5")
    path = tmp_path / "db"
    engine = RoutedEngine(FallbackAdapter([primary, cheap]), path, MetricsRegistry(), 5)
    with closing(db.connect(path)) as conn:
        assert run_review(conn, engine=engine)["verdict"] == "clean"
        assert (primary.calls, cheap.calls) == (1, 0)


def test_economy_model_retains_provider_and_base_url(tmp_path, monkeypatch):
    from agents.iris.watcher.routing import configured_router
    from core.config import AgentConfig
    from core.llm_adapters import build_adapter

    monkeypatch.setenv("IRIS_OPENAI_API_KEY", "local-test")
    cfg = AgentConfig.from_sources(
        environ={
            "IRIS_LLM_PROVIDER": "openai",
            "IRIS_COST_ROUTING": "true",
            "IRIS_ECONOMY_MODEL": "cheap",
            "IRIS_OPENAI_BASE_URL": "http://127.0.0.1:19998/v1",
        }
    )
    router = configured_router(cfg, build_adapter(cfg), tmp_path / "db", MetricsRegistry())
    assert router.candidates[1].model == "cheap"
    assert router.candidates[1].base_url == router.candidates[0].base_url == "http://127.0.0.1:19998/v1"


def test_deterministic_finding_is_ineligible():
    with closing(db.connect(":memory:")) as conn:
        out = run_review(conn, source="result = requests.get(url)")
        row = conn.execute("SELECT id FROM review_findings WHERE finding_key='S1'").fetchone()
        assert row and out["stage0_alerts"] == 1
        with pytest.raises(ValueError):
            feedback.decide(conn, row[0])


def test_cli_reads_pinned_file_instead_of_worktree(tmp_path, capsys):
    pytest.importorskip("tree_sitter_kotlin")
    from agents.iris.__main__ import main
    import subprocess

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True)

    git("init", "-q")
    file = tmp_path / "Order.ts"
    file.write_text("const a = card.cvv;\nconsole.log(a);\n")
    git("add", "Order.ts")
    git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", "snapshot")
    sha = git("rev-parse", "HEAD").strip()
    diff = tmp_path / "review.diff"
    diff.write_text(git("show", "--format=", sha))
    file.write_text("console.log('uncommitted');\n")
    (tmp_path / "preflight.yml").write_text("semantic: true")
    assert (
        main(
            [
                "--config",
                str(tmp_path / "iris.yml"),
                "--preflight",
                str(diff),
                "--source-repo",
                str(tmp_path),
                "--head",
                sha,
                "--repo",
                "org/api",
            ]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert not out["coverage_gaps"]
    assert any(a.get("file_line") == 2 for a in out["alerts"])
