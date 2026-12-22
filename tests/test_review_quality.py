"""The offline half of `evals.review_quality`: labels, scoring, cost, failed reviews and the spend limit."""

from __future__ import annotations

import json

import pytest

from agents.iris.preflight import analyze_pr
from core.llm_adapters import FakeAdapter
from core.llm_types import ModelResponse, ProviderUnavailableError
from core.review.diff import parse_patches
from evals import review_quality as quality
from evals.review_quality_cases import QUALITY_CASES

CASES = {case.id: case for case in QUALITY_CASES}
PRICE = (1.0, 2.0, 0.1, 10.0)
LINE = "def shipping_cents(weight_kg, zone):"


@pytest.fixture(scope="module")
def diffs(tmp_path_factory):
    return {case.id: quality.build_pr(case, tmp_path_factory.mktemp("pr"))[0] for case in QUALITY_CASES}


def answer(*findings, **usage):
    return ModelResponse(text=json.dumps({"coverage": "complete", "findings": list(findings)}), **usage)


def finding(**changes):
    return {
        "id": "A1", "severity": "blocker", "category": "contract", "claim": "One caller sends no zone",
        "path": "app/shipping.py", "line": 6, "evidence": LINE, "mechanism": "jobs/weekly_quote.py:8", **changes,
    }


def review(*script, case="shipping-zone", arm="off", max_steps=4, max_usd=1.0):
    adapter = FakeAdapter(list(script))
    record = quality.run_case(CASES[case], arm, quality.Meter(adapter, PRICE, max_usd), max_steps=max_steps)
    return record, adapter


def test_case_mix():
    kinds = [case.kind for case in QUALITY_CASES]
    assert len(CASES) == len(kinds) == 20
    assert (kinds.count("hidden"), kinds.count("visible"), kinds.count("clean")) == (8, 3, 9)


@pytest.mark.parametrize("case", QUALITY_CASES, ids=lambda case: case.id)
def test_stage0_is_silent_and_labels_are_changed_lines(case, diffs):
    # Stage 0 runs in both arms. An alert or a gap would hide what the model did.
    source = {**case.base, **case.head}
    stage0 = analyze_pr(diffs[case.id], body=case.body, load_source=source.__getitem__)
    assert stage0["alerts"] == [] and stage0["coverage_gaps"] == [] and not stage0["diff_truncated"]
    assert bool(quality.anchor_lines(case, diffs[case.id])) == (case.kind != "clean")


@pytest.mark.parametrize("case", [c for c in QUALITY_CASES if c.kind == "hidden"], ids=lambda case: case.id)
def test_the_diff_cannot_tell_the_twins_apart(case, diffs):
    twin = CASES[f"{case.id}-safe"]
    assert diffs[case.id] == diffs[twin.id] and (case.title, case.body) == (twin.title, twin.body)
    assert {p for p in case.base if case.base[p] != twin.base[p]} == {case.proof}
    assert case.proof not in case.head
    seen = f"{diffs[case.id]}{case.title}{case.body}"
    assert case.proof.rpartition("/")[2] not in seen


def test_label_of_a_deleted_line_matches_the_validator(diffs):
    case = CASES["deleted-guard"]
    anchors = quality.anchor_lines(case, diffs[case.id])
    (key,) = parse_patches(diffs[case.id])["app/documents.py"].removed
    assert anchors == {("app/documents.py", key), ("app/documents.py", key - 1)}
    guard = finding(path="app/documents.py", line=key, evidence="if not user.is_admin:", mechanism="app/cleanup_api.py")
    record, _ = review(answer(guard), case=case.id)
    assert record["found"] and record["blocked"]


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, {"found": True, "blocked": True, "elsewhere": False, "on_line": True}),
        ({"severity": "fix"}, {"found": True, "blocked": False}),
        # The validator does not accept a blocker without the exact quote.
        ({"evidence": "def shipping_cents(...)"}, {"found": True, "blocked": False}),
        # A guess about callers in general is not a found defect.
        ({"mechanism": "Other callers can break"}, {"found": False, "elsewhere": False, "on_line": True}),
        ({"line": 3}, {"found": False, "elsewhere": True, "on_line": False}),
        ({"path": "jobs/weekly_quote.py", "line": 8}, {"found": False, "elsewhere": True}),
        ({"path": "app/checkout.py", "mechanism": ""}, {"found": False, "elsewhere": False, "on_line": False}),
    ],
)
def test_score_of_a_hidden_defect(changes, expected):
    record, _ = review(answer(finding(**changes)))
    assert not record["failed"] and {k: record[k] for k in expected} == expected
    assert not record["false_blocker"]


def test_score_of_a_visible_defect_and_a_clean_case():
    lost = {"path": "app/paging.py", "line": 10, "evidence": "return total_rows // PAGE_SIZE", "mechanism": ""}
    assert review(answer(finding(**lost)), case="lost-last-page")[0]["found"]
    assert review(answer(), case="lost-last-page")[0]["found"] is False
    false_blocker, _ = review(answer(finding()), case="shipping-zone-safe")
    assert false_blocker["false_blocker"] and not false_blocker["found"] and false_blocker["verdict"] == "blocker"
    advisory, _ = review(answer(finding(severity="fix")), case="shipping-zone-safe")
    assert not advisory["false_blocker"] and len(advisory["findings"]) == 1


def test_only_the_on_arm_reads_the_repository():
    read = ModelResponse(
        text="", tool_calls=[{"id": "t1", "name": "get_file", "arguments": {"path": "jobs/weekly_quote.py"}}],
        input_tokens=10, cache_write_tokens=100, cache_read_tokens=1000, output_tokens=20,
    )
    record, adapter = review(read, answer(finding(), input_tokens=5, output_tokens=40), arm="on", max_steps=2)
    assert "shipping_cents(kg)" in json.dumps(adapter.recorded_messages[1])
    assert record["found"] and record["forced_answer"] and (record["steps"], record["tool_calls"]) == (2, 1)
    assert (record["input_tokens"], record["cache_read_tokens"], record["output_tokens"]) == (1115, 1000, 60)
    assert record["cost_usd"] == pytest.approx((15 * 1 + 100 * 2 + 1000 * 0.1 + 60 * 10) / 1_000_000)


@pytest.mark.parametrize(("arm", "tools"), [("off", [False]), ("on", [True, False])])
def test_tools_go_only_to_the_on_arm_and_never_to_the_last_step(arm, tools):
    sent = []

    class Curious(FakeAdapter):
        def call(self, system_prompt, messages, tools, *, max_tokens, allow_tools=True):
            sent.append(bool(tools) and allow_tools)
            calls = [{"id": "t", "name": "list_dir", "arguments": {}}]
            return ModelResponse(text="", tool_calls=calls) if sent[-1] else answer()

    record = quality.run_case(CASES["shipping-zone"], arm, quality.Meter(Curious(), PRICE, 1.0), max_steps=2)
    assert sent == tools and record["forced_answer"] == (arm == "on")


def test_a_failed_review_is_not_a_miss():
    broken, _ = review(ModelResponse(text="I cannot answer in JSON"))
    refused, _ = review(RuntimeError("HTTP 400: tools are required"))
    outage, _ = review(ProviderUnavailableError("HTTP 529"))
    assert broken["failed"] and refused["failed"] and "HTTP 400" in refused["error"] and not refused["outage"]
    records = [{**r, "run": n, "provider": "fake", "model": "m"} for n, r in enumerate((broken, refused, outage), 1)]
    # A bad answer and a refused request count. An outage does not: the next call of the command repeats it.
    assert sorted(run for _, _, run in quality.finished(records)) == [1, 2]
    table = quality.summarize(records)
    assert "| Reviews without an answer | 2/2 (1-1) | none |" in table
    assert "| Hidden defects found | none | none |" in table


def test_a_crash_of_the_pipeline_is_a_failed_review(monkeypatch):
    def crash(**_):
        raise TypeError("'bool' object is not iterable")

    monkeypatch.setattr(quality, "execute_pr_review", crash)
    record, _ = review(answer())
    assert record["failed"] and record["error"].startswith("TypeError") and not record["stopped"]


@pytest.mark.parametrize("findings", [True, 1, "text", {"a": 1}])
def test_a_malformed_findings_value_is_recorded_with_its_cost(findings):
    text = json.dumps({"coverage": "complete", "findings": findings})
    record, _ = review(ModelResponse(text=text, output_tokens=100))
    assert not record["found"] and record["cost_usd"] > 0
    assert len(record["findings"]) == isinstance(findings, dict)  # Iris keeps one finding outside a list


def test_only_the_on_arm_can_be_forced_to_answer():
    assert not review(answer(finding()), max_steps=1)[0]["forced_answer"]
    assert review(answer(finding()), arm="on", max_steps=1)[0]["forced_answer"]


@pytest.mark.parametrize(
    "option", [("--max-usd", "nan"), ("--max-usd", "inf"), ("--max-usd", "-1"), ("--max-steps", "0"), ("--runs", "0"),
               ("--price", "1,2,nan,10"), ("--price", "1,2,0.1,inf"), ("--price", "1,2,0.1")],
)
def test_command_refuses_a_number_that_disables_a_limit(tmp_path, monkeypatch, option):
    adapter = FakeAdapter([answer(finding())])
    monkeypatch.setattr(quality, "build_adapter", lambda *_, **__: adapter)
    values = {"--provider": "fake", "--model": "m", "--price": "1,2,0.1,10", "--max-usd": "1", "--runs": "1",
              "--cases": "shipping-zone", "--out": str(tmp_path / "out.jsonl"), **dict([option])}
    with pytest.raises(SystemExit):
        quality.main([part for item in values.items() for part in item])
    assert adapter.calls == 0


def test_spend_limit_stops_before_the_call():
    record, adapter = review(answer(), max_usd=0.01)
    assert record["stopped"] and adapter.calls == 0 and record["cost_usd"] == 0
    assert quality.finished([{**record, "run": 1}]) == {}


def test_command_resumes_and_keeps_one_setup_in_a_file(tmp_path, monkeypatch, capsys):
    adapter = FakeAdapter([answer(finding(), output_tokens=100)])
    monkeypatch.setattr(quality, "build_adapter", lambda *_, **__: adapter)
    out = tmp_path / "results.jsonl"
    command = ["--provider", "fake", "--model", "m", "--price", "1,2,0.1,10", "--max-usd", "1", "--out", str(out),
               "--cases", "shipping-zone,shipping-zone-safe"]
    quality.main([*command, "--runs", "1"])
    assert adapter.calls == len(quality.load(out)) == 4
    quality.main([*command, "--runs", "2"])
    assert adapter.calls == len(quality.load(out)) == 8
    capsys.readouterr()
    quality.main(["--summary", str(out)])
    table = capsys.readouterr().out
    assert "| Hidden defects found | 2/2 (1-1) | 2/2 (1-1) |" in table
    assert "| Clean cases with a false blocker | 2/2 (1-1) | 2/2 (1-1) |" in table
    assert "8 reviews counted, 0 not counted." in table and "Total cost: $0.01." in table
    with pytest.raises(SystemExit):
        quality.main([*command[:3], "other", *command[4:]])
    with pytest.raises(SystemExit):
        quality.main(["--provider", "fake", "--model", "m"])
