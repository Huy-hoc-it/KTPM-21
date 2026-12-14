# Hệ thống đặt hàng Flash Sale

Pha 2 bổ sung giao dịch đặt và hủy đơn, chống tạo đơn trùng khi gửi lại, giới hạn số yêu cầu ghi đồng thời và kiểm tra kết nối PostgreSQL. Xem [cách đặt đơn](#đặt-đơn-và-gửi-lại-yêu-cầu), [demo gửi lại](#demo-qa-03-khi-mất-phản-hồi), [cách xử lý lỗi 503](#thử-lại-khi-đặt-hoặc-hủy-đơn-gặp-lỗi-503), [cấu hình chạy](#cấu-hình-giới-hạn-tải-và-postgresql) và [đặc tả Pha 2](PHA2_SPEC.md). Các số liệu Kaggle ở mục 5 thuộc Pha 1.

## 1. Mô tả bài toán và nghiệp vụ cơ bản

Hệ thống phục vụ các chiến dịch bán hàng Flash Sale. Điểm khó khăn chính của bài toán là xử lý lượng truy cập đồng thời lớn khi nhiều khách hàng cùng tranh mua một số lượng hàng hóa có hạn, đòi hỏi tính nhất quán của dữ liệu tồn kho và thời gian phản hồi nhanh.

| Role     | Nghiệp vụ                                                                                                             |
| :------- | :-------------------------------------------------------------------------------------------------------------------- |
| Customer | Xem danh sách và chi tiết các sản phẩm Flash Sale, đặt mua sản phẩm, xem lịch sử đơn hàng của bản thân, hủy đơn hàng. |
| Admin    | Thêm/xóa sản phẩm trong danh sách Flash Sale                                                                          |

Nghiệp vụ cơ bản:

- Khách hàng có thể duyệt danh sách các mặt hàng đang mở bán và số lượng tồn kho của từng mặt hàng.
- Khách hàng chọn sản phẩm và số lượng muốn mua. Hệ thống kiểm tra số lượng tồn kho trong CSDL:
  - Nếu vẫn còn đủ số hàng: Trừ số lượng tương ứng và tạo bản ghi đơn hàng mới.
  - Nếu hết hàng: Từ chối yêu cầu và trả về lỗi.
- Khách hàng có thể xem lịch sử đơn hàng, lọc theo trạng thái, phân trang và xem thống kê số đơn, tổng chi tiêu.
- Chủ đơn có thể hủy đơn `PENDING`. Hủy lặp hoặc đồng thời chỉ hoàn kho một lần.
- Admin có thể cập nhật thông tin sản phẩm và điều chỉnh tồn kho.

## 2. Kiến trúc hệ thống

### 2.1. Kiến trúc phân tầng

```mermaid
flowchart TB
    Client(["Client"])
    subgraph Presentation["Presentation Layer"]
        AuthAPI["Auth API"]
        ProductAPI["Product API"]
        Capacity["Giới hạn chung cho đặt và hủy đơn"]
        OrderAPI["Order API"]
    end
    subgraph Business["Business Layer"]
        AuthService["Auth Service"]
        ProductService["Product Service"]
        OrderService["Order Service"]
    end
    subgraph Persistence["Persistence Layer"]
        UserRepo["User Repository"]
        ProductRepo["Product Repository"]
        OrderRepo["Order Repository"]
        UoW["Order Unit of Work"]
        KeyRepo["Order Idempotency Repository"]
    end
    DB[("PostgreSQL")]
    Client --> AuthAPI
    Client --> ProductAPI
    Client -->|Đọc đơn| OrderAPI
    Client -->|Đặt hoặc hủy| Capacity
    Capacity -->|Còn suất| OrderAPI
    Capacity -->|Hết suất| Busy["503 ORDER_CAPACITY_EXCEEDED"]
    AuthAPI --> AuthService
    ProductAPI --> ProductService
    OrderAPI --> OrderService
    AuthService --> UserRepo
    ProductService --> ProductRepo
    OrderService --> UoW
    UoW --> ProductRepo
    UoW --> OrderRepo
    UoW --> KeyRepo
    KeyRepo --> DB
    UserRepo --> DB
    ProductRepo --> DB
    OrderRepo --> DB
```

- Presentation Layer: nhận yêu cầu về tài khoản, sản phẩm và đơn hàng; kiểm tra đầu vào, xác thực/phân quyền và trả phản hồi.

- Business Layer: Xử lý logic nghiệp vụ như quản lý trạng thái Flash Sale, kiểm tra tồn kho, tính tổng tiền, lọc sản phẩm/đơn hàng và hoàn kho khi hủy đơn.

- Persistence Layer: Chịu trách nhiệm quản lý và tương tác với cơ sở dữ liệu PostgreSQL.

Khi đặt hoặc hủy đơn, API [kiểm tra suất xử lý](app/api/order_capacity.py) trước khi xác thực và truy cập DB. Bước xác thực trả kết nối về pool trước khi mở giao dịch ghi. Mỗi yêu cầu giữ tối đa một kết nối tại một thời điểm. API đóng session rồi trả suất trước khi gửi phản hồi, kể cả khi có lỗi. Thứ tự này dùng [`Depends(scope="function")` từ FastAPI 0.121.0](https://fastapi.tiangolo.com/advanced/advanced-dependencies/).

Khi đặt hàng, [OrderService](app/services/order_service.py) dùng [Unit of Work](app/infrastructure/unit_of_work.py) để các repository dùng chung một session. Với khóa mới, hệ thống nhận khóa, trừ kho có điều kiện, tạo đơn và lưu phản hồi gốc trong cùng một giao dịch. Nếu bước ghi nào thất bại, PostgreSQL rollback toàn bộ. Khi hủy, chỉ giao dịch chuyển được đơn từ `PENDING` sang `CANCELLED` mới hoàn kho.

Khi admin điều chỉnh kho, PostgreSQL cộng trực tiếp lượng thay đổi vào số tồn hiện tại và kiểm tra giới hạn từ 0 đến 1.000.000 món. Khi sửa thông tin sản phẩm, `PATCH` chỉ ghi các trường được gửi lên. Xem [các ca đối soát đặt hàng và kho](docs/kiem-thu-don-hang-va-kho.md).

Bảng `order_idempotency` dùng khóa chính `(user_id, idempotency_key)`. Hai yêu cầu cùng khóa của một người dùng được phân xử bằng ràng buộc này. Nếu giao dịch đầu commit, lượt sau đối chiếu SHA-256 của chuỗi UTF-8 `<product_id>:<quantity>` sau validation, với UUID chuẩn chữ thường và số lượng nguyên thập phân. Nếu khớp, hệ thống trả lại phản hồi gốc đã lưu trong JSONB trước khi kiểm tra kho hoặc thời gian bán hiện tại. Nếu giao dịch đầu rollback, lượt sau có thể nhận khóa và thử đặt đơn theo tình trạng kho mới nhất.

### 2.2. Tổ chức mã nguồn

Framework: FastAPI

| Thư viện          | Vai trò                                       |
| :---------------- | :-------------------------------------------- |
| Uvicorn           | Chạy ứng dụng FastAPI.                        |
| Pydantic          | Định nghĩa schema.                            |
| SQLAlchemy        | Ánh xạ bảng, truy vấn và quản lý transaction. |
| Alembic           | Nâng cấp schema PostgreSQL theo phiên bản.    |
| Psycopg           | Kết nối PostgreSQL.                           |
| Python JOSE       | Tạo và xác minh JWT.                          |
| Passlib và bcrypt | Băm và kiểm tra mật khẩu.                     |

```text
app/
├── api/                        Presentation Layer
│   ├── v1/
│   │   ├── router.py           Tổng hợp các router
│   │   ├── auth.py             Đăng nhập, đăng xuất và thông tin cá nhân
│   │   ├── products.py         API sản phẩm
│   │   └── orders.py           API đơn hàng
│   ├── order_capacity.py       Giới hạn đồng thời khi đặt và hủy đơn
│   ├── availability.py         Xử lý lỗi DB tạm thời trên các API
│   ├── schemas.py              Schema request/response
│   └── dependencies.py         Cung cấp dependency, xác thực và phân quyền
├── services/                   Business Layer: xử lý nghiệp vụ
│   ├── auth_service.py         Xác thực người dùng
│   ├── product_service.py      Quản lý sản phẩm
│   └── order_service.py        Đặt và hủy đơn hàng
├── domain/                     Business Layer: các định nghĩa nghiệp vụ
│   ├── models.py               Entity người dùng, sản phẩm và đơn hàng
│   ├── repositories.py         Interface repository
│   ├── unit_of_work.py         Giao diện giao dịch đặt và hủy đơn
│   └── exceptions.py           Lỗi nghiệp vụ
├── infrastructure/             Persistence Layer
│   ├── models.py               ORM model
│   ├── unit_of_work.py         Commit hoặc rollback trên session chung
│   └── repositories.py         Repository SQLAlchemy
├── core/                       Các thành phần hỗ trợ
│   ├── config.py               Cấu hình ứng dụng
│   ├── database.py             Kết nối và session CSDL
│   ├── datetime_utils.py       Chuẩn hóa thời gian về UTC
│   └── security.py             Mật khẩu và JWT
└── main.py                     Khởi tạo ứng dụng và đăng ký router
```

## 3. Đặc tả các REST API

- Đặc tả OpenAPI: [openapi.json](openapi.json).

- Xem và thử API bằng Swagger UI: [http://localhost:8000/docs](http://localhost:8000/docs) sau khi khởi động hệ thống.

- Các API nghiệp vụ dùng tiền tố `/api/v1`. Hai endpoint `/health` và `/ready` nằm ở đường dẫn gốc.

- Xác thực: Gửi kèm header `Authorization: Bearer <access_token>` đối với các route yêu cầu xác thực.

### Bảng tổng hợp các endpoint

| Nhóm           | Method   | Đường dẫn                              | Quyền hạn    | Mô tả chức năng                                               |
| :------------- | :------- | :------------------------------------- | :----------- | :------------------------------------------------------------ |
| **Auth**       | `POST`   | `/auth/login`                          | Public       | Đăng nhập                                                     |
|                | `POST`   | `/auth/logout`                         | Auth         | Đăng xuất                                                     |
|                | `GET`    | `/users/me`                            | Auth         | Xem thông tin chi tiết của tài khoản                          |
| **Flash Sale** | `GET`    | `/products`                            | Public       | Xem và lọc danh sách sản phẩm Flash Sale                      |
|                | `GET`    | `/products/{product_id}`               | Public       | Xem thông tin chi tiết và số lượng tồn kho của 1 sản phẩm     |
|                | `POST`   | `/products`                            | Admin        | Thêm mới một sản phẩm vào danh sách Flash Sale                |
|                | `PATCH`  | `/products/{product_id}`               | Admin        | Cập nhật thông tin sản phẩm                                   |
|                | `POST`   | `/products/{product_id}/stock-adjustments` | Admin    | Điều chỉnh số lượng tồn kho                                   |
|                | `DELETE` | `/products/{product_id}`               | Admin        | Xóa một sản phẩm khỏi danh sách Flash Sale                    |
| **Orders**     | `POST`   | `/orders`                              | Customer     | Đặt mua sản phẩm, hỗ trợ header `Idempotency-Key` tùy chọn     |
|                | `GET`    | `/orders`                              | Customer     | Xem, lọc và phân trang danh sách đơn hàng của người dùng hiện tại |
|                | `GET`    | `/orders/summary`                      | Customer     | Xem thống kê đơn hàng của người dùng hiện tại                 |
|                | `GET`    | `/orders/{order_id}`                   | Customer     | Xem trạng thái hiện tại của đơn                               |
|                | `POST`   | `/orders/{order_id}/cancel`            | Customer     | Hủy đơn, hoàn kho một lần                                     |
| **Hệ thống**   | `GET`    | `/health`                              | Public       | Kiểm tra trạng thái hoạt động của Backend và kết nối Database |
|                | `GET`    | `/ready`                               | Public       | Trả `200` khi truy vấn DB thành công, `503` khi DB chưa sẵn sàng |

### Đặt đơn và gửi lại yêu cầu

Với `POST /api/v1/orders`, hãy tạo **một khóa riêng cho mỗi lần mua** trước lần gửi đầu tiên. Nếu bị timeout hoặc mất phản hồi, gửi lại cùng khóa, tài khoản, `product_id` và `quantity`. Đổi khóa có thể tạo thêm đơn.

Ví dụ sau dùng token đăng nhập và UUID của sản phẩm đang mở bán, lần lượt đặt trong hai biến môi trường `TOKEN` và `PRODUCT_ID`.

```bash
curl -i http://localhost:8000/api/v1/orders \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: sale-2026:cart_42.1" \
  -d "{\"product_id\":\"$PRODUCT_ID\",\"quantity\":2}"
```

Khóa phân biệt chữ hoa và chữ thường, dài 1–128 ký tự. Các ký tự hợp lệ gồm chữ cái ASCII, chữ số và `.`, `_`, `-`, `:`. Mỗi đơn mua một sản phẩm với số lượng từ 1 đến 20.

| Trường hợp | Kết quả |
| --- | --- |
| Khóa mới, tạo đơn thành công | `201` với đơn `PENDING` sau khi commit. |
| Cùng tài khoản, cùng khóa và cùng nội dung | `201` với toàn bộ phản hồi lần đầu. Kho và đơn giữ nguyên, kể cả khi đã hết hàng hoặc đơn đã bị hủy. |
| Cùng tài khoản và khóa nhưng đổi sản phẩm hoặc số lượng hợp lệ | `409` với `{"detail":"IDEMPOTENCY_KEY_REUSED"}`. |
| Hai tài khoản dùng cùng chuỗi khóa | Mỗi tài khoản đặt đơn độc lập. |
| Bỏ qua header | Mỗi lần gửi là một lần đặt hàng riêng, kể cả khi nội dung giống nhau. |
| Khóa sai định dạng, UUID không hợp lệ hoặc số lượng không dương | `422`. |
| Sản phẩm không mở bán, kho không đủ hoặc mua quá 20 món | `400`. Lượt đặt thất bại không giữ khóa. |
| Thiếu hoặc sai token khi còn suất xử lý | `401`. |

### Hủy đơn và tra cứu trạng thái

`POST /api/v1/orders/{order_id}/cancel` không yêu cầu khóa. Chủ đơn nhận `200` với đơn `CANCELLED` ở lần hủy đầu và các lần hủy lại. Hủy đồng thời chỉ hoàn kho một lần. Nếu hoàn kho thất bại, trạng thái đơn và kho đều được khôi phục. Đơn ở trạng thái khác `PENDING` và `CANCELLED` trả `400`. Khi còn suất xử lý, thiếu hoặc sai token trả `401`, người dùng khác nhận `403` và đơn không tồn tại trả `404`.

Sau khi hủy, gửi lại yêu cầu **tạo** đơn với khóa cũ vẫn trả phản hồi `201` ban đầu với trạng thái `PENDING`. Dùng `GET /api/v1/orders/{order_id}` để xem trạng thái hiện tại `CANCELLED`.

### Thử lại khi đặt hoặc hủy đơn gặp lỗi 503

Cả `POST /api/v1/orders` và `POST /api/v1/orders/{order_id}/cancel` có thể trả **HTTP `503` kèm header `Retry-After: 1`**. Client cần đợi ít nhất một giây trước khi thử lại.

| Phản hồi JSON | Ý nghĩa |
| --- | --- |
| `{"detail":"ORDER_CAPACITY_EXCEEDED"}` | Đã hết suất xử lý. Yêu cầu bị từ chối trước xác thực, chưa truy cập DB và chưa ghi dữ liệu. |
| `{"detail":"DB_TEMPORARILY_UNAVAILABLE"}` | Gặp lỗi DB tạm thời, chẳng hạn mất kết nối hoặc hết thời gian chờ pool, khóa hay câu lệnh. Nếu mất kết nối lúc commit, client có thể chưa biết giao dịch đã thành công hay chưa. |

- **Đặt đơn** – Dùng lại cùng `Idempotency-Key`, tài khoản, sản phẩm và số lượng. Nếu đã commit, API trả đúng đơn cũ. Nếu đã rollback, API có thể xử lý lại. Với yêu cầu ban đầu thiếu khóa, hãy kiểm tra lịch sử đơn trước khi quyết định đặt lại để tránh mua trùng.
- **Hủy đơn** – Gửi lại trên cùng `order_id`. Hủy lại thành công trả `200` và không hoàn kho thêm lần nữa.
- **Lỗi `409` hoặc `422`** – Kiểm tra khóa và dữ liệu gửi lên. Gửi lặp nguyên yêu cầu sai sẽ gặp lại lỗi.

### Kiểm tra trạng thái dịch vụ

Hai endpoint công khai dưới đây dùng truy vấn `SELECT 1` và không chiếm suất đặt hoặc hủy đơn. PostgreSQL cần hoạt động khi khởi động API để chạy migration.

| Đường dẫn | Truy vấn thành công | Không truy vấn được DB |
| --- | --- | --- |
| `GET /ready` | `200` · `{"status":"ready"}` | `503` · `{"status":"not_ready"}` |
| `GET /health` | `200` · `{"status":"healthy","database":"connected"}` | `200` · `{"status":"healthy","database":"disconnected"}` |

Dùng `/ready` để theo dõi kết nối và `/health` cho client Pha 1. Sau khi DB hoạt động trở lại, kiểm tra thêm một lượt mua thành công vì `/ready` chỉ xác nhận truy vấn tại thời điểm kiểm tra.

## 4. Hướng dẫn chạy dự án

### Migration cho Docker và Kaggle

Sau khi đặt `DATABASE_URL` và cài các thư viện, chạy lệnh sau từ thư mục gốc trước khi seed hoặc nhận yêu cầu.

```bash
python -m alembic upgrade head
```

Lệnh dùng được cho DB trống và DB Pha 1 đã có dữ liệu. [Migration đầu](migrations/versions/0001_phase1.py) tạo các bảng còn thiếu. [Migration tiếp theo](migrations/versions/0002_order_idempotency.py) thêm bảng khóa và phản hồi. Có thể chạy lại lệnh trên cùng DB. `scripts.seed` và bước khởi động API cũng tự chạy migration, nên Docker Compose không cần thao tác thủ công.

### Cách 1: Sử dụng Docker Compose

Yêu cầu: Đã cài đặt Docker và Docker Compose.

1. Khởi động toàn bộ hệ thống:

```bash
docker compose up --build
```

2. Truy cập tài liệu API:

- Đường dẫn: `http://localhost:8000/docs`

- Tài khoản thử nghiệm:

  - Quản trị viên: `admin` / `admin123`

  - Khách hàng: `customer1` / `password123`

### Cách 2: Chạy trực tiếp bằng Python

Yêu cầu: Python 3.10+ và PostgreSQL đang chạy.

1. Cài đặt thư viện:

```bash
pip install -r requirements.txt
```

2. Thiết lập cấu hình:

- Sao chép `.env.example` thành `.env` và cập nhật thông tin `DATABASE_URL`.

3. Khởi tạo dữ liệu thử nghiệm:

```bash
python -m scripts.seed
```

4. Khởi chạy API với một worker để so sánh các lần đo.

```bash
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

5. Kiểm tra kết nối ở terminal thứ hai.

```bash
curl -i http://127.0.0.1:8000/ready
```

### Cấu hình giới hạn tải và PostgreSQL

Đặt các biến sau trong `.env` hoặc môi trường chạy ứng dụng, rồi khởi động lại API. [Cấu hình Python](app/core/config.py), [.env.example](.env.example) và [Docker Compose](docker-compose.yml) dùng chung các mặc định sau.

| Biến | Mặc định | Tác dụng |
| --- | ---: | --- |
| `ORDER_MAX_IN_FLIGHT` | 16 | Số yêu cầu đặt và hủy đơn tối đa được xử lý cùng lúc trên mỗi worker. |
| `DB_POOL_SIZE` | 10 | Số kết nối tối đa giữ lại trong pool mỗi worker. |
| `DB_MAX_OVERFLOW` | 20 | Số kết nối bổ sung tối đa khi pool bận. |
| `DB_POOL_TIMEOUT_SECONDS` | 1 | Số giây chờ lấy kết nối khi đã dùng hết pool và phần bổ sung. |
| `DB_CONNECT_TIMEOUT_SECONDS` | 2 | Thời gian chờ mở kết nối PostgreSQL, tính bằng giây, tối thiểu 2. |
| `DB_LOCK_TIMEOUT_MS` | 1000 | Giới hạn chờ lấy mỗi khóa PostgreSQL, tính bằng mili giây. |
| `DB_STATEMENT_TIMEOUT_MS` | 3000 | Giới hạn thời gian chạy mỗi câu lệnh PostgreSQL, tính bằng mili giây. |

Với một worker, tối đa 16 thao tác đặt hoặc hủy cùng lúc dùng chung pool tối đa 30 kết nối với các API khác. Giới hạn 16 áp dụng riêng cho từng worker. Các thời gian chờ ở bảng trên áp dụng cho từng bước xử lý.

Tên biến dùng chung theo [đặc tả FR-05](PHA2_FR05_SPEC.md) là `ORDER_MAX_IN_FLIGHT`. Nếu chưa đặt biến này, ứng dụng và Docker Compose vẫn nhận tên cũ `ORDER_MAX_CONCURRENCY`.

Trong log Uvicorn, đếm `event=order_capacity_exceeded` để biết số lượt hết suất, `event=db_pool_timeout` để biết số lần chờ pool quá hạn và `event=db_request_unavailable` để theo dõi lỗi DB tạm thời. Thêm `--log-level debug` để xem thời gian lấy kết nối (`event=db_checkout duration_ms`, gồm cả mở hoặc kiểm tra kết nối) và thời gian giữ kết nối (`event=db_checkin held_ms`).

### Kiểm thử đặt hàng, kho và FR-05 bằng Docker

Hai bộ test sau tự tạo PostgreSQL 16 riêng bằng Docker, chạy Uvicorn trên localhost và dọn container sau khi kiểm tra. Trên PowerShell, bật Docker rồi chạy từ thư mục gốc.

```powershell
python -m pip install -r requirements-dev.txt
$env:KTPM_TEST_POSTGRES = "1"
$testTemp = Join-Path $env:TEMP ("ktpm-fr05-" + [guid]::NewGuid().ToString("N"))
python -m pytest -q --basetemp $testTemp tests/integration/test_order_stock.py tests/integration/test_fr05.py
```

### Kiểm thử QA-03

Dùng PostgreSQL thử nghiệm với tài khoản có quyền tạo schema. Đặt `TEST_DATABASE_URL` trong môi trường chạy pytest. Mỗi ca QA-03 tạo một schema riêng và dọn schema sau khi chạy. Nếu thiếu biến này, pytest bỏ qua các ca tích hợp QA-03. Đặt cả `TEST_DATABASE_URL` và `KTPM_TEST_POSTGRES=1` để chạy đủ các bộ test khi Docker đang hoạt động.

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q tests/integration/test_order_idempotency.py
python -m pytest -q
```

Ca gửi lặp dùng 20 yêu cầu, tối đa 8 client, kho đầu 10 và mỗi đơn mua 2 món. Kết quả mong đợi là 20 phản hồi `201` giống nhau, 1 đơn, 1 bản ghi khóa và kho còn 8. Bộ kiểm thử còn đối chiếu dữ liệu sau khi bỏ qua phản hồi, thay đổi nội dung, dùng cùng khóa ở hai tài khoản, gây lỗi ghi và hủy đồng thời.

### Demo QA-03 khi mất phản hồi

[Kịch bản demo](scripts/demo_qa03.py) chạy Uvicorn trên một cổng trống của máy, tạo schema PostgreSQL riêng và chạy migration. Sau khi đặt 2 món, client đóng phản hồi đầu trước khi đọc nội dung. Demo đọc DB để xác nhận giao dịch đã commit. Khách chỉ cần giữ khóa `qa03:cart-1` và thông tin đã gửi để lấy lại đơn.

**Dùng PostgreSQL tạm** nếu máy chưa chạy DB. Từ thư mục gốc, cài các thư viện một lần rồi chạy demo.

```bash
python -m pip install -r requirements-dev.txt pgserver==0.1.4
python -m scripts.demo_qa03 --temp-db --report reports/phase2/qa03-local.json
```

**Dùng PostgreSQL có sẵn** nếu đã cài `requirements-dev.txt` và đặt `TEST_DATABASE_URL` như phần kiểm thử. Bỏ `--temp-db` để chạy mà không cần cài `pgserver`.

```bash
python -m scripts.demo_qa03 --report reports/phase2/qa03-local.json
```

| Bước trình bày | Điều cần kiểm tra | Tồn kho |
| --- | --- | ---: |
| Bỏ qua nội dung phản hồi đầu | PostgreSQL có 1 đơn `PENDING` và 1 bản ghi khóa. | 8 |
| Gửi lại 20 lượt qua tối đa 8 client | Cả 20 lượt nhận `201`, cùng mã đơn và toàn bộ nội dung đã lưu. | 8 |
| Giữ khóa nhưng đổi số lượng, sau đó thử khóa sai | Lần lượt nhận `409 IDEMPOTENCY_KEY_REUSED` và `422`. | 8 |
| Hủy đồng thời hai lần rồi hủy lại | Cả ba lượt trả `200`, kho chỉ được hoàn một lần. | 10 |
| Gửi lại yêu cầu tạo đơn rồi tra cứu mã đơn | `POST` trả phản hồi gốc `201 PENDING`. `GET` trả trạng thái hiện tại `200 CANCELLED`. | 10 |

Trong file JSON, so sánh `after_loss`, `after_retry` và `after_cancel`. Mỗi mốc phải có một đơn, một khóa và `stock_error = 0`. Demo không điều chỉnh kho thủ công nên `stock + active_quantity = 10` ở cả ba mốc. Khi kết thúc, chương trình dừng API và dọn schema thử nghiệm. Có thể bỏ `--report` để chỉ xem trên terminal.

Để thử trường hợp nhiều yêu cầu cùng tranh **khóa mới** ngay từ đầu, hai tài khoản dùng cùng khóa và gửi lại sau rollback, chạy bộ test tích hợp với `TEST_DATABASE_URL`.

```bash
python -m pytest -q tests/integration/test_order_idempotency.py -k "concurrent_retries or two_users or failed_write"
```

Khóa chỉ bảo vệ các lần gửi lại cùng thao tác của cùng tài khoản. Mỗi đơn có khóa cần thêm một bản ghi và lưu nội dung phản hồi gốc. Trong thời gian đánh giá, hệ thống giữ các bản ghi này để có thể phát lại kết quả sau khi trạng thái đơn thay đổi.

### Kiểm thử lỗi 503 và đối chiếu OpenAPI

Sau khi cài các thư viện kiểm thử và thiết lập `TEST_DATABASE_URL` như trên, chạy các lệnh sau từ thư mục gốc.

```bash
python -m scripts.export_openapi
python -m pytest -q tests/api
python -m pytest -q tests/integration/test_order_idempotency.py -k "lock_timeout or releases_auth"
```

Các test API kiểm tra hai mã lỗi, `Retry-After`, việc trả suất sau lỗi, `/ready`, `/health` và đối chiếu [openapi.json](openapi.json) với `GET /api/v1/openapi.json`. Các test PostgreSQL kiểm tra thời điểm trả kết nối xác thực và gửi lại sau khi hết thời gian chờ khóa. Xem [QA-06 và QA-07](PHA2_SPEC.md#4-kịch-bản-chất-lượng-và-nghiệm-thu) để kiểm tra tải đồng thời và khôi phục DB trên môi trường thử nghiệm riêng.

## 5. Kết quả kiểm thử Pha 1 trên Kaggle

### 5.1. Tổng quan môi trường kiểm thử

Cấu hình: Kaggle CPU, Accelerator: None, Internet on.

Kiểm thử trên endpoint `POST /api/v1/orders`, timeout mỗi request 60 giây.

Mỗi mức tải được chạy 3 lần độc lập; bảng kết quả ghi khoảng giá trị nhỏ nhất, lớn nhất của 3 lần.

Chỉ số đánh giá:
  - HTTP 201: số request tạo đơn thành công; HTTP 500: số request server trả lỗi nội bộ.

  - Timeout: số request không nhận được phản hồi sau 60 giây.

  - Tồn kho thực tế là số sản phẩm còn lại sau khi chạy. Số đơn trong DB được đối chiếu trực tiếp với dữ liệu đã lưu.

  - p95: thời gian phản hồi mà 95% request nhanh hơn hoặc bằng, tính cả request timeout.

### 5.2. Kịch bản thứ 1

Kịch bản kiểm thử:

- Khởi tạo một sản phẩm có số lượng tồn kho là 100.

- Gửi đồng thời 20 request đặt mua sản phẩm.

- Kiểm tra số đơn hàng được tạo và số lượng tồn kho còn lại.

| Request đồng thời | Đơn trong DB | Tồn kho mong đợi | Tồn kho thực tế |
| ----------------: | -----------: | ---------------: | --------------: |
|                20 |           20 |               80 |         95 – 96 |

Hệ thống chưa đảm bảo tính nhất quán của dữ liệu tồn kho khi xử lý các request đặt hàng đồng thời.

### 5.3. Kịch bản thứ 2

Kịch bản kiểm thử:

- Khởi tạo một sản phẩm có số lượng tồn kho là 10000 cho mỗi mức tải.

- Gửi tổng cộng 1000 request đặt mua sản phẩm, lần lượt với 10, 50, 100 và 200 client.

- Kiểm tra kết quả xử lý, thời gian phản hồi và số lượng tồn kho còn lại. Nếu tạo đủ 1000 đơn thì số lượng hàng tồn kho phải còn 9000.

| Client đồng thời | HTTP 201 | HTTP 500 |   Timeout | Đơn trong DB | Tồn kho mong đợi | Tồn kho thực tế |      p95 (ms) |
| ---------------: | -------: | -------: | --------: | -----------: | ---------------: | --------------: | ------------: |
|               10 |     1000 |        0 |         0 |         1000 |             9000 |     9538 – 9559 |     128 – 162 |
|               50 |     1000 |        0 |         0 |         1000 |             9000 |     9776 – 9793 |     751 – 871 |
|              100 |  10 – 18 | 86 – 102 | 865 – 881 |    271 – 287 |      9713 – 9729 |     9903 – 9913 | 60121 – 60139 |
|              200 |        0 |       40 | 950 – 955 |          --- |              --- |             --- | 60225 – 60347 |

Tồn kho mong đợi = 10000 − số đơn hàng thực tế được lưu.

Nhận xét:

- Ở mức 10 và 50 client, tất cả request đều thành công nhưng tồn kho vẫn bị trừ thiếu ở cả 3 lần chạy.

- Ở mức 100 client, phần lớn request bị lỗi hoặc timeout, p95 vượt 60 giây.

- Ở mức 200 client, không request nào thành công.

Khi số lượng request đặt hàng đồng thời tăng cao, hệ thống phản hồi chậm, khả năng xử lý chưa ổn định và dữ liệu tồn kho không còn chính xác.

## 6. Vấn đề dễ thấy và hướng cải tiến Phase 2

| Nội dung | Vấn đề ở Phase 1 | Hướng cải tiến Phase 2 |
| :--- | :--- | :--- |
| Tính nhất quán dữ liệu khi xử lý đồng thời | Pha 1 commit riêng bước giữ kho và ghi đơn. Khi ghi đơn lỗi, tồn kho có thể bị giảm dù không có đơn. | Đặt đơn và trừ kho trong cùng giao dịch. Đối soát tổng số lượng đã bán cộng tồn kho còn lại với tồn kho ban đầu trong kịch bản chỉ đặt hàng. |
| Độ tin cậy khi gửi lại yêu cầu | Khi mạng chậm hoặc client timeout, khách có thể gửi lại yêu cầu dù lần trước vẫn đang được xử lý. Hai kịch bản hiện tại chưa đánh giá khả năng duy trì một kết quả giao dịch thống nhất trong tình huống này. | Dùng mã định danh yêu cầu để nhận biết các lần gửi lại của cùng một thao tác và trả về cùng kết quả. Kiểm thử gửi lặp khi đặt/hủy đơn và khi timeout, bảo đảm mỗi thao tác chỉ làm thay đổi đơn hàng, tồn kho một lần. |
| Khả năng chịu tải | Nhiều yêu cầu mua cùng một sản phẩm gây nghẽn khi tải cao. | Dùng một worker để đối chiếu các phiên bản. Giới hạn số thao tác ghi đồng thời, trả kết nối sớm và đo cả số đơn hoàn tất, tỷ lệ `503`, timeout và khả năng đọc sản phẩm. |
| Bảo mật khi vận hành | Phase 1 sử dụng cấu hình và tài khoản thử nghiệm; các kịch bản hiện tại tập trung vào đặt hàng, chưa đánh giá mức bảo vệ trước việc dò mật khẩu hoặc gửi yêu cầu liên tục. Cần bổ sung đánh giá bảo mật trước khi vận hành thực tế. | Quản lý khóa ký token và mật khẩu database bằng cấu hình riêng cho từng môi trường; giới hạn tần suất đăng nhập và yêu cầu theo chính sách. Kiểm thử khả năng ngăn chặn lạm dụng, đồng thời bảo đảm người dùng hợp lệ vẫn sử dụng được hệ thống. |
| Khả năng phục hồi khi có sự cố | Các ca tải cao ghi nhận nhiều timeout; khả năng trở lại hoạt động ổn định sau quá tải, mất kết nối database hoặc khởi động lại chưa được hai kịch bản hiện tại đánh giá. | Bổ sung theo dõi trạng thái sẵn sàng, thời gian chờ có giới hạn và cách tra cứu kết quả sau timeout. Thử ngắt kết nối, khởi động lại và giảm tải để đo thời gian phục hồi, đối soát dữ liệu. Chuẩn bị sao lưu và thử khôi phục để đánh giá khả năng bảo toàn dữ liệu khi có sự cố. |
