# GitHub Integration

## 1. Create a Dedicated GitHub App
Never give Iris a personal access token (PAT). Create a dedicated GitHub App owned by your account or org.

### Minimum Repository Permissions
| Permission | Access | Needed for |
| --- | --- | --- |
| Metadata | Read | Required by GitHub |
| Contents | Read | Reading files, cloning via short-lived tokens |
| Pull requests | Read & Write | Diffs, reviews, opening promotion PRs (Iris has **no** merge method) |
| Checks | Read | Reading CI check results |
| Actions | Read | Reading workflow run failure details |
| Commit statuses | Write | Publishing `iris/review` status gate (optional) |
| Issues | Read & Write | Reading/creating issues (optional). `review.pr_comments` needs read access |

### Authentication (Zero Python Crypto Deps)
`core/github_app.py` signs RS256 JWTs using the `openssl` CLI and caches short-lived installation tokens:
- `GITHUB_APP_ID`
- `GITHUB_APP_INSTALLATION_ID`
- `GITHUB_APP_PRIVATE_KEY_PATH` (mode `0600`, or systemd credential)

## 2. Choose the Repositories
Install the App on a repository, and the watcher reviews its pull requests. A change of the installation needs no restart: the next sweep sees it.

| `watched_repos` in `config/iris.yml` | The watcher covers |
| --- | --- |
| Not set | Each repository of the installation, public or private. It skips an archived repository. |
| A list of `owner/name` | Only the repositories in the list |

- The person who installs the App chooses the repositories. An injected pull request cannot add one.
- One Iris covers one installation, so one account or organization (`GITHUB_APP_INSTALLATION_ID`).
- The `ocr` layer and the Claude Code CLI need a [local clone](../production.md) of each repository. Without it, their part of the review fails. The `llm` layer needs no clone.
- Each new repository can cost model calls. `budget.day_usd` limits the native calls of a day.
- This is for the service (`iris --run`). For an MCP host, see [the OpenBot guide](../openbot.md).

## 3. Optional Required Status Ruleset (`iris/review`)
Lock the required check to your App's `integration_id` so no user or other app can spoof it:
```bash
APP_ID=$(gh api /apps/<your-app-slug> --jq .id)
gh api -X POST "repos/<org>/<repo>/rulesets" --input - <<JSON
{
  "name": "iris-review",
  "target": "branch",
  "enforcement": "active",
  "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
  "rules": [{
    "type": "required_status_checks",
    "parameters": {
      "required_status_checks": [{"context": "iris/review", "integration_id": ${APP_ID}}]
    }
  }]
}
JSON
```

## 4. Emergency Release Command
Set `review.pr_comments` and `review.post_status`. Then an authorized login (`release_logins` in `config/iris.yml`) can comment on a PR that Iris holds:
```text
@iris release abc1234: hotfix verified by on-call
```
Enforced rules (`agents/iris/status.py`, `agents/iris/watcher/conversation.py`):
- PR authors **cannot** release their own PRs. A person who wrote or committed one of its commits cannot release it either.
- Iris refuses the release when GitHub links a commit to no account, or when the PR has 250 commits or more.
- Commit identity comes from Git metadata, which a writer can forge. Put only people that you trust in `release_logins`.
- Commit SHA prefix (>= 7 hex chars) must match the current head.
- An edited comment is rejected, because the comment list does not say who edited it. Write a new comment.
- The comment must be newer than the last review of that commit.

For `@iris review` and replies to findings, see [Answer comments](../pull-request-reviews.md#answer-comments).
