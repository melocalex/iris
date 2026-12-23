# Running Iris Through OpenBot

Iris supports a **dual-runtime model**:
1. **Standalone Python runtime** (`python -m agents.iris`) for headless VMs, CI-adjacent hosts, or cron jobs.
2. **OpenBot workspace** (`openbot/`) so [OpenBot](https://openbot.run) drives conversations, multi-agent rooms, and providers (Anthropic, OpenRouter, Codex, Ollama, etc.) **while still invoking Iris's deterministic Python harness over MCP**.

## Why connect OpenBot to the MCP harness?
Copying only `persona.md` into OpenBot would drop Stage 0 structural checks, nonce fencing, PII masking, and code-derived verdicts. Wiring `openbot/mcp.json` connects OpenBot directly to `core/mcp_server.py`:

| MCP Tool | What it enforces |
| --- | --- |
| `preflight_pr` | Stage 0 SQL statement parser + Python AST + JS/TS structural checks + diff prioritizer (up to 96,000 characters) |
| `read_pr` | Hands out the diff of a PR of any size in parts, inside a nonce fence. A part that was not read makes coverage partial |
| `fence_untrusted` | Wraps external PR/comment/log/web text in a cryptographic per-turn nonce fence |
| `mask_pii` | Redacts emails, card numbers, phone numbers, and formatted tax IDs |
| `validate_review` | Validates structured review JSON, strips unproven blockers, runs Stage 0 itself when given the PR `diff` and merges its alerts in code, forces partial coverage on truncated diffs, derives verdict in code, renders Markdown |
| `get_my_profile` | Returns only the profile of the server's configured owner (`IRIS_MCP_OWNER_ID` in the MCP launch env), only in a 1:1 DM |

## Setup Steps
1. Point OpenBot at the `openbot/` folder inside your Iris checkout (it reads `openbot/AGENTS.md` and `openbot/persona.md`).
2. Register `openbot/mcp.json` in your OpenBot MCP configuration (adjust `cwd`/`PYTHONPATH` to the checkout path).
3. Configure your preferred model provider inside OpenBot (Anthropic, OpenRouter, local Ollama, etc.).
4. Connect OpenBot's Discord / Telegram / Slack / GitHub channels directly — or talk with the service of Iris on [Telegram](integrations/telegram.md).
5. To switch voices, point `openbot/persona.md` at `agents/iris/voices/spicy.md` instead of `default.md`.
6. For a private repository only: set `IRIS_MCP_REPOS` and [the App variables](#let-iris-read-the-changed-files). A public repository needs no setting.

After an update of Iris, restart the MCP server. If you copied `openbot/AGENTS.md` into the agent, copy it again.

## Review a pull request of any size

A model cannot send a large diff in one call, and GitHub returns no diff for more than 300 files. With `repo` and
`number`, Iris reads the pull request herself:

1. `preflight_pr` asks GitHub for the commits. Iris makes the diff from git and runs Stage 0 on all of it. The answer
   gives the number of `parts`.
2. `read_pr` hands out one part, of about 32,000 characters. Code comes first, then tests, then data and generated files.
3. `validate_review` runs Stage 0 again, checks each quoted line against the real diff, and derives the verdict.

| Content | Result |
| --- | --- |
| A part that nobody read | Coverage is `partial`. |
| Images, fonts, audio and video | No text to read. The review gives their number. |
| Another binary file, for example `.so`, or a program with the name of an image | Coverage gap |
| A file with a secret name, for example `.env` | Coverage gap. Iris never hands it out. Stage 0 still checks it, and an alert does not show its text. |
| A diff above 20 MB | An error. Split the pull request. |

- A public repository needs no setting. Iris reads it without a credential, so she sees only what is public.
- A private repository must be in [`IRIS_MCP_REPOS`](#let-iris-read-the-changed-files). Iris uses the credential of the
  GitHub App only for a repository in this list.
- GitHub answers 60 requests an hour for each address without a credential. `preflight_pr` uses two. If GitHub answers
  403 or 429, wait, or put the repository in the list with the App variables.
- The first call downloads two commits. For a repository of 500 MB, that took 49 seconds. If your host stops waiting,
  call `preflight_pr` again.
- The parts belong to one commit. To read a new commit, call `preflight_pr` again.
- A restart of the MCP server forgets the parts that were read.
- For a private repository, the GitHub App needs read access to pull requests.

**Known limits**

- Iris knows that a part left the MCP server. She cannot know that the model used it.
- One process of the MCP server holds the record. If your host starts a server for each sub-agent, their parts do not
  count, and coverage is `partial`.
- The caller gives the CI results in `checks`. A model can leave out a failed check, so look at the checks on GitHub too.
- Iris reads the name and the first bytes of an image, a font, audio or video. She does not look at the picture.

## Let Iris read the changed files

A diff shows pieces of a file. Python cannot parse half of a function, so Stage 0 reports a coverage gap. The verdict
is then `inconclusive`. With `repo` and `number`, or with `repo` and `head_sha`, `preflight_pr` and `validate_review` read each changed file at the
PR commit.

With `number`, a public repository needs no variable. For a private repository, and for each call with `head_sha`, set
these variables in the `env` of the MCP server:

| Variable | Value |
| --- | --- |
| `IRIS_MCP_REPOS` | The repositories that Iris can read with your credential, for example `your-org/api,your-org/web`. Empty means none. |
| `IRIS_CLONES_DIR` | The folder of the cache. The default is `store/clones`. The MCP server uses only the folder `_mcp` in it, so the watcher can use the same value. |
| `GITHUB_APP_ID`, `GITHUB_APP_INSTALLATION_ID`, `GITHUB_APP_PRIVATE_KEY_PATH` | Needed for a private repository. Iris asks GitHub for a token that can only read files. |

- The server needs `git` and access to `github.com`. A public repository needs no credential.
- The model names the repository. An injected PR can choose that name, so the credential works only for the list.
- Stage 0 compares each file with the diff. A file that differs is a coverage gap.
- `read_pr` returns the diff. The tools return no other text of a file. They run no code from the PR.
- If a read fails, the review says so, and coverage is `partial`. The log of the MCP server gives the details.
- If you set `GITHUB_APP_ID`, set the other two App variables too. Without them, each read fails.

## Coverage and remarks

| Field of the review | Content | Effect |
| --- | --- | --- |
| `coverage_notes` | What the review needs and the model did not read | Coverage is `partial`. The verdict is never `clean`. |
| `review_notes` | Other remarks, for example "did not run the PR code" | None. The review shows at most 5. |

Python never moves a note from one field to the other. A `diff` argument above 96,000 characters is still `partial`. Use `number` for a larger pull request.

**Known limits**

- Without `number`, a model sends the diff. Iris cannot prove that it is the diff of the PR.
- A model can ask for any public pull request, and each one uses disk space in the cache.
- List only repositories that the users of the MCP host can read. `read_pr` gives them the diff of each PR there. The
  gap "source differs from diff" tells a caller if its lines match a file.
