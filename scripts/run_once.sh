#!/usr/bin/env bash
# One grab attempt, driven by oracle-grab.timer every 150s.
# Exit-code contract from grab_a1.py:
#   0 success/already exists, 1 fatal (stop timer), 2 retryable,
#   3 unexpected exception, 124 timeout kill.
set -u
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR"
if [[ -f config.env ]]; then
  set -a; # shellcheck disable=SC1091
  source config.env; set +a
fi
export STATE_DIR="${STATE_DIR:-$DIR}"
PY="${PYTHON:-$DIR/venv/bin/python}"
[[ -x "$PY" ]] || PY="$(command -v python3)"

# Single-instance lock: manual runs cannot overlap the timer or each other.
exec 9>run.lock
if ! flock -n 9; then exit 0; fi

notify_once() {
  local flag="$1" title="$2" desp="$3"
  # No .sendkey file = notifications off, silently.
  [[ -f .sendkey ]] || return 0
  if [[ ! -f "$flag" ]]; then
    if "$PY" scripts/notify_wechat.py "$title" "$desp" >> grab_a1.log 2>&1; then
      touch "$flag"
    fi
  fi
}

stop_timer() {
  sudo systemctl disable --now oracle-grab.timer >/dev/null 2>&1 || true
}

if [[ -f result.json ]]; then
  notify_once .notified-success "甲骨文 A1 抢到了" "A1 实例已创建，详情看 result.json。"
  stop_timer
  exit 0
fi

now=$(date +%s)
# 429 backoff: stay quiet for 10 minutes after a rate-limit response.
if [[ -f backoff-until ]]; then
  until_ts=$(cat backoff-until 2>/dev/null || echo 0)
  if [[ "$now" -lt "$until_ts" ]]; then exit 0; fi
fi
# Minimum-interval guard: never attempt twice within 130s, even if the
# timer and a manual run line up. Sub-120s gaps are what trigger 429s.
if [[ -f last-attempt ]]; then
  last_ts=$(cat last-attempt 2>/dev/null || echo 0)
  if [[ $((now - last_ts)) -lt 130 ]]; then exit 0; fi
fi
date +%s > last-attempt

out=$(timeout 60 "$PY" scripts/grab_a1.py --once 2>&1)
code=$?
echo "$out"

if [[ -f result.json ]]; then
  # Push content deliberately carries no IP / instance ID: Server酱 is a
  # third-party channel, keep identifiers off it.
  notify_once .notified-success "甲骨文 A1 抢到了" "A1 实例已创建，详情看 result.json。"
  rm -f exception-marker
  stop_timer
  exit 0
fi
if [[ "$code" -eq 1 ]]; then
  notify_once .notified-fatal "甲骨文抢机停了" "脚本遇到致命错误（400/401/403/404）已停 timer，看 grab_a1.log。"
  stop_timer
  exit 1
fi
if echo "$out" | grep -qE "attempt [0-9]+: 429 "; then
  echo $(($(date +%s) + 600)) > backoff-until
fi
if [[ "$code" -eq 3 || "$code" -eq 124 ]]; then
  echo "$(date -u +%FT%TZ) exit=$code" > exception-marker
  exit "$code"
fi
rm -f exception-marker
exit 0
