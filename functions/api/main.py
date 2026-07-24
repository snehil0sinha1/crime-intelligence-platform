import zcatalyst_sdk
from flask import jsonify, make_response
from logic import handle


def handler(request):
    app = zcatalyst_sdk.initialize()

    auth = app.authentication()
    current_user = auth.get_current_user()

    user = {
        "user_id": current_user["user_id"],
        "email": current_user["email_id"],
        "role_name": current_user["role_details"]["role_name"]
    }
    

    result = handle(
        app,
        request.path,
        request.args.to_dict(),
        user,
    )

    status = result.pop("status", 200)
    return make_response(jsonify(result), status)