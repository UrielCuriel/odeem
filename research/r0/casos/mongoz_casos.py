"""Casos R0 para Mongoz (no figuraba en RESEARCH.md; se añadió por estar activo)."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import mongoz
from mongoz import Document, EmbeddedDocument, Index, Q, Registry
from pymongo import monitoring

from comun import (
    GRABADORA, RS_URI, aintento, capturar_logs, caso, ejecutar, intento, limpiar,
)

# Registry sólo acepta la URI: la grabadora se registra de forma global en PyMongo.
monitoring.register(GRABADORA)
registro = Registry(RS_URI + "&tz_aware=true")


class Meta_(EmbeddedDocument):
    source: str = mongoz.String(default="web")
    rating: int = mongoz.Integer(default=0)


class Note(Document):
    title: str = mongoz.String(min_length=1, max_length=80)
    body: str = mongoz.String(default="")
    internal_tag: str = mongoz.String(default="default", alias="itag")
    status: str = mongoz.String(default="new")
    info: Meta_ = mongoz.Embed(Meta_, default=Meta_())
    created_at: datetime = mongoz.DateTime(auto_now_add=True)
    updated_at: datetime = mongoz.DateTime(auto_now=True)

    class Meta:
        registry = registro
        database = "r0_a"
        collection = "notes"


class Plain(Document):
    title: str = mongoz.String()
    body: str = mongoz.String(default="")

    class Meta:
        registry = registro
        database = "r0_a"
        collection = "plain"


class Partial(Document):
    kind: str = mongoz.String()
    code: str = mongoz.String()

    class Meta:
        registry = registro
        database = "r0_a"
        collection = "partial"
        indexes = [
            Index("code", name="code_a", unique=True, partialFilterExpression={"kind": "a"}),
            Index("code", name="code_b", unique=True, partialFilterExpression={"kind": "b"}),
        ]


CONTROL: Any = None


def preparar() -> Any:
    global CONTROL
    CONTROL = limpiar()
    GRABADORA.vaciar()
    return CONTROL["r0_a"]


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
def r01() -> dict:
    return {"valido": intento(lambda: Plain(title="Hola")), "valido_con_fechas": intento(lambda: Note(title="a")),
            "invalido": intento(lambda: Note(title=""))}


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {"campos": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
            "coleccion": intento(lambda: Note.meta.collection.name),
            "indices": intento(lambda: [i.name for i in Partial.meta.indexes])}


@caso("R04", "Mismo modelo en dos bases simultáneas")
async def r04() -> dict:
    preparar()
    await asyncio.gather(*(Plain.objects.using(b).create(title=f"en {b}") for b in ("r0_a", "r0_b") * 5))
    return {"using()": {b: CONTROL[b].plain.distinct("title") for b in ("r0_a", "r0_b")},
            "contexto_ambiental": "no: hay que propagar using() en cada consulta"}


@caso("R06", "Inspección de filtro/update sin ejecutar")
def r06() -> dict:
    return {"filtro_interno": intento(lambda: Note.objects.filter(internal_tag="x")._pipeline()),
            "Q": intento(lambda: Q.eq(Note.title, "a")),
            "valor_de_tipo_incorrecto": intento(lambda: Note.objects.filter(info__rating__gt="no int")._pipeline()),
            "campo_inexistente": intento(lambda: Note.objects.filter(titel="a")._pipeline())}


@caso("R07", "Dos campos en un update")
async def r07() -> dict:
    db = preparar()
    n = await Plain(title="t0", body="b0").create()
    GRABADORA.vaciar()
    await n.update(title="t1", body="b1")
    out = {"update": GRABADORA.vaciar()[0]["updates"][0]["u"], "final": db.plain.find_one({"_id": n.id})}
    out["campo_inexistente"] = await aintento(n.update(titel="x"))
    out["tipo_incorrecto"] = await aintento(n.update(title=5))
    m = await Note(title="a").create()
    GRABADORA.vaciar()
    out["alias"] = await aintento(m.update(internal_tag="z"))
    out["update_con_alias"] = [c["updates"][0]["u"] for c in GRABADORA.vaciar()]
    return out


@caso("R08", "Cambios disjuntos de dos lectores y campos desconocidos")
async def r08() -> dict:
    db = preparar()
    n = await Plain(title="t", body="b").create()
    db.plain.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
    a, b = await Plain.objects.get(id=n.id), await Plain.objects.get(id=n.id)
    a.title, b.body = "de A", "de B"
    await a.save()
    await b.save()
    out: dict[str, Any] = {"save_por_defecto": db.plain.find_one({"_id": n.id})}
    a, b = await Plain.objects.get(id=n.id), await Plain.objects.get(id=n.id)
    await a.update(title="A2")
    await b.update(body="B2")
    out["update_por_campos"] = db.plain.find_one({"_id": n.id})
    db.plain.delete_one({"_id": n.id})
    out["save_de_documento_borrado"] = await aintento(a.save())
    return out


@caso("R09", "Índices parciales con las mismas claves")
async def r09() -> dict:
    avisos = capturar_logs()
    db = preparar()
    plan = await aintento(Partial.plan_indexes())
    crear = await aintento(Partial.check_indexes())
    return {"plan": plan, "check_indexes": crear, "en_el_servidor": sorted(db.partial.index_information()),
            "avisos_en_el_log": avisos}


@caso("R10", "Fechas administradas y codificación")
async def r10() -> dict:
    db = preparar()
    n = await Note(title="a").create()
    out: dict[str, Any] = {"al_crear": db.notes.find_one({"_id": n.id})}
    for nombre, op in (("documento.update()", lambda: n.update(body="x")),
                       ("consulta.update()", lambda: Note.objects.filter(id=n.id).update(body="y")),
                       ("save()", lambda: n.save())):
        previo = db.notes.find_one({"_id": n.id})["updated_at"]
        await asyncio.sleep(0.005)
        r = await aintento(op())
        cambia = db.notes.find_one({"_id": n.id})["updated_at"] != previo
        out[nombre] = ("actualiza" if cambia else "NO actualiza") + " updated_at" + ("" if r[:2] == "ok" else f" ({r})")
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    m = await Note(title="g", created_at=local).create()
    out["hora_-06:00_leida"] = repr((await Note.objects.get(id=m.id)).created_at)
    return out


@caso("R12", "Filtro, orden, proyección y conteo con alias")
async def r12() -> dict:
    preparar()
    for i in range(6):
        await Note(title=f"n{i}", internal_tag="ab"[i % 2]).create()
    GRABADORA.vaciar()
    q = Note.objects.filter(internal_tag="a")
    out: dict[str, Any] = {"filtro_con_alias": [d.title for d in await q.sort("title", mongoz.Order.DESCENDING).limit(2)]}
    out["conteo"] = await q.count()
    out["comandos"] = GRABADORA.vaciar()
    return out


@caso("R13", "find_one_and_update")
def r13() -> dict:
    return {"metodo": [m for m in (*dir(Document), *dir(type(Document.objects))) if "and_update" in m]
            or "no expuesto; se usa collection.driver"}


@caso("R14", "Transacción real y rollback")
async def r14() -> dict:
    db = preparar()
    db.create_collection("plain")
    async with registro.driver.start_session() as s:
        try:
            async with await s.start_transaction():
                await Plain(title="con sesión").create(session=s)
                await Plain(title="olvidé la sesión").create()
                raise RuntimeError("forzar rollback")
        except RuntimeError:
            pass
    return {"quedan_tras_rollback": db.plain.distinct("title")}


if __name__ == "__main__":
    ejecutar("mongoz", ["mongoz"])
