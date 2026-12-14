"""Check the same HTTP demo that the team can run from the command line."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_lost_response_demo_recovers_the_committed_order(tmp_path):
    if not os.environ.get("TEST_DATABASE_URL"):
        pytest.skip("Set TEST_DATABASE_URL to run the PostgreSQL demo")
    report = tmp_path / "qa03.json"
    subprocess.run(
        [sys.executable, "-m", "scripts.demo_qa03", "--report", str(report)],
        cwd=Path(__file__).resolve().parents[2],
        timeout=60,
        check=True,
    )
    result = json.loads(report.read_text(encoding="utf-8"))
    committed = result["after_loss"]
    assert committed["stock"] == 8
    assert committed["orders"] == committed["keys"] == 1
    assert committed["active_quantity"] == 2
    assert committed["stock_error"] == 0
    assert result["retry"]["status_code"] == 201
    assert result["retry"]["order_id"] == committed["order_id"]
    assert result["retry"]["responses_201"] == 20
    assert result["retry"]["unique_orders"] == 1
    assert result["changed_payload"] == 409
    assert result["invalid_key"] == 422
    assert result["after_retry"] == committed
    assert result["cancel_statuses"] == [200, 200, 200]
    assert result["replay_status"] == "PENDING"
    assert result["current_status"] == "CANCELLED"
    assert result["after_cancel"] == {
        **committed,
        "status": "CANCELLED",
        "stock": 10,
        "active_quantity": 0,
    }
