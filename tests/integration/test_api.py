"""End-to-end HTTP tests through the real FastAPI app and PostgreSQL."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from ledgerline.api.app import create_app
from ledgerline.config import Settings


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(settings)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
            yield c


async def _post(
    client: httpx.AsyncClient, path: str, body: dict[str, Any] | None = None, key: str | None = None
) -> httpx.Response:
    headers = {"Idempotency-Key": key or str(uuid.uuid4())}
    return await client.post(path, json=body, headers=headers)


async def _account(
    client: httpx.AsyncClient, *, system: bool = False, currency: str = "USD"
) -> str:
    body = {
        "name": "system" if system else "wallet",
        "currency": currency,
        "allow_negative": system,
    }
    response = await _post(client, "/v1/accounts", body)
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _transfer(
    client: httpx.AsyncClient, src: str, dst: str, amount: int, key: str | None = None
) -> httpx.Response:
    body = {
        "source_account_id": src,
        "destination_account_id": dst,
        "amount": amount,
        "currency": "USD",
    }
    return await _post(client, "/v1/transfers", body, key)


async def test_transfer_flow_and_idempotent_replay(client: httpx.AsyncClient) -> None:
    world, alice = await _account(client, system=True), await _account(client)

    first = await _transfer(client, world, alice, 1_500, key="t-1")
    replay = await _transfer(client, world, alice, 1_500, key="t-1")
    conflict = await _transfer(client, world, alice, 1_501, key="t-1")

    assert first.status_code == 201
    assert replay.status_code == 201
    assert replay.headers["Idempotent-Replayed"] == "true"
    assert replay.json() == first.json()
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_key_reused"
    account = (await client.get(f"/v1/accounts/{alice}")).json()
    assert (account["balance"], account["available"]) == (1_500, 1_500)


async def test_insufficient_funds_maps_to_422(client: httpx.AsyncClient) -> None:
    alice, bob = await _account(client), await _account(client)
    response = await _transfer(client, alice, bob, 1)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "insufficient_funds"


@pytest.mark.parametrize("amount", [10.5, "100", 0, -3, True])
async def test_non_integer_or_non_positive_amounts_are_rejected(
    client: httpx.AsyncClient, amount: object
) -> None:
    body = {
        "source_account_id": str(uuid.uuid4()),
        "destination_account_id": str(uuid.uuid4()),
        "amount": amount,
        "currency": "USD",
    }
    response = await _post(client, "/v1/transfers", body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_failed"


async def test_missing_idempotency_key_is_rejected(client: httpx.AsyncClient) -> None:
    response = await client.post("/v1/accounts", json={"name": "x", "currency": "USD"})
    assert response.status_code == 422


async def test_unbalanced_manual_entry_is_rejected(client: httpx.AsyncClient) -> None:
    world, alice = await _account(client, system=True), await _account(client)
    body = {
        "postings": [
            {"account_id": world, "amount": -100, "currency": "USD"},
            {"account_id": alice, "amount": 90, "currency": "USD"},
        ]
    }
    response = await _post(client, "/v1/entries", body)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unbalanced_entry"


async def test_hold_capture_refund_and_reversal_over_http(client: httpx.AsyncClient) -> None:
    world, customer, merchant = (
        await _account(client, system=True),
        await _account(client),
        await _account(client),
    )
    assert (await _transfer(client, world, customer, 10_000)).status_code == 201

    hold = await _post(
        client,
        "/v1/holds",
        {
            "source_account_id": customer,
            "destination_account_id": merchant,
            "amount": 4_000,
            "currency": "USD",
        },
    )
    assert hold.status_code == 201
    hold_id = hold.json()["id"]
    assert (await client.get(f"/v1/accounts/{customer}")).json()["available"] == 6_000

    captured = await _post(client, f"/v1/holds/{hold_id}/capture", {"amount": 2_500})
    assert captured.status_code == 200
    assert captured.json()["status"] == "captured"
    capture_entry = captured.json()["capture_entry_id"]

    refund = await _post(client, f"/v1/entries/{capture_entry}/refunds", {"amount": 500})
    assert refund.status_code == 201
    assert refund.json()["refund_of_entry_id"] == capture_entry

    void_after_capture = await _post(client, f"/v1/holds/{hold_id}/void")
    assert void_after_capture.status_code == 409

    deposit = await _transfer(client, world, merchant, 100)
    reversal = await _post(client, f"/v1/entries/{deposit.json()['id']}/reversal")
    assert reversal.status_code == 201
    assert reversal.json()["kind"] == "reversal"

    customer_account = (await client.get(f"/v1/accounts/{customer}")).json()
    assert (customer_account["balance"], customer_account["held"]) == (8_000, 0)
    report = (await client.get("/v1/reconciliation")).json()
    assert report["ok"] is True
    assert report["currency_totals"] == {"USD": 0}


async def test_point_in_time_balance_endpoint(client: httpx.AsyncClient) -> None:
    world, alice = await _account(client, system=True), await _account(client)
    entry = (await _transfer(client, world, alice, 700)).json()
    await _transfer(client, world, alice, 300)

    response = await client.get(
        f"/v1/accounts/{alice}/balance", params={"as_of": entry["posted_at"]}
    )

    assert response.status_code == 200
    assert response.json()["balance"] == 700


async def test_not_found_and_ops_endpoints(client: httpx.AsyncClient) -> None:
    missing = await client.get(f"/v1/accounts/{uuid.uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "account_not_found"
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).status_code == 200
    metrics = await client.get("/metrics")
    assert "ledgerline_http_requests_total" in metrics.text
    assert "x-request-id" in missing.headers
    schema = (await client.get("/openapi.json")).json()
    assert "/v1/transfers" in schema["paths"]
