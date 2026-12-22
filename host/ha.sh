#!/usr/bin/env bash
# ha.sh - call a Home Assistant service through the REST API.
#
#   ha.sh <service> <entity_id> [extra-json]
#   ha.sh light.toggle light.living_room
#   ha.sh light.turn_on light.kitchen '{"brightness_pct": 40}'
#   ha.sh scene.turn_on scene.movie_night
#   ha.sh media_player.media_play_pause media_player.living_room
#
# Reads HA_URL and HA_TOKEN from the environment; the systemd service loads
# them from ~/.config/herdr-pad.env.  Result lines go to
# ~/.local/state/herdr-pad/ha.log so failures are visible even though the pad
# daemon discards command output.
set -uo pipefail

STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/herdr-pad"
LOG="$STATE_DIR/ha.log"
mkdir -p "$STATE_DIR"

log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

if [ -z "${HA_URL:-}" ]; then
  log "FAIL $* -> HA_URL is not set (edit ~/.config/herdr-pad.env)"
  exit 1
fi
if [ -z "${HA_TOKEN:-}" ]; then
  log "FAIL $* -> HA_TOKEN is not set (edit ~/.config/herdr-pad.env)"
  exit 1
fi
HA_URL="${HA_URL%/}"

service="${1:?usage: ha.sh <service> <entity_id> [extra-json]}"
entity="${2:-}"
extra="${3:-}"

if [ -n "$entity" ] && [ -n "$extra" ]; then
  data=$(python3 -c 'import json,sys; d=json.loads(sys.argv[2]); d.setdefault("entity_id", sys.argv[1]); print(json.dumps(d))' "$entity" "$extra") || {
    log "FAIL $service -> bad extra JSON: $extra"; exit 2; }
elif [ -n "$entity" ]; then
  data=$(python3 -c 'import json,sys; print(json.dumps({"entity_id": sys.argv[1]}))' "$entity")
elif [ -n "$extra" ]; then
  data="$extra"
else
  data='{}'
fi

resp=$(curl -sS -m 8 -w '\n%{http_code}' -X POST \
  -H "Authorization: Bearer $HA_TOKEN" \
  -H "Content-Type: application/json" \
  -d "$data" \
  "$HA_URL/api/services/$service" 2>&1)
code="${resp##*$'\n'}"
body="${resp%$'\n'*}"

if [ "$code" = "200" ] || [ "$code" = "201" ]; then
  log "OK   $service $entity"
  exit 0
fi
log "FAIL $service $entity -> HTTP ${code:-?}: $(printf '%s' "$body" | tr '\n' ' ' | cut -c1-200)"
exit 1
