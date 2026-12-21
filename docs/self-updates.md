# Verified Self-Updates (Claude Code CLI & OCR)

Iris keeps her two external reviewer binaries updated safely via `agents/iris/maintenance.py`.

## 1. Open Code Review (`alibaba/open-code-review`)
Updates run automatically on a configurable cadence (default: every 7 days) only when installed under the versioned symlink layout (`~/.local/opt/opencodereview/<tag>/<binary>` + `current` symlink):

1. **Soak window (`ocr_soak_days: 3`):** Ignores releases younger than 3 days (bad releases are usually pulled quickly).
2. **No downgrades & blocklist:** Only selects tags newer than the current version and not marked bad.
3. **SHA-256 verification:** Downloads `sha256sum.txt` and rejects any mismatch.
4. **GitHub build attestation:** Runs `gh attestation verify` against `alibaba/open-code-review/.github/workflows/release.yml@refs/tags/<tag>` using the bot's own GitHub App token and an empty `GH_CONFIG_DIR` (never your personal login).
5. **Smoke test:** Runs `--version` and a temporary 2-commit `--preview --format json` test before switching.
6. **Atomic swap:** Replaces the `current` symlink via temp symlink + `os.replace()`.
7. **Auto-rollback (`ocr_max_failures: 3`):** If the next 3 consecutive OCR runs fail after an upgrade, Iris atomically swaps back to the previous version and blocklists the broken tag.

## 2. Claude Code CLI
Updates run once per day (`claude update` in a scrubbed environment):
1. Captures version before and after update.
2. Runs **`core/claude_cli.py:verify_isolation_flags()`** against `claude --help`.
3. **Fails closed:** If any required sandbox flag (`--safe-mode`, `--restricted`, `--setting-sources`, `--settings`, `--strict-mcp-config`, `--mcp-config`, `--tools`, `--allowedTools`, `--disallowedTools`, `--permission-mode`, `--permission-prompts`, `--no-session-persistence`) disappears or is renamed, Iris disables the Claude CLI runner immediately and alerts the operator.
4. Runs `claude auth status --json` every 30 minutes (zero tokens spent) and tracks login, credit, and quota reset timestamps. Never uses personal accounts — give Iris a dedicated seat/account.
