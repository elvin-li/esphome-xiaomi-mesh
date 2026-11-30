#!/bin/sh
set -eu

WEB_PORT=18090
VERBOSE_FLAG=""

if [ -f /data/options.json ]; then
  WEB_PORT=$(python3 -c 'import json; d=json.load(open("/data/options.json")); print(int(d.get("web_port", 18090)))' 2>/dev/null || echo 18090)
  LOG_LEVEL=$(python3 -c 'import json; d=json.load(open("/data/options.json")); print(str(d.get("log_level", "info")).lower())' 2>/dev/null || echo info)
  if [ "$LOG_LEVEL" = "debug" ]; then
    VERBOSE_FLAG="-v"
  fi
fi

export EXM_CONFIG=/data/config.json
export EXM_WEB_HOST=0.0.0.0
export EXM_WEB_PORT="${WEB_PORT}"

exec python3 -m xiaomi_mesh --config /data/config.json --web-port "${WEB_PORT}" ${VERBOSE_FLAG}
