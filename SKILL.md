---
name: oracle-a1-grab
description: Grab an Oracle Cloud Always Free Ampere A1 instance (VM.Standard.A1.Flex, 2 OCPU/12 GB) by retrying the OCI launch API on a systemd timer until capacity frees up, with duplicate-launch protection, 429 backoff, fatal-error stop, and optional Server酱 WeChat push on success. Use when the user wants to keep retrying an out-of-capacity Oracle free ARM instance from an always-on Linux machine.
---

# Oracle A1 Grab

Retry `launch_instance` for an Always Free A1 shape every 150 seconds from an
always-on Linux host until Oracle has capacity, then stop and notify.
Designed from 2300+ real attempts against a congested home region.

## Hard rules (do not improvise around these)

- **One shooter only.** Exactly one machine/timer retries against a tenancy.
  Two retry loops collide into HTTP 429 and can each create an instance.
- **Keep 150s.** Gaps under 120s triggered 429 in 8/19 measured cases.
  Higher nominal frequency buys more backoff, not more real attempts.
- **Keep 2 OCPU / 12 GB** unless the user explicitly decides otherwise.
  That is the current Always Free A1 quota; above it, PAYG accounts bill.
- **Secrets stay local.** OCI private key, `oci/config`, `.sendkey`,
  `config.env` never go into git, chat logs, or the push message.
  Push content carries no IP or instance ID (Server酱 is third-party).
- **Fatal errors stop the timer** (400/401/403/404). Do not "fix" this by
  retrying forever; surface the error to the user instead.

## Prerequisites

- An Oracle Cloud account whose **home region** is where capacity is wanted
  (Always Free resources only launch in the home region; it cannot change).
- A VCN with a **public subnet** in that region (console: Networking →
  Virtual Cloud Networks → Start VCN Wizard → "Create VCN with Internet
  Connectivity"). Note the public subnet's display name.
- An always-on Linux host with systemd (a spare VPS, home server, or an
  Oracle E2.1.Micro if one can be created). A laptop that sleeps will not do.
- Python 3.10+ and `pip install oci` (a venv in the repo root is fine).
- Optional: a Server酱 SendKey from https://sct.ftqq.com for WeChat push.

## Setup flow for the agent

1. **OCI API key.** Generate a key pair locally
   (`openssl genrsa -out oci_api_key.pem 2048`, then derive the public key),
   and have the user add the public key in the console under
   Profile → My profile → API keys → Add API key. The console then shows a
   config snippet; save it as `oci/config` in the repo root and point
   `key_file` at the private key path. `chmod 600` both files,
   `chmod 700 oci/`. Never ask the user to paste the private key anywhere.
2. **Configure.** `cp config.example.env config.env`, fill in
   `INSTANCE_NAME`, `SUBNET_NAME` (or `SUBNET_ID`), and `SSH_PUBKEY` /
   `SSH_PUBKEY_FILE`. Region comes from `oci/config`, not from config.env.
3. **Optional WeChat push.** Have the user create the SendKey file
   themselves: `umask 077; printf '%s' 'SENDKEY' > .sendkey; chmod 600 .sendkey`.
   Verify with one test push:
   `venv/bin/python scripts/notify_wechat.py "测试" "抢机推送已接通"`.
   Remind them to turn off 消息免打扰 for the 方糖 Connect service account.
4. **Dry-check one round by hand** before enabling the timer:
   `scripts/run_once.sh`, then read `grab_a1.log`. Expected first lines:
   the discovered AD/subnet/image, `existing check: none found`, then either
   `attempt 1: 500 ... Out of host capacity` (normal, keep going) or
   SUCCESS. A 401/403 means the API key/config is wrong — stop and fix,
   do not enable the timer.
5. **Install the timer.** Adjust `User=`/`WorkingDirectory=` in
   `systemd/oracle-grab.service` to the clone path, copy both units to
   `/etc/systemd/system/`, then
   `sudo systemctl daemon-reload && sudo systemctl enable --now oracle-grab.timer`.
   The wrapper needs passwordless `sudo systemctl disable` for the timer
   (it stops itself on success/fatal), or run the service as root.
6. **Log rotation.** Add `/etc/logrotate.d/oracle-grab`:
   daily, rotate 14, compress, copytruncate, missingok, notifempty,
   pointing at the repo's `grab_a1.log`.

## How it behaves

- Every round: discover AD/subnet/latest aarch64 Ubuntu image (cached,
  7-day TTL, corrupt cache self-heals), **check for an existing instance
  with the same display name first** (paginated; TERMINATED does not count),
  and only then launch, with an `opc-retry-token` for in-request dedupe.
  This closes the "launch succeeded but the response was lost, next round
  creates a second one" hole.
- `Out of host capacity` → retry next tick. 429 → 10-minute backoff file.
  A launch 400 force-refreshes the discover cache and retries once (stale
  image/subnet), a second 400 is fatal. 400/401/403/404 stop the timer.
- Minimum-interval guard (130s) + `flock` keep manual runs and the timer
  from ever double-firing. Unexpected exceptions land in the log with a
  traceback and leave an `exception-marker` file.
- Success (or finding the instance already exists) writes `result.json`
  atomically, including the public IP when assigned, pushes WeChat once,
  and disables the timer. Fatal stop pushes once too.

## Verification

- `systemctl is-active oracle-grab.timer` → `active`.
- Log shows an attempt roughly every 150s; after a 429, a ~10-minute gap.
  Realistic density in a congested region is ~21–30 attempts per 2 hours.
- `result.json` appears only on success. If it exists, the instance exists —
  read the public IP from it and SSH in with the configured key.

## Troubleshooting

- **401/403 immediately**: API key not added to the user, wrong fingerprint,
  or `key_file` path wrong in `oci/config`. Fix before re-enabling.
- **400 on every launch**: subnet/image from a stale cache (auto-refresh
  covers one round), shape above quota, or boot volume above free storage.
  Read the full message in `grab_a1.log`.
- **Constant 429**: something else is also retrying against the tenancy,
  or the interval was lowered. Restore 150s, kill the other shooter.
- **No attempts in the log**: timer not enabled, host asleep, or the
  backoff file is in the future (`cat backoff-until`).
- **Push not arriving**: test `notify_wechat.py` by hand; check the
  service account's 消息免打扰 is off; `.notified-success` already existing
  suppresses repeats (delete it to re-arm).

## After you get the machine

- Put a real workload on it. Always Free instances can be reclaimed when
  idle (low CPU/network over 7 days); a running service avoids this
  honestly — do not burn CPU with stress tools to fake activity.
- If the account is PAYG, set a small budget alert and confirm the
  instance stays within 2 OCPU / 12 GB so it remains free.
