# Evaluating Iris

[Back to Iris](../README.md) · [Cases](../evals/cases.py) · [Runner](../evals/runner.py) · [Historical replay](../evals/history.py)

## Reproduce the public checks

From a source checkout with the development dependencies installed, run the checks offline.

```sh
python -m pytest
python -m evals.runner
```

The runner compares each case's highest alert severity and expected message fragments with the output of `analyze_pr`. It exits with a nonzero status on a mismatch. The 33 cases include 17 expected blockers, five advisory cases and eleven clean controls. A clean fixture means the preflight emitted no alerts. A full PR review has a separate coverage requirement.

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
