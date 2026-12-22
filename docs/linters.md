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

Iris does not install a linter. Put the program on the `PATH` of Iris. Iris does not start when a selected linter is
missing. The Docker image contains no linters, so extend the image to add them.

## Other tools

A tool that prints a [SARIF 2.1.0](https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html) report on standard
output needs only a command and its file patterns:

```yaml
review:
  linters:
    - name: ruff
      command: [ruff, check, --isolated, --no-cache, --exit-zero, --output-format, sarif]
      files: ["*.py"]
    - name: semgrep
      command: [semgrep, scan, --sarif, --metrics, "off", --disable-nosem, --disable-version-check, --config, /etc/iris/semgrep.yml]
      files: ["*.py", "*.js", "*.ts"]
      category: security
```

These two commands come from the documentation of the tools. The Iris tests do not run them.

Iris adds the full path of each file at the end of the command. Exit codes 0 and 1 are normal. Any other code is a
failure. Use only flags that make the tool ignore settings next to the files. For ESLint, that is
`--no-config-lookup` with your own `--config`.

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
| Add a file that the linter loads as settings or code. | Iris does not give settings of `gitleaks` or ESLint to the linter. The file is a coverage gap. The linter starts in an empty directory. |
| Read the secrets of Iris. | The linter gets a short list of environment variables without secrets, and an empty home directory. |
| Stop the linter, or make it slow. | A failure, 60 seconds or 5 MB of output is a coverage gap. The review is then never `clean`. |
| Hide a result with a strange file name or line break. | A result that matches no file or line, or a source with unusual line breaks, is a coverage gap. |

A linter runs with the operating-system user of Iris and is not in a sandbox. A defect in the linter itself can
expose what that user can read. Run Iris as its own user, and select only linters that do not execute the code they read.

## Limits

- A comment in the code can still switch off one rule, for example `# shellcheck disable=SC2086`. `gitleaks` is the
  exception: Iris ignores its `gitleaks:allow` comment.
- A linter sees only the changed files. A rule that needs the whole project gives fewer results.
- A file that a built-in linter cannot parse is a coverage gap. Iris does not recognize the syntax errors of a custom
  tool, except when its report says that the run failed.
- The default rules of `gitleaks` skip some files, such as lock files and images. Iris does not change those rules.
- The MCP tools do not run linters. Only the watcher and `python -m agents.iris --preflight` do.
