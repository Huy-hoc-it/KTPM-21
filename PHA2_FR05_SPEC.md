# Đặc tả FR-05 cho Người 3

Đặc tả này cụ thể hóa phần kết nối, giới hạn tải và readiness trong [Pha 2](PHA2_SPEC.md). Chuỗi tích hợp là A (`f75cb37`), B (transaction và chống trùng), rồi C (B cộng FR-05). Khi B chưa có nhánh, kiểm thử FR-05 trên mã nghiệp vụ hiện tại và chạy lại trên C sau khi ghép.

## 1. Trả kết nối và giới hạn thời gian chờ

- Kết thúc session đọc hồ sơ xác thực trong cùng lời gọi xác thực, trước khi nghiệp vụ mở transaction. Quyền truy cập tiếp tục dựa trên hồ sơ hiện tại trong DB.
- Đóng session nghiệp vụ sau khi xử lý và dựng phản hồi, trước khi gửi phản hồi HTTP. Lỗi phải trả kết nối về pool. Khi ghép B, Unit of Work sở hữu commit và rollback của thao tác ghi.
- Cấu hình mặc định cho mỗi worker gồm pool 10 kết nối thường và 20 kết nối bổ sung, `DB_POOL_TIMEOUT_SECONDS=1`, `DB_CONNECT_TIMEOUT_SECONDS=2`, `DB_LOCK_TIMEOUT_MS=1000` và `DB_STATEMENT_TIMEOUT_MS=3000`. PostgreSQL áp dụng giới hạn khóa và câu lệnh trên các kết nối của ứng dụng.
- Nghiệm thu bằng đặt đơn, đọc, hủy đơn và ôm khóa một dòng sản phẩm bằng session thử nghiệm. API phải thoát khi hết thời gian chờ và xử lý được yêu cầu mới sau khi bỏ khóa.

## 2. Giới hạn đồng thời và phản hồi quá tải

- Chia sẻ `ORDER_MAX_IN_FLIGHT=16` suất mỗi tiến trình giữa `POST /api/v1/orders` và `POST /api/v1/orders/{order_id}/cancel`. Thử lấy suất ngay khi route đã khớp, trước bước xác thực có truy vấn DB. Khi hết suất, trả ngay `503`, `Retry-After: 1` và `{"detail":"ORDER_CAPACITY_EXCEEDED"}`.
- Giữ suất đến khi ứng dụng hoàn tất xử lý và trả tài nguyên DB, kể cả khi nghiệp vụ hoặc xác thực báo lỗi. GET đơn hàng và GET sản phẩm đi theo luồng đọc thông thường.
- Nghiệm thu bằng cách đặt giới hạn thử nghiệm thấp và giữ một lượt ghi chờ khóa. Đặt và hủy phải cùng dùng giới hạn, yêu cầu bị từ chối không thay đổi đơn hoặc kho, API đọc vẫn trả kết quả, và suất được dùng lại sau thành công hoặc lỗi.

## 3. Lỗi hạ tầng và readiness

- Cạn pool, mất kết nối và các lỗi PostgreSQL tạm thời đã nhận diện như chờ khóa hoặc câu lệnh quá hạn trả `503`, `Retry-After: 1` và `{"detail":"DB_TEMPORARILY_UNAVAILABLE"}`. Lỗi nghiệp vụ giữ mã hiện tại. Lỗi DB ngoài nhóm tạm thời đi qua xử lý lỗi server.
- `GET /ready` dùng truy vấn DB ngắn. DB truy cập được trả `200 {"status":"ready"}`. Khi DB không sẵn sàng, trả `503 {"status":"not_ready"}`. `GET /health` giữ contract Pha 1.
- Nghiệm thu bằng cách dừng và khởi động PostgreSQL thử nghiệm trong khi backend vẫn chạy. Kiểm tra readiness, mã lỗi của API có truy cập DB và một lượt đặt hàng sau phục hồi.

## 4. Dữ liệu bàn giao cho benchmark

- Ghi log có cấu trúc cho từng lần từ chối vì hết suất, cạn pool và lỗi DB. Ghi thời gian lấy kết nối (gồm thời gian chờ, kết nối hoặc kiểm tra lại kết nối) và thời gian từ lúc lấy được đến lúc trả về pool. Tên trường và cách bật log được ghi trong README.
- Kiểm tra nghẽn trên A bằng log và `pg_stat_activity`. Kiểm tra QA-06 với luồng mua và lượt thăm dò đọc, QA-07 với khởi động lại DB. Bàn giao cấu hình một worker, tệp cấu hình và bộ test có thể chạy lại. Phép đo chính thức A/B/C dùng cùng Kaggle CPU và do Người 4 tổng hợp sau khi có B.

## 5. Kết quả kiểm tra cục bộ

Mỗi dòng là một lượt 1.000 yêu cầu mua cùng một sản phẩm, kho đầu 10.000, một worker, PostgreSQL 16 trong Docker và timeout đọc đơn hàng phía client 6 giây. Thăm dò API đọc song song và kiểm tra lại trong 5 giây sau tải. Bản A + FR-05 dùng giới hạn 16 suất. Số liệu dưới đây phục vụ kiểm tra chức năng và chẩn đoán. Tiêu chí hiệu năng của Pha 2 được đánh giá bằng các lượt lặp trên Kaggle CPU.

| Phiên bản | Client | HTTP 201 | HTTP 503 do hết suất | Timeout mua | Thăm dò đọc thành công | Đơn trong DB / kho cuối |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A `f75cb37` | 100 | 0 | 0 | 1.000 | 1/61 | 30 / 9.970 tại thời điểm kiểm tra |
| A + FR-05 | 10 | 1.000 | 0 | 0 | 21/21 | 1.000 / 9.000 |
| A + FR-05 | 100 | 870 | 130 | 0 | 8/8 | 870 / 9.130 |
| A + FR-05 | 200 | 811 | 189 | 0 | 7/7 | 811 / 9.189 |

Ở A, quan sát được 30 kết nối cùng ở trạng thái `idle in transaction`, log báo cạn pool và lượt đọc sau tải vẫn thất bại trong cửa sổ 5 giây. Ở A + FR-05, log ghi nhận 0 lần cạn pool trong ba lượt thử. Kết quả tại 100 và 200 client thể hiện đánh đổi giữa số đơn được chấp nhận và khả năng phục vụ API đọc. Khi ghép B, chạy lại [test tích hợp FR-05](tests/integration/test_fr05.py) và ma trận Kaggle theo đặc tả chung.
