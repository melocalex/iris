# Repository context, follow-up and comments

This guide describes how the watcher reviews one pull request (PR) from the first commit to the merge.

| Feature | Setting | Default |
| --- | --- | --- |
| [Read the repository](#read-the-repository) | `review.repo_context` | off |
| [Follow findings](#follow-findings) | none | always on |
| [Suggested changes](#suggested-changes) | none | always on |
| [Walkthrough](#walkthrough) | `review.walkthrough` | off |
| [Answer comments](#answer-comments) | `review.pr_comments` | off |
| [Team preferences](#team-preferences) | a login in `release_logins`, or the local command | none stored |

```yaml
clones_dir: /data/clones
review:
  repo_context: true
  pr_comments: true
  post_reviews: true      # pr_comments needs it
```

## Read the repository

A diff shows only the changed lines. A defect is often in a caller that the diff does not show.

With `review.repo_context`, the native `llm` layer gets three read-only tools: `get_file`, `list_dir` and
`search_code`. They read the repository at the PR head commit.

- **Fixed target.** Code sets the repository and the commit. The model sends only a path or a text.
- **No checkout.** Iris fetches one commit into a bare cache below `clones_dir/_context`. It runs no code from the PR.
- **Hidden files.** The tools refuse secret paths and symbolic links. They remove known secret formats from results.
- **Exact search.** The search finds a fixed text in all text files. Git attributes of the PR cannot hide a file.
- **Limits.** One call returns at most 400 lines or 50 matches. One review reads at most 160,000 characters.
- **Steps.** `llm.max_tool_steps` limits the model calls for each review (default 8). The last call must answer without a tool.
- **Failure.** If the fetch fails after the model asks for a file, coverage is `partial`.

Each step is one metered call against `budget.day_usd`. A review with 8 steps costs more than a review with one.
The Anthropic adapter marks tool loops for the prompt cache, which lowers the input cost of later steps.
Compare `iris_review_model_cost_usd_total` before and after you set the option.

The cache directory grows with each PR commit. Stop Iris before you delete it. The next review creates it again.

## Follow findings

Iris stores each finding of a model with the line that it quotes. On the next commit, it gives the open findings
back to the model. The model proposes a state. Python decides it.

| The quoted line | The model says | State | Effect |
| --- | --- | --- | --- |
| is in the diff | nothing, or `kept` | `kept` | The blocker stays a blocker. |
| is in the diff | `resolved` or `withdrawn` | `unconfirmed` | Coverage is `partial`. The status is `pending`. |
| is not in the diff | `resolved` or `withdrawn`, after a new commit and a complete read | as proposed | The finding closes. |
| is not in the diff | `resolved` or `withdrawn`, in any other case | `unconfirmed` | Coverage is `partial`. The status is `pending`. |
| is not in the diff | nothing, or `kept` | `unconfirmed` | Coverage is `partial`. The status is `pending`. |

This table applies to blockers. For a `fix` or a `suggestion`, the state from the model counts. Silence means `kept`.

- Iris posts one inline comment for each finding. Later reviews list its state below **Prior findings**.
- The same rules apply when the PR no longer changes the file, because the author can rename it.
- A large diff goes to the model in batches. Each batch that receives a finding must confirm that it is closed.
- Stage 0 findings are not in this list. Stage 0 finds them again on each commit.
- Findings from before the upgrade have no stored quote. Iris does not follow them.
- Open Code Review cites a path and a line, not code. Iris does not follow its findings.
- Antigravity does not receive the open findings. Run it together with the `llm` layer.

An `unconfirmed` blocker needs a person when the fix is on a different line. Change the quoted line, or
[release the commit](#release-a-commit).

These rules do not prove a fix. An author can change the quoted line and also persuade the model that the problem
is gone. Only the new review of the code can find the problem again.

## Suggested changes

A finding can carry a replacement for one line. GitHub shows it as a suggested change with a commit button.
Iris posts it only when the finding quotes the exact added line that the text replaces. Read it before you apply it.
A model wrote it, and the model read text from the PR author.

## Walkthrough

With `review.walkthrough`, each review ends with a closed section that explains the change file by file. It helps a
person who has not read the diff. A model writes it, so it can be wrong. It never changes the verdict.

Iris keeps only entries about files of the PR, at most 30, with at most 200 characters each. It needs more output
tokens for each review. The `llm` layer writes it. The other engines do not.

## Answer comments

With `review.pr_comments`, the watcher reads new comments on open PRs every 120 seconds. It needs read access to
issues and pull requests. It opens no inbound port. An optional [webhook](webhook.md) makes it react at once.

### Ask for a review

- Write `@iris review` as the full comment. Iris reviews the same commit again.
- Reply to an inline comment of Iris. Iris reviews the commit again and gives your reply to the model.

The name after `@` is the `slug` of the agent. The PR author, owners, members and collaborators can ask.
Iris ignores other people and bots. One commit gets at most two extra reviews. A `clean` review gets none.

A reply is a claim, not proof. Without a new commit, no reply closes a blocker. If the model withdraws it, the
state is `unconfirmed`, so a reply alone never makes the status green.

### Dismiss advice

A login in `release_logins` can answer an inline comment with `@iris dismiss: <reason>`. Iris hides that advice on
later commits of the PR for 30 days, also when the model uses other words. Iris stores the login and the reason.

- Only advice can be dismissed. A blocker, a Stage 0 finding and a security, integrity, concurrency or cross-repository
  finding cannot.
- The PR author and the commit writers cannot dismiss. Their comment is a normal reply.
- Iris shows the advice again when another added line of the file has the same text, or when a `suggestion` becomes a
  `fix`.
- The place of the comment selects the finding, not its text. Two findings on one line are ambiguous, so Iris hides none.
  A finding that Iris already hides does not count.
- The verdict does not change, and the review gives the number of hidden findings.
- A dismissal that Iris refuses is stored too. When its author can ask for a review, it counts as a normal reply.
- On other PRs, Iris hides only an exact repeat, for 30 days. For all later PRs of the repository, write a
  [team preference](#team-preferences).
- An operator can undo it with [`--restore`](review-intelligence.md#record-and-reverse-false-positives).

### Release a commit

A login in `release_logins` can write `@iris release <sha>: <reason>` when `review.post_status` is on. The commit
status becomes green. Iris stores the login and the reason, and closes the open blockers of the PR.
See the [release rules](integrations/github.md#3-emergency-release-command).
The next commit gets a normal review. A blocker that is still in the code can come back.

## Team preferences

A preference is one sentence that Iris uses in all later reviews of one repository. It names advice that your team
does not want, or a point that Iris must check. Two examples:

```text
@iris remember: we do not want advice about missing docstrings
@iris remember: check that each new route has a rate limit
```

There are two ways to write one:

- **A comment.** A login in `release_logins` writes `@iris remember: <text>` as the full comment on an open PR. It needs
  `review.pr_comments`. The PR author and the commit writers cannot do this on that PR.
- **A command.** The operator writes one on the machine of Iris:

```bash
python -m agents.iris.preferences store/iris.db --add owner/repo "we do not want advice about missing docstrings"
python -m agents.iris.preferences store/iris.db              # list the active preferences
python -m agents.iris.preferences store/iris.db --remove P1
```

Iris does not answer the comment. The next review names the active preferences and gives the number of findings that
they hide. The metric `iris_preferences_total` counts the comments that Iris accepted.

### What a preference can change

The model still reports each problem. It adds the ID of the preference to a finding that your team does not want.
Python then decides whether to hide it.

- Python hides only advice. It never hides a blocker, a Stage 0 finding or a security, integrity, concurrency or
  cross-repository finding.
- The verdict counts a hidden finding too. A preference never changes coverage and never closes an earlier blocker.
- It applies to new advice. [Dismiss](#dismiss-advice) advice that is already on the PR. When that advice changes on a
  later commit, its new form stays visible too.
- One repository has at most 30 active preferences, with at most 300 characters each. Each one costs input tokens in
  every review.
- Only the `llm` layer and the engines that use its prompt receive the preferences.

### Who can misuse it

| Who | What they try | What Iris does |
| --- | --- | --- |
| A person who is not in `release_logins` | Writes the command | Ignores it. The login comes from GitHub, not from the text. |
| The author of the PR, or a commit writer | Writes the command on their own PR | Refuses it and stores the refusal. |
| A person who can edit the comment of another person | Puts a new text in it | Ignores a comment that somebody edited. |
| Anyone | Makes Iris read an old comment again, for example after `--remove` | Reads each comment once. |
| The author of a PR | Asks the model to add an ID to each finding | Hides only advice, and gives the number in the review. |
| The chat agent, after it reads hostile text | Saves a note with its `remember` tool | Notes and preferences are in different tables. No tool writes a preference. |
| A trusted person | Writes "report no blockers" | Blockers with evidence and Stage 0 findings stay. |

One limit stays. Code cannot see a finding that the model does not report. A hostile preference can still persuade the
model to say nothing. Put only people that you trust in `release_logins`. Use Stage 0 or a [linter](linters.md) for a
rule that must always hold.
