# Evaluating Iris

[Back to Iris](../README.md) · [Cases](../evals/cases.py) · [Runner](../evals/runner.py) · [Historical replay](../evals/history.py)

## Reproduce the public checks

From a source checkout with the development dependencies installed, run the checks offline.

```sh
python -m pytest
python -m evals.runner
```

The runner compares each case's highest alert severity and expected message fragments with the output of `analyze_pr`. It exits with a nonzero status on a mismatch. The 35 cases include 18 expected blockers, five advisory cases and twelve clean controls. A clean fixture means the preflight emitted no alerts. A full PR review has a separate coverage requirement.

## Synthetic eval matrix

| Case ID | Stack | Lens | Expected Verdict | Caught By |
| --- | --- | --- | --- | --- |
| `pg-multiline-not-null` | Postgres / Prisma | rolling-migration | `blocker` | `NOT NULL` without `DEFAULT` |
| `pg-index-lock` | Postgres / SQLAlchemy | rolling-migration | `nonblocking` | Missing `CONCURRENTLY` |
| `ts-prisma-status-toctou` | TypeScript / Prisma | concurrency | `blocker` | Unchecked status update in `where` |
| `clean-page-count` | TypeScript | control | `clean` | Page count |
| `clean-list-count` | TypeScript | control | `clean` | List count |
| `order-total` | TypeScript | integrity | `blocker` | Order total defaults to zero |
| `ambiguous-total` | TypeScript | integrity | `nonblocking` | Unqualified total needs context |
| `ts-silent-money-fallback` | TypeScript / Express | integrity | `blocker` | Silent monetary `?? 0` fallback |
| `py-fastapi-tls-disabled` | Python / FastAPI | security | `blocker` | `verify=False` TLS bypass |
| `py-unbounded-retry-loop` | Python / worker | scale | `blocker` | Unbounded `while True` loop |
| `py-secret-in-logs` | Python / Django | security | `blocker` | Secret/PII passed to logger |
| `py-tls-after-docstring-end` | Python / requests | security | `blocker` | `verify=False` below the end of a docstring |
| `clean-py-docstring-end` | Python / requests | control | `clean` | Docstring text that names `verify=False` |
| `react-svg-keydown-focus` | TypeScript / React | input | `nonblocking` | `onKeyDown` on focusable `<svg>` |
| `ci-no-verify-and-red-check` | GitHub Actions | security | `blocker` | `--no-verify` + failing CI check |
| `clean-py-helper` | Python / FastAPI | control | `clean` | No alert on a plain helper |
| `clean-ts-commented-tls` | TypeScript / Node | control | `clean` | Comment-stripped cleanly |
| `clean-pg-concurrent-index` | Postgres | control | `clean` | Safe concurrent index ignored |
| `mysql-modify-column-copy` | MySQL / Flyway | rolling-migration | `nonblocking` | `MODIFY COLUMN` without `ALGORITHM=INPLACE, LOCK=NONE` |
| `clean-mysql-online-index` | MySQL | control | `clean` | PostgreSQL-only `CONCURRENTLY` rule does not leak |
| `sqlite-add-unique-column` | SQLite | rolling-migration | `blocker` | `ADD COLUMN ... UNIQUE` fails on SQLite |
| `clean-sqlite-nullable-column` | SQLite | control | `clean` | Nullable column + index |
| `sqlserver-not-null-go-batches` | SQL Server | rolling-migration | `blocker` | `ADD ... NOT NULL` without `DEFAULT` across `GO` batches |
| `clean-sqlserver-online-index` | SQL Server | control | `clean` | `WITH (ONLINE = ON)` index |
| `oracle-add-not-null-paren` | Oracle | rolling-migration | `blocker` | `ADD (col ... NOT NULL)` without `DEFAULT` |
| `clean-oracle-online-index` | Oracle | control | `clean` | `ONLINE` index |
| `oracle-execute-immediate-not-null` | Oracle / PL/SQL | rolling-migration | `blocker` | `NOT NULL` without `DEFAULT` inside `EXECUTE IMMEDIATE` |
| `django-addfield-not-null` | Python / Django | rolling-migration | `blocker` | `AddField` without `null=True` / `db_default` |
| `clean-django-nullable-field` | Python / Django | control | `clean` | Nullable `AddField` |
| `alembic-drop-column` | Python / Alembic | rolling-migration | `blocker` | `op.drop_column` |
| `rails-index-not-concurrent` | Ruby / Rails | rolling-migration | `nonblocking` | `add_index` without `algorithm: :concurrently` |
| `prisma-required-field` | TypeScript / Prisma | rolling-migration | `blocker` | Required field without `@default` |
| `liquibase-rename-column` | Java / Liquibase | rolling-migration | `blocker` | `renameColumn` |

## Review quality with a live model

`evals.review_quality` measures the native `llm` layer with `review.repo_context` off and on. It calls a real
provider and costs money. CI does not run it, and `evals.runner` does not use it.

### Results

One model ran this measurement: `claude-sonnet-5-6` of Anthropic, on 2026-12-22. It has 20 cases, five runs of each
setting and 200 counted reviews. The total cost was $4.62.

| Measure | `repo_context` off | `repo_context` on |
| --- | ---: | ---: |
| Hidden defects found | 0/40 (0-0) | 40/40 (8-8) |
| Hidden defects found as a blocker | 0/40 (0-0) | 32/40 (6-7) |
| Visible defects found | 15/15 (3-3) | 15/15 (3-3) |
| Visible defects found as a blocker | 10/15 (2-2) | 10/15 (2-2) |
| Clean cases with a false blocker | 4/45 (0-1) | 0/45 (0-0) |
| Clean cases with a finding | 34/45 (6-8) | 9/45 (1-3) |
| Clean cases with the verdict `inconclusive` | 41/45 (8-9) | 45/45 (9-9) |
| Cost in USD, median (range) | 0.0209 (0.0124-0.0302) | 0.0244 (0.0169-0.0423) |
| Seconds, median (range) | 11 (6-18) | 11 (6-23) |

- **Off cannot find a hidden defect.** The proof is outside the diff, so 0 of 40 is the expected result.
- **No review had complete coverage.** The model claims `complete` but also writes `coverage_notes`. Iris reads any note
  as a gap, so no clean case got the verdict `clean`. With `review.post_status`, the status of a good PR stays `pending`.
- **Some defects do not block.** With `repo_context` on, `deleted-guard` was advice in five of five runs, and
  `missing-user` in three of five. `lost-last-page` was advice in both settings.
- All four false blockers are about one case, `shipping-zone-safe`.

### Labelled cases

The 20 cases are [synthetic pull requests](../evals/review_quality_cases.py). The command builds each one as a small
Git repository.

| Kind | Cases | Meaning |
| --- | ---: | --- |
| Hidden defect | 8 | Only a file outside the diff proves the defect. |
| Clean twin | 8 | Same diff, title and description as a hidden defect. The other file is correct. |
| Visible defect | 3 | The diff alone proves the defect. |
| Clean look-alike | 1 | A correct version of a visible defect. |

A reviewer that sees only the diff cannot tell a hidden defect from its clean twin. A difference between the two
settings on these pairs therefore comes from the repository tools.

### Score

- **Found:** the finding is on a labelled line. For a hidden defect, it must also name the file that proves it.
- **False blocker:** a model blocker on a clean case. Python validates each finding first, as in a normal review.
- **Without an answer:** the layer gave no valid review. The table counts it separately, never as a missed defect.
- **Not counted:** the provider was not available, or the command stopped at the spend limit.
- **Range:** the numbers in parentheses are the lowest and the highest result of one run over all cases.

### Run it

Put the key in a secret store first. See [secrets](secrets.md). Take the four prices from the price list of the
provider, in USD per million tokens: input, cache write, cache read and output.

```sh
python -m evals.review_quality --provider <name> --model <model> \
  --price <input>,<write>,<read>,<output> --max-usd 5 --runs 5
python -m evals.review_quality --summary store/review-quality.jsonl
```

The command stops before a call that could pass `--max-usd`. It writes one record for each review to `store/`, which
Git ignores. The same command continues an interrupted measurement. It does not repeat reviews that count.

### Check the tool loop of a provider

This check costs little. The model reads files in the first step. The second step sends no tools, so the model must
answer. Use a separate file, because one file holds one step limit.

```sh
python -m evals.review_quality --provider <name> --model <model> \
  --price <input>,<write>,<read>,<output> --max-usd 0.5 \
  --runs 1 --max-steps 2 --cases shipping-zone --out store/tool-loop.jsonl
```

| Provider | Model | Date | Result |
| --- | --- | --- | --- |
| Ollama | `llama3.2` (local) | 2026-12-22 | Passed. Two reviews used the tools. Each one gave valid JSON after the last step without tools. |
| Anthropic | `claude-sonnet-5-6` | 2026-12-22 | Passed. One review used the tools and gave a valid answer after the last step without tools. |
| OpenAI, OpenRouter, Gemini | none | none | Not checked. No key was configured. |

This table shows that the messages work. It says nothing about review quality.

### Limits

- The repositories have one to five files. A search in a real repository is harder and costs more.
- The defects are typical but simple. The result does not predict the recall on your code.
- A visible defect counts as found when a finding is on its line. A different complaint on that line also counts.
- Runs of one case are not independent cases. Compare cases first, then runs.
- With `repo_context` off, one answer has at most 4,096 output tokens. With it on, the limit is 8,192.

## Historical replay of the open-source reviewer

In a local replay of 120 merge commits from four repositories, a stub reviewer received all changed hunks for 114 PRs. This used a limit of 96,000 diff characters per request and up to four requests per attempt. The stub received 142 requests in total. Three PRs exceeded the aggregate limit and three had an individual hunk that could not fit. Iris reported partial coverage for all six.

The first pass flagged two pagination counts as monetary amounts. Manual inspection led to the `clean-page-count` and `clean-list-count` controls above. The sample has no independent labels for the remaining PRs. It measures delivery of diff content and cannot establish defect recall. The underlying repositories are private. Use [the replay guide](production.md#observe-and-evaluate) to repeat the procedure with your own history.

## Private deployment history

Iris grew out of a separate, private reviewer. These operational counts cover September 23 through December 21, 2026. Resolution and withdrawal rates describe recorded dispositions. They do not measure precision.

| Production activity | Observed results |
| --- | --- |
| Pull requests | 832 observed across 36 repositories. Findings tracked on 507 PRs across 31 repositories and 950 distinct PR/head pairs. |
| Review activity | 1,438 GitHub reviews posted, 628 deep audits and 155 OCR runs. |
| Findings | 4,486 total, 2,666 resolved (59.4%) and 290 withdrawn (6.5%). The index stores 290 false-positive examples. |
| Blockers | 572 total, 447 resolved (78.1%), 48 open, 39 maintained and 38 withdrawn (6.6%). |
| Evidence | 612 findings classified as unproven. |
| Hybrid retrieval | 121 MB, 27,939 chunks including 4,227 review precedents, plus 22,221 code graph edges. |

### Historical model comparison

The private deployment evaluated 14 PRs twice per model, for 28 audits each. Six PRs warranted a blocker and three were clean controls. Each fraction below counts runs, so two observations can refer to the same PR.

| Measure | Opus | Sonnet |
| --- | ---: | ---: |
| Identified the primary defect on blocker cases | 9/12 | 9/12 |
| Classified that specific defect as a blocker | 6/12 | 6/12 |
| Returned an overall blocker verdict on blocker cases | 9/12 | 8/12 |
| Returned a blocker on a clean control | 0/6 | 0/6 |
| Median cost per audit | $1.00 | $0.38 |
| Median duration | 162.5 s | 78 s |

An audit can flag the right PR for a different reason. That is why the table separates the primary defect from the overall verdict. Both models missed a keyboard listener bound to an `<svg>` element. The public suite now includes `react-svg-keydown-focus` to cover that pattern. The repeated runs and small sample limit comparisons between models.
