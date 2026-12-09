"""Secret redaction (E19). Runs at the tool boundary before storage, model calls and memory."""

from __future__ import annotations

import pytest

from app.redact import REDACTED, redact, redact_obj

PEM = (
    "-----BEGIN RSA PRIVATE KEY-----\n"
    "MIIEowIBAAKCAQEAu1SU1LfVLPHCozMxH2Mo4lgOEePzNm0tRgeLezV6ffAt0gun\n"
    "VTLw7onLRnrq0/IzW7yWR7QkrmBL7jTKEn5u+qKhbwKfBstIs+bMY2Zkp18gnTxK\n"
    "-----END RSA PRIVATE KEY-----"
)


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("init s3 client access_key=AKIAIOSFODNN7EXAMPLE region=x", "AKIAIOSFODNN7EXAMPLE"),
        ("using AKIAIOSFODNN7EXAMPLE for uploads", "AKIAIOSFODNN7EXAMPLE"),
        ("Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig-_x", "eyJhbGciOi"),
        ("curl -H 'authorization: basic dXNlcjpwYXNz'", "dXNlcjpwYXNz"),
        (f"key material:\n{PEM}\ndone", "MIIEowIBAAKCAQEA"),
        ("contact oncall@example.com for access", "oncall@example.com"),
        ("connected to 10.244.1.17:6379", "10.244.1.17"),
        ("password=hunter2 user=bob", "hunter2"),
        ('DB_PASSWORD: "s3cr3t value"', "s3cr3t value"),
        ("api_key='abc123def'", "abc123def"),
        ('{"client_secret": "zzz-top"}', "zzz-top"),
        ("token=ghp_abcdefghijklmnop&next=1", "ghp_abcdefghijklmnop"),
        ("REDIS_URL=redis://admin:pa55word@redis:6379/0", "pa55word"),
        ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
    ],
)
def test_redaction(text: str, secret: str) -> None:
    out = redact(text)
    assert secret not in out, out
    assert REDACTED in out


def test_redaction_unterminated_private_key() -> None:
    out = redact("log tail\n-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0B\nAAAA")
    assert "MIIEvQIBADANBgkqhkiG9w0B" not in out
    assert out.startswith("log tail\n")


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-09T09:58:01.113Z INFO  config: REDIS_URL=redis://redis:6379/0 ALLOC_MB=256",
        "registry.local/demo-api:2.0.0 restarts=5 exit_code=137",
        "NAME  READY  STATUS  RESTARTS  AGE\napi-7c6d8f9b5-x2k4p  0/1  CrashLoopBackOff  4  9m",
        "monotonic version 1.4.2 and 2.0.0-rc1",
    ],
)
def test_redaction_keeps_ordinary_text(text: str) -> None:
    assert redact(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "password=hunter2 Bearer abc.def AKIAIOSFODNN7EXAMPLE x@y.io 192.168.0.1",
        f"{PEM}\ntoken: 'q' secret=\"w\" redis://u:p@h:1",
    ],
)
def test_redaction_is_idempotent(text: str) -> None:
    once = redact(text)
    assert redact(once) == once


def test_redact_obj_walks_structures() -> None:
    obj = {"msg": "password=x", "items": ["a@b.co", 3], "nested": {"ip": "8.8.8.8"}}
    out = redact_obj(obj)
    assert "x" not in out["msg"].split("=")[1]
    assert out["items"][1] == 3
    assert "8.8.8.8" not in out["nested"]["ip"]
    assert obj["msg"] == "password=x"  # input untouched
