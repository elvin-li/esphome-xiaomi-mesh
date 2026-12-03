#!/bin/sh
set -eu

WEB_PORT=18090
LOG_LEVEL="info"

if [ -f /data/options.json ]; then
  WEB_PORT=$(python3 -c 'import json; d=json.load(open("/data/options.json")); print(int(d.get("web_port", 18090)))' 2>/dev/null || echo 18090)
  LOG_LEVEL=$(python3 -c 'import json; d=json.load(open("/data/options.json")); v=str(d.get("log_level", "info")).lower(); print(v if v in ("debug","info","warning","error") else "info")' 2>/dev/null || echo info)
fi

export EXM_CONFIG=/data/config.json
export EXM_WEB_HOST=0.0.0.0
export EXM_WEB_PORT="${WEB_PORT}"
export EXM_LOG_LEVEL="${LOG_LEVEL}"

exec python3 -m xiaomi_mesh --config /data/config.json --web-port "${WEB_PORT}" --log-level "${LOG_LEVEL}"
