#!/usr/bin/env bash
# Fault: a good patch release (1.4.3), then a "config cleanup" that drops REDIS_URL. The new
# pods exit 1 at start and crash loop (sim fault bad_config). Two revisions, so the bad one is
# not the image change.
set -euo pipefail
source "$(dirname "$0")/common.sh"
kadmin -n "$NS" annotate deployment api --overwrite kubernetes.io/change-cause="image 1.4.3 (patch release)"
kadmin -n "$NS" set image deployment/api api="$DEMO_IMAGE:1.4.3"
kadmin -n "$NS" rollout status deployment/api --timeout=120s
kadmin -n "$NS" annotate deployment api --overwrite kubernetes.io/change-cause="config cleanup: drop unused env"
kadmin -n "$NS" set env deployment/api REDIS_URL-
post_alert KubePodCrashLooping critical "Pods of deployment demo/api are crash looping after a config change"
