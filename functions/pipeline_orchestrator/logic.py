"""FUNCTION 7 — pipeline_orchestrator
Catalyst component: Job Function (Python), the target of the nightly
Job Scheduling cron (01:00 IST).

Why this exists: the Circuits component is unavailable on the EU / AU / IN /
CA data centers, so on those DCs the five-step pipeline cannot be a Circuit.
This function IS the circuit: it runs the steps in dependency order, stops on
the first failure, and logs one PipelineRun row per step — giving the same
per-step observability a Circuit dashboard would.

Import strategy: each Catalyst function deploys as an independent bundle, so
at deploy time the five step modules are copied into this function's bundle
as steps/<name>.py (see DEPLOYMENT_GUIDE.md §4.2). In the repo/local-test
layout they live under functions/<name>/main.py instead. _load_step tries the
bundle layout first, then falls back to the repo layout, so the same file
works deployed and under tests/test_pipeline_local.py unchanged.
"""
from __future__ import annotations

import importlib
import os
import sys
import time

from common.db import insert_rows

STEPS: list[str] = [
    "ingest_validate",   # bronze -> silver (skips gracefully if no new objects)
    "build_gold",        # gold marts
    "build_graph",       # person edges + communities
    "intelligence",      # hotspots, trend alerts, serial gaps
    "scorecard",         # ground-truth validation
]


def _load_step(name: str):
    """Bundle layout (steps.<name>) first, repo layout (functions.<name>.main)
    as fallback for local testing."""
    try:
        return importlib.import_module(f"steps.{name}")
    except ModuleNotFoundError:
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        return importlib.import_module(f"functions.{name}.main")


def run(app, payload: dict) -> dict:
    """Execute the pipeline. payload may carry:
       objects   - list of Stratus object keys for the ingest step
       batch_id  - lineage tag (default: 'nightly')
       as_of     - ISO date for the intelligence step's evaluation window
       skip      - list of step names to skip (e.g. ["ingest_validate"] when
                   Signals already ingested everything in real time)
    """
    batch_id = payload.get("batch_id", "nightly")
    skip = set(payload.get("skip", []))
    results: dict = {}

    for name in STEPS:
        if name in skip:
            results[name] = {"status": "skipped"}
            continue
        step_payload = dict(payload)
        step_payload.setdefault("batch_id", batch_id)
        t0 = time.time()
        try:
            results[name] = _load_step(name).run(app, step_payload)
            status = "OK"
        except Exception as exc:  # stop-on-failure: later steps depend on this one
            results[name] = {"status": "failed", "error": str(exc)[:500]}
            status = "FAILED"
        insert_rows(app, "PipelineRun", [{
            "StepName": f"orchestrator.{name}", "RowsIn": 0, "RowsOut": 0,
            "Status": f"{status} ({time.time() - t0:.1f}s)"}])
        if status == "FAILED":
            results["pipeline"] = "aborted"
            return results

    results["pipeline"] = "completed"
    return results
