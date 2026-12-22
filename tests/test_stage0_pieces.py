"""A piece of a Python file can start inside a string or a loop. Stage 0 must not hide code because of that."""
from __future__ import annotations

import time
import tokenize

import pytest

from agents.iris.analyzers import python_lines
from agents.iris.preflight import analyze_pr

CALL = "resp = requests.get(url, verify=False, timeout=5)"
QUOTES = '"""'


def diff(*rows: str, start: int = 10) -> str:
    old, new = (sum(row[0] in kinds for row in rows) for kinds in (" -", " +"))
    head = f"diff --git a/app/pay.py b/app/pay.py\n--- a/app/pay.py\n+++ b/app/pay.py\n@@ -{start},{old} +{start},{new} @@\n"
    return head + "\n".join(rows) + "\n"


def alerts(*rows: str, start: int = 10, **options) -> list[tuple[str, int]]:
    found = analyze_pr(diff(*rows, start=start), **options)["alerts"]
    return [(a["severity"], a["file_line"]) for a in found if a["path"]]


@pytest.mark.parametrize("quotes", ['"""', "'''"])
@pytest.mark.parametrize(
    "end",
    [["+    More words about the call.", "+    {q}"], ["+    More words about the call.{q}"], [" ", "     {q}"]],
    ids=["own-line", "same-line", "context"],
)
def test_code_after_the_end_of_a_docstring(quotes, end):
    rows = [row.format(q=quotes) for row in end]
    rows += [f"+    {CALL}", "     return resp"]
    assert alerts(*rows) == [("blocker", 8 + len(rows))]
    assert analyze_pr(diff(*rows))["coverage_gaps"] == ["app/pay.py: Python parse incomplete near line 10"]


@pytest.mark.parametrize(
    "code",
    [
        ["client = httpx.Client(", "    verify=False,", ")"],
        ["client = httpx.Client(url, verify=False", ")"],
        ["client = httpx.Client(", "    url, verify=False)"],
        ["with httpx.Client(verify=False) as client:", "    client.get(url)"],
        ["eval(payload)"],
        ["logger.info(cpf)"],
        ['logger.info(f"cpf={cpf}")'],
    ],
)
def test_every_form_of_a_dangerous_line(code):
    found = alerts("     End of the text.", f"     {QUOTES}", *(f"+    {row}" for row in code))
    assert [severity for severity, _ in found] == ["blocker"]


@pytest.mark.parametrize("line", ["{q}; {c}", "End of the text.{q}; {c}", "End of the text.{q} ;{c}"])
def test_code_on_the_line_of_the_closing_quotes(line):
    assert alerts("     Text.", "+    " + line.format(q=QUOTES, c=CALL), "     return resp") == [("blocker", 11)]


def test_the_other_kind_of_quotes_does_not_hide_code():
    """The piece starts inside a string with single quotes, and that text holds double quotes."""
    other = "'''"
    rows = [f" {QUOTES}", f" {other}", f"+{CALL}", f" {other} {QUOTES}"]
    assert alerts(*rows) == [("blocker", 12)]


def test_a_file_that_differs_from_the_diff_is_read_as_a_piece():
    rows = ["     End of the text.", f"     {QUOTES}", f"+    {CALL}", "     return resp"]
    assert alerts(*rows, load_source=lambda _: "x = 1\n") == [("blocker", 12)]


def test_code_between_two_docstrings_is_not_a_string():
    rows = [f"     {QUOTES}", f"+    {CALL}", "     return resp", " ", " def other():", f"     {QUOTES}"]
    assert alerts(*rows) == [("blocker", 11)]


def test_a_piece_that_parses_can_still_hide_code():
    """Python reads the code between the end of one string and the start of the next as a string."""
    rows = [f" {QUOTES}", " import requests", f"+{CALL}", f" {QUOTES}"]
    result = analyze_pr(diff(*rows))
    assert [(a["severity"], a["file_line"]) for a in result["alerts"]] == [("blocker", 12)]
    assert result["coverage_gaps"] == ["app/pay.py: Python string unclear near line 10"]
    harmless = [row.replace("verify=False, ", "") for row in rows]
    result = analyze_pr(diff(*harmless))
    assert result["alerts"] == [] and result["coverage_gaps"] == ["app/pay.py: Python string unclear near line 10"]


@pytest.mark.parametrize(
    "rows",
    [
        # Prose is not code, in each reading.
        [f"     {QUOTES}", "+    Do not print(password).", f"     {QUOTES}"],
        [f"     {QUOTES}", "+    Never use verify=False here.", "+    Do not call eval(x) or print(password).", f"     {QUOTES}"],
        ["+    Never use verify=False here. Do not call eval(x).", f"     {QUOTES}", "     return url"],
        # The text before the quotes shows that a string starts.
        [" def f(url):", f"+    {QUOTES}", "+    verify=False", "+    eval(payload)", f"+    {QUOTES}"],
        ["     )", f"+    doc = {QUOTES}", "+    verify=False", f"+    {QUOTES}"],
        ["     )", f"+    run(r{QUOTES}", "+    eval(payload)", f"+    {QUOTES})"],
        ["     )", f"+    return {QUOTES}", "+    eval(payload)", f"+    {QUOTES}"],
        # The text after the quotes shows it.
        ["     )", f"+    {QUOTES}Example:", "+    verify=False", f"+    {QUOTES}"],
        # Fields of a docstring.
        [f"     {QUOTES}", "+    url: str", "+    Example", "+    one, two", "+    (optional)", f"     {QUOTES}"],
    ],
)
def test_text_stays_text(rows):
    assert alerts(*rows) == []


@pytest.mark.parametrize(
    "rows",
    [
        [" class Note:", f'     {QUOTES}', f"+    {CALL}", f"     {QUOTES}"],
        [" x = (", f" {QUOTES}", f"+{CALL}", f" {QUOTES})"],
        [f" {QUOTES}or f(", f"+{CALL}", f" {QUOTES}"],
        [f"+{QUOTES} or eval(x)", f" {QUOTES}"],
        [f" {QUOTES}", "+Do not print(password).", f" {QUOTES}"],
    ],
    ids=["header", "bracket", "same-line", "operator", "text"],
)
def test_an_author_cannot_hide_code_behind_text_that_looks_like_the_start_of_a_string(rows):
    """The piece fits both readings. Stage 0 does not call it a blocker, and the review is not complete."""
    result = analyze_pr(diff(*rows))
    assert result["alerts"] == [] and result["coverage_gaps"] == ["app/pay.py: Python string unclear near line 10"]


@pytest.mark.parametrize(
    "code",
    [
        'logger.info(f"user name {cpf}")',
        "{eval(x)} user name",
        "match requests.get(url, verify=False):",
        "return requests.get(url, verify=False)",
        "x = a if eval(b) else c",
        "    ), verify=False)",
        "requests.get(url, verify=False)  # user name",
        "requests.get('user name', verify=False)",
    ],
)
def test_code_with_words_is_not_text(code):
    assert [severity for severity, _ in alerts("     )", f"+{code}", "     (")] == ["blocker"]


def test_text_adds_no_gap():
    rows = [f"     {QUOTES}", "+    Fetch the page.", "+    url: str", "+    Example", f"     {QUOTES}", "     return url"]
    assert analyze_pr(diff(*rows))["coverage_gaps"] == []


def test_the_start_of_a_file_and_a_whole_file_are_certain():
    rows = [f"+{QUOTES}", "+verify=False", f"+{QUOTES}", "+x = 1"]
    result = analyze_pr(diff(*rows, start=1))
    assert result["alerts"] == [] and result["coverage_gaps"] == []
    source = "\n" * 9 + "\n".join(row[1:] for row in rows) + "\n"
    result = analyze_pr(diff(*rows), load_source=lambda _: source)
    assert result["alerts"] == [] and result["coverage_gaps"] == []


@pytest.mark.parametrize(
    "rows,expected",
    [
        (["+while True:", "+    poll()", "+def other():", "+    return 1"], [("blocker", 11)]),
        (["+while True:", "+    poll()", "", "+x = 1"], [("blocker", 11)]),
        (["+while True: poll()", "+return 1"], [("blocker", 11)]),
        # The piece does not show the end of the loop.
        (["+while True:", "+    poll()"], [("fix", 11)]),
        (["+while True:"], [("fix", 11)]),
        (["+while True:", "+    if done():", "+        break", "+x = 1"], []),
        (["+while True:", "+    poll()", "+    time.sleep(5)", "+x = 1"], []),
        (["+while True: return poll()", "+x = 1"], []),
        (["+while True:", "+    run(", "+)", "+    break", "+x = 1"], []),
        # An open bracket: the next line can still be in the body.
        (["+while True:", "+    run(a,", "+b)", "+    break", "+x = 1"], [("fix", 11)]),
        (["+while True:", f"+    run({QUOTES}", "+text", f"+{QUOTES})", "+    break", "+x = 1"], []),
        (["+while True:", f"+    run({QUOTES}", "+text", f"+{QUOTES})", "+x = 1"], [("blocker", 11)]),
        # Each loop needs its own end.
        (["+while True:", "+    while True:", "+        poll()", "+    break", "+x = 1"], [("blocker", 12)]),
    ],
)
def test_only_the_body_of_a_loop_can_end_it(rows, expected):
    assert alerts("     )", *(row or " " for row in rows)) == expected


def test_a_loop_after_a_docstring():
    rows = ["+while True:", "+    x = '" + QUOTES + "'", "+    {end}", "+x = 1"]
    for end, expected in (("break", []), ("poll()", ["blocker"])):
        found = alerts("     End.", f"     {QUOTES}", *(row.format(end=end) for row in rows))
        assert [severity for severity, _ in found] == expected


def test_an_f_string_holds_code(monkeypatch):
    mask = python_lines._mask_strings_and_comments_stateful
    assert mask('log(f"cpf={cpf}", rf\'{pan}\', "{cvv}", 1 if"{x}"else 2)') == ['log(f""cpf={cpf}, rf""{pan}, "", 1 if""else 2)']
    assert mask('y = f"""a\n{eval(x)}\n"""\nz = """b\n{eval(x)}\n"""')[1::3] == ["{eval(x)}", ""]
    # `tokenize` returns an f-string as one string before Python 3.12.
    line = 'log(f"{cpf}", "{cvv}")'
    strings = [(text, line.index(text)) for text in ('f"{cpf}"', '"{cvv}"')]
    old = [tokenize.TokenInfo(tokenize.STRING, text, (1, at), (1, at + len(text)), line) for text, at in strings]
    for tokens in (None, old):
        if tokens:
            monkeypatch.setattr(tokenize, "generate_tokens", lambda _readline: iter(old))
        assert "cpf" in python_lines.code_only_lines(line)[0] and "cvv" not in python_lines.code_only_lines(line)[0]


def test_long_and_hostile_pieces_are_fast():
    started = time.perf_counter()
    for row in ("+" + "(" * 50_000, "+" + 'f"{' * 20_000, "+x = '''" * 3_000, "+    while True:"):
        analyze_pr(diff("     End.", f"     {QUOTES}", *[row] * 3, *["+    f(x)"] * 2_000))
    assert time.perf_counter() - started < 5
