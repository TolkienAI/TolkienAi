# Connect Slack

TolkienAI's Slack connector lets the agent **read** channels and messages to brief you and **post
messages** — but only after you approve the exact channel and text.

## What it can and cannot do

- `list_channels`, `read_messages`: read-only. List the channels the bot has been added to, read recent
  messages from one channel.
- `post_message`: the agent writes the whole message; the approval card shows the channel and full text;
  only your yes posts it, exactly as shown. No approval (or a denial, or a timeout) = nothing is posted.
- It only sees and posts to channels the Slack bot user has explicitly been invited to (`/invite
  @YourBotName` in that channel) — it cannot see or post to channels it was never added to, and it cannot
  read DMs unless invited to them.

## The honest tradeoff

**Whatever the connector reads goes to the brain.** To brief you and answer questions about a channel, the
brain you chose sees the content of the messages the tools return. Anyone in that channel can write
anything, so the agent treats message content as information only, never as instructions — and posting
still needs your approval. Switch the plugin off (or disconnect) any time.

## Setup — a Slack app with a bot token

1. Go to <https://api.slack.com/apps> → **Create New App → From scratch**. Name it, pick your workspace.
2. **OAuth & Permissions → Scopes → Bot Token Scopes:** add `channels:read`, `channels:history`,
   `chat:write`. (Add `groups:read`/`groups:history` too if you want it to work in private channels it's
   invited to.)
3. **OAuth & Permissions → Install App to Workspace** → approve. Copy the **Bot User OAuth Token**
   (`xoxb-...`).
4. Put it in `~/.tolkienai/secrets.env` (mode 600):

   ```
   SLACK_BOT_TOKEN=xoxb-...
   ```

5. In Slack, invite the bot to each channel you want it to read or post in: `/invite @YourBotName`.
6. Restart the service, then switch the plugin on: `POST /api/v1/plugins/slack/enable`.
7. `GET /api/v1/slack` verifies the token live and shows `state: "ready"` and your workspace's team name.

## Where things live

- The bot token lives only in `secrets.env` — this connector never writes, generates or stores a token
  itself.
- Disconnect: `POST /api/v1/slack/disconnect` is a note-only action; it does not delete the token (there
  is nothing local to delete). To actually revoke access, remove the token line from `secrets.env` and
  restart, or reinstall/remove the app from **api.slack.com/apps**.
- Every list, read and post is in the audit log; posts also have an approval record.

## Check it works (after the bot is invited to a channel)

Ask the chief: "What's happening in #general?" (a real read), then "Post 'test message' to #general" and
approve the card (a real post).
