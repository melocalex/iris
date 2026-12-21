# Contributing to Iris

Thanks for helping keep Iris sharp, small, and honest.

## Rules
1. **Keep modules focused:** Every Python file under `core/` and `agents/` must stay **≤ 400 lines** (enforced automatically by `tests/test_hygiene_and_leaks.py`).
2. **Offline tests only in `tests/`:** Mock network, LLM APIs, and subprocesses — CI runs with zero keys and zero network.
3. **Never add `tools=None`:** Every agent declares an explicit `frozenset` allowlist and every tool declares its `Shield` sink class.
4. **One strict boolean parser:** Always use `core.config.parse_bool()`.
5. **No secrets, tokens, or private data** in code, tests, docs, or eval cases.

## Local Development
```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[yaml]" pytest

python -m agents.iris --check
pytest -v
python -m evals.runner
```

## Pull Request Checklist
- [ ] All tests pass (`pytest -v`)
- [ ] Eval suite passes (`python -m evals.runner`)
- [ ] Updated relevant docs in `docs/` or `README.md`
- [ ] Added negative/security tests for any new parser, tool, or gate
