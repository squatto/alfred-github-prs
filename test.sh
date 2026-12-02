#!/bin/bash
# Run the script filter the way Alfred does: minimal PATH, Apple's python3, config via env vars.
# Usage: bash test.sh "<query>" [VAR=value ...]   e.g. bash test.sh 87 gh_owners=my-org gh_repos="api web"
ROOT="$(cd "$(dirname "$0")" && pwd)"
q="$1"; shift
start=$(python3 -c 'import time; print(time.time())')
env -i PATH=/usr/bin:/bin HOME="$HOME" alfred_workflow_cache="$ROOT/.testcache" \
  gh_include_personal=1 gh_max_results=9 gh_recent_state=all "$@" \
  /usr/bin/python3 "$ROOT/src/ghpr.py" filter "$q" > "$ROOT/.test.out" 2> "$ROOT/.test.err"
code=$?
python3 - "$ROOT/.test.out" "$start" <<'PY'
import json, sys, time
raw = open(sys.argv[1]).read()
elapsed = time.time() - float(sys.argv[2])
try:
    d = json.loads(raw)
except ValueError:
    print("INVALID JSON (%.1fs): %s" % (elapsed, raw[:300])); sys.exit()
print("%.1fs | rerun: %s | items: %d" % (elapsed, d.get("rerun"), len(d["items"])))
for i in d["items"]:
    print(" -", i["title"][:68], "|", i.get("subtitle", ""))
PY
if [ -s "$ROOT/.test.err" ]; then echo "STDERR:"; tail -3 "$ROOT/.test.err"; fi
exit $code
