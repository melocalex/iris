# Slack Integration

`core/transports/slack.py` uses Socket Mode so Iris needs **no public URL or inbound firewall port**.

## Setup Steps
1. Create a Slack App and enable **Socket Mode** (generates `SLACK_APP_TOKEN`, `xapp-...`).
2. Add Bot Token Scopes:
   - `chat:write`, `channels:history`, `groups:history`, `im:history`, `app_mentions:read`, `reactions:read`, `reactions:write`, `users:read`, `channels:read`, `groups:read`, `files:write` (for long reports/files).
3. Subscribe to Bot Events:
   - `app_mention`, `message.im`, `reaction_added` (reactions become feedback/approval events).
4. Install the app to your workspace and store `SLACK_BOT_TOKEN` (`xoxb-...`) and `SLACK_APP_TOKEN` (`xapp-...`) in your secret provider.
5. Map user IDs in `config/roster.yml` (`slack_id`).
6. Run **exactly one** Socket Mode process per Slack App.
