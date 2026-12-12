"""분산 추적 (Task 6i) — 거래가 아니라 **틱(재생 1초분 묶음) 하나를 추적 하나**로 잡는다.

    tick.publish (api, 재생기) → tick.score (scorer) → tick.apply (api, watermark 갱신) → tick.broadcast (api, WebSocket)

- 이어 주는 것은 **시각 표지(mark) 메시지의 Kafka 헤더 `traceparent`**(W3C Trace Context) 하나다.
  거래 · 경보 메시지에는 헤더를 넣지 않는다 — 하루 43만 건마다 추적하면 추적 데이터가 서비스보다 커진다.
  그래서 aiokafka 자동 계측(모든 메시지에 헤더를 넣음)은 쓰지 않고 헤더를 직접 넣고 뺀다.
- `WHITEEYE_TRACING=on`일 때만 켠다(기본 off, compose에서만 on). 꺼져 있으면 OpenTelemetry의 no-op
  tracer가 돌아 스팬도 헤더도 생기지 않는다.
- 보내는 곳은 OTLP/HTTP. 주소는 표준 환경 변수 `OTEL_EXPORTER_OTLP_ENDPOINT`(compose: http://tempo:4318).
- 전역 TracerProvider를 바꾸지 않고 이 모듈 안에만 둔다 — 테스트가 메모리 exporter로 몇 번이고 다시 켤 수 있게.
"""
from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator, Mapping

from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

ENV = "WHITEEYE_TRACING"
HEADER = "traceparent"
_PROPAGATOR = TraceContextTextMapPropagator()
_NOOP = trace.NoOpTracer()
_provider = None


def enabled() -> bool:
    return os.environ.get(ENV, "off").strip().lower() in ("on", "1", "true")


def setup(service_name: str, exporter=None) -> None:
    """추적을 켠다. 꺼져 있으면 아무것도 안 한다. 이미 켜져 있으면 그대로 둔다(테스트의 메모리 exporter 유지).

    exporter: 테스트용(InMemorySpanExporter, 바로 내보냄). 없으면 OTLP/HTTP로 묶어 보낸다.
    """
    global _provider
    if not enabled() or _provider is not None:
        return
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if exporter is None:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    else:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    _provider = provider


def reset() -> None:
    """끈다 (테스트 정리용). 남은 스팬을 내보내고 provider를 버린다."""
    global _provider
    if _provider is not None:
        _provider.shutdown()
    _provider = None


def provider():
    return _provider


def tracer() -> trace.Tracer:
    return _provider.get_tracer("whiteeye_be") if _provider is not None else _NOOP


def has_parent(headers: Mapping[str, str] | None) -> bool:
    return bool(headers) and HEADER in headers


@contextlib.contextmanager
def span(name: str, parent: Mapping[str, str] | trace.Span | None = None, start_time: int | None = None,
         **attrs) -> Iterator[trace.Span]:
    """parent: 받은 메시지 헤더(dict) 또는 같은 프로세스의 부모 스팬. 없으면 지금 문맥(없으면 새 추적)."""
    if isinstance(parent, trace.Span):
        ctx = trace.set_span_in_context(parent)
    elif parent is not None:
        ctx = _PROPAGATOR.extract(dict(parent))
    else:
        ctx = None
    with tracer().start_as_current_span(name, context=ctx, start_time=start_time,
                                        attributes={k: v for k, v in attrs.items() if v is not None}) as s:
        yield s


def inject() -> dict[str, str]:
    """지금 스팬을 이을 헤더. 추적이 꺼져 있거나 스팬이 없으면 빈 dict."""
    carrier: dict[str, str] = {}
    _PROPAGATOR.inject(carrier)
    return carrier


def exemplar() -> dict[str, str] | None:
    """Prometheus 히스토그램 exemplar — 지금 스팬의 trace_id. Grafana가 이 값으로 Tempo 추적을 연다."""
    sc = trace.get_current_span().get_span_context()
    if not sc.is_valid or not sc.trace_flags.sampled:
        return None
    return {"trace_id": format(sc.trace_id, "032x")}


def instrument_fastapi(app) -> None:
    """HTTP 요청 스팬 (켜져 있을 때만). /metrics(5초마다 긁음) · WebSocket(오래 열림)은 뺀다."""
    if _provider is None:
        return
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    FastAPIInstrumentor.instrument_app(app, tracer_provider=_provider, excluded_urls="metrics,ws/")
