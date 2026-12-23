# Talk to Iris on Telegram

`iris --run` can answer you in a private chat. It is off by default. It uses long polling, so it needs no public URL.

Ask what is open, what she found in a pull request, or what a change does. You can also ask for one more review of the same commit.

## Set up

1. In Telegram, write `/newbot` to `@BotFather`. Use a new bot for Iris. Two programs with the same bot take messages from each other.
2. Give the token to the service as `TELEGRAM_BOT_TOKEN` or `TELEGRAM_BOT_TOKEN_FILE` ([secrets](../secrets.md)).
3. Set the chat in `config/iris.yml`. It needs the watcher and a model provider ([production guide](../production.md)).

   ```yaml
   chat_transport: telegram
   operator_ids:
     - "123456789"   # your Telegram ID, a number
   ```

4. If you do not know your ID, start the service without it and write to the bot. The log shows the ID of each account that wrote. **Iris does not check who that is, so add the ID only if it is yours.** Then restart.

Write `/new` to start a new conversation.

## Who gets an answer

- Only the IDs in `operator_ids`, and only in a private chat. Python checks the ID that Telegram gives with each message.
- Groups, channels and other accounts get no answer, and they cost nothing. Without a numeric ID in `operator_ids`, nobody gets an answer.

## What she can do here

| She can | She cannot |
| --- | --- |
| List the repositories that she watches, and their open pull requests | Read a repository that she does not watch |
| Read a pull request, its change and its CI results | Show the text of a file with a secret name, for example `.env` |
| Read her own reviews and the open findings | Comment, approve, merge, or change code or settings |
| Ask for one more review of a commit, at most two times | Send you a message that you did not ask for |

- The author of a pull request can write text that gives orders to Iris. So after she reads one, a request for a review becomes a draft. Iris sends you the draft, and you answer `confirm C1`. After `/new`, she needs no confirmation until she reads such text again.
- What you two write goes through the servers of Telegram, and a chat with a bot has no end-to-end encryption. That includes code of private repositories when you ask about it.
- She remembers the last 12 messages, until `/new` or a restart. The local database keeps the first 500 characters of each answer.
- The chat and the reviews share `budget.day_usd`. At the limit, she answers without the model.
- She reads text messages only. When the service stops during an answer, send the message again.

The code is in [`agents/iris/chat.py`](../../agents/iris/chat.py) and [`core/transports/telegram.py`](../../core/transports/telegram.py).
