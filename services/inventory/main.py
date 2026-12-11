import os
from time import sleep

from fastapi import FastAPI, HTTPException

from http_observability import add_http_observability

app = FastAPI()
add_http_observability(app, "inventory")
STOCKED_SKUS = {"demo-001"}
FAULT_SKU = "demo-500"
FAULT_ENABLED = os.getenv("INVENTORY_FAULT_ENABLED", "false").lower() == "true"
DELAY_SKU = "demo-slow"
DELAY_ENABLED = os.getenv("INVENTORY_DELAY_ENABLED", "false").lower() == "true"
DELAY_SECONDS = 1.0


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/inventory/{sku}")
def inventory(sku: str) -> dict[str, str | bool]:
    if FAULT_ENABLED and sku == FAULT_SKU:
        raise HTTPException(status_code=500, detail="Controlled inventory failure")
    if DELAY_ENABLED and sku == DELAY_SKU:
        sleep(DELAY_SECONDS)
    return {"sku": sku, "available": sku in STOCKED_SKUS}
