#!/usr/bin/env bash
# Prepares Catalyst function bundles from this repo.
# Run from inside your `catalyst init` project directory, with this repo
# checked out alongside (adjust REPO if elsewhere). Idempotent — safe to rerun
# after every code change; ALWAYS rerun before `catalyst deploy` so the
# orchestrator's step copies never go stale.
set -euo pipefail
REPO="${1:-../ksp_crime_intel}"
FUNCS="api ingest_validate build_gold build_graph intelligence scorecard pipeline_orchestrator notify_failure"

for f in $FUNCS; do
  [ -d "functions/$f" ] || { echo "MISSING functions/$f — create it first with 'catalyst functions:add' (see DEPLOYMENT_GUIDE.md §4)"; exit 1; }
  cp "$REPO/functions/$f/main.py" "functions/$f/main_logic.py"   # keep the CLI's template main.py as the handler
  rm -rf "functions/$f/common"; cp -r "$REPO/common" "functions/$f/common"
done

# orchestrator additionally bundles the step modules it calls
mkdir -p functions/pipeline_orchestrator/steps
: > functions/pipeline_orchestrator/steps/__init__.py
for s in ingest_validate build_gold build_graph intelligence scorecard; do
  cp "$REPO/functions/$s/main.py" "functions/pipeline_orchestrator/steps/$s.py"
done
echo "Bundles prepared. Wire each template handler to main_logic.run(app, payload) once (DEPLOYMENT_GUIDE.md §4.2), then: catalyst deploy"
