import traceback
import zcatalyst_sdk
from logic import cleanup_duplicates

def handler(job_details, context):
    app = zcatalyst_sdk.initialize()

    try:
        payload = job_details.get_all_job_params() or {}

        result = cleanup_duplicates(app, payload)

        context.close_with_success()
        return result

    except Exception as e:
        print(traceback.format_exc())
        context.close_with_failure(str(e))
        raise