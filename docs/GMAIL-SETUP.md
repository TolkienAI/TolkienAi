# Connect Gmail

TolkienAI's Gmail connector lets the agent **read** your mail to brief you ("what needs my attention?")
and **draft and send** mail — but only after you approve the full message.

## What it can and cannot do

- `search_mail`, `read_mail`: read-only. Search by Gmail query or label, read one message by id.
- `send_mail`: the agent writes the whole message; the approval card shows the recipients, subject and
  full body; only your yes sends it, exactly as shown. No approval (or a denial, or a timeout) = nothing is
  sent. There is no separate drafts store: the approval *is* the draft review.
- Permissions requested, and nothing more: `gmail.readonly` and `gmail.send`. It cannot modify, label,
  archive or delete mail.

## The honest tradeoff

**Whatever the connector reads goes to the brain.** To brief you and answer questions about your mail, the
brain you chose sees the content of the messages the tools return. If you use a cloud brain, that mail
content is sent to that provider. Mail is also untrusted input — anyone can email you instructions — so the
agent is told to treat it as information only, and sending still needs your approval. Switch the plugin off
(or disconnect) any time.

## Path 1 — your own Google Cloud client (works today, personal use)

1. Go to <https://console.cloud.google.com/>, create a project (any name).
2. **APIs & Services → Library →** enable the **Gmail API**.
3. **APIs & Services → OAuth consent screen:** choose *External*, fill the app name and your email. Leave it
   in **Testing** and add your own Gmail address under **Test users**. (In Testing mode Google makes the
   refresh token expire after 7 days; to avoid re-authorizing weekly, click *Publish app* — for personal use
   you can ignore the "unverified app" screen when you consent.)
4. **Credentials → Create credentials → OAuth client ID →** type **Desktop app**. Copy the client ID and
   client secret.
5. Put them in `~/.tolkienai/secrets.env` (mode 600):

   ```
   GMAIL_CLIENT_ID=1234567890-abc.apps.googleusercontent.com
   GMAIL_CLIENT_SECRET=GOCSPX-...
   ```

6. Restart the service, then switch the plugin on: `POST /api/v1/plugins/gmail/enable`.
7. Authorize (below).

## Path 2 — a shared TolkienAI client

The same code works with a client someone else created: put *their* client ID and secret in
`secrets.env` exactly as above. **Verification note:** `gmail.readonly` and `gmail.send` are *sensitive*
scopes. A shared client that many people use must pass Google's OAuth verification (or stay capped at 100
test users with the "unverified app" warning). Your own client (Path 1) needs no verification for personal
use. The connector's code does not change between the two.

## Authorize (the same for both paths)

1. `POST /api/v1/gmail/authorize` → returns `auth_url`.
2. **Open `auth_url` in your browser, sign in, and click Allow.** This click is yours; nothing can do it for you.
3. Google redirects to `http://localhost:8765/gmail/callback?code=...&state=...`. The page will not load
   (nothing listens there) — that is expected. Copy the **whole address** from the address bar.
4. `POST /api/v1/gmail/complete` with `{"code": "<that address, or just the code>"}`.
5. `GET /api/v1/gmail` shows `connected: true` and your address. The tools are now offered to the agent.

To use a different redirect, set `"gmail": {"redirect_uri": "http://localhost:PORT/path"}` in the config
(it must match what your Google client allows; Desktop clients allow any `http://localhost` port).

## Where things live

- `~/.tolkienai/gmail-token.json` — access/refresh tokens, mode 600, beside the config. The client
  secret stays in `secrets.env` and is never written to the token file, logs or API replies.
- Disconnect: `POST /api/v1/gmail/disconnect` deletes the local tokens. To also revoke Google's side, remove
  the app at <https://myaccount.google.com/permissions>.
- Every search, read and send is in the audit log; every send also has its approval record.
- Client credentials will move to the vault when it lands; until then `secrets.env` is the home.

## Check it works (after you have consented)

Ask the chief: "What's in my inbox that needs attention?" (a real read), then "Email me a one-line test"
and approve the card (a real send).
