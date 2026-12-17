"""Explicit tariff snapshots and decimal estimates for direct model calls."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from typing_extensions import TypedDict

DEFAULT_PRICES = Path(__file__).resolve().parent / "infra/inference-prices.json"
CostStatus = Literal["complete", "incomplete", "not_applicable"]


class Tariff(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    provider: Literal["bedrock"]
    model: str = Field(min_length=1)
    region: str = Field(min_length=1)
    effective_from: date
    source: str = Field(min_length=1)
    input_usd_per_million: Decimal = Field(ge=0, max_digits=18, decimal_places=12)
    output_usd_per_million: Decimal = Field(ge=0, max_digits=18, decimal_places=12)


class CallCost(TypedDict):
    call_id: str
    status: CostStatus
    reason: str | None
    region: str | None
    tariff: dict | None
    input_usd: str | None
    output_usd: str | None


class InferenceCost(TypedDict):
    status: CostStatus
    input_usd: str | None
    output_usd: str | None
    total_usd: str | None
    calls: list[CallCost]


def load_tariffs(path: Path) -> list[Tariff]:
    rates = TypeAdapter(list[Tariff]).validate_json(path.read_text(encoding="utf-8"))
    keys = {(rate.provider, rate.model, rate.region, rate.effective_from) for rate in rates}
    if len(keys) != len(rates):
        raise ValueError("Inference tariff entries must have unique provider, model, region and effective date.")
    return rates


def select_tariff(
    rates: list[Tariff], provider: str, model: str, region: str | None, day: date,
) -> Tariff | None:
    return max(
        (rate for rate in rates if (rate.provider, rate.model, rate.region) == (provider, model, region)
         and rate.effective_from <= day),
        key=lambda rate: rate.effective_from, default=None,
    )


def usd(amount: Decimal | None) -> str | None:
    if amount is None:
        return None
    return format(amount.normalize(), "f")


def estimate(calls: list[CallCost]) -> InferenceCost:
    billable = [call for call in calls if call["status"] != "not_applicable"]

    def total_for(field: Literal["input_usd", "output_usd"]) -> Decimal | None:
        amounts = [call[field] for call in billable]
        if not amounts or None in amounts:
            return None
        return sum((Decimal(amount) for amount in amounts if amount is not None), Decimal(0))

    input_cost = total_for("input_usd")
    output_cost = total_for("output_usd")
    total = input_cost + output_cost if input_cost is not None and output_cost is not None else None
    return {
        "status": "not_applicable" if not billable else "incomplete" if total is None else "complete",
        "input_usd": usd(input_cost),
        "output_usd": usd(output_cost),
        "total_usd": usd(total),
        "calls": calls,
    }


def estimate_call(
    call_id: str, provider: str, model: str, region: str | None, snapshot: str | None,
    input_tokens: int | None, output_tokens: int | None,
) -> CallCost:
    result: CallCost = {
        "call_id": call_id, "region": region, "status": "incomplete",
        "reason": "missing_tariff", "tariff": None, "input_usd": None, "output_usd": None,
    }
    if provider in {"ollama", "mock"}:
        return {**result, "status": "not_applicable",
                "reason": "local_inference" if provider == "ollama" else "simulated"}
    if snapshot is None:
        return result
    rate = Tariff.model_validate_json(snapshot)
    if (rate.provider, rate.model, rate.region) != (provider, model, region):
        return result
    input_cost = rate.input_usd_per_million * input_tokens / 1_000_000 if input_tokens is not None else None
    output_cost = rate.output_usd_per_million * output_tokens / 1_000_000 if output_tokens is not None else None
    complete = input_cost is not None and output_cost is not None
    return {
        **result, "status": "complete" if complete else "incomplete",
        "reason": None if complete else "missing_tokens", "tariff": rate.model_dump(mode="json"),
        "input_usd": usd(input_cost), "output_usd": usd(output_cost),
    }
