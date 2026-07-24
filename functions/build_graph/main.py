"""
Catalyst Entry Point - build_graph

This file contains only the Catalyst handler.
All business logic lives in logic.py.
"""

import zcatalyst_sdk

from logic import run


def handler(job_details, context):
    """
    Job Function entry point.

    Invoked by:
    - Job Scheduling
    - pipeline_orchestrator
    """

    app = zcatalyst_sdk.initialize()

    try:
        payload = job_details.get_all_job_params() or {}

        result = run(app, payload)

        context.close_with_success()

        return result

    except Exception:
        context.close_with_failure()
        raise