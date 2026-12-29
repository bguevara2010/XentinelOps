"""Expose only the local demo's Alertmanager webhook on the Kind bridge."""

from http import HTTPStatus

from fastapi import FastAPI, Request, Response
import httpx

from xentinelops_alertmanager import WebhookPayload
from pydantic import ValidationError

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MAX_BODY = 256 * 1024


@app.post("/webhooks/alertmanager")
async def receive_alert(request: Request) -> Response:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            return Response(status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
        body.extend(chunk)
    try:
        payload = WebhookPayload.model_validate_json(body)
    except ValidationError:
        return Response(status_code=HTTPStatus.BAD_REQUEST)

    try:
        async with httpx.AsyncClient(timeout=180, trust_env=False) as client:
            result = await client.post(
                "http://127.0.0.1:18090/webhooks/alertmanager",
                json=payload.model_dump(),
            )
    except httpx.RequestError:
        return Response(status_code=HTTPStatus.BAD_GATEWAY)
    return Response(
        content=result.content, status_code=result.status_code, media_type="application/json",
    )
