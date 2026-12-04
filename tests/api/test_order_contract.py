import json
from pathlib import Path

import pytest

from app.main import app


@pytest.mark.parametrize("source", ["live", "exported"])
def test_order_contract(source):
    spec = (
        app.openapi()
        if source == "live"
        else json.loads((Path(__file__).resolve().parents[2] / "openapi.json").read_text(encoding="utf-8"))
    )
    create = spec["paths"]["/api/v1/orders"]["post"]
    key = next(item for item in create["parameters"] if item["name"] == "Idempotency-Key")
    assert key["in"] == "header" and not key["required"]
    assert {"201", "400", "401", "409", "422"} <= create["responses"].keys()
    conflict = create["responses"]["409"]["content"]["application/json"]
    assert conflict["example"] == {"detail": "IDEMPOTENCY_KEY_REUSED"}
    quantity = spec["components"]["schemas"]["OrderCreateRequest"]["properties"]["quantity"]
    assert quantity["maximum"] == 20
    cancel = spec["paths"]["/api/v1/orders/{order_id}/cancel"]["post"]
    assert {"200", "400", "401", "403", "404", "422"} <= cancel["responses"].keys()
    assert "CANCELLED" in cancel["responses"]["200"]["description"]
