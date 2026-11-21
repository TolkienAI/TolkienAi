# TolkienAI beta — install and setup guide

*Dreamed by Tolkien · Coded by Muse & Claude*

> **Beta note.** The code repository goes public at beta. The clone step and
> the Issues link below work once it does. Until then the repo is private and
> they will ask for a GitHub login.

## What this is

TolkienAI is your own agent, running on a computer you own. No cloud company
sees your life. This beta is an early test version: it works, it's rough at
the edges, and some pieces (easy phone connection, one-click installer) are
still coming.

## What you need

- A computer that stays on, running Linux (Debian or Ubuntu). A Raspberry Pi
  or an old laptop works. You will type commands in a terminal.
- `git` and Python 3 (`python3`). Python 3.11 or newer is the target; the
  project is developed and tested on 3.13. No extra packages to install —
  TolkienAI uses the Python standard library only.
- A brain: a free Gemini API key (from Google AI Studio), or a ChatGPT
  subscription for the ChatGPT brain.
- A phone with Telegram — optional, but the easiest way to talk to it away
  from home.
- For the browser, desktop and Android faces on other devices: a free
  [Tailscale](https://tailscale.com) account with Tailscale installed on the
  server and on each device. (Tailscale is a private network between your own
  devices. TolkienAI refuses to talk to anything outside it.)

## Install

1. Clone the repo into `~/tolkienai` (the folder name matters for step 5 of
   "Start the service" below):

   ```
   git clone https://github.com/TolkienAI/TolkienAi.git ~/tolkienai
   ```

   (Works once the repo is public — see the beta note at the top.)
2. `cd ~/tolkienai`
3. Put the command on your path:

   ```
   mkdir -p ~/.local/bin
   ln -s "$PWD/bin/tolkienai" ~/.local/bin/tolkienai
   ```

   Then open a new terminal. (If `tolkienai` is still not found, add
   `~/.local/bin` to your `PATH`.) The launcher uses `/usr/bin/python3`.
4. Optional — prove the install: `python3 -m unittest discover -s tests`
5. `tolkienai status` will say the service is **not healthy** at this point.
   That is expected: nothing is running yet. It works after "Start the
   service".

## Set up a brain

TolkienAI keeps its private settings in `~/.tolkienai/`. Create the secrets
file first. It must be readable only by you (mode 600) — TolkienAI refuses to
read it otherwise.

```
mkdir -p ~/.tolkienai
touch ~/.tolkienai/secrets.env
chmod 600 ~/.tolkienai/secrets.env
```

Pick one (or both):

- **Gemini (free):** get a key at https://aistudio.google.com/apikey (sign in
  with a Google account), then add a line to `~/.tolkienai/secrets.env`:

  ```
  GEMINI_API_KEY=paste-your-key-here
  ```
- **ChatGPT:** `tolkienai login chatgpt` — signs in with your ChatGPT
  subscription through OpenAI's own Codex CLI. That CLI (OpenAI's
  `@openai/codex` package) must be installed in `~/.tolkienai/tools/codex`
  first; `tolkienai brains` tells you if it is missing. This is the fiddlier
  option — Gemini is the quicker start. Nothing is typed into TolkienAI and
  no token passes through chat.
  If the machine has no browser, the default is a device code; add
  `--browser` to sign in through a browser on that machine instead.

Check: `tolkienai brains` — it tells you which brains are ready and what to
do if one isn't. The secrets file is the only place keys go: never in the
repo, never in chat.

## Start the service

1. Try it first: `tolkienai test-chat` — chat from the terminal;
   `/brain` switches brains. (`tolkienai test-chat -m "hello"` sends one
   message and exits.) This runs without the service.
2. Run it for real as a background service (systemd user service). The unit
   file ships in the repo as `systemd/tolkienai.service`. **It has the
   author's home folder (`/home/errin`) written into it** — in
   `WorkingDirectory`, the two log paths and `Documentation=`. Install a copy
   and point it at your own home before you enable it:

   ```
   mkdir -p ~/.config/systemd/user
   cp systemd/tolkienai.service ~/.config/systemd/user/
   sed -i "s|/home/errin|$HOME|g" ~/.config/systemd/user/tolkienai.service
   grep -n "$HOME" ~/.config/systemd/user/tolkienai.service
   ```

   The `grep` should show your paths. (Use double quotes in the `sed`, as
   shown, so `$HOME` is filled in. This assumes the repo is at `~/tolkienai`,
   as in the Install step; if you cloned elsewhere, edit the file by hand.)
3. Enable and start it:

   ```
   systemctl --user daemon-reload
   systemctl --user enable --now tolkienai
   ```
4. Keep it running when you log out, and start it at boot:
   `sudo loginctl enable-linger "$USER"`
5. Check: `tolkienai status` (healthy, version, brains, token counts).
   Logs: `logs/tolkienai.log` in the repo (and `logs/service.out.log` for
   anything the process prints).

The service listens on `127.0.0.1:8787` — this computer only.

## Talk to it from your phone (Telegram)

1. Make a bot: message **@BotFather** on Telegram, send `/newbot`, copy the
   token it gives you.
2. Add the token to `~/.tolkienai/secrets.env` as
   `TELEGRAM_BOT_TOKEN=...`
3. Restart the service: `systemctl --user restart tolkienai`
4. In Telegram, open your new bot and send `/start`. It replies that a
   one-time pairing code was written to the service log on the computer
   running TolkienAI. (The reply says "on the server" — that is just the
   author's machine name; it means your server.)
5. On the server, read the code (it looks like `ABCD-EFGH`):

   ```
   grep telegram_pairing_code ~/tolkienai/logs/tolkienai.log | tail -1
   ```

   Send that code to the bot as a message within 10 minutes. The bot says
   "Paired." From then on it answers only your Telegram account.
6. Try `/help`, `/usage`, `/brain`, and ask it something. When something
   needs your yes, it arrives as a card with ✅ / ❌ buttons. No tap counts as
   no.

`tolkienai telegram` shows whether the door is on and whether the token is
present. `tolkienai telegram unpair` forgets the paired account so you can
pair another.

## Talk to it from a browser (web face)

- On the same computer: http://127.0.0.1:8787/
- From another device on your Tailscale network: on the server run
  `tailscale serve --bg 8787`, then open
  `https://<your-machine>.<tailnet>.ts.net` (the address `tailscale serve`
  prints).
- The first time, the page asks for a pairing code. Make one on the server:

  ```
  tolkienai pair --name "My laptop"
  ```

  and type the code into the page. The code is good for 10 minutes and for
  one device. `tolkienai nodes` lists paired devices; `tolkienai unpair <id>`
  removes one.
- Never expose it publicly (no Funnel, no public port). The service refuses
  callers that are not on your tailnet or this machine, by design.

## Starter bots (templates)

A template is a ready-made bot (or a small team of bots) you load with one
step. Five starters ship with the beta:

- **Roam** — plans trips: day-by-day routes, a rough budget, what to book
  early, and a packing list. Asks before it looks anything up on the web.
- **Cram** — a study buddy that explains, quizzes you in small rounds, and
  comes back to what you got wrong.
- **Sprout** — keeps a care log for your plants and tells you what needs
  attention. Asks before it writes to the log.
- **App Workshop** — a three-bot crew (Blueprint, Forge, Lens) for planning,
  building and reviewing app changes.
- **Money Desk** — a three-bot crew (Ledger, Tally, Nudge) for sorting
  spending, budgets and bills. It works only from what you give it and never
  touches an account.

To load one:

- **Desktop app:** open the Templates page and load the template you want.
- **API:** `POST /api/v1/templates/<id>/load` with an empty body `{}`, using
  a paired device's token (`Authorization: Bearer ...`; the device needs the
  `approvals` permission, which `tolkienai pair` gives by default).
  `<id>` is `roam`, `cram`, `sprout`, `app-workshop` or `money-desk`.
  `GET /api/v1/templates` lists what is available.

Loading is all-or-nothing: if a name is already taken, nothing is created and
you get an error. Scheduled routines in a template always load **paused**; you
switch them on yourself.

*Beta note: a freshly updated service must be restarted before the template
routes appear:* `systemctl --user restart tolkienai`

## The desktop app

The Windows desktop app is a window onto the same service as the web face. It
talks to your server over your Tailscale network and pairs the same way:
run `tolkienai pair --name "My PC"` on the server and type the code into the
app. Install Tailscale on the Windows PC too, and enter your server's
`https://<your-machine>.<tailnet>.ts.net` address when the app asks where to
connect.

- Needs the **.NET 8 Desktop Runtime** on the PC.
- The beta build is unsigned, so Windows SmartScreen will warn the first time
  you run it.
- **Download: TBD — pending the beta release. No public download link exists
  yet.**

## The Android app

The Android app is also a window onto the same service, paired the same way.
Until the direct-connect slice lands, the phone reaches your server **over
Tailscale only**: install Tailscale on the phone, sign in to the same
tailnet, then pair with a code from `tolkienai pair --name "My phone"`.

- **APK download: TBD — pending the beta release. No public download link
  exists yet.**

## What the beta does NOT have yet

- Easy phone connection without Tailscale (direct-connect is the next slice
  after beta; the service's own gateway lists it as planned).
- A one-click installer (you install by hand, per this guide).
- Team bots (in active build; **not promised for this beta**), a Gmail
  connector, a private mode, and a providers page — all coming later.
- Memory between conversations (the memory slice is not built yet).
  `/journey` shows a log of changes you made to your bots' memory, not
  recalled facts.

## Safety notes (the short version)

- Commands the agent runs are allowlisted: read-only diagnostics run free;
  everything else asks you first, and no answer in 10 minutes counts as no.
  `tolkienai allowlist` shows exactly which forms run without asking.
- Files stay jailed to the `workspace/` folder in the repo. The agent's file
  tool has no delete, move or rename.
- Every tool call, decision, and result goes in the audit log
  (`~/.tolkienai/audit/audit.jsonl`); `tolkienai audit --verify` checks
  nothing was edited.
- Secrets live only in `~/.tolkienai/secrets.env` — never in the repo, never
  in chat.

## Report a problem

Open an issue: https://github.com/TolkienAI/TolkienAi/issues

*(Beta note: the repo goes public at beta; this link works once it does.)*
Include the output of `tolkienai status` and the relevant lines of
`logs/tolkienai.log` — but remove anything private first.
