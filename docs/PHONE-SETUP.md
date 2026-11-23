# Connect Phone (SMS and calls)

TolkienAI's Phone connector lets the agent **read** recent messages it already knows about and **send a
text or place a call** — but only after you approve the exact number and content, and only an Android
device you explicitly paired ever carries it out. There is no "relay" vendor or cloud SMS service here:
your own phone, running a small relay app, is the thing that actually sends the text or dials the call.

## What it can and cannot do

- `list_messages`: read-only, from what the relay has already reported inbound.
- `send_sms`, `place_call`: the agent proposes the whole action; the approval card shows the number and
  the full text (or the call's purpose); only your yes queues it as a job. No approval (or a denial, or a
  timeout) = no job is ever queued, and the paired phone never sees anything.
- A queued job sits until your paired Android device polls for it, performs it, and reports back. If no
  phone is paired, approved jobs simply wait — nothing is lost, nothing is sent another way.
- The phone's own audit trail never carries the message body or the phone number in the normal
  (non-error) case — only job ids, status and message ids are logged.

## Why this needs its own paired device, not just an API key

Unlike Gmail/Calendar/Drive/Slack, there is no cloud API that sends SMS or places a call from *your own*
phone number — Google and Slack have one; your carrier does not give third parties one. So the "relay" is
literally the Android phone in your pocket, running a small HTTP client that polls this service for jobs
and carries them out using the phone's own SMS/dialer. That phone must be paired as a device with the new
`relay` capability — separate from the `chat`/`approvals`/`status` capabilities every other paired device
(like your laptop or Pixel) gets by default. A normal pairing never grants `relay`; it has to be requested
explicitly.

## Setup

1. Switch the plugin on: `POST /api/v1/plugins/phone/enable`.
2. On the machine that runs TolkienAI, create a pairing code for the Android relay device with the
   `relay` capability:

   ```
   tolkienai pair --name "My Android relay" --capabilities relay
   ```

   This prints a one-time pairing code.
3. On the Android phone, open the relay app (or whatever thin client you're running there — see the
   caveat below) and enter that code. It exchanges the code for a token and is now a paired `relay`
   device: it can poll `/relay/v1/sms/pending` and `/relay/v1/calls/pending`, report results to
   `/relay/v1/jobs/{job_id}/result`, and push inbound texts to `/relay/v1/sms/inbound`. It CANNOT read chat,
   approve anything, or do anything a `chat`/`approvals`/`status` device can do — `relay` is its own,
   narrower capability.
4. `GET /api/v1/phone` confirms the plugin is on; the tools are now offered to the agent.

## The Play Store caveat

Google tightened the Play Store's SMS/call-log permission policy: apps outside a small set of approved
categories (default SMS/dialer app, a11y services, etc.) cannot ship with broad SMS-read/send permission
through the Play Store. A generic "automation relay" app built for this connector will very likely be
rejected by Play Store review, or need to be the phone's default SMS app to qualify — which is a much
bigger commitment than most people want. The practical paths today are: sideload a relay APK outside the
Play Store (you accept that risk yourself), use an Android automation app that already has a legitimate
Play Store listing in an approved category and exposes an HTTP trigger (e.g. certain Tasker-style apps)
and script it to call these three relay endpoints, or skip SMS/calls entirely and keep Gmail/Slack as the
owner's reachable channels. This connector's service side does not depend on which path you take — it only
needs something that can authenticate as the paired `relay` device and speak the contract below.

## The relay contract (what the paired phone actually calls)

- `GET /relay/v1/sms/pending` / `GET /relay/v1/calls/pending` — the phone polls these for queued, approved
  jobs.
- `POST /relay/v1/jobs/{job_id}/result` with `{"approval_id", "status"}` — the phone reports back once it
  has sent the text or placed the call. The `approval_id` must match the one the job was queued with
  exactly; a request with the wrong id, or a second request trying to flip an already-finalized job to a
  different outcome, is refused. An identical repeat of an already-acknowledged result is accepted as a
  no-op (safe to retry).
- `POST /relay/v1/sms/inbound` with `{"from", "body", "device_message_id"}` — the phone pushes a text it
  received. `device_message_id` makes a repeated push harmless: resending the same inbound message never
  creates a duplicate.
- `POST /relay/v1/calls/log` — the phone reports call log entries. The contract calls for `GET`; this
  connector implements it as `POST` instead, since the phone is the one with new information to report,
  not the service — documented here as a deliberate deviation.

All five routes require a valid paired-device token with the `relay` capability; an unpaired caller, a
caller with the wrong token, or a device paired only with the default capabilities gets refused.

## Where things live

- Pairings (including the `relay` capability grant) live in the same node store as every other paired
  device — `tolkienai pair --capabilities relay` is the only way to grant it; no automatic upgrade path
  exists.
- Revoke a paired relay phone the same way as any device: `tolkienai nodes revoke <node-id>` (or the
  equivalent settings route).
- Every queued job, inbound message and call-log receipt is in the audit log, with the body and number
  redacted.

## Check it works (after a relay device is paired)

Ask the chief: "Text +15555550123 saying I'm running 10 minutes late" and approve the card — the job sits
queued until your paired phone polls for it and reports back `sent`.
