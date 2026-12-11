"""Weather tool service instrumented with OpenTelemetry (configured via OTEL_* env vars)."""
from __future__ import annotations

import time
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Status, StatusCode


def init_tracing() -> None:
    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)


init_tracing()

app = FastAPI(title="Weather Tool Service")
FastAPIInstrumentor.instrument_app(app)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/weather")
def get_weather(location: str = "Hanoi", fault: str | None = None):
    span = trace.get_current_span()
    span.set_attribute("tool.name", "get_weather")
    span.set_attribute("tool.args.location", location)

    if fault == "tool_error":
        err = RuntimeError("Simulated weather provider 500 error")
        span.record_exception(err)
        span.set_status(Status(StatusCode.ERROR, str(err)))
        return JSONResponse(status_code=500, content={"error": "weather_provider_error"})

    if fault == "tool_timeout":
        time.sleep(3.0)

    time.sleep(0.05)
    return {"location": location, "temperature": "28C", "condition": "Sunny"}
