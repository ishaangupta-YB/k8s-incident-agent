"""Minimal protobuf encoder for OTLP traces (``ExportTraceServiceRequest``), stdlib only.

OTLP over HTTP takes protobuf, and the Phoenix collector reliably accepts it, while JSON support
varies by version (ADR-027). Encoding the handful of messages we send by hand avoids the
opentelemetry SDK and protobuf runtime dependencies (CLAUDE.md: ask before adding one).
Field numbers follow ``opentelemetry/proto/trace/v1/trace.proto``,
``common/v1/common.proto``, ``resource/v1/resource.proto`` and
``collector/trace/v1/trace_service.proto``.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

VARINT, I64, LEN, I32 = 0, 1, 2, 5

SPAN_KIND_INTERNAL = 1
SPAN_KIND_CLIENT = 3
STATUS_UNSET, STATUS_OK, STATUS_ERROR = 0, 1, 2


def _varint(n: int) -> bytes:
    n &= (1 << 64) - 1  # int64 negatives as two's complement, as protobuf does
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _tag(num: int, wire: int) -> bytes:
    return _varint((num << 3) | wire)


def _len(num: int, payload: bytes) -> bytes:
    return _tag(num, LEN) + _varint(len(payload)) + payload


def _str(num: int, s: str) -> bytes:
    return _len(num, s.encode()) if s else b""


def _fixed64(num: int, n: int) -> bytes:
    return _tag(num, I64) + struct.pack("<Q", n)


def _uint(num: int, n: int) -> bytes:
    return _tag(num, VARINT) + _varint(n) if n else b""


def any_value(v: Any) -> bytes:
    """``AnyValue``: string 1, bool 2, int 3, double 4. Other types become strings."""
    if isinstance(v, bool):
        return _tag(2, VARINT) + _varint(int(v))
    if isinstance(v, int):
        return _tag(3, VARINT) + _varint(v)
    if isinstance(v, float):
        return _tag(4, I64) + struct.pack("<d", v)
    return _len(1, str(v).encode())


def key_value(k: str, v: Any) -> bytes:
    return _str(1, k) + _len(2, any_value(v))


def _attrs(num: int, attrs: dict[str, Any]) -> bytes:
    return b"".join(_len(num, key_value(k, v)) for k, v in attrs.items() if v is not None)


@dataclass
class SpanEvent:
    name: str
    time_ns: int
    attributes: dict[str, Any] = field(default_factory=dict)

    def encode(self) -> bytes:
        return _fixed64(1, self.time_ns) + _str(2, self.name) + _attrs(3, self.attributes)


@dataclass
class Span:
    trace_id: bytes
    span_id: bytes
    name: str
    start_ns: int
    end_ns: int
    parent_span_id: bytes = b""
    kind: int = SPAN_KIND_INTERNAL
    attributes: dict[str, Any] = field(default_factory=dict)
    events: list[SpanEvent] = field(default_factory=list)
    status_code: int = STATUS_UNSET
    status_message: str = ""

    def encode(self) -> bytes:
        status = _str(2, self.status_message) + _uint(3, self.status_code)
        return b"".join(
            [
                _len(1, self.trace_id),
                _len(2, self.span_id),
                _len(4, self.parent_span_id) if self.parent_span_id else b"",
                _str(5, self.name),
                _uint(6, self.kind),
                _fixed64(7, self.start_ns),
                _fixed64(8, max(self.end_ns, self.start_ns)),
                _attrs(9, self.attributes),
                *(_len(11, e.encode()) for e in self.events),
                _len(15, status) if status else b"",
            ]
        )


def export_request(
    resource: dict[str, Any], scope_name: str, scope_version: str, spans: list[Span]
) -> bytes:
    """``ExportTraceServiceRequest`` with one ResourceSpans and one ScopeSpans."""
    scope = _str(1, scope_name) + _str(2, scope_version)
    scope_spans = _len(1, scope) + b"".join(_len(2, s.encode()) for s in spans)
    resource_spans = _len(1, _attrs(1, resource)) + _len(2, scope_spans)
    return _len(1, resource_spans)


# -- decoding (tests and debugging only) ------------------------------------------------------


def decode(buf: bytes) -> list[tuple[int, int, Any]]:
    """Generic wire decode: ``[(field, wire_type, value)]``; LEN values stay bytes."""
    out: list[tuple[int, int, Any]] = []
    i = 0
    while i < len(buf):
        key, i = _read_varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == VARINT:
            v, i = _read_varint(buf, i)
        elif wire == I64:
            v, i = struct.unpack_from("<Q", buf, i)[0], i + 8
        elif wire == I32:
            v, i = struct.unpack_from("<I", buf, i)[0], i + 4
        elif wire == LEN:
            n, i = _read_varint(buf, i)
            v, i = buf[i : i + n], i + n
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.append((num, wire, v))
    return out


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = n = 0
    while True:
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7
