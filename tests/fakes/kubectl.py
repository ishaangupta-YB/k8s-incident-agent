"""Fake ``kubectl`` for the kind backend tests: no cluster, no subprocess, no network.

``FakeKubectl.exec`` has the ``Exec`` signature of ``app/tools/backends/kubectl.py``. It
serves objects from ``tests/fixtures/kind/`` (captured from a live kind cluster in the
bad-deploy state, plus a PodMetricsList from metrics-server), applies RFC 6902 JSON patches
in memory (``test``, ``add``, ``replace``), and keeps every argv for assertions. ``errors``
maps a verb to a canned failure; ``raw_error`` fails ``get --raw`` alone.
``pod_metrics = None`` acts as a cluster without metrics-server.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from app.tools.backends.kubectl import Completed, Kubectl

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "kind"
REJECTED = "The request is invalid: the server rejected our request due to an error in our request"


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text())


def _unescape(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def apply_patch(obj: dict[str, Any], ops: list[dict[str, Any]]) -> dict[str, Any]:
    """Minimal RFC 6902 for the ops the backend sends. Raises ValueError like a 422."""
    doc = copy.deepcopy(obj)
    for op in ops:
        *parents, last = [_unescape(t) for t in op["path"].split("/")[1:]]
        node: Any = doc
        for key in parents:
            node = node[int(key)] if isinstance(node, list) else node[key]
        key: Any = int(last) if isinstance(node, list) else last
        if op["op"] == "test":
            if node[key] != op["value"]:
                raise ValueError("test failed")
        elif op["op"] in ("add", "replace"):
            if op["op"] == "replace" and key not in node:
                raise ValueError("replace of a missing member")
            node[key] = copy.deepcopy(op["value"])
        else:
            raise ValueError(f"unsupported op {op['op']}")
    return doc


class FakeKubectl:
    def __init__(self) -> None:
        self.deployments: dict[str, dict[str, Any]] = {"api": load("bad_deploy_deployment.json")}
        self.replicasets: list[dict[str, Any]] = load("bad_deploy_replicasets.json")["items"]
        self.pods: list[dict[str, Any]] = load("bad_deploy_pods.json")["items"]
        self.events: list[dict[str, Any]] = load("bad_deploy_events.json")["items"]
        self.pod_metrics: list[dict[str, Any]] | None = load("bad_deploy_pod_metrics.json")["items"]
        self.raw_error: str | None = None
        self.logs: dict[str, str] = {}
        self.errors: dict[str, str] = {}
        self.calls: list[list[str]] = []
        self.patches: list[list[dict[str, Any]]] = []

    def client(self, kubeconfig: str = ".kube/agent.kubeconfig") -> Kubectl:
        return Kubectl(kubeconfig, exec_fn=self.exec)

    def verbs(self) -> list[str]:
        return [c[3] for c in self.calls]

    @staticmethod
    def _flag(args: list[str], name: str) -> str | None:
        for a in args:
            if a.startswith(f"--{name}="):
                return a.split("=", 1)[1]
        return None

    @staticmethod
    def _ok(data: Any) -> Completed:
        return Completed(0, json.dumps(data), "")

    @staticmethod
    def _err(stderr: str) -> Completed:
        return Completed(1, "", stderr)

    def _match(self, items: list[dict[str, Any]], selector: str | None) -> list[dict[str, Any]]:
        if not selector:
            return items
        want = dict(term.split("=", 1) for term in selector.split(","))
        return [
            i for i in items
            if all((i["metadata"].get("labels") or {}).get(k) == v for k, v in want.items())
        ]  # fmt: skip

    def _raw(self, url: str) -> Completed:
        """``kubectl get --raw`` for the metrics.k8s.io pod list, the one raw path we use."""
        if self.raw_error is not None:
            return self._err(self.raw_error)
        parts = urlsplit(url)
        segs = parts.path.strip("/").split("/")
        if segs[:3] != ["apis", "metrics.k8s.io", "v1beta1"] or segs[-1] != "pods":
            return self._err(f"error: unexpected raw path {url!r} for the fake")
        if self.pod_metrics is None:
            return self._err("Error from server (NotFound): the server could not find the "
                             "requested resource")  # fmt: skip
        selector = (parse_qs(parts.query).get("labelSelector") or [None])[0]
        items = self.pod_metrics if segs[4] == "demo" else []
        data = {"kind": "PodMetricsList", "apiVersion": "metrics.k8s.io/v1beta1",
                "metadata": {}, "items": self._match(items, selector)}  # fmt: skip
        return Completed(0, json.dumps(data), "")

    async def exec(self, argv: list[str], timeout_s: float) -> Completed:
        self.calls.append(argv)
        args = argv[3:]
        verb = args[0]
        if verb in self.errors:
            return self._err(self.errors[verb])
        ns = self._flag(args, "namespace")
        if verb == "get" and args[1].startswith("--raw="):
            return self._raw(args[1].split("=", 1)[1])
        if verb == "get":
            kind = args[1]
            if kind == "deployment":
                dep = self.deployments.get(args[2])
                if dep is None or ns != "demo":
                    return self._err(
                        f'Error from server (NotFound): deployments.apps "{args[2]}" not found'
                    )
                return self._ok(dep)
            items = {"replicasets": self.replicasets, "pods": self.pods, "events": self.events}[
                kind
            ]
            if ns != "demo":
                return self._ok({"items": []})
            return self._ok({"items": self._match(items, self._flag(args, "selector"))})
        if verb == "logs":
            pod = args[1]
            if pod not in self.logs:
                return self._err(
                    f'error from server (NotFound): pods "{pod}" not found in namespace "demo"'
                )
            return Completed(0, self.logs[pod], "")
        if verb == "patch":
            name = args[2]
            ops = json.loads(self._flag(args, "patch") or "[]")
            self.patches.append(ops)
            try:
                new = apply_patch(self.deployments[name], ops)
            except (ValueError, KeyError, IndexError):
                return self._err(REJECTED)
            if "--dry-run=server" not in args:
                if new["spec"] != self.deployments[name]["spec"]:
                    new["metadata"]["generation"] += 1
                self.deployments[name] = new
            return self._ok(new)
        return self._err(f"error: unknown command {verb!r} for the fake")
