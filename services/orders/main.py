import os
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from http_observability import add_http_observability

app = FastAPI()
add_http_observability(app, "orders")
INVENTORY_URL = os.environ.get("INVENTORY_URL", "http://inventory:8000").rstrip("/")
INVENTORY_TIMEOUT = httpx.Timeout(2.0)


class Availability(BaseModel):
    sku: str
    available: bool


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/orders/{sku}", response_model=Availability)
def orders(sku: str) -> Availability:
    try:
        response = httpx.get(
            f"{INVENTORY_URL}/inventory/{quote(sku, safe='')}",
            timeout=INVENTORY_TIMEOUT,
        )
        response.raise_for_status()
        return Availability.model_validate_json(response.content)
    except httpx.TimeoutException as exc:
        raise HTTPException(status_code=504, detail="Inventory request timed out") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Invalid response from inventory") from exc
