"""Export finished runs from the event log to an OTLP collector (Phoenix by default).

    uv run python scripts/otel_export.py [RUN_ID ...]   # no ids: every finished run

Reads DB_PATH and OTEL_EXPORTER_OTLP_ENDPOINT like the app (ADR-027). Traces are a projection of
the event log, so a run can be exported again at any time; the trace id is derived from the run
id, so a collector sees the same trace each time.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import load_settings  # noqa: E402
from app.otel import OtelExporter  # noqa: E402
from app.store import Store  # noqa: E402


async def main(run_ids: list[str]) -> int:
    settings = load_settings()
    store = Store(settings.db_path)
    exporter = OtelExporter(
        store, settings.otel_endpoint, capture_content=settings.otel_capture_content
    )
    if not run_ids:
        run_ids = [s.run_id for s in await store.list_runs(1000) if s.terminal]
    ok = 0
    for rid in run_ids:
        sent = await exporter.export_run(rid)
        ok += sent
        print(f"{rid}: {'sent' if sent else 'FAILED'}")
    await store.close()
    print(f"{ok}/{len(run_ids)} runs exported to {settings.otel_endpoint}")
    return 0 if ok == len(run_ids) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
