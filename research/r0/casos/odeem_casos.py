"""Casos R0 para el prototipo P0 de Odeem (packages/odeem, PR 1), con el mismo arnés."""

import asyncio
from datetime import datetime, timezone
from typing import Annotated, Any

from odeem import (
    Attr, BsonName, OdeemContext, Contract, CreatedAt, Embedded, Generated, Id, Internal, Model,
    UpdatedAt, default, default_factory, metadata, transaction,
)
from pydantic import Field
from pymongo import AsyncMongoClient

from comun import GRABADORA, RS_URI, SOLO_URI, aintento, caso, ejecutar, intento, limpiar


class Meta(Embedded):
    source: Attr[str] = default("web")
    rating: Attr[int] = default(0)


class Note(Model, collection="notes"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[Annotated[str, Field(min_length=1, max_length=80)]]
    body: Attr[str] = default("")
    internal_tag: Attr[Annotated[str, Internal(), BsonName("itag")]] = default("default")
    status: Attr[str] = default("new")
    meta: Attr[Meta] = default_factory(Meta)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]


class NoteCreate(Contract[Note]):
    title: str
    body: str


CONTROL: Any = None
CLIENTE: Any = None
AHORA = datetime(2026, 1, 1, tzinfo=timezone.utc)


def preparar() -> Any:
    global CONTROL, CLIENTE
    CONTROL = limpiar()
    if CLIENTE is None:
        CLIENTE = AsyncMongoClient(RS_URI, event_listeners=[GRABADORA], tz_aware=True)
    GRABADORA.vaciar()
    return CONTROL["r0_a"]


async def nueva(titulo: str, etiqueta: str = "default") -> Note:
    return await Note.insert(NoteCreate(title=titulo, body="b"), internal_tag=etiqueta)


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
def r01() -> dict:
    v = {"id": Id(), "created_at": AHORA, "updated_at": AHORA}
    return {"valido": intento(lambda: Note(title="Hola", **v)), "invalido": intento(lambda: Note(title="", **v))}


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {"descriptor": intento(lambda: metadata(Note).fields["internal_tag"]) }


@caso("R03", "Contratos en FastAPI")
def r03() -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/notes")
    def crear(n: NoteCreate) -> dict[str, str]:
        return {"title": n.title}

    c = TestClient(app)
    ok = {"title": "a", "body": "b"}

    def interno() -> Any:
        class Mala(Contract[Note]):
            internal_tag: str
        return Mala

    return {"valido": c.post("/notes", json=ok).status_code,
            "restriccion_heredada": c.post("/notes", json={**ok, "title": ""}).status_code,
            "campo_interno": c.post("/notes", json={**ok, "internal_tag": "x"}).status_code,
            "declarar_campo_interno": intento(interno)}


@caso("R04", "Mismo modelo en dos bases simultáneas")
async def r04() -> dict:
    preparar()
    ctx = {b: OdeemContext(CLIENTE[b]) for b in ("r0_a", "r0_b")}

    async def en(b: str) -> None:
        async with ctx[b]:
            await asyncio.sleep(0)
            await nueva(f"en {b}")

    await asyncio.gather(*(en(b) for b in ("r0_a", "r0_b") * 5))
    out = {"concurrente": {b: CONTROL[b].notes.distinct("title") for b in ctx},
           "sin_bloque": await aintento(Note.find().to_list())}
    async with ctx["r0_a"]:
        q = Note.find()
    async with ctx["r0_b"]:
        out["consulta_construida_en_a_ejecutada_en_b"] = sorted({n.title for n in await q.to_list()})

    async def hija() -> Any:
        await asyncio.sleep(0.05)
        return await nueva("tardía")

    async with ctx["r0_a"]:
        t = asyncio.create_task(hija())
    out["tarea_hija_tras_cerrar_el_bloque"] = await aintento(t)
    return out


@caso("R06", "Inspección de filtro/update sin ejecutar")
def r06() -> dict:
    return {"filtro": intento(lambda: Note.find().where(Note.internal_tag.eq("x")).compile()),
            "valor_de_tipo_incorrecto": intento(lambda: Note.find().where(Note.status.eq(5)).compile())}  # type: ignore


@caso("R07", "Dos set encadenados y conflicto padre/hijo")
async def r07() -> dict:
    db = preparar()
    async with OdeemContext(CLIENTE["r0_a"]):
        n = await nueva("t0")
        await Note.update().where(Note.id.eq(n.id)).set(Note.title, "t1").set(Note.body, "b1").one()
        d = db.notes.find_one({"_id": n.id})
        return {"final": [d["title"], d["body"]], "updated_at_cambia": d["updated_at"] != d["created_at"],
                "misma_ruta": intento(lambda: Note.update().where(Note.id.eq(n.id)).set(Note.title, "a")
                                      .set(Note.title, "b").compile(now=AHORA))}


@caso("R12", "Orden, conteo con alias")
async def r12() -> dict:
    preparar()
    async with OdeemContext(CLIENTE["r0_a"]):
        for i in range(6):
            await nueva(f"n{i}", "ab"[i % 2])
        q = Note.find().where(Note.internal_tag.eq("a"))
        orden = await Note.find().sort(Note.internal_tag.desc(), Note.title.asc()).to_list()
        return {"orden_con_alias": [n.title for n in orden],
                "conteo": await q.count(), "conteo_con_limit_2": await aintento(q.limit(2).count())}


@caso("R13", "find_one_and_update y reclamación concurrente")
async def r13() -> dict:
    preparar()
    async with OdeemContext(CLIENTE["r0_a"]):
        for i in range(10):
            await nueva(f"n{i}")
        u = Note.update().where(Note.status.eq("new")).set(Note.status, "taken")
        r = await asyncio.gather(*(u.one_and_return("after") for _ in range(25)))
    ok = [n.title for n in r if n]
    return {"ganados": len(ok), "distintos": len(set(ok))}


@caso("R14", "Transacción real, rollback y servidor sin soporte")
async def r14() -> dict:
    db = preparar()
    db.create_collection("notes")
    try:
        async with OdeemContext(CLIENTE["r0_a"]), transaction():
            await nueva("sin pasar sesión")
            raise RuntimeError("forzar rollback")
    except RuntimeError:
        pass
    solo_control = limpiar(SOLO_URI)
    solo = AsyncMongoClient(SOLO_URI)

    async def sin_soporte() -> None:
        async with OdeemContext(solo["r0_a"]), transaction():
            await nueva("standalone")

    out = {"quedan_tras_rollback": db.notes.distinct("title"), "standalone": await aintento(sin_soporte()),
           "escrito_en_standalone": solo_control["r0_a"].notes.count_documents({})}
    await solo.close()
    return out


if __name__ == "__main__":
    ejecutar("odeem_p0", ["odeem", "fastapi"])
