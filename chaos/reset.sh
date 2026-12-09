#!/usr/bin/env bash
# Back to healthy: api 1.4.2 with REDIS_URL and no ALLOC_MB, redis at 1, loadgen as shipped.
# "kubectl apply" alone is not enough: it only removes fields that it applied itself, so env
# added by the faults (kubectl set env, patch) would survive. So apply (creates anything
# missing), then replace each Deployment with its manifest. The api rollout history keeps
# the fault revisions; the reset is one more revision.
set -euo pipefail
source "$(dirname "$0")/common.sh"
kadmin apply -f kind/app.yaml
kadmin create --dry-run=client -o json -f kind/app.yaml \
  | python3 -c 'import json, sys
text, dec, pos, items = sys.stdin.read(), json.JSONDecoder(), 0, []
while text[pos:].strip():  # one JSON document per object, back to back
    obj, end = dec.raw_decode(text[pos:].lstrip())
    pos = len(text) - len(text[pos:].lstrip()) + end
    items += obj.get("items", [obj])
json.dump({"apiVersion": "v1", "kind": "List",
           "items": [i for i in items if i["kind"] == "Deployment"]}, sys.stdout)' \
  | kadmin replace -f -
for d in redis api loadgen; do kadmin -n "$NS" rollout status "deployment/$d" --timeout=180s; done
