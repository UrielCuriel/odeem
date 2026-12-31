"""Utilities shared by the R0 cases.

Each case returns observed facts (not verdicts). The classification into
native / extension / workaround / not available is done by hand in
docs/research/R0-COMPARISON.md, citing these results.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import platform
import sys
import traceback
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from pymongo import MongoClient
from pymongo.monitoring import CommandListener

RS_URI = os.environ.get("R0_RS_URI", "mongodb://127.0.0.1:27117/?replicaSet=rs0")
SOLO_URI = os.environ.get("R0_SOLO_URI", "mongodb://127.0.0.1:27118/")
RESULTS = Path(__file__).resolve().parent.parent / "results"

_NOISE = {
    "hello", "ismaster", "ping", "endSessions", "buildInfo", "getMore",
    "listCollections", "listIndexes", "saslStart", "saslContinue",
}
_HIDDEN = {"lsid", "$clusterTime", "$db", "txnNumber", "$readPreference"}


class Recorder(CommandListener):
    """Keeps the commands that the driver really sends to the server."""

    def __init__(self) -> None:
        self.commands: list[dict[str, Any]] = []

    def started(self, event: Any) -> None:
        if event.command_name in _NOISE:
            return
        cmd = {k: v for k, v in event.command.items() if k not in _HIDDEN}
        cmd["$db"] = event.database_name
        self.commands.append(cmd)

    def succeeded(self, event: Any) -> None: ...

    def failed(self, event: Any) -> None: ...

    def drain(self) -> list[dict[str, Any]]:
        output, self.commands = self.commands, []
        return output


RECORDER = Recorder()


def clean(uri: str = RS_URI) -> MongoClient:
    """Drops the r0_* databases and returns a synchronous control client."""
    client: MongoClient = MongoClient(uri)
    for name in client.list_database_names():
        if name.startswith("r0_"):
            client.drop_database(name)
    return client


def attempt(fn: Any) -> str:
    """Runs fn and describes the result or the exception in one line."""
    try:
        return f"ok: {fn()!r}"[:400]
    except Exception as exc:  # noqa: BLE001 - the error is the finding
        return f"{type(exc).__name__}: {exc}"[:400]


async def aattempt(coro: Any) -> str:
    try:
        return f"ok: {await coro!r}"[:400]
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"[:400]


def capture_logs() -> list[str]:
    """Live list of the warnings (WARNING or above) that any library emits."""
    messages: list[str] = []

    class _List(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            messages.append(record.getMessage())

    logging.getLogger().addHandler(_List(level=logging.WARNING))
    return messages


CASES: dict[str, tuple[str, Any]] = {}


def case(code: str, title: str):
    def register(fn: Any) -> Any:
        CASES[code] = (title, fn)
        return fn

    return register


async def _one(fn: Any) -> Any:
    r = fn()
    return await r if inspect.isawaitable(r) else r


async def _all(solo: set[str]) -> dict[str, Any]:
    output: dict[str, Any] = {}
    for code, (title, fn) in CASES.items():
        if solo and code not in solo:
            continue
        RECORDER.drain()
        try:
            facts = await _one(fn)
        except Exception as exc:  # noqa: BLE001
            facts = {
                "CASE_ERROR": f"{type(exc).__name__}: {exc}"[:600],
                "trace": traceback.format_exc().splitlines()[-6:],
            }
        output[code] = {"title": title, "facts": facts}
    return output


def _v(package: str) -> str | None:
    try:
        return version(package)
    except PackageNotFoundError:
        return None


def run_cases(name: str, packages: list[str]) -> None:
    solo = set(sys.argv[1:])
    result = {
        "library": name,
        "environment": {
            "python": platform.python_version(),
            "os": platform.platform(),
            "mongodb": MongoClient(RS_URI).server_info()["version"],
            **{p: _v(p) for p in [*packages, "pymongo", "pydantic"]},
        },
        "cases": asyncio.run(_all(solo)),
    }
    text = json.dumps(result, indent=1, ensure_ascii=False, default=repr)
    if solo:
        print(text)
        return
    RESULTS.mkdir(exist_ok=True)
    (RESULTS / f"{name}.json").write_text(text + "\n", encoding="utf-8")
    failures = [c for c, r in result["cases"].items() if "CASE_ERROR" in r["facts"]]
    print(f"{name}: {len(result['cases'])} cases, failing themselves: {failures or 'none'}")
