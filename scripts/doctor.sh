#!/usr/bin/env bash
# make doctor: check this machine before make sim / make up (docs/LOCAL_SETUP.md).
# Read-only. Prints tool versions, Docker resources and which credential variables are SET
# in the current shell. It prints variable names only, never values, and never reads .env.
# Exits 1 if a required tool is missing; warnings do not fail.
set -uo pipefail
cd "$(dirname "$0")/.."

fail=0
ok() { printf '  ok    %s\n' "$*"; }
warn() { printf '  warn  %s\n' "$*"; }
bad() { printf '  FAIL  %s\n' "$*"; fail=1; }
first_line() { "$@" 2>/dev/null | head -n 1 | cut -c1-70; }

# version_ge 0.31.0 0.30.2 -> true. Numeric fields only; extra text is ignored.
version_ge() {
  python3 - "$1" "$2" <<'PY'
import re, sys
def v(s): return [int(x) for x in re.findall(r"\d+", s)[:3]] + [0, 0, 0]
sys.exit(0 if v(sys.argv[1])[:3] >= v(sys.argv[2])[:3] else 1)
PY
}

tool() {  # tool <name> <required:1|0> <min version or -> <version command...>
  local name="$1" required="$2" min="$3"; shift 3
  if ! command -v "$name" >/dev/null 2>&1; then
    if [[ "$required" == 1 ]]; then bad "$name not found"; else warn "$name not found (optional)"; fi
    return
  fi
  local ver
  ver=$(first_line "$@")
  if [[ "$min" != - ]] && ! version_ge "$ver" "$min"; then
    bad "$name $ver is older than $min"
  else
    ok "$name: $ver"
  fi
}

echo "host:"
ok "$(uname -s) $(uname -m)"

echo "tools (sim tier):"
if ! command -v python3 >/dev/null 2>&1; then
  bad "python3 not found (the scripts use it; uv installs Python 3.12 for the app itself)"
elif ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
  bad "python3 $(python3 --version 2>&1) is older than 3.9 (the scripts need 3.9+)"
else
  ok "python3: $(python3 --version 2>&1) (scripts only; the app uses uv's Python 3.12)"
fi
tool uv 1 0.5 uv --version
tool node 1 22.12 node --version
tool npm 1 - npm --version
tool make 1 - make --version
tool curl 1 - curl --version
tool git 1 - git --version

echo "tools (kind tier):"
tool docker 1 - docker --version
tool kind 1 0.31.0 kind version
tool kubectl 1 1.34 kubectl version --client
if command -v docker >/dev/null 2>&1; then
  if docker info >/dev/null 2>&1; then
    mem=$(docker info -f '{{.MemTotal}}' 2>/dev/null || echo 0)
    gib=$(python3 -c "print(round(int('${mem:-0}') / 2**30, 1))" 2>/dev/null || echo 0)
    if python3 -c "import sys; sys.exit(0 if float('$gib') >= 6 else 1)" 2>/dev/null; then
      ok "Docker daemon up: $(docker info -f '{{.NCPU}}' 2>/dev/null) CPUs, ${gib} GiB memory"
    else
      warn "Docker has ${gib} GiB memory; give it at least 6 GiB (8 GiB is comfortable)"
    fi
  else
    bad "Docker daemon is not running (start Docker Desktop)"
  fi
fi

echo "credentials in this shell (names only; values are never printed):"
is_set() { [[ -n "${!1:-}" ]]; }
for v in REPLAY LLM_MODE INCEPTION_API_KEY AWS_PROFILE AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY \
         AWS_SESSION_TOKEN AWS_REGION BACKEND; do
  if is_set "$v"; then printf '  set   %s\n' "$v"; else printf '  -     %s\n' "$v"; fi
done
if is_set REPLAY; then
  ok "REPLAY is set: no keys needed (make sim replays the recorded run)"
elif is_set INCEPTION_API_KEY || is_set AWS_PROFILE || is_set AWS_ACCESS_KEY_ID; then
  ok "at least one model provider is configured"
  if (is_set AWS_PROFILE || is_set AWS_ACCESS_KEY_ID) && ! is_set AWS_REGION; then
    warn "AWS credentials without AWS_REGION: set AWS_REGION (for example us-east-1)"
  fi
else
  warn "no provider keys in this shell: use REPLAY=1, or run: set -a; source .env; set +a"
fi
[[ -f .env ]] && ok ".env exists (not read)" || warn ".env missing: cp .env.example .env"

echo "project:"
[[ -d .venv ]] && ok ".venv exists" || warn ".venv missing: run uv sync"
[[ -d web/node_modules ]] && ok "web/node_modules exists" || warn "web/node_modules missing: make sim installs it"
if command -v kind >/dev/null 2>&1 && kind get clusters 2>/dev/null | grep -qx "${KIND_CLUSTER:-incident-agent}"; then
  ok "kind cluster ${KIND_CLUSTER:-incident-agent} exists"
else
  printf '  -     no kind cluster yet (make up creates it)\n'
fi
if python3 -c "import socket, sys; s = socket.socket(); sys.exit(s.connect_ex(('127.0.0.1', ${PORT:-8000})) != 0)" 2>/dev/null; then
  warn "port ${PORT:-8000} is in use (an agent already running? PORT=8001 make sim)"
else
  ok "port ${PORT:-8000} is free"
fi

if ((fail)); then echo "doctor: fix the FAIL lines above"; exit 1; fi
echo "doctor: ready"
