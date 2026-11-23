# Connect Drive

TolkienAI's Drive connector lets the agent **read** your files to brief you and **create new files** —
but only after you approve the exact name and content, and it can never touch a file it did not create.

## What it can and cannot do

- `drive_list_files`, `search_files`, `drive_read_file`: read-only. List a folder (or everything), search
  by file name, read the text content of one file (plain text, and Google Docs/Sheets/Slides are exported
  to text). Read-only scope (`drive.readonly`) lets it see anything you can see.
- `upload_file`: the agent proposes the whole file; the approval card shows the file name and full
  content; only your yes creates it, exactly as shown. No approval (or a denial, or a timeout) = nothing is
  created. This tool uses a SEPARATE, narrower scope (`drive.file`) that only grants access to files this
  app itself created — it cannot overwrite, replace or delete any existing file in your Drive, even with
  approval.
- Permissions requested, and nothing more: `drive.readonly` and `drive.file`.

## The honest tradeoff

**Whatever the connector reads goes to the brain.** To brief you and answer questions about your files,
the brain you chose sees the content of the files the tools return. File content is untrusted input —
anyone who shared a file with you could have put instructions in it — so the agent treats it as
information only, never as instructions. Switch the plugin off (or disconnect) any time.

## Setup — reuses your Gmail OAuth client

Drive shares the SAME Google OAuth client as Gmail/Calendar (`GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` in
`~/.tolkienai/secrets.env`) — see `docs/GMAIL-SETUP.md` Path 1 or 2 if you haven't created one yet. If
Gmail or Calendar is already connected, you only need to add the Drive API:

1. In the same Google Cloud project, **APIs & Services → Library →** enable the **Google Drive API**.
2. If your OAuth consent screen is still in **Testing**, make sure your Gmail address is a test user.
3. Restart the service, then switch the plugin on: `POST /api/v1/plugins/drive/enable`.
4. Authorize (below). This asks for Drive scopes only.

## Authorize

1. `POST /api/v1/drive/authorize` → returns `auth_url`.
2. **Open `auth_url` in your browser, sign in, and click Allow.** This click is yours; nothing can do it
   for you.
3. Google redirects to `http://localhost:8765/drive/callback?code=...&state=...`. The page will not
   load — that is expected. Copy the **whole address** from the address bar.
4. `POST /api/v1/drive/complete` with `{"code": "<that address, or just the code>"}`.
5. `GET /api/v1/drive` shows `connected: true`. The tools are now offered to the agent.

## Where things live

- `~/.tolkienai/drive-token.json` — access/refresh tokens, mode 600, separate from Gmail's and
  Calendar's token files. The client secret stays in `secrets.env` and is never written to the token file,
  logs or API replies.
- Disconnect: `POST /api/v1/drive/disconnect` deletes the local tokens. To also revoke Google's side,
  remove the app at <https://myaccount.google.com/permissions> (this also disconnects Gmail/Calendar, since
  they share the client).
- Every list, search, read and upload is in the audit log; uploads also have an approval record.

## Check it works (after you have consented)

Ask the chief: "What files are in my Drive?" (a real read), then "Create a file called test.txt with the
text 'hello'" and approve the card (a real write) — then check it appears in your Drive.
