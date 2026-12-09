"""Kind tier wiring: backend choice in services, the registry boundary over KindBackend, and
the demo app's log format as the kind error_rate source."""

from __future__ import annotations

import importlib.util
import io
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from app.contracts.tools import ToolContext, ToolName
from app.tools.backends.kind import KindBackend
from app.tools.backends.kind_metrics import parse_requests
from app.tools.registry import Registry
from tests.fakes.kubectl import FakeKubectl
from tests.helpers_tools import MemoryBlobStore
from tests.p2_helpers import services_for

ROOT = Path(__file__).resolve().parent.parent


def test_services_pick_the_kind_backend(tmp_path: Path) -> None:
    kubeconfig = tmp_path / "agent.kubeconfig"
    kubeconfig.write_text("apiVersion: v1\nkind: Config\n")
    s = services_for(tmp_path, BACKEND="kind", AGENT_KUBECONFIG=str(kubeconfig))
    assert isinstance(s.backend, KindBackend)
    assert s.backend.kubectl.kubeconfig == str(kubeconfig)


def test_kind_without_a_kubeconfig_fails_at_startup(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="make up"):
        services_for(tmp_path, BACKEND="kind", AGENT_KUBECONFIG=str(tmp_path / "missing"))


async def test_registry_wraps_kind_logs_as_untrusted() -> None:
    fake = FakeKubectl()
    fake.logs["api-6569bfcbc-hggft"] = "warming cache\nAKIAIOSFODNN7EXAMPLE\n"
    registry = Registry(KindBackend("k", kubectl=fake.client()), MemoryBlobStore())
    ctx = ToolContext(run_id="run_1", step=1, tool_call_id="tc_run_1_1_0", idem_key="i")
    args = registry.validate(ToolName.GET_LOGS, {"ns": "demo", "pod": "api-6569bfcbc-hggft"})
    res = await registry.execute(ToolName.GET_LOGS, args, ctx)
    assert res.ok and res.trust == "untrusted" and res.source == "logs:demo/api-6569bfcbc-hggft"
    assert "AKIAIOSFODNN7EXAMPLE" not in res.content
    gone = registry.validate(ToolName.GET_LOGS, {"ns": "demo", "pod": "api-gone-1"})
    res = await registry.execute(ToolName.GET_LOGS, gone, ctx)
    assert not res.ok and res.error_class == "not_found" and res.retryable


def test_demo_app_log_lines_parse_as_traffic() -> None:
    spec = importlib.util.spec_from_file_location("demo_server", ROOT / "kind/demo-app/server.py")
    assert spec and spec.loader
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    buf = io.StringIO()
    with redirect_stdout(buf):
        server.log("INFO", "GET /api/items 200 3ms")
        server.log("INFO", "GET /api/cart 503 1ms (redis unavailable)")
        server.log("INFO", "GET /healthz 503 1ms (redis unavailable)")
        server.log("WARN", "GET http://api:8080/api/items error <urlopen error refused> 2ms")
        server.log("WARN", server.PLANTED)
    reqs = parse_requests(buf.getvalue())
    assert [ok for _, ok in reqs] == [True, False, False]
