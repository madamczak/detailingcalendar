import azure.functions as func

from api.routes import handle_request

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)


@app.route(route="{*path}", methods=["GET", "POST", "PUT", "DELETE"])
def api(req: func.HttpRequest) -> func.HttpResponse:
    return handle_request(req)
