from uuid import UUID

from app.services.order_service import order_request_fingerprint


def test_order_request_fingerprint_uses_canonical_product_id_and_quantity():
    product_id = UUID("123E4567E89B12D3A456426614174000")
    expected = "ef036128ed8fec7964b522ae8dce7cec0e79fadc64c6ec02eedfbde16967ebcb"
    assert order_request_fingerprint(product_id, 2) == expected
    assert order_request_fingerprint(product_id, 3) != expected
