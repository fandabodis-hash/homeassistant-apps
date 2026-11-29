#!/usr/bin/env bash
# F173 R2: READ ONLY preflight for exact FANDA 00019 before a separately approved canary rollout.
# Execute only in Home Assistant 00019 Terminal & SSH add-on with Supervisor access.
# Never updates add-ons, actuates a switch, edits a database or clears a fault latch.
set -Eeuo pipefail
umask 077
export LC_ALL=C
EXPECTED_UUID='648d4229-7c17-400f-bbed-ffe5ab04b844'
EXPECTED_SITE='980e5e5e-76b4-4cac-9b6c-1f31fa5fd6e1'
EXPECTED_SERIAL='F800711-TNG-00019'
for bin in curl jq date grep sha256sum; do
  command -v "$bin" >/dev/null || { echo "F173_R2_STOP|UTILITY_MISSING=$bin"; exit 3; }
done
[[ -n "${SUPERVISOR_TOKEN:-}" ]] || { echo 'F173_R2_STOP|RUN_INSIDE_HA_TERMINAL_WITH_SUPERVISOR_TOKEN'; exit 3; }
CONFIG_ROOT='/addon_configs'
[[ -d "$CONFIG_ROOT" ]] || CONFIG_ROOT='/app_configs'
[[ -d "$CONFIG_ROOT" ]] || { echo 'F173_R2_STOP|ADDON_CONFIGS_NOT_MOUNTED'; exit 3; }
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
REPORT="/share/F173_R2_00019_PREFLIGHT_${STAMP}.txt"
if [[ -d /share && -w /share ]]; then
  exec > >(tee "$REPORT") 2>&1
else
  REPORT='stdout_only'
fi
echo 'F173_R2|MODE|READ_ONLY_NO_ACTIONS'
echo "F173_R2|REPORT|$REPORT"
get(){
  local route="$1" data
  data="$(curl --silent --show-error --fail --connect-timeout 7 --max-time 30 -H "Authorization: Bearer $SUPERVISOR_TOKEN" -H 'Accept: application/json' "http://supervisor$route")" || return 15
  jq -e '.result=="ok"' <<<"$data" >/dev/null || return 16
  printf '%s' "$data"
}
fail(){ echo "F173_R2_STOP|$1"; exit 4; }
addons="$(get /addons)" || fail 'SUPERVISOR_UNAVAILABLE'
count="$(jq -r '[.data.addons[]? | select(.name=="TNG IQ FANDA Agent" and (.slug|endswith("_tng_iq_fanda_agent")))] | length' <<<"$addons")"
[[ "$count" == "1" ]] || fail "EXPECTED_SINGLE_AGENT_FOUND_$count"
slug="$(jq -r '[.data.addons[]? | select(.name=="TNG IQ FANDA Agent" and (.slug|endswith("_tng_iq_fanda_agent")))][0].slug' <<<"$addons")"
[[ "$slug" =~ ^[0-9a-f]{8}_tng_iq_fanda_agent$ ]] || fail 'UNEXPECTED_ADDON_SLUG'
info="$(get "/addons/$slug/info")" || fail 'AGENT_INFO_UNAVAILABLE'
state="$(jq -r '.data.state // "unknown"' <<<"$info")"
version="$(jq -r '.data.version // "unknown"' <<<"$info")"
latest="$(jq -r '.data.version_latest // "unknown"' <<<"$info")"
auto="$(jq -r '.data.auto_update // "unknown"' <<<"$info")"
boot="$(jq -r '.data.boot // "unknown"' <<<"$info")"
repository="$(jq -r '.data.repository // "unknown"' <<<"$info")"
echo "F173_R2|AGENT|slug=$slug version=$version latest=$latest state=$state auto_update=$auto boot=$boot repo=$repository"
conf="$CONFIG_ROOT/$slug"
[[ -d "$conf" && ! -L "$conf" && -f "$conf/device.json" && ! -L "$conf/device.json" ]] || fail 'AGENT_DEVICE_CONFIG_NOT_VISIBLE_OR_UNSAFE'
id="$conf/device.json"
uuid="$(jq -r '.device_uuid // ""' "$id")" || fail 'DEVICE_JSON_INVALID'
site="$(jq -r '.site_id // ""' "$id")" || fail 'DEVICE_JSON_INVALID'
serial="$(jq -r '.serial_number // .device_serial_number // ""' "$id")" || fail 'DEVICE_JSON_INVALID'
has_token="$(jq -r 'if ((.device_token // "")|type)=="string" and ((.device_token // "")|length)>0 then "yes" else "no" end' "$id")" || fail 'DEVICE_JSON_INVALID'
[[ "$uuid" == "$EXPECTED_UUID" && "$serial" == "$EXPECTED_SERIAL" && "$site" == "$EXPECTED_SITE" && "$has_token" == 'yes' ]] || fail 'FANDA_00019_IDENTITY_MISMATCH'
echo 'F173_R2|IDENTITY|PASS_UUID_SITE_SERIAL_TOKEN_PRESENT_NO_SECRETS_PRINTED'
journal="$conf/f171-midea-00019-thermostat.json"
if [[ -f "$journal" && ! -L "$journal" ]]; then
  jq -r '"F173_R2|THERMOSTAT|phase="+(.phase//"missing")+" status="+(.status//"missing")+" reason="+(.reason//"missing")+" locked="+((.locked//false)|tostring)+" owns_relay="+((.owns_relay//false)|tostring)+" revision="+((.revision//"missing")|tostring)' "$journal" || fail 'THERMOSTAT_JOURNAL_INVALID'
  echo "F173_R2|JOURNAL_SHA256|$(sha256sum "$journal" | awk '{print $1}')"
else
  echo 'F173_R2|THERMOSTAT|NO_READABLE_JOURNAL'
fi
[[ "$state" == 'started' ]] || fail 'AGENT_NOT_STARTED'
[[ "$version" == '0.1.184' ]] || fail 'AGENT_VERSION_DRIFT_REVIEW_BEFORE_INSTALL'
[[ "$auto" == 'false' ]] || fail 'AGENT_AUTO_UPDATE_MUST_BE_DISABLED_BEFORE_SCOPED_RELEASE'
echo 'F173_R2_RESULT=PASS_READ_ONLY_00019_184_SCOPED_PREFLIGHT'
echo 'F173_R2_NEXT=REVIEW_BACKUP_AND_BACKEND_VERSION_GATE_BEFORE_MANUAL_CANARY'
