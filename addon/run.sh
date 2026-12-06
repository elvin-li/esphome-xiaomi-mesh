#!/bin/sh
set -eu

WEB_PORT=18090
LOG_LEVEL="info"

if [ -f /data/options.json ]; then
  if opts=$(python3 -c 'import json
with open("/data/options.json", encoding="utf-8") as fh:
    d = json.load(fh)
p = int(d.get("web_port", 18090))
p = p if 1 <= p <= 65535 else 18090
v = str(d.get("log_level", "info")).lower()
v = v if v in ("debug", "info", "warning", "error") else "info"
print(f"{p} {v}")' 2>/dev/null); then
    WEB_PORT="${opts%% *}"
    LOG_LEVEL="${opts#* }"
  fi
fi

export EXM_CONFIG=/data/config.json
export EXM_WEB_HOST=0.0.0.0
export EXM_WEB_PORT="${WEB_PORT}"
export EXM_LOG_LEVEL="${LOG_LEVEL}"

exec python3 -m xiaomi_mesh --config /data/config.json --web-port "${WEB_PORT}" --log-level "${LOG_LEVEL}"
