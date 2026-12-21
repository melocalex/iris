# Discord Integration

`core/transports/discord.py` formats Iris review cards as color-coded embeds (`#E01E5A` blocker, `#ECB22E` nonblocking, `#2EB67D` clean, `#64748B` inconclusive) and disarms `@everyone` / `@here` mass mentions automatically.

## Setup Steps
1. Create an application at the [Discord Developer Portal](https://discord.com/developers/applications) and add a Bot user.
2. Enable **Message Content Intent** under Bot settings.
3. Invite the bot with scopes `bot` and minimum permissions:
   - View Channels, Send Messages, Send Messages in Threads, Create Public Threads, Read Message History, Add Reactions, Embed Links.
4. Store the bot token in your secret provider as `DISCORD_BOT_TOKEN` (never committed to git).
5. Restrict servers with `DISCORD_ALLOWED_GUILD_IDS`.
6. Map operator/team Discord user IDs in `config/roster.yml` (`discord_id`).

## Recommended Channel Layout
- `#pr-reviews`: one card per PR, full discussion and re-reviews inside the PR thread.
- `#iris-ops`: deploy notices, health alerts, and scheduled reports.
- Optional private channel for agent-to-agent handoffs (`core/handoff.py`).
