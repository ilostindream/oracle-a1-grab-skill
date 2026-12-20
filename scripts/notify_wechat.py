#!/usr/bin/env python3
"""Push a WeChat message via Server酱 (https://sct.ftqq.com).

Usage: notify_wechat.py <title> [description]

The SendKey is read from a `.sendkey` file in the repo root (next to
config.env), never from argv or the environment, so it does not show up
in process listings. Create it with locked-down permissions:

    umask 077
    printf '%s' 'YOUR_SENDKEY' > .sendkey
    chmod 600 .sendkey

No .sendkey file = notifications off (run_once.sh checks before calling).
Exit 0 only when Server酱 confirms success (code == 0), so the caller can
retry on the next round instead of marking the push as sent.
"""
import json
import pathlib
import sys
import urllib.parse
import urllib.request

BASE = pathlib.Path(__file__).resolve().parent.parent
KEY_FILE = BASE / ".sendkey"


def main():
    if not KEY_FILE.exists():
        print("no .sendkey file, skipping notification")
        return 0
    key = KEY_FILE.read_text().strip()
    title = sys.argv[1] if len(sys.argv) > 1 else "甲骨文抢机通知"
    desp = sys.argv[2] if len(sys.argv) > 2 else ""
    data = urllib.parse.urlencode({"title": title, "desp": desp}).encode()
    req = urllib.request.Request(f"https://sctapi.ftqq.com/{key}.send", data=data)
    with urllib.request.urlopen(req, timeout=15) as r:
        body = r.read().decode("utf-8", "replace")
    # Response contains a readkey; print only the status fields.
    try:
        parsed = json.loads(body)
        print(f"serverchan code={parsed.get('code')} "
              f"error={(parsed.get('data') or {}).get('error')}")
        return 0 if parsed.get("code") == 0 else 1
    except Exception:
        print("serverchan response unparseable")
        return 1


if __name__ == "__main__":
    sys.exit(main())
