# React at once with a webhook

The watcher looks at GitHub every 120 seconds. With a webhook, GitHub tells Iris when to look, so a new commit or a
comment starts a sweep after about three seconds. The webhook is off by default.

```yaml
review:
  watch_enabled: true
  webhook: true
  webhook_host: 127.0.0.1   # the default
  webhook_port: 9109        # the default
```

## Set it up

1. Create a long random secret. Give it to Iris as `IRIS_WEBHOOK_SECRET` ([secrets](secrets.md)). Iris does not start
   without it.
2. Put a reverse proxy with TLS in front of `http://127.0.0.1:9109/webhook/github`. Forward only that path.
3. In the settings of the GitHub App, set the webhook URL and the same secret. Use the content type `application/json`.
4. Subscribe the App to these events. A repository webhook works too.

| Event | Starts a sweep when |
| --- | --- |
| Pull request | Someone opens, updates or reopens a PR, or marks it as ready. |
| Issue comment | A comment on a PR mentions `@iris`. |
| Pull request review comment | Someone replies to an inline comment. |
| Check suite | A check suite completes. Iris waits for the checks before it reviews a commit. |

## What a delivery can do

A delivery only wakes the watcher. The sweep then reads the PR, the commit, the comment and its author from the GitHub
API, with the same rules as before. The content of a delivery reaches no other code.

| Caller | What they must prove | Effect of a forged input |
| --- | --- | --- |
| Anyone on the network | An HMAC-SHA256 signature of the body with the secret | Without it, the answer is `401` and nothing runs. |
| Someone who replays a delivery | Nothing: the signature is valid. | Iris ignores a body that it saw before. After a restart, a replay starts one sweep that finds nothing new. |
| Someone who comments often | A GitHub account that can comment | Events start at most one sweep every 30 seconds. A commit still gets at most two requested reviews. |
| Someone who knows the secret | The secret | They can start sweeps. They cannot start a review, release a commit or change a result. |

## Limits

- Polling goes on, so a lost delivery only means a wait of up to 120 seconds. GitHub does not send a failed delivery again.
- Each sweep covers all watched repositories. Without `watched_repos`, it skips a repository with no open issue, no open
  PR and no recent push. Many busy repositories use more of the API rate limit of the App.
- A long review delays the next sweep, because one watcher runs at a time.
- `iris_webhook_wakes_total` counts the deliveries that woke the watcher.
