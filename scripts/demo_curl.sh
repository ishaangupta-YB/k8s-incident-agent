#!/usr/bin/env bash
# Drive the SCOPE §3 demo through the API (PHASES P2 task 7). Needs curl and python3.
#
#   scripts/demo_curl.sh                 # against http://127.0.0.1:8000
#   BASE=http://host:port OPERATOR=bob scripts/demo_curl.sh
#   PAUSE_AT_APPROVAL=1 scripts/demo_curl.sh   # stop at the first approval (kill -9 demo)
#   RUN_ID=run_... scripts/demo_curl.sh  # continue an existing run (after a restart)
#
# Story: inject bad_deploy_oom (a run starts), wait for the rollout_undo approval, edit it to
# restart_deployment, wait for the failed verify and the second approval, approve the undo,
# wait for the outcome. Prints one line per step and exits 0 only if the run resolved.
set -euo pipefail

BASE="${BASE:-http://127.0.0.1:8000}"
OPERATOR="${OPERATOR:-alice}"
TIMEOUT_S="${TIMEOUT_S:-120}"

json() { python3 -c "import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {}, {'d': d}))" "$1"; }
get() { curl -fsS "$BASE$1"; }
post() { curl -fsS -X POST -H 'content-type: application/json' -d "$2" "$BASE$1"; }

state() { get "/api/runs/$RUN_ID" | json "$1"; }

# Wait until the run waits for an approval (prints its id) or ends (prints the outcome).
wait_for_gate() {
  local deadline=$((SECONDS + TIMEOUT_S)) out
  while ((SECONDS < deadline)); do
    out=$(get "/api/runs/$RUN_ID" | json "(d['state']['pending_approval'] or {}).get('approval_id') or ('END:' + d['state']['outcome'] if d['state']['terminal'] else '')")
    if [[ -n "$out" && "$out" != "$1" ]]; then echo "$out"; return 0; fi
    sleep 0.5
  done
  echo "timeout" >&2; return 1
}

get /healthz >/dev/null || { echo "server not reachable at $BASE" >&2; exit 2; }

if [[ -z "${RUN_ID:-}" ]]; then
  RUN_ID=$(post /api/sim/faults "{\"fault\":\"bad_deploy_oom\",\"operator\":\"$OPERATOR\"}" | json "d['run']['run_id']")
  echo "run started: $RUN_ID   (console: $BASE/#/runs/$RUN_ID)"
fi

AP1=$(wait_for_gate "")
[[ "$AP1" == END:* ]] && { echo "run ended early: ${AP1#END:}"; exit 1; }
echo "approval 1: $AP1 proposes $(state "d['state']['pending_approval']['request']['action']")"
if [[ -n "${PAUSE_AT_APPROVAL:-}" ]]; then
  echo "paused at the approval. kill -9 the server, restart it, then: RUN_ID=$RUN_ID $0"
  exit 0
fi

if [[ "$(state "d['state']['pending_approval']['request']['action']['tool']")" == "rollout_undo" \
      && "$(state "len([a for a in d['state']['approvals'] if a['decision']])")" == "0" ]]; then
  post "/api/runs/$RUN_ID/approvals/$AP1" "{\"decision\":\"edit\",\"operator\":\"$OPERATOR\",\"edited_tool\":\"restart_deployment\",\"edited_args\":{\"ns\":\"demo\",\"name\":\"api\"},\"reason\":\"Try the lower-risk restart first.\"}" >/dev/null
  echo "edited approval 1 to restart_deployment"
  AP2=$(wait_for_gate "$AP1")
else
  AP2="$AP1"
fi
[[ "$AP2" == END:* ]] && { echo "outcome: ${AP2#END:}"; [[ "${AP2#END:}" == resolved ]]; exit; }
echo "last verify: $(state "(d['state']['last_verify'] or {}).get('passed')")"
echo "approval 2: $AP2 proposes $(state "d['state']['pending_approval']['request']['action']")"
post "/api/runs/$RUN_ID/approvals/$AP2" "{\"decision\":\"approve\",\"operator\":\"$OPERATOR\"}" >/dev/null
echo "approved"

END=$(wait_for_gate "$AP2")
echo "outcome: ${END#END:}"
[[ "$END" == "END:resolved" ]]
