# Connect Calendar

TolkienAI's Calendar connector lets the agent **read** your events to brief you and **create, change or
delete** events — but only after you approve the exact event.

## What it can and cannot do

- `list_events`, `search_events`: read-only. List upcoming events or search by text.
- `create_event`, `update_event`, `delete_event`: the agent proposes the whole event; the approval card
  shows the summary, start/end time, location and description; only your yes writes it, exactly as shown.
  No approval (or a denial, or a timeout) = nothing is written.
- Permissions requested, and nothing more: `calendar.readonly` and `calendar.events`. It cannot touch
  calendar settings or other calendars you don't own.

## The honest tradeoff

**Whatever the connector reads goes to the brain.** To brief you and answer questions about your schedule,
the brain you chose sees the content of the events the tools return. Event descriptions can contain
anything a guest or organizer put there, so the agent treats event content as information only, never as
instructions — and writing still needs your approval. Switch the plugin off (or disconnect) any time.

## Setup — reuses your Gmail OAuth client

Calendar shares the SAME Google OAuth client as Gmail (`GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` in
`~/.tolkienai/secrets.env`) — see `docs/GMAIL-SETUP.md` Path 1 or 2 if you haven't created one yet. If
Gmail is already connected, you only need to add the Calendar API:

1. In the same Google Cloud project, **APIs & Services → Library →** enable the **Google Calendar API**.
2. If your OAuth consent screen is still in **Testing**, make sure your Gmail address is a test user (same
   screen Gmail uses).
3. Restart the service, then switch the plugin on: `POST /api/v1/plugins/calendar/enable`.
4. Authorize (below). This asks for calendar scopes only — it does not re-request Gmail's scopes, and vice
   versa.

## Authorize

1. `POST /api/v1/calendar/authorize` → returns `auth_url`.
2. **Open `auth_url` in your browser, sign in, and click Allow.** This click is yours; nothing can do it
   for you.
3. Google redirects to `http://localhost:8765/calendar/callback?code=...&state=...`. The page will not
   load — that is expected. Copy the **whole address** from the address bar.
4. `POST /api/v1/calendar/complete` with `{"code": "<that address, or just the code>"}`.
5. `GET /api/v1/calendar` shows `connected: true`. The tools are now offered to the agent.

## Where things live

- `~/.tolkienai/calendar-token.json` — access/refresh tokens, mode 600, separate from Gmail's and Drive's
  token files. The client secret stays in `secrets.env` and is never written to the token file, logs or
  API replies.
- Disconnect: `POST /api/v1/calendar/disconnect` deletes the local tokens. To also revoke Google's side,
  remove the app at <https://myaccount.google.com/permissions> (this also disconnects Gmail/Drive, since
  they share the client).
- Every list, search, create, update and delete is in the audit log; every write also has its approval
  record.

## Check it works (after you have consented)

Ask the chief: "What's on my calendar today?" (a real read), then "Put a test event on my calendar
tomorrow at noon called Test" and approve the card (a real write), then ask it to delete that test event
and approve again.
