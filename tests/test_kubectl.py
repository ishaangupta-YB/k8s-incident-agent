"""The kubectl runner: argv only, agent kubeconfig, error classes (invariant 6)."""

from __future__ import annotations

import asyncio
import inspect
import os

import pytest

from app.contracts.tools import ToolError, ToolErrorClass
from app.tools.backends import kubectl as kmod
from app.tools.backends.kubectl import Completed, Kubectl, classify


@pytest.mark.parametrize(
    ("stderr", "cls", "retryable"),
    [
        ('Error from server (NotFound): deployments.apps "x" not found', "not_found", False),
        (
            'Error from server (Forbidden): pods is forbidden: User "system:serviceaccount:'
            'incident-agent:incident-agent" cannot delete resource "pods"',
            "permanent",
            False,
        ),
        ("error: You must be logged in to the server (Unauthorized)", "permanent", False),
        ("Error from server (Conflict): the object has been modified", "transient", True),
        (
            "Unable to connect to the server: dial tcp 127.0.0.1:6443: connect: connection refused",
            "transient",
            True,
        ),
        ("Error from server (InternalError): an error on the server", "transient", True),
        ("Error from server (ServiceUnavailable): the server is unavailable", "transient", True),
        (
            "Error from server (Timeout): the server was unable to return a response",
            "transient",
            True,
        ),
        ("net/http: TLS handshake timeout", "transient", True),
        (
            'Error from server (BadRequest): container "api" in pod "p" is waiting to start: '
            "ContainerCreating",
            "transient",
            True,
        ),
        (
            'Error from server (BadRequest): container "api" in pod "p" is waiting to start: '
            "trying and failing to pull image",
            "permanent",
            False,
        ),
        (
            'Error from server (BadRequest): previous terminated container "api" in pod "p" not '
            "found",
            "permanent",
            False,
        ),
        (
            'Error from server (BadRequest): Unable to find "/v1, Resource=pods" that match label '
            "selector \"app in ((\": unable to parse requirement: found '(', expected: ','",
            "invalid_args",
            False,
        ),
        (
            'The Deployment "api" is invalid: spec.template.spec.containers[0].resources.requests: '
            "Invalid value: must be less than or equal to memory limit",
            "invalid_args",
            False,
        ),
        ("something unexpected", "permanent", False),
        ("", "permanent", False),
    ],
)
def test_classify_maps_kubectl_errors(stderr: str, cls: str, retryable: bool) -> None:
    err = classify(stderr)
    assert err.error_class == ToolErrorClass(cls)
    assert err.retryable is retryable
    assert err.message


def test_forbidden_says_rbac() -> None:
    assert classify("Error from server (Forbidden): secrets is forbidden").message.startswith(
        "refused by RBAC"
    )


def test_error_message_is_bounded() -> None:
    assert len(classify("x" * 5000).message) <= kmod.MAX_ERROR_CHARS


async def test_argv_carries_the_agent_kubeconfig_and_a_request_timeout() -> None:
    seen: list[list[str]] = []

    async def fake(argv: list[str], timeout_s: float) -> Completed:
        seen.append(argv)
        return Completed(0, '{"items": []}', "")

    k = Kubectl(".kube/agent.kubeconfig", exec_fn=fake)
    assert await k.json(["get", "pods", "--namespace=demo"]) == {"items": []}
    assert seen == [[
        "kubectl", "--kubeconfig=.kube/agent.kubeconfig", "--request-timeout=10s",
        "get", "pods", "--namespace=demo", "-o", "json",
    ]]  # fmt: skip


async def test_nonzero_exit_raises_the_classified_error() -> None:
    async def fake(argv: list[str], timeout_s: float) -> Completed:
        return Completed(1, "", 'Error from server (NotFound): pods "p" not found')

    with pytest.raises(ToolError) as e:
        await Kubectl("k", exec_fn=fake).run(["get", "pod", "p"])
    assert e.value.error_class is ToolErrorClass.NOT_FOUND


async def test_timeout_is_transient_and_missing_binary_is_permanent() -> None:
    async def slow(argv: list[str], timeout_s: float) -> Completed:
        raise TimeoutError

    async def missing(argv: list[str], timeout_s: float) -> Completed:
        raise FileNotFoundError("kubectl")

    with pytest.raises(ToolError) as e:
        await Kubectl("k", exec_fn=slow).run(["get", "pods"])
    assert (e.value.error_class, e.value.retryable) == (ToolErrorClass.TRANSIENT, True)
    with pytest.raises(ToolError) as e:
        await Kubectl("k", exec_fn=missing).run(["get", "pods"])
    assert e.value.error_class is ToolErrorClass.PERMANENT


async def test_bad_json_is_transient() -> None:
    async def fake(argv: list[str], timeout_s: float) -> Completed:
        return Completed(0, "not json", "")

    with pytest.raises(ToolError) as e:
        await Kubectl("k", exec_fn=fake).json(["get", "pods"])
    assert e.value.error_class is ToolErrorClass.TRANSIENT


async def test_subprocess_exec_uses_an_argv_list_without_kubeconfig_env(monkeypatch) -> None:
    captured: dict = {}

    class Proc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"ok", b""

    async def fake_exec(*argv, **kwargs):
        captured["argv"], captured["kwargs"] = argv, kwargs
        return Proc()

    monkeypatch.setenv("KUBECONFIG", "/root/.kube/config")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    done = await kmod.subprocess_exec(["kubectl", "version"], 5)
    assert done == Completed(0, "ok", "")
    assert captured["argv"] == ("kubectl", "version")
    assert "shell" not in captured["kwargs"]
    assert "KUBECONFIG" not in captured["kwargs"]["env"]
    assert os.environ["KUBECONFIG"]  # the process env itself is untouched


def test_no_shell_anywhere_in_the_kind_backend() -> None:
    from app.tools.backends import kind, kind_metrics, kind_patch, kind_render

    for mod in (kmod, kind, kind_metrics, kind_patch, kind_render):
        src = inspect.getsource(mod)
        assert "shell=True" not in src
        assert "create_subprocess_shell" not in src
        assert "os.system" not in src
