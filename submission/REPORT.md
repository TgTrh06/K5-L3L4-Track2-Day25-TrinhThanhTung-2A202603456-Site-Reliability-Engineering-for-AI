# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Trịnh Thanh Tùng · MSSV: 2A202603456 · Máy đo: Intel64 Family 6 Model 165 Stepping 2 (12 lõi), Windows 11 (`Windows-11-10.0.26300-SP0`), Python 3.12.6

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT:
- **SLI Latency:** tỉ lệ request thành công (`status == 200`) có **TTFT** (`ttft_ms`) $\le 800\text{ ms}$, tính p95 trên cửa sổ 30 ngày (`ttft_p95_ms = 800` trong `submission/slo.json`). Ở `results/baseline.json`, `ttft_ms.p95 = 172.0 ms`, `tpot_ms.p95 = 8.58 ms`, `good_rate = 1.0`.
- **SLI Availability:** tỉ lệ request trả về thành công (`status == 200`) trên tổng số request hợp lệ (`success_rate`), mục tiêu SLO $\ge 0.99$ trong 30 ngày (`results/baseline.json`: `success_rate = 1.0`, `meets_slo = true`).
- **Lý do tách TTFT và TPOT:** Với giao thức streaming (SSE), người dùng cảm nhận độ phản hồi ban đầu qua **TTFT** (thời gian chờ token đầu tiên: gồm mạng, hàng đợi, backoff/retry và prefill). Trong khi đó, **TPOT** (thời gian trung bình giữa các token tiếp theo) quyết định tốc độ đọc và tổng thời lượng stream. Hai đại lượng này chịu tác động bởi hai nút cổ chai khác nhau (TTFT nhạy với hàng đợi slot, retry, độ dài prompt; TPOT phụ thuộc tốc độ decode của model và `max_tokens`). Nếu gộp thành một chỉ số `total_ms` duy nhất, request sinh nhiều token sẽ làm sai lệch đánh giá độ trễ khởi phát và che khuất sự cố nghẽn hàng đợi.

**A2.** p95 TTFT tự tính và so với `results/baseline.json`:
Đọc 137 bản ghi `status == 200` từ `results/baseline.requests.jsonl` và áp dụng đúng công thức phân vị của gateway (`xs[min(len(xs) - 1, int(0.95 * len(xs)))]`, tức phần tử thứ `int(0.95 * 137) = 130` tính từ 0):
- Kết quả tự tính: `N_ok = 137`, `p95 = 172.0 ms`.
- Đối chiếu `results/baseline.json`: `ttft_ms.p95 = 172.0` — **khớp hoàn toàn**. (Nếu dùng nội suy tuyến tính chuẩn, giá trị nằm giữa chỉ số 129 và 130, có thể lệch vài ms tùy phương pháp làm tròn/nội suy).

**A3.** Error budget 30 ngày:
- Với SLO availability $99\%$, error budget là $1 - 0.99 = 1\% = 0.01$.
- **Theo thời gian:** $30 \times 24 \times 60 \times 0.01 = 432\text{ phút}$ (tương đương 7 giờ 12 phút) không khả dụng tối đa trong 30 ngày.
- **Theo số request lỗi ở 300 req/phút:** Tổng request trong 30 ngày = $30 \times 1440 \times 300 = 12{,}960{,}000\text{ requests}$. Budget tối đa là $12{,}960{,}000 \times 0.01 = 129{,}600\text{ request lỗi}$.

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook (mỗi bước đo bằng `py lab.py chaos`, mốc đầu lưu tại `results/before/chaos.json` và bản cuối tại `results/chaos.json`):

| Thay đổi | errors: success / p95 / amp | outage: success / p95 / amp | ratelimit: success / p95 / amp |
|---|---|---|---|
| starter (`results/before/chaos.json`) | 0.7681 / 172.0 ms / 1.0 | 0.0 / None / 1.0 | 0.8519 / 172.0 ms / 1.0 |
| + `is_retryable` (`429,502,503,504`) & `max_attempts=3` | 0.9855 / 172.0 ms / 1.275 | 0.0 / None / 3.0 | 0.8519 / 204.0 ms / 1.309 |
| + `backoff_delay` (full jitter + tôn trọng `retry-after`) | 1.0 / 219.0 ms / 1.29 | 0.0 / None / 3.0 | 0.9012 / 1172.0 ms / 1.309 |
| + `CircuitBreaker` (3 trạng thái, ngưỡng 5, reset 2.0 s) | 1.0 / 219.0 ms / 1.29 | 0.0 / None / 0.304 | 0.9012 / 1203.0 ms / 1.259 |
| + `fallback_model="fallback-small"` & tuning C/D (`results/chaos.json`) | 1.0 / 234.0 ms / 1.29 | 1.0 / 203.0 ms / 1.304 | 0.9136 / 2219.0 ms / 1.272 |

**B2.** Status được retry và lý do:
- **Retry:** `429` (Too Many Requests), `502` (Bad Gateway), `503` (Service Unavailable), `504` (Gateway Timeout). Đây là các lỗi tạm thời (transient faults) do nghẽn cục bộ, rớt kết nối tạm hoặc hết hạn mức ngắn hạn; gọi lại sau một khoảng backoff có xác suất thành công cao.
- **Không retry:** Các lỗi phía client như `400` (Bad Request — payload sai), `401` (Unauthorized — sai API key), `403`, `404`. Những lỗi này mang tính tất định (deterministic): gọi lại bao nhiêu lần vẫn thất bại tương tự, vừa làm tăng độ trễ vô ích cho người dùng, vừa tạo tải rác (amplification) lên gateway/provider và có thể làm sai lệch bộ đếm lỗi nếu không tách riêng.

**B3.** Đánh đổi `retry-after` với TTFT ở `ratelimit`:
- Trong `results/chaos.json`, kịch bản `ratelimit` (giảm ITPM xuống 15k/key) trả về `429` kèm `retry-after >= 1 s` (lớn hơn ngưỡng TTFT SLO $800\text{ ms}$).
- Khi **tôn trọng `retry-after`** (`sleep >= 1.0 s + jitter`), `success_rate` tăng từ `0.8519` (`results/before/chaos.json`) lên `0.9136` (`results/chaos.json`), và khi bucket quá ngưỡng 5 lần liên tiếp breaker mở chuyển sang `fallback-small` (`fallback_share = 0.0135`). Tuy nhiên, vì thời gian ngủ backoff cộng trực tiếp vào TTFT, `ttft_ms.p95` tăng từ `172.0 ms` lên `2219.0 ms`, khiến `good_rate` giảm còn `0.8025`.
- **Lựa chọn:** Ưu tiên **tôn trọng `retry-after`** để bảo vệ `success_rate` (tránh thất bại hoàn toàn với người dùng) và không spam thêm tải vào provider đang nghẽn ITPM; chấp nhận đánh đổi TTFT khi bị rate-limit theo đúng hợp đồng API của nhà cung cấp.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cách chọn `tenant_rate_per_s`, `tenant_burst`:
- Theo `vlab/provider.py`, `main-large` có $S = 6$ decode slots, $TTFT_{base} = 0.12\text{ s}$, $TPOT = 0.008\text{ s}$. Với `max_tokens = 32`, thời gian giữ slot trung bình $W \approx 0.12 + 31 \times 0.008 = 0.368\text{ s}$, suy ra công suất lý thuyết $\lambda_{\max} \approx 6 / 0.368 \approx 16.3\text{ req/s}$.
- Chọn `tenant_rate_per_s = 12.0` và `tenant_burst = 16`:
  - Đủ rộng để một tenant bình thường (`shop` 8 req/s ở baseline/chaos) hoặc tải chia đều 3 tenant ở `ramp` (tối đa $28 / 3 = 9.33\text{ req/s}$) không bị bóp nghẹt kể cả khi có cụm burst Poisson tự nhiên.
  - Đồng thời kìm `noisy` (30 req/s trong `fairness`) xuống tối đa 12 req/s, giữ tổng tải đi qua bucket quanh mức công suất của provider thay vì tràn hàng đợi.

**C2.** 503 sớm (`should_shed`) so với xếp hàng, số `shop`/`noisy` trước và sau:
- **Trước (`results/before/fairness.json`):** Không có giới hạn tenant và shedding, `noisy` (30 req/s) làm nghẽn chung 6 slot của `main-large`. Kết quả `shop.good_rate = 0.1111`, `shop.ttft_ms.p95 = 9984.0 ms` (vượt SLO hơn 12 lần) dù `shop.success_rate = 0.9722`; `noisy.good_rate = 0.059`, `p95 = 9891.0 ms`.
- **Sau (`results/fairness.json`):** `TokenBucket` chặn 170/305 request của `noisy` bằng `429`, và `should_shed` (`max_inflight = 10`, hoặc `recent_p95_ttft_ms > 650.0` khi `inflight >= 6`) trả `503` tức thời cho tải dư thừa (2 request của `shop`, 12 của `noisy`). Nhờ hàng đợi không bị phình, `shop.good_rate` tăng vọt từ `0.1111` lên **`0.9444`** với `p95 = 344.0 ms` (đạt SLO 800 ms); `noisy.good_rate` cũng tăng từ `0.059` lên `0.4033` (`p95 = 344.0 ms`).
- **Cơ chế:** Khi tốc độ đến vượt công suất phục vụ, xếp hàng không làm tăng thông lượng mà chỉ kéo dài thời gian đợi cho *mọi* request, khiến tất cả cùng trễ SLO (thậm chí timeout `504`). Fail-fast `503` giải phóng hàng đợi để các request được nhận hoàn thành trong SLO.

**C3.** Token bucket khi có nhiều replica và bản production:
- Nếu gateway chạy **3 replica** mà mỗi replica giữ `TokenBucket` trong bộ nhớ cục bộ, giới hạn thực tế cho mỗi tenant bị nhân lên $3\times$ (36 req/s thay vì 12 req/s), làm mất tác dụng bảo vệ provider khi tải phân tán qua Load Balancer.
- **Bản production cần:**
  1. Dùng kho trạng thái dùng chung như **Redis** kết hợp **Lua script** (hoặc Redis Cell) để thao tác *đọc – nạp token – kiểm tra – trừ* diễn ra **nguyên tử (atomic)**, tránh race condition giữa các replica.
  2. Giới hạn theo **token đầu vào/đầu ra (TPM — Tokens Per Minute)** thay vì chỉ đếm số request, vì một prompt dài 4,000 token tiêu tốn tài nguyên ITPM và prefill gấp nhiều lần prompt 50 token.

## Phần D: Capacity, đầu gối, Little's law

**D1.** Đầu gối trước và sau, goodput theo `offered_rps`:

| `offered_rps` | Trước (`results/before/ramp.csv`): goodput / p95 / good_rate | Sau (`results/ramp.csv`): goodput / p95 / good_rate |
|---:|---|---|
| 4 | 3.50 / 157.0 ms / 1.0000 | 3.50 / 157.0 ms / 1.0000 |
| 8 | 6.33 / 172.0 ms / 1.0000 | 6.33 / 203.0 ms / 1.0000 |
| 12 | 11.83 / 406.0 ms / 1.0000 | 11.50 / 344.0 ms / 0.9718 |
| 16 | **16.67** / 797.0 ms / 0.9524 | 16.00 / 390.0 ms / 0.9143 |
| 20 | 7.83 / 1563.0 ms / 0.4052 | 15.33 / 390.0 ms / 0.7931 |
| 24 | 7.17 / 3156.0 ms / 0.2966 | 15.83 / 422.0 ms / 0.6552 |
| 28 | **3.17** / 5234.0 ms / 0.1073 | **16.33** / 438.0 ms / 0.5537 |

- **Trước khi sửa (`results/before/ramp_meta.json`):** Đầu gối ở `16 req/s` (`first_step_below_slo_rps = 16`, `max_goodput_rps = 16.67`). Ngay khi vượt qua 16 req/s, hàng đợi tích tụ làm p95 TTFT vọt lên 1563–5234 ms và goodput sụp đổ từ `16.67` xuống còn `3.17 req/s` ở bậc 28 req/s.
- **Sau khi sửa (`results/ramp_meta.json`):** `max_goodput_rps = 16.33`. Nhờ `should_shed` (`max_inflight = 10`), khi tải tăng lên 20–28 req/s, gateway giữ p95 TTFT ổn định trong khoảng `390.0–438.0 ms` (< 800 ms) và duy trì `goodput_rps = 16.33` ở bậc `28 req/s` (**100% `max_goodput_rps`**, vượt ngưỡng $\ge 80\%$). (`first_step_below_slo_rps = 12` do từ bậc 12 req/s bắt đầu có ~2.8% request rơi vào shed khi burst Poisson chạm `max_inflight`).

**D2.** Kiểm Little's law ($L = \lambda \cdot W$):
- Trên `main-large` ($L = S = 6$ decode slots), thời gian phục vụ trung bình mỗi request (`max_tokens = 32`) là:
  $$W = \text{TTFT}_{\text{base}} + (32 - 1) \times \text{TPOT} = 0.12 + 31 \times 0.008 = 0.368\text{ s}$$
- Thông lượng tối đa lý thuyết theo định luật Little:
  $$\lambda_{\max} = \frac{L}{W} = \frac{6}{0.368} \approx 16.30\text{ req/s}$$
- Giá trị lý thuyết `16.30 req/s` khớp sát với `max_goodput_rps = 16.33 req/s` đo được trong `results/ramp_meta.json` (và `16.67 req/s` ở `results/before/ramp_meta.json`, dao động nhỏ do random hệ số $0.7\text{–}1.3$ trên `TTFT` và cửa sổ đo 6 s).

**D3.** Số replica cho `60 req/s` và giả định:
- **Giả định:** Giữ headroom an toàn (chỉ chạy tối đa **75%** công suất lý thuyết mỗi replica để hấp thụ burst Poisson và giữ p95 TTFT < 800 ms), cộng thêm dự phòng **N+1** để chịu lỗi 1 replica.
- **Provider (`main-large`):** Công suất hiệu dụng mỗi replica $\approx 16.3 \times 0.75 \approx 12.2\text{ req/s}$. Để phục vụ `60 req/s` cần $\lceil 60 / 12.2 \rceil = 5$ replica hoạt động; áp dụng N+1 cần **6 replica provider**.
- **Gateway:** Gateway nhẹ (I/O-bound, giữ kết nối SSE và gọi HTTP), một process Python chịu được hàng trăm kết nối đồng thời, tuy nhiên cần chạy ít nhất **2–3 replica gateway** (N+1) sau Load Balancer kèm readiness probe `/readyz` để đảm bảo HA khi deploy hoặc sập 1 node, kết hợp Redis cho TokenBucket dùng chung.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Ngưỡng và % budget mỗi rule (`submission/alerts.json`, kiểm bằng `results/alerts.json`):

| Rule | Severity | Long / Short (phút) | Burn rate | % budget 30 ngày tiêu trong cửa sổ dài | Kết quả trên `results/alerts.json` |
|---|---|---:|---:|---:|---|
| `page-fast` | `page` | 60 / 5 | 14.4 | $14.4 \times \frac{60}{43200} = 2.0\%$ | Bắt `fast_burn` sau `34` phút; không page `blip` |
| `page-slow` | `page` | 360 / 30 | 6.0 | $6.0 \times \frac{360}{43200} = 5.0\%$ | Bắt `slow_burn` sau `273` phút |
| `ticket-chronic` | `ticket` | 4320 / 360 | 1.0 | $1.0 \times \frac{4320}{43200} = 10.0\%$ | Mở ticket `chronic` sau `2200` phút; không page |

- Nhờ điều kiện **cả cửa sổ dài và cửa sổ ngắn** (1/12 cửa sổ dài) cùng vượt ngưỡng, `blip_paged = false`, `chronic_paged = false` và `noise_pages = 0`.

**E2.** Runbook cho cảnh báo `page-fast` (`long_window=60m`, `short_window=5m`, `burn_rate > 14.4`):
1. **Triệu chứng:** Tỉ lệ lỗi (HTTP $\neq 200$) hoặc lỗi vi phạm SLO vượt ngưỡng $\sim 14.4\%$ trong 5–60 phút gần nhất, tiêu thụ $\ge 2\%$ error budget/giờ.
2. **Dashboard & Log cần kiểm tra ngay:**
   - Lọc log JSON (`results/*.requests.jsonl`): kiểm tra phân bố `status`, `reason` (`provider_503`, `provider_504`, `breaker_open`, `shed`, `tenant_rate_limit`), `tenant`, `model`, `fallback`, `attempts`, `ttft_ms`.
   - Lọc trace OTel (`results/*.spans.jsonl`): kiểm tra `http.response.status_code`, `gen_ai.request.model`, `gen_ai.response.model`, `app.tenant`, `app.attempts`.
3. **Các bước giảm thiểu (theo thứ tự ưu tiên):**
   - *Bước 1 (Xác định phạm vi):* Nhóm log theo `tenant` và `reason`. Nếu một tenant gửi đột biến gây `shed`/`429`, tạm siết `tenant_rate_per_s` và `tenant_burst` cho tenant đó.
   - *Bước 2 (Cô lập provider lỗi):* Nếu `reason` là `provider_503`/`504` trên `main-large`, kiểm tra `CircuitBreaker` đã mở chưa; nếu chưa, hạ `breaker_failure_threshold` hoặc ép chuyển toàn bộ lưu lượng sang `fallback_model` (`fallback-small`).
   - *Bước 3 (Bảo vệ goodput):* Nếu `ttft_ms` tăng cao do nghẽn slot, hạ `max_inflight` để shed bớt tải thay vì để hàng đợi sụp đổ.
   - *Bước 4 (Rate limit 429):* Nếu lỗi là `429` từ provider, kiểm tra ITPM theo key và chuyển bớt sang key dự phòng hoặc fallback model.
4. **Escalate:** Nếu sau 15 phút xử lý ở gateway mà cả `main-large` lẫn `fallback-small` đều trả 5xx/429 (lỗi diện rộng phía nhà cung cấp), escalate lên SRE Lead và kích hoạt thông báo sự cố tới chủ sở hữu tenant `shop`/`bank`.
5. **Đóng cảnh báo:** Chỉ đóng khi cửa sổ ngắn (5 phút) và cửa sổ dài (60 phút) trở về dưới ngưỡng burn rate, `success_rate >= 0.99`, `ttft_ms.p95 <= 800 ms` ổn định ít nhất 15 phút.

**E3.** Postmortem sự cố `fast_burn` (không đổ lỗi):
- **Tóm tắt:** Sự cố `fast_burn` khởi phát tại phút `7800` (ngày thứ 5) kéo dài `60 phút` với `error_ratio = 0.25` (25% request lỗi). Cảnh báo `page-fast` kích hoạt sau `34 phút` (`results/alerts.json`).
- **Tác động:** Tiêu thụ `4.66%` (`budget_consumed = 0.0466`) tổng error budget 30 ngày chỉ trong 1 giờ; một phần khách hàng CSKH của các tenant gặp lỗi 5xx/trễ phản hồi trong khung giờ này.
- **Timeline:**
  - `T+0m` (phút 7800): Tỉ lệ lỗi tăng vọt lên 25% trên hệ thống.
  - `T+34m` (phút 7834): Cả cửa sổ 60 phút và 5 phút cùng vượt burn rate $14.4\times$, `page-fast` bắn page tới on-call.
  - `T+35m–T+59m`: On-call kiểm tra log/span, xác nhận lỗi từ upstream provider và áp dụng giảm thiểu (circuit breaker + fallback).
  - `T+60m` (phút 7860): Tỉ lệ lỗi trở về mức nền (`0.001`), cửa sổ ngắn tắt nhanh, xác nhận hệ thống ổn định.
- **Nguyên nhân gốc (giả định):** Provider chính gặp suy giảm nghiêm trọng cục bộ (25% 503) trong 1 giờ; ở cấu hình chưa bật fallback tức thời hoặc ngưỡng phát hiện chậm, lỗi dội thẳng ra người dùng.
- **Điều làm tốt:** Luật multiwindow `page-fast` phát hiện đúng sự cố thực tế trong 34 phút mà không tạo bất kỳ cảnh báo giả nào từ 6 spike nhiễu 1 phút (`noise_pages = 0`, `blip_paged = false`).
- **Điều cần cải thiện:** Rút ngắn thời gian từ lúc mở breaker đến khi chuyển hẳn sang `fallback-small`, đồng thời tự động hóa dashboard hiển thị `reason` và `fallback_share` theo thời gian thực.
- **Action items:**
  1. *(SRE On-call — trong 3 ngày):* Thiết lập alert phụ theo `fallback_share > 0.2` để nhận biết sớm trạng thái degrade dù availability vẫn đạt 99%.
  2. *(Platform Team — trong 1 tuần):* Bổ sung kiểm thử chaos định kỳ hàng tuần cho kịch bản 25% error rate để xác minh `CircuitBreaker` và `fallback_model` chuyển mạch trong < 5 giây.

## Ghi chú dùng AI

- **Công cụ sử dụng:** Trợ lý AI lập trình tích hợp trong IDE (Antigravity).
- **Phạm vi hỗ trợ:** Phân tích cấu trúc harness (`vlab/gateway.py`, `vlab/provider.py`, `lab.py`), gợi ý cài đặt các hook chuẩn thư viện chuẩn trong `submission/policy.py`, thiết kế bộ luật burn-rate trong `submission/alerts.json`, và biên tập cấu trúc `submission/REPORT.md`.
- **Kiểm chứng:** Tự chạy toàn bộ kịch bản bằng `py lab.py all`, lưu mốc đối chứng trong `results/before/`, tự viết lệnh Python đối chiếu phân vị `p95` trên `results/baseline.requests.jsonl` và kiểm tra tính hợp lệ cuối cùng bằng `py -m labkit`.
