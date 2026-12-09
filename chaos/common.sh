# Shared helpers for the chaos scripts (sourced). They act as the cluster admin, never as the
# agent, and then post the alert Alertmanager would send to the agent, if one is running.
#
#   AGENT_URL   agent base URL (default http://127.0.0.1:8000); NO_ALERT=1 skips the post
#   SYMPTOM_S   seconds to let symptoms develop before alerting (default 45)
cd "$(dirname "${BASH_SOURCE[0]}")/.."
source scripts/kind-env.sh
need kubectl curl python3
AGENT_URL="${AGENT_URL:-http://127.0.0.1:8000}"
SYMPTOM_S="${SYMPTOM_S:-45}"
[[ -f "$ADMIN_KUBECONFIG" ]] || { echo "no $ADMIN_KUBECONFIG: run make up first" >&2; exit 2; }

# Wait for symptoms, then post a firing alert for demo/api to /api/incidents. Like
# Alertmanager repeating a group, it posts again while the agent answers "debouncing".
# Args: alertname severity summary
post_alert() {
  local name="$1" severity="$2" summary="$3"
  if [[ -n "${NO_ALERT:-}" ]]; then echo "NO_ALERT set: not alerting"; return 0; fi
  echo "waiting ${SYMPTOM_S}s for symptoms"
  sleep "$SYMPTOM_S"
  kadmin -n "$NS" get pods -l app=api
  if ! curl -fsS -o /dev/null "$AGENT_URL/healthz" 2>/dev/null; then
    echo "agent not reachable at $AGENT_URL: fault injected, no alert posted"
    return 0
  fi
  local fp body out result run_id until_s i
  # python3, not sha256sum: macOS has shasum but no sha256sum
  fp=$(printf '%s|%s|%s' "$name" "$NS" api \
    | python3 -c 'import hashlib, sys; print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()[:16])')
  body=$(python3 -c 'import json,sys
n,sev,summ,fp,ns=sys.argv[1:]
labels={"alertname":n,"namespace":ns,"deployment":"api","severity":sev}
print(json.dumps({"version":"4","status":"firing","receiver":"incident-agent","alerts":[{
 "status":"firing","labels":labels,"fingerprint":fp,
 "annotations":{"summary":summ,"runbook":"https://runbooks.local/k8s/"+n.lower()}}]}))' \
    "$name" "$severity" "$summary" "$fp" "$NS")
  for i in $(seq 1 20); do
    out=$(curl -fsS -X POST -H 'content-type: application/json' -d "$body" "$AGENT_URL/api/incidents")
    result=$(python3 -c 'import json,sys; r=json.load(sys.stdin)["runs"][0]; print("|".join([r["result"], r.get("run_id") or "", r.get("debounce_until") or ""]))' <<<"$out")
    IFS='|' read -r result run_id until_s <<<"$result"
    if [[ "$result" != debouncing ]]; then
      echo "alert $name: $result run $run_id (console: $AGENT_URL/#/runs/$run_id)"
      return 0
    fi
    echo "alert $name: debouncing until $until_s"
    sleep "$(python3 -c 'import sys,datetime as d
u=d.datetime.fromisoformat(sys.argv[1].replace("Z","+00:00"))
print(max(1, min(60, int((u-d.datetime.now(d.timezone.utc)).total_seconds())+1)))' "$until_s")"
  done
  echo "alert $name: still debouncing after 20 posts" >&2
  return 1
}
