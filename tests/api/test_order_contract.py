import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.mark.parametrize("source", ["live", "exported"])
def test_order_contract(source):
    if source == "live":
        client = TestClient(app)
        try:
            response = client.get("/api/v1/openapi.json")
            assert response.status_code == 200
            spec = response.json()
        finally:
            client.close()
    else:
        path = Path(__file__).resolve().parents[2] / "openapi.json"
        spec = json.loads(path.read_text(encoding="utf-8"))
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

    for operation in (create, cancel):
        busy = operation["responses"]["503"]
        retry = busy["headers"]["Retry-After"]
        assert retry["required"] and retry["schema"]["const"] == "1"
        content = busy["content"]["application/json"]
        model = spec["components"]["schemas"][content["schema"]["$ref"].split("/")[-1]]
        codes = {"ORDER_CAPACITY_EXCEEDED", "DB_TEMPORARILY_UNAVAILABLE"}
        assert set(model["properties"]["detail"]["enum"]) == codes
        assert {case["value"]["detail"] for case in content["examples"].values()} == codes
    probe = spec["paths"]["/ready"]["get"]
    assert not probe.get("security")
    for status, value in (("200", "ready"), ("503", "not_ready")):
        body = probe["responses"][status]["content"]["application/json"]["schema"]
        model = spec["components"]["schemas"][body["$ref"].split("/")[-1]]
        assert model["properties"]["status"]["const"] == value
    assert "200" in spec["paths"]["/health"]["get"]["responses"]
