"""``kubectl`` runner for the kind backend (CLAUDE.md invariant 6).

Every call is ``asyncio.create_subprocess_exec`` with an argv list, the agent kubeconfig and a
request timeout. No shell, no string commands, no inherited ``KUBECONFIG``. Values go in
``--flag=value`` form so a value can never be read as a flag. A failed call raises
:class:`ToolError` with an error class from :func:`classify`. Stderr is cut to a few hundred
characters; the registry redacts it at the tool boundary like any other output.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.contracts.tools import ToolError, ToolErrorClass

log = logging.getLogger(__name__)

MAX_ERROR_CHARS = 400


@dataclass(frozen=True)
class Completed:
    returncode: int
    stdout: str
    stderr: str


Exec = Callable[[list[str], float], Awaitable[Completed]]
"""Runs one argv with a timeout in seconds. Tests replace it with a fake kubectl."""


async def subprocess_exec(argv: list[str], timeout_s: float) -> Completed:
    env = {k: v for k, v in os.environ.items() if k != "KUBECONFIG"}
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout_s)
    except BaseException:  # timeout or cancellation: never leave kubectl running
        if proc.returncode is None:
            proc.kill()
            await asyncio.shield(proc.wait())
        raise
    code = proc.returncode if proc.returncode is not None else -1
    return Completed(code, out.decode(errors="replace"), err.decode(errors="replace"))


_TRANSIENT = re.compile(
    r"\((InternalError|ServiceUnavailable|Timeout|TooManyRequests|Conflict)\)"
    r"|Unable to connect to the server|connection refused|connection reset|i/o timeout"
    r"|TLS handshake timeout|context deadline exceeded|unexpected EOF|http2: "
    r"|the server is currently unable|the object has been modified"
    r"|is waiting to start: (ContainerCreating|PodInitializing)",
    re.IGNORECASE,
)
_INVALID = re.compile(
    r"\((Invalid|UnprocessableEntity)\)|unable to parse requirement|found '.*', expected"
    r"|invalid label selector|is invalid:",
    re.IGNORECASE,
)


def short(text: str) -> str:
    text = " ".join(text.strip().split())
    text = re.sub(r"^error: ", "", text)
    return text if len(text) <= MAX_ERROR_CHARS else text[: MAX_ERROR_CHARS - 3] + "..."


def classify(stderr: str) -> ToolError:
    """Map a failed kubectl call to a ``ToolErrorClass``. Order matters: an RBAC refusal or a
    missing object is never retried, a timeout or a conflict is (``retryable``)."""
    msg = short(stderr) or "kubectl failed with no error output"
    if "(NotFound)" in stderr:
        return ToolError(ToolErrorClass.NOT_FOUND, msg)
    if "(Forbidden)" in stderr or "(Unauthorized)" in stderr:
        return ToolError(ToolErrorClass.PERMANENT, f"refused by RBAC: {msg}")
    if _TRANSIENT.search(stderr):
        return ToolError(ToolErrorClass.TRANSIENT, msg, retryable=True)
    if _INVALID.search(stderr):
        return ToolError(ToolErrorClass.INVALID_ARGS, msg)
    return ToolError(ToolErrorClass.PERMANENT, msg)


class Kubectl:
    """Runs ``kubectl --kubeconfig <path> --request-timeout=<t> <args>``."""

    def __init__(
        self,
        kubeconfig: str,
        *,
        binary: str = "kubectl",
        request_timeout_s: int = 10,
        exec_fn: Exec | None = None,
    ) -> None:
        self.kubeconfig = kubeconfig
        self.binary = binary
        self.request_timeout_s = request_timeout_s
        self._exec = exec_fn or subprocess_exec

    def argv(self, args: list[str]) -> list[str]:
        return [
            self.binary,
            f"--kubeconfig={self.kubeconfig}",
            f"--request-timeout={self.request_timeout_s}s",
            *args,
        ]

    async def run(self, args: list[str]) -> str:
        argv = self.argv(args)
        try:
            done = await self._exec(argv, self.request_timeout_s + 5.0)
        except TimeoutError:
            raise ToolError(
                ToolErrorClass.TRANSIENT,
                f"timeout: kubectl did not finish within {self.request_timeout_s + 5}s",
                retryable=True,
            ) from None
        except FileNotFoundError:
            raise ToolError(
                ToolErrorClass.PERMANENT, f"kubectl not found ({self.binary}); see README"
            ) from None
        if done.returncode != 0:
            err = classify(done.stderr or done.stdout)
            log.info("kubectl_failed verb=%s class=%s", args[0] if args else "", err.error_class)
            raise err
        return done.stdout

    async def json(self, args: list[str]) -> dict[str, Any]:
        out = await self.run([*args, "-o", "json"])
        try:
            data = json.loads(out)
        except json.JSONDecodeError as e:
            raise ToolError(ToolErrorClass.TRANSIENT, f"kubectl returned bad JSON: {e}") from e
        if not isinstance(data, dict):
            raise ToolError(ToolErrorClass.PERMANENT, "kubectl returned JSON that is not an object")
        return data
