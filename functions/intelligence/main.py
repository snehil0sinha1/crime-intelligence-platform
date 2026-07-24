"""
Catalyst Entry Point - intelligence
"""

import traceback
import zcatalyst_sdk

from logic import run


def handler(job_details, context):

    app = zcatalyst_sdk.initialize()

    try:
        payload = job_details.get_all_job_params() or {}

        result = run(app, payload)

        context.close_with_success()

        return result

    except Exception as e:
        print("\n" + "=" * 80)
        print("INTELLIGENCE FUNCTION FAILED")
        traceback.print_exc()
        print("=" * 80 + "\n")

        context.close_with_failure(str(e))
        raise

