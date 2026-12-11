# Observability cho AI Agent với OpenTelemetry + Jaeger v2

## 1. Kiến trúc hệ thống

```text
                       [Client / Evaluator]
                                |
                       HTTP POST /chat (+ traceparent)
                                v
                  +---------------------------+
                  |     ai-agent-service      | :8000
                  |  - FastAPI + W3C Context  |
                  |  - Retry/Backoff/Jitter   |
                  |  - PII Scrubbing          |
                  |  - GenAI SemConv Span     |
                  +-------------+-------------+
                                |
          HTTP GET /weather     | OTLP gRPC (:4317)
          (+ traceparent)       |
                  v             |
     +------------------------+ |
     |  weather-tool-service  | |
     +------------+-----------+ |
                  |             |
                  | OTLP gRPC   |
                  v             v
            +-------------------------+
            |     otel-collector      | :4317 / :8889
            | - batch processor       |
            | - spanmetrics connector |
            +------+-----------+------+
                   |           |
       OTLP gRPC   |           | Prometheus scrape (:8889)
                   v           v
            +----------+   +------------+
            | Jaeger   |<--| Prometheus | :9090
            |   v2     |   +------------+
            +----+-----+
                 |
                 v
         Jaeger UI & Monitor (:16686)
```

- **Luồng request:** Client gọi `POST /chat` tới `ai-agent-service` (`:8000`). Agent trích xuất W3C `traceparent`, lọc PII trước khi ghi attribute, gọi `weather-tool-service` qua HTTP (có retry tối đa 2 lần với exponential backoff + full jitter + trần cho lỗi 5xx, gắn `http.request.resend_count`), rồi gọi mock LLM với GenAI semantic conventions.
- **Luồng telemetry:** Cả 2 service cấu hình qua biến môi trường chuẩn (`OTEL_SERVICE_NAME`, `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_TRACES_SAMPLER=parentbased_always_on`) và đẩy span về `otel-collector`. Collector vừa chuyển tiếp trace sang `jaeger` v2, vừa dùng connector `spanmetrics` sinh RED metrics để `prometheus` scrape và hiển thị trên tab **Monitor** của Jaeger.

## 2. Cách chạy

```bash
cd assignments/otel-jaeger/submission
docker compose up -d --build
```

Kiểm tra bằng script tự động (từ `assignments/otel-jaeger/`):

```bash
python3 check_assignment.py
```

Dừng hệ thống:

```bash
docker compose down -v
```

## 3. Ảnh minh họa

### Trace bình thường (2 service: `ai-agent-service` → `weather-tool-service` + span LLM)
![Trace bình thường](screenshots/normal-trace.png)

### Trace lỗi (`tool_error`: 3 lần gọi tool với `http.request.resend_count`, status ERROR)
![Trace lỗi](screenshots/error-trace.png)

### Tab Monitor của `ai-agent-service` (Latency, Error rate > 0, Request rate)
![Tab Monitor](screenshots/monitor.png)
