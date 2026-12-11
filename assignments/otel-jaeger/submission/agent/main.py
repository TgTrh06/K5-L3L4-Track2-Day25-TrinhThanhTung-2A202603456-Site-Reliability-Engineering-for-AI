"""AI Agent service with W3C Trace Context propagation, retry/backoff/jitter, PII scrubbing, and GenAI semconv."""
from __future__ import annotations

import os
import random
import re
import time
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import SpanKind, Status, StatusCode

TOOL_BASE_URL = os.getenv("WEATHER_TOOL_URL", "http://weather-tool-service:8001")
TOOL_TIMEOUT_S = 1.0
MAX_TOOL_ATTEMPTS = 3  # 1 initial + 2 retries

PII_PATTERNS = (
    ("EMAIL", re.compile(r"[\w.\-+]+@[\w.\-]+\.\w+")),
    ("PHONE", re.compile(r"(?:\+84|0)\d{9,10}\b")),
    ("CCCD", re.compile(r"\b\d{12}\b")),
)


def scrub_pii(text: str) -> str:
    """Redact emails, phone numbers, and ID numbers before recording in telemetry."""
    out = text
    for label, pattern in PII_PATTERNS:
        out = pattern.sub(f"[REDACTED_{label}]", out)
    return out


def init_tracing() -> trace.Tracer:
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    return trace.get_tracer("ai.agent.tracer")


tracer = init_tracing()
app = FastAPI(title="AI Agent Service")
FastAPIInstrumentor.instrument_app(app)


class ToolRetryableError(RuntimeError):
    """Raised on 5xx responses from the weather tool."""


class ToolTimeoutError(TimeoutError):
    """Raised when the weather tool exceeds client timeout."""


def call_weather_tool(location: str, fault: str | None) -> dict[str, Any]:
    """Call weather-tool-service over HTTP with exponential backoff, full jitter, and cap."""
    base_delay = 0.08
    max_delay = 0.4

    for attempt in range(MAX_TOOL_ATTEMPTS):
        url = f"{TOOL_BASE_URL}/weather"
        params = {"location": location}
        if fault in ("tool_error", "tool_timeout"):
            params["fault"] = fault

        with tracer.start_as_current_span("GET /weather", kind=SpanKind.CLIENT) as span:
            span.set_attribute("http.request.method", "GET")
            span.set_attribute("url.full", url)
            if attempt > 0:
                span.set_attribute("http.request.resend_count", attempt)

            headers: dict[str, str] = {}
            propagate.inject(headers)

            try:
                resp = httpx.get(url, params=params, headers=headers, timeout=TOOL_TIMEOUT_S)
                span.set_attribute("http.response.status_code", resp.status_code)
                if 500 <= resp.status_code < 600:
                    err = ToolRetryableError(f"Weather tool returned HTTP {resp.status_code}")
                    span.record_exception(err)
                    span.set_status(Status(StatusCode.ERROR, str(err)))
                    if attempt == MAX_TOOL_ATTEMPTS - 1:
                        raise err
                else:
                    resp.raise_for_status()
                    return resp.json()
            except httpx.TimeoutException as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, "Weather tool request timed out"))
                raise ToolTimeoutError(str(exc)) from exc
            except httpx.RequestError as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                if attempt == MAX_TOOL_ATTEMPTS - 1:
                    raise ToolRetryableError(str(exc)) from exc

        backoff = min(max_delay, base_delay * (2 ** attempt))
        time.sleep(random.uniform(0.0, backoff))

    raise ToolRetryableError("Exhausted tool retries")


def call_llm(sanitized_query: str, weather: dict[str, Any], fault: str | None) -> str:
    """Mock LLM invocation following OTel GenAI semantic conventions."""
    model_name = "demo-model"
    with tracer.start_as_current_span(f"chat {model_name}") as span:
        span.set_attribute("gen_ai.operation.name", "chat")
        span.set_attribute("gen_ai.provider.name", "anthropic")
        span.set_attribute("gen_ai.request.model", model_name)
        span.set_attribute("gen_ai.usage.input_tokens", max(10, len(sanitized_query) // 4 + 20))

        if fault == "llm_error":
            err = RuntimeError("Mock LLM upstream failure")
            span.record_exception(err)
            span.set_status(Status(StatusCode.ERROR, str(err)))
            span.set_attribute("gen_ai.usage.output_tokens", 0)
            raise err

        time.sleep(0.12)
        span.set_attribute("gen_ai.usage.output_tokens", 42)
        span.set_status(Status(StatusCode.OK))
        return (
            f"Thời tiết tại {weather.get('location', 'Hanoi')}: "
            f"{weather.get('temperature', '28C')}, {weather.get('condition', 'Sunny')}."
        )


@app.get("/health")
def health():
    return {"ok": True}


@app.post("/chat")
async def chat(request: Request):
    body = await request.json()
    raw_query = str(body.get("query") or "Thời tiết Hà Nội thế nào?")
    fault = body.get("fault")

    safe_query = scrub_pii(raw_query)
    current_span = trace.get_current_span()
    current_span.set_attribute("app.query_length", len(raw_query))
    current_span.set_attribute("app.query_sanitized", safe_query)

    try:
        weather = call_weather_tool(location="Hanoi", fault=fault)
    except ToolTimeoutError:
        return JSONResponse(status_code=504, content={"error": "tool_timeout"})
    except ToolRetryableError:
        return JSONResponse(status_code=503, content={"error": "tool_unavailable"})

    try:
        answer = call_llm(sanitized_query=safe_query, weather=weather, fault=fault)
    except RuntimeError:
        return JSONResponse(status_code=502, content={"error": "llm_error"})

    return {"status": "success", "response": answer}
