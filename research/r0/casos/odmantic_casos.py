"""Casos R0 para ODMantic."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pymongo
from motor.motor_asyncio import AsyncIOMotorClient
from odmantic import AIOEngine, EmbeddedModel, Field, Model, ObjectId, Reference
from pymongo import IndexModel

from comun import (
    GRABADORA, RS_URI, SOLO_URI, aintento, capturar_logs, caso, ejecutar, intento, limpiar,
)


def ahora() -> datetime:
    return datetime.now(timezone.utc)


class Meta(EmbeddedModel):
    source: str = "web"
    rating: int = 0


class Tag(Model):
    label: str
    model_config = {"collection": "tags"}


class Note(Model):
    title: str = Field(min_length=1, max_length=80)
    body: str = ""
    internal_tag: str = Field(default="default", key_name="itag")
    status: str = "new"
    meta: Meta = Meta()
    created_at: datetime = Field(default_factory=ahora)
    updated_at: datetime = Field(default_factory=ahora)
    model_config = {"collection": "notes"}


class Plain(Model):
    title: str
    body: str = ""
    model_config = {"collection": "plain"}


class Linked(Model):
    title: str
    tag: Tag = Reference()
    model_config = {"collection": "linked"}


class Partial(Model):
    kind: str
    code: str
    model_config = {
        "collection": "partial",
        "indexes": lambda: [
            IndexModel([("code", 1)], name="code_a", unique=True,
                       partialFilterExpression={"kind": "a"}),
            IndexModel([("code", 1)], name="code_b", unique=True,
                       partialFilterExpression={"kind": "b"}),
        ],
    }


class Mail(Model):
    email: str = Field(unique=True)
    model_config = {"collection": "mail"}


CONTROL: Any = None
CLIENTE: Any = None


def preparar(base: str = "r0_a") -> tuple[Any, AIOEngine]:
    global CONTROL, CLIENTE
    CONTROL = limpiar()
    if CLIENTE is None:
        CLIENTE = AsyncIOMotorClient(RS_URI, event_listeners=[GRABADORA], tz_aware=True)
    GRABADORA.vaciar()
    return CONTROL[base], AIOEngine(client=CLIENTE, database=base)


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
def r01() -> dict:
    return {
        "valido": intento(lambda: Note(title="Hola")),
        "invalido": intento(lambda: Note(title="")),
        "referencia_por_id": intento(lambda: Linked(title="x", tag=ObjectId())),
        "Optional_nativo_X_|_None": intento(
            lambda: type("Opt", (Model,), {"__annotations__": {"a": "int | None"},
                                           "__module__": __name__, "a": None})()),
    }


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {
        "campos_pydantic": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
        "coleccion_con_+Modelo": intento(lambda: +Note),
        "clave_bson_con_+Campo": intento(lambda: +Note.internal_tag),
        "__odm_fields__ (no documentado)": intento(lambda: sorted(Note.__odm_fields__)),
        "indices_declarados": intento(lambda: Note.model_config.get("indexes")),
    }


@caso("R06", "Inspección de filtro/update sin ejecutar")
def r06() -> dict:
    return {
        "filtro": intento(lambda: dict((Note.internal_tag == "x") & (Note.meta.rating > 3))),
        "valor_de_tipo_incorrecto": intento(lambda: dict(Note.meta.rating > "no soy int")),
        "campo_inexistente": intento(lambda: Note.titel == "a"),
        "campo_anidado_inexistente": intento(lambda: Note.meta.ratign == 1),
        "constructor_de_updates": "no existe API de update por consulta",
    }


@caso("R03", "Contratos: modelo como entrada y salida en FastAPI")
def r03() -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/notes", response_model=Note)
    def crear(n: Note) -> Any:
        return n

    c = TestClient(app)
    r = c.post("/notes", json={"title": "a", "internal_tag": "inyectado", "id": "5f" * 12,
                               "created_at": "2000-01-01T00:00:00Z", "extra": 1})
    esquemas = c.get("/openapi.json").json()["components"]["schemas"]
    return {
        "status_con_id_interno_y_extra": r.status_code, "respuesta": r.json(),
        "campos_en_openapi": {k: sorted(v.get("properties", {})) for k, v in esquemas.items()
                              if "Error" not in k},
        "Field(exclude=True)": intento(lambda: Field(exclude=True)),
        "patch": "model_update(patch_model) documentado, con un BaseModel escrito a mano",
    }


@caso("R04", "Mismo modelo en dos bases simultáneas")
async def r04() -> dict:
    preparar()
    motores = {b: AIOEngine(client=CLIENTE, database=b) for b in ("r0_a", "r0_b")}
    await asyncio.gather(*(motores[b].save(Plain(title=f"en {b}")) for b in ("r0_a", "r0_b") * 5))
    return {"concurrente": {b: CONTROL[b].plain.distinct("title") for b in motores}}


@caso("R07", "Dos set encadenados y conflicto padre/hijo")
async def r07() -> dict:
    db, m = preparar()
    n = await m.save(Plain(title="t0", body="b0"))
    GRABADORA.vaciar()
    n.title, n.body = "t1", "b1"
    await m.save(n)
    return {"save_tras_dos_asignaciones": GRABADORA.vaciar()[0]["updates"][0]["u"],
            "update_por_consulta": "no disponible; se usa get_collection() con PyMongo/Motor"}


@caso("R08", "Cambios disjuntos de dos lectores y campos desconocidos")
async def r08() -> dict:
    db, m = preparar()
    out: dict[str, Any] = {}
    n = await m.save(Plain(title="t", body="b"))
    db.plain.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
    a = await m.find_one(Plain, Plain.id == n.id)
    b = await m.find_one(Plain, Plain.id == n.id)
    a.title, b.body = "de A", "de B"
    GRABADORA.vaciar()
    await m.save(a)
    out["comando_de_save"] = GRABADORA.vaciar()[0]
    await m.save(b)
    out["save_por_defecto"] = db.plain.find_one({"_id": n.id})
    k = await m.save(Note(title="t"))
    a = await m.find_one(Note, Note.id == k.id)
    b = await m.find_one(Note, Note.id == k.id)
    a.meta.source, b.meta.rating = "A", 9
    await m.save(a)
    await m.save(b)
    out["submodelo_disjunto"] = db.notes.find_one({"_id": k.id})["meta"]
    db.plain.delete_one({"_id": n.id})
    a = Plain(id=n.id, title="borrado")
    out["revision_optimista"] = "no disponible"
    z = await m.save(Plain(title="borrado", body="cuerpo"))
    z = await m.find_one(Plain, Plain.id == z.id)
    db.plain.delete_one({"_id": z.id})
    z.title = "cambio"
    await m.save(z)
    out["save_de_documento_borrado"] = db.plain.find_one({"_id": z.id})
    return out


@caso("R09", "Índices parciales con las mismas claves")
async def r09() -> dict:
    avisos = capturar_logs()
    db, m = preparar()
    out: dict[str, Any] = {
        "configure_database": await aintento(m.configure_database([Partial])),
        "en_el_servidor": sorted(db.partial.index_information()),
    }
    db.mail.create_index("email", name="email_1")
    out["mismo_nombre_otras_opciones"] = await aintento(m.configure_database([Mail]))
    out["con_update_existing_indexes"] = await aintento(
        m.configure_database([Mail], update_existing_indexes=True))
    out["avisos_en_el_log"] = avisos
    return out


@caso("R10", "Fechas administradas y codificación")
async def r10() -> dict:
    db, m = preparar()
    n = await m.save(Note(title="a"))
    previo = db.notes.find_one({"_id": n.id})["updated_at"]
    n.body = "x"
    await asyncio.sleep(0.005)
    await m.save(n)
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    ing = datetime(2026, 1, 1, 12, 0, 0, 123456)
    return {
        "save()": "NO actualiza updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] == previo
        else "actualiza updated_at",
        "naive_con_microsegundos": intento(lambda: Note(title="f", created_at=ing).created_at),
        "hora_-06:00": intento(lambda: Note(title="f", created_at=local).created_at),
        "submodelo_en_coleccion_cruda": await aintento(
            m.get_collection(Note).update_one({"_id": n.id}, {"$set": {"meta": Meta()}})),
    }


@caso("R11", "Referencia por id sin carga implícita")
async def r11() -> dict:
    db, m = preparar()
    t = await m.save(Tag(label="x"))
    GRABADORA.vaciar()
    ids = [(await m.save(Linked(title=str(i), tag=t))).id for i in range(3)]
    out: dict[str, Any] = {
        "comandos_al_guardar_3": [next(iter(c)) for c in GRABADORA.vaciar()],
        "bson": db.linked.find_one({"_id": ids[0]}),
    }
    docs = await m.find(Linked)
    out["comandos_al_leer_3"] = [
        (next(iter(c)), [next(iter(e)) for e in c.get("pipeline", [])]) for c in GRABADORA.vaciar()]
    out["tipo_leido"] = type(docs[0].tag).__name__
    out["leer_solo_el_id"] = "no disponible: Reference() siempre añade $lookup"
    db.tags.delete_many({})
    out["referencia_huerfana"] = await aintento(m.find(Linked))
    return out


@caso("R12", "Filtro, orden, proyección y conteo con alias")
async def r12() -> dict:
    _, m = preparar()
    await m.save_all([Note(title=f"n{i}", internal_tag="ab"[i % 2]) for i in range(6)])
    GRABADORA.vaciar()
    docs = await m.find(Note, Note.internal_tag == "a", sort=Note.title.desc(), limit=2)
    n = await m.count(Note, Note.internal_tag == "a")
    orden = await m.find(Note, sort=(Note.internal_tag.desc(), Note.title))
    return {"titulos": [d.title for d in docs], "conteo": n, "proyeccion": "no disponible en find()",
            "orden_con_alias": [d.title for d in orden], "comandos": GRABADORA.vaciar()}


@caso("R13", "find_one_and_update y reclamación concurrente")
async def r13() -> dict:
    _, m = preparar()
    await m.save_all([Note(title=f"n{i}") for i in range(10)])
    col = m.get_collection(Note)

    async def reclamar() -> Any:
        return await col.find_one_and_update(
            {+Note.status: "new"}, {"$set": {+Note.status: "taken"}},
            return_document=pymongo.ReturnDocument.AFTER)

    r = await asyncio.gather(*(reclamar() for _ in range(25)))
    ok = [Note.model_validate_doc(d).title for d in r if d]
    return {"via": "get_collection() + model_validate_doc()", "ganados": len(ok),
            "distintos": len(set(ok))}


@caso("R14", "Transacción real, rollback y servidor sin soporte")
async def r14() -> dict:
    db, m = preparar()
    db.create_collection("plain")
    try:
        async with m.transaction() as t:
            await t.save(Plain(title="con sesión"))
            await m.save(Plain(title="usé engine y no la transacción"))
            raise RuntimeError("forzar rollback")
    except RuntimeError:
        pass
    out = {"quedan_tras_rollback": db.plain.distinct("title")}
    limpiar(SOLO_URI)
    solo = AIOEngine(client=AsyncIOMotorClient(SOLO_URI), database="r0_a")

    async def sin_soporte() -> None:
        async with solo.transaction() as t:
            await t.save(Plain(title="standalone"))
            await t.commit()

    out["standalone"] = await aintento(sin_soporte())
    return out


if __name__ == "__main__":
    ejecutar("odmantic", ["odmantic", "motor", "fastapi"])
