"""Utilidades compartidas por los casos R0.

Cada caso devuelve hechos observados (no veredictos). La clasificación en
nativo / extensión / workaround / no disponible se hace a mano en
docs/research/R0-COMPARATIVA.md, citando estos resultados.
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
RESULTADOS = Path(__file__).resolve().parent.parent / "resultados"

_RUIDO = {
    "hello", "ismaster", "ping", "endSessions", "buildInfo", "getMore",
    "listCollections", "listIndexes", "saslStart", "saslContinue",
}
_OCULTAR = {"lsid", "$clusterTime", "$db", "txnNumber", "$readPreference"}


class Grabadora(CommandListener):
    """Guarda los comandos que el driver envía de verdad al servidor."""

    def __init__(self) -> None:
        self.comandos: list[dict[str, Any]] = []

    def started(self, event: Any) -> None:
        if event.command_name in _RUIDO:
            return
        cmd = {k: v for k, v in event.command.items() if k not in _OCULTAR}
        cmd["$db"] = event.database_name
        self.comandos.append(cmd)

    def succeeded(self, event: Any) -> None: ...

    def failed(self, event: Any) -> None: ...

    def vaciar(self) -> list[dict[str, Any]]:
        salida, self.comandos = self.comandos, []
        return salida


GRABADORA = Grabadora()


def limpiar(uri: str = RS_URI) -> MongoClient:
    """Borra las bases r0_* y devuelve un cliente síncrono de control."""
    cliente: MongoClient = MongoClient(uri)
    for nombre in cliente.list_database_names():
        if nombre.startswith("r0_"):
            cliente.drop_database(nombre)
    return cliente


def intento(fn: Any) -> str:
    """Ejecuta fn y describe el resultado o la excepción en una línea."""
    try:
        return f"ok: {fn()!r}"[:400]
    except Exception as exc:  # noqa: BLE001 - el error es el dato
        return f"{type(exc).__name__}: {exc}"[:400]


async def aintento(coro: Any) -> str:
    try:
        return f"ok: {await coro!r}"[:400]
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"[:400]


def capturar_logs() -> list[str]:
    """Lista viva con los avisos (WARNING o más) que emita cualquier biblioteca."""
    mensajes: list[str] = []

    class _Lista(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            mensajes.append(record.getMessage())

    logging.getLogger().addHandler(_Lista(level=logging.WARNING))
    return mensajes


CASOS: dict[str, tuple[str, Any]] = {}


def caso(codigo: str, titulo: str):
    def registrar(fn: Any) -> Any:
        CASOS[codigo] = (titulo, fn)
        return fn

    return registrar


async def _uno(fn: Any) -> Any:
    r = fn()
    return await r if inspect.isawaitable(r) else r


async def _todos(solo: set[str]) -> dict[str, Any]:
    salida: dict[str, Any] = {}
    for codigo, (titulo, fn) in CASOS.items():
        if solo and codigo not in solo:
            continue
        GRABADORA.vaciar()
        try:
            hechos = await _uno(fn)
        except Exception as exc:  # noqa: BLE001
            hechos = {
                "ERROR_DEL_CASO": f"{type(exc).__name__}: {exc}"[:600],
                "traza": traceback.format_exc().splitlines()[-6:],
            }
        salida[codigo] = {"titulo": titulo, "hechos": hechos}
    return salida


def _v(paquete: str) -> str | None:
    try:
        return version(paquete)
    except PackageNotFoundError:
        return None


def ejecutar(nombre: str, paquetes: list[str]) -> None:
    solo = set(sys.argv[1:])
    resultado = {
        "biblioteca": nombre,
        "entorno": {
            "python": platform.python_version(),
            "so": platform.platform(),
            "mongodb": MongoClient(RS_URI).server_info()["version"],
            **{p: _v(p) for p in [*paquetes, "pymongo", "pydantic"]},
        },
        "casos": asyncio.run(_todos(solo)),
    }
    texto = json.dumps(resultado, indent=1, ensure_ascii=False, default=repr)
    if solo:
        print(texto)
        return
    RESULTADOS.mkdir(exist_ok=True)
    (RESULTADOS / f"{nombre}.json").write_text(texto + "\n", encoding="utf-8")
    fallos = [c for c, r in resultado["casos"].items() if "ERROR_DEL_CASO" in r["hechos"]]
    print(f"{nombre}: {len(resultado['casos'])} casos, con error propio: {fallos or 'ninguno'}")
