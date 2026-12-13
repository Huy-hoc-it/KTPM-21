# Kiểm thử đặt hàng, hủy đơn và điều chỉnh kho

Ngày 13/12/2026, Windows, Python 3.13.0, FastAPI 0.168.0, SQLAlchemy 2.1.10, PostgreSQL 16.15 và một worker Uvicorn.

Đã chạy 65 test, gồm 52 test service và schema, 13 test tích hợp qua HTTP. Cả 65 đều qua. Kết quả này dùng để đối soát FR-01 đến FR-03 trên máy cục bộ. Nhóm sẽ đo hiệu năng A/B/C riêng trên Kaggle.

Khi ghép thử với `phase2-person-3` tại `61dd415` trong thư mục tạm, cả 68 test đều qua, gồm thêm 3 test FR-05. Riêng bộ test đơn hàng và kho đặt thời gian chờ khóa 6 giây để kiểm tra ca hết giờ bán khi giữ khóa 2 giây. Cấu hình chạy ứng dụng của nhóm vẫn giữ nguyên.

## Chạy lại

Mở Docker Desktop và chạy các lệnh PowerShell từ thư mục gốc của repo.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest httpx
$env:KTPM_TEST_POSTGRES = "1"
.\.venv\Scripts\python.exe -m pytest -q tests/services tests/integration/test_order_stock.py
```

[Test tích hợp](../tests/integration/test_order_stock.py) tự tạo container `postgres:16-alpine`, tạo dữ liệu mẫu, chạy Uvicorn trên localhost và đăng nhập qua API. Mỗi ca dùng một sản phẩm riêng. Khi kết thúc, bộ test dừng server và dọn container. Nếu bỏ biến `KTPM_TEST_POSTGRES`, pytest sẽ bỏ qua phần tích hợp.

## Kết quả đối soát

| Ca | Thao tác | Phản hồi HTTP | Dữ liệu PostgreSQL |
| --- | --- | --- | --- |
| QA-01 | Kho 50, gửi 200 lượt mua mỗi lượt 1 món, 8 client đồng thời | 50 lần 201 và 150 lần 400 hết hàng | 50 mã đơn khác nhau khớp với HTTP, mỗi đơn 1 món, kho 0 |
| QA-02 | Kho 10, mua 2, ép lỗi khi thêm đơn | 500 | Kho vẫn 10, không có đơn. Gỡ lỗi và thử lại được 1 đơn, kho 8 |
| QA-02 | Kho 8, hủy đơn 2 món, ép lỗi khi hoàn kho | 500 | Đơn vẫn PENDING, kho 8. Gỡ lỗi và hủy lại được CANCELLED, kho 10 |
| QA-04 | Kho 10, admin nhập 5 trong lúc khách mua 2 | Nhập kho 200, đặt đơn 201 | 1 đơn 2 món, kho 13. Đối soát được 13 + 2 = 10 + 5 |
| Hủy đồng thời | Hai yêu cầu hủy cùng đơn 2 món, sau đó hủy lại | Cả ba lần đều 200 | 1 đơn CANCELLED, kho từ 8 về 10 đúng một lần |

QA-02 dùng ràng buộc `CHECK` tạm trong PostgreSQL để gây lỗi tại bước ghi thứ hai. QA-04 giữ khóa dòng sản phẩm, đợi cả hai yêu cầu cùng chờ khóa rồi mới thả. Các ca này kiểm tra trực tiếp bảng `orders` và `products` sau khi API trả kết quả.

Các ca còn lại kiểm tra quyền truy cập, giới hạn số lượng, giá tại thời điểm trừ kho, thời gian mở bán UTC và PATCH. Nếu hết giờ bán trong lúc chờ khóa, yêu cầu trả 400 và kho giữ nguyên. Nếu admin đổi giá trong lúc khách chờ, đơn dùng giá mới từ `UPDATE ... RETURNING`.

## Ghép phần chống trùng của Người 2

- [OrderService](../app/services/order_service.py) cung cấp `create_order(user_id, product_id, quantity, *, idempotency_key=None)`. Nhánh này chưa nhận header chống trùng qua HTTP. Service từ chối khóa khác `None` cho tới khi ghép FR-04.
- Thêm repository khóa vào [UnitOfWork](../app/domain/unit_of_work.py) và khởi tạo bằng cùng `db` trong [unit_of_work()](../app/infrastructure/unit_of_work.py). Các repository chỉ đọc, cập nhật hoặc `flush()`. Khi ra khỏi khối `with`, SQLAlchemy commit nếu thành công và rollback nếu gặp lỗi.
- Trong `create_order`, nhận khóa trước khi gọi `reserve_stock`. Khi tạo đơn mới, lưu phản hồi gốc sau `work.order_repo.create(order)` và trước khi ra khỏi khối `with`. Nếu khóa đã có kết quả hợp lệ thì trả lại kết quả đó ngay, tránh trừ kho lần hai.
- Sau khi ghép FR-04, chạy lại QA-01 đến QA-04 theo [đặc tả Pha 2](../PHA2_SPEC.md) và lưu SHA của bản B.
