# Running Iris Through OpenBot

Iris supports a **dual-runtime model**:
1. **Standalone Python runtime** (`python -m agents.iris`) for headless VMs, CI-adjacent hosts, or cron jobs.
2. **OpenBot workspace** (`openbot/`) so [OpenBot](https://openbot.run) drives conversations, multi-agent rooms, and providers (Anthropic, OpenRouter, Codex, Ollama, etc.) **while still invoking Iris's deterministic Python harness over MCP**.

## Why connect OpenBot to the MCP harness?
Copying only `persona.md` into OpenBot would drop Stage 0 structural checks, nonce fencing, PII masking, and code-derived verdicts. Wiring `openbot/mcp.json` connects OpenBot directly to `core/mcp_server.py`:

| MCP Tool | What it enforces |
| --- | --- |
| `preflight_pr` | Stage 0 SQL statement parser + Python AST + JS/TS structural checks + diff prioritizer (up to 96,000 characters) |
| `fence_untrusted` | Wraps external PR/comment/log/web text in a cryptographic per-turn nonce fence |
| `mask_pii` | Redacts emails, card numbers, phone numbers, and formatted tax IDs |
| `validate_review` | Validates structured review JSON, strips unproven blockers, runs Stage 0 itself when given the PR `diff` and merges its alerts in code, forces partial coverage on truncated diffs, derives verdict in code, renders Markdown |
| `get_my_profile` | Returns only the profile of the server's configured owner (`IRIS_MCP_OWNER_ID` in the MCP launch env), only in a 1:1 DM |

## Setup Steps
1. Point OpenBot at the `openbot/` folder inside your Iris checkout (it reads `openbot/AGENTS.md` and `openbot/persona.md`).
2. Register `openbot/mcp.json` in your OpenBot MCP configuration (adjust `cwd`/`PYTHONPATH` to the checkout path).
3. Configure your preferred model provider inside OpenBot (Anthropic, OpenRouter, local Ollama, etc.).
4. Connect OpenBot's Discord / Telegram / Slack / GitHub channels directly — or run Iris's native transport adapters (`core/transports/`).
5. To switch voices, point `openbot/persona.md` at `agents/iris/voices/spicy.md` instead of `default.md`.
6. Set `IRIS_MCP_REPOS`, so that Iris can [read the changed files](#let-iris-read-the-changed-files).

After an update of Iris, restart the MCP server. If you copied `openbot/AGENTS.md` into the agent, copy it again.

## Let Iris read the changed files

A diff shows pieces of a file. Python cannot parse half of a function, so Stage 0 reports a coverage gap. The verdict
is then `inconclusive`. With `repo` and `head_sha`, `preflight_pr` and `validate_review` read each changed file at the
PR commit.

Set these variables in the `env` of the MCP server:

| Variable | Value |
| --- | --- |
| `IRIS_MCP_REPOS` | The repositories that Iris can read, for example `your-org/api,your-org/web`. Empty means none. |
| `IRIS_CLONES_DIR` | The folder of the cache. The default is `store/clones`. The MCP server uses only the folder `_mcp` in it, so the watcher can use the same value. |
| `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, `GITHUB_APP_PRIVATE_KEY_PATH` | Needed for a private repository. Iris asks GitHub for a token that can only read files. |

- The server needs `git` and access to `github.com`. A public repository needs no credential.
- The model names the repository, but the server accepts only a name in `IRIS_MCP_REPOS`.
- Stage 0 compares each file with the diff. A file that differs is a coverage gap.
- The tools never return the text of a file. They run no code from the PR.
- If a read fails, the review says so, and coverage is `partial`. The log of the MCP server gives the details.
- If you set `GITHUB_APP_ID`, set the other two App variables too. Without them, each read fails.

## Coverage and remarks

| Field of the review | Content | Effect |
| --- | --- | --- |
| `coverage_notes` | What the review needs and the model did not read | Coverage is `partial`. The verdict is never `clean`. |
| `review_notes` | Other remarks, for example "did not run the PR code" | None. The review shows at most 5. |

Python never moves a note from one field to the other. A diff above 96,000 characters is still `partial`.

**Known limits**

- Over MCP, a model sends the diff and the review. Iris cannot prove that the diff is the diff of the PR.
  The [watcher](production.md) reads the diff from GitHub.
- The gap "source differs from diff" tells the caller if its lines match a file. List only repositories that the
  users of the MCP host can read.
