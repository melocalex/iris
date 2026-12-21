# Telegram Integration

`core/transports/telegram.py` uses Python's stdlib HTTP client (no heavy framework required) and supports **inline approval buttons** for operator gates (`Approve`, `Dismiss`, `Confirm C<n>`).

## Setup Steps
1. Message `@BotFather` on Telegram and run `/newbot` to create a dedicated bot.
2. Store the token in your secret provider as `TELEGRAM_BOT_TOKEN`.
3. Add only authorized private/group chat IDs to `TELEGRAM_ALLOWED_CHAT_IDS` — the adapter refuses to send to any chat outside this allowlist.
4. Map operator/team Telegram user IDs in `config/roster.yml` (`telegram_id`).
5. For group chats, disable Privacy Mode via `@BotFather` (`/setprivacy`) **only** if you want contextual replies without `@mentions`; otherwise keep Privacy Mode enabled.
6. Use long polling on a self-hosted machine (no public webhook URL or port forwarding needed).
