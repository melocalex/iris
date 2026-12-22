# External linters

Stage 0 can run linters that you already trust. Their results become Stage 0 alerts, so a model cannot remove them.
Linters are off by default.

```yaml
review:
  linters:
    - shellcheck
    - {name: gitleaks, severity: blocker}
```

`IRIS_LINTERS=shellcheck,gitleaks` selects the same linters with severity `fix`.

## Built-in linters

| Name | Files | Tested version |
| --- | --- | --- |
| `shellcheck` | `*.sh`, `*.bash` | 0.11.0 |
| `actionlint` | GitHub Actions workflows | 1.7.12 |
| `biome` | JavaScript and TypeScript | 2.6.9 |
| `gitleaks` | Added lines of every file, for secrets | 8.30.1 |
| `ruff` | `*.py`, `*.pyi` | 0.17.8 |
| `hadolint` | `Dockerfile`, `Dockerfile.*`, `Containerfile`, `*.dockerfile` | 2.17.0 |
| `semgrep` | Source files of 15 languages, with [your rules](#semgrep-and-eslint) | 1.190.0 |
| `eslint` | `*.js`, `*.mjs`, `*.cjs`, with [your rules](#semgrep-and-eslint) | 10.17.0 |

Iris does not install a linter. Put the program on the `PATH` of Iris. Iris does not start when a selected linter is
missing. The Docker image contains no linters, so extend the image to add them.

`ruff` uses its rules that find defects: `E9`, `E722`, `F`, `B`, `PLE`, `ASYNC` and `W605`, without `B904` and `B905`.
It does not check style, because style depends on the settings of your project. Iris does not read those settings.

### Semgrep and ESLint

These two linters find nothing without rules. Write the rules in a file on the machine of Iris, and give its full path:

```yaml
review:
  linters:
    - {name: semgrep, config: /etc/iris/semgrep.yml, severity: blocker}
    - {name: eslint, config: /etc/iris/eslint.config.mjs, files: ["*.js", "*.ts"]}
```

- Keep the file outside the repositories that Iris reviews. The PR author must not control it.
- `config` is always a file. Iris does not download rules, and `semgrep` runs without its network features.
- `files` is optional. It replaces the patterns in the table. Name only files that your rules cover: a file that ESLint
  ignores is a coverage gap. ESLint always ignores `node_modules`.
- ESLint starts one directory above the changed files. Write its patterns with `**/`, for example `**/src/**/*.js`.
- A rule with `warn` in your ESLint settings is always a `suggestion`. `severity` applies to the rules with `error`.
- ESLint loads your settings and plugins as code. Install the plugins next to the settings file.
- The results of `semgrep` have the category `security`. Iris then reviews the PR with the stronger model.

## Other tools

A tool that prints a [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html) report on standard
output needs only a command and its file patterns:

```yaml
review:
  linters:
    - name: my-scanner
      command: [/opt/tools/my-scanner, --format, sarif]
      files: ["*.py"]
      category: security
```

Iris adds the full path of each file at the end of the command. Exit codes 0 and 1 are normal. Any other code is a
failure. Use only flags that make the tool ignore settings next to the files. The tool starts in an empty directory.
Check that it reads files outside that directory. Iris skips a result that the report marks as suppressed.

## What Iris reports

- Only problems on lines that the PR adds. A result for another line of a changed file is not about this PR.
- `category` is `pattern` for a custom tool. Set `security` for a security scanner.
- `severity` applies to errors and warnings. A minor problem is always a `suggestion`. The default is `fix`, which
  does not block. Use `blocker` only for a linter that you trust to stop a PR.
- At most 20 results for each linter. One more line gives the number of the others.
- Iris does not comment again on the next commit when the same problems are still there. The review lists them in the
  body. Iris compares the number of problems of each kind in each file with the last review. When there are more, it
  comments on all of them again.
- `review.cost_routing` ignores `pattern` advice from a linter. A linter blocker or a `security` result still selects
  the stronger model.

## What the PR author can do

The PR author controls the files that a linter reads.

| Attempt | Result |
| --- | --- |
| Add linter settings to the PR, such as `biome.json` or `.gitleaksignore`. | The linter reads a new directory with only the changed files of its types. The settings are not there. |
| Add a file that the linter loads as settings or code. | Iris does not give settings of `gitleaks` to `gitleaks`, or settings of ESLint to a custom tool. The file is a coverage gap. The built-in `eslint` checks a settings file as code, and uses only your `config`. No linter starts in the directory of the changed files. |
| Read the secrets of Iris. | The linter gets a short list of environment variables without secrets, and an empty home directory. |
| Stop the linter, or make it slow. | A failure, 60 seconds or 5 MB of output is a coverage gap. The review is then never `clean`. |
| Hide a result with a strange file name or line break. | A result that matches no file or line, or a source with unusual line breaks, is a coverage gap. |

A linter runs with the operating-system user of Iris and is not in a sandbox. A defect in the linter itself can
expose what that user can read. Run Iris as its own user, and select only linters that do not execute the code they read.

## Limits

- A comment in the code can still switch off a rule, for example `# shellcheck disable=SC2086` or `# noqa`. Some
  comments switch off all rules for a file, for example `# ruff: noqa` or `/* eslint-disable */`. The two security
  scanners are the exception: Iris ignores `gitleaks:allow` and `nosem`.
- A linter sees only the changed files. A rule that needs the whole project gives fewer results.
- A file that a built-in linter cannot check is a coverage gap. Iris does not recognize the syntax errors of a custom
  tool, except when its report says that the run failed.
- `semgrep` reads a file with a syntax error as far as it can. It does not always report the part that it skipped.
- The default rules of `gitleaks` skip some files, such as lock files and images. Iris does not change those rules.
- The MCP tools do not run linters. Only the watcher and `python -m agents.iris --preflight` do.
