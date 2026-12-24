"""Casos R0 para MongoEngine (síncrono)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import mongoengine as me
from mongoengine.context_managers import switch_db
from mongoengine.connection import disconnect_all

from comun import (
    GRABADORA, RS_URI, capturar_logs, caso, ejecutar, intento, limpiar,
)


def ahora() -> datetime:
    return datetime.now(timezone.utc)


class Meta(me.EmbeddedDocument):
    source = me.StringField(default="web")
    rating = me.IntField(default=0)


class Tag(me.Document):
    label = me.StringField(required=True)
    meta = {"collection": "tags"}


class Note(me.Document):
    title = me.StringField(required=True, min_length=1, max_length=80)
    body = me.StringField(default="")
    internal_tag = me.StringField(db_field="itag", default="default")
    status = me.StringField(default="new")
    info = me.EmbeddedDocumentField(Meta, default=Meta)
    created_at = me.DateTimeField(default=ahora)
    updated_at = me.DateTimeField(default=ahora)
    meta = {"collection": "notes"}


class Plain(me.Document):
    title = me.StringField(required=True)
    body = me.StringField(default="")
    meta = {"collection": "plain", "strict": False}


class Strict(me.Document):
    title = me.StringField(required=True)
    meta = {"collection": "plain"}


class Linked(me.Document):
    title = me.StringField()
    tag = me.ReferenceField(Tag)
    meta = {"collection": "linked"}


class Lazy(me.Document):
    title = me.StringField()
    tag = me.LazyReferenceField(Tag)
    meta = {"collection": "linked", "strict": False}


class Partial(me.Document):
    kind = me.StringField()
    code = me.StringField()
    meta = {
        "collection": "partial",
        "indexes": [
            {"fields": ["code"], "name": "code_a", "unique": True,
             "partialFilterExpression": {"kind": "a"}},
            {"fields": ["code"], "name": "code_b", "unique": True,
             "partialFilterExpression": {"kind": "b"}},
        ],
    }


class Mail(me.Document):
    email = me.StringField(unique=True)
    meta = {"collection": "mail"}


CONTROL: Any = None


def preparar(uri: str = RS_URI) -> Any:
    global CONTROL
    disconnect_all()
    CONTROL = limpiar(uri)
    me.connect("r0_a", host=uri, event_listeners=[GRABADORA], uuidRepresentation="standard")
    me.connect("r0_b", alias="b", host=uri, event_listeners=[GRABADORA],
               uuidRepresentation="standard")
    GRABADORA.vaciar()
    return CONTROL["r0_a"]


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
def r01() -> dict:
    return {
        "valido": intento(lambda: Note(title="Hola").validate()),
        "constructor_acepta_invalido": intento(lambda: Note(title="", info=Meta(rating="x"))),
        "validate_de_invalido": intento(lambda: Note(title="").validate()),
        "campo_desconocido": intento(lambda: Note(titel="a")),
    }


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {
        "campos": {k: (type(f).__name__, f.db_field, f.required) for k, f in Note._fields.items()},
        "coleccion": intento(Note._get_collection_name),
        "indices": intento(lambda: [dict(s) for s in Partial._meta["index_specs"]]),
        "nota": "_fields y _meta llevan guion bajo; no hay API pública documentada",
    }


@caso("R06", "Inspección de filtro/update sin ejecutar")
def r06() -> dict:
    disconnect_all()
    sin = intento(lambda: Note.objects(title="a")._query)
    preparar()
    return {
        "filtro_sin_conexion": sin,
        "filtro_con_conexion": intento(lambda: Note.objects(internal_tag="x", info__rating__gt=3)._query),
        "comandos": GRABADORA.vaciar(),
        "valor_de_tipo_incorrecto": intento(lambda: Note.objects(info__rating__gt="no int")._query),
        "campo_inexistente": intento(lambda: Note.objects(titel="a")._query),
        "campo_anidado_inexistente": intento(lambda: Note.objects(info__ratign=1)._query),
        "update_inspeccionable": "no hay forma pública; transform.update es interno",
    }


@caso("R03", "Contratos")
def r03() -> dict:
    return {"integracion_pydantic": "ninguna",
            "to_json": intento(lambda: Note(title="a").to_json()),
            "json_schema": intento(lambda: Note.schema())}


@caso("R04", "Mismo modelo en dos bases simultáneas")
def r04() -> dict:
    preparar()

    def en(alias: str) -> None:
        with switch_db(Plain, alias) as P:
            time.sleep(0.02)
            P(title=f"en {alias}").save()

    with ThreadPoolExecutor(2) as ex:
        list(ex.map(en, ["default", "b"] * 5))
    out = {"switch_db_en_2_hilos": {b: sorted(CONTROL[b].plain.distinct("title")) for b in ("r0_a", "r0_b")}}
    for b in ("r0_a", "r0_b"):
        CONTROL[b].plain.delete_many({})
    out["consulta_con_using"] = intento(lambda: Plain.objects.using("b").create(title="using b"))
    out["using_guarda_en"] = [b for b in ("r0_a", "r0_b") if CONTROL[b].plain.count_documents({})]
    return out


@caso("R07", "Dos set encadenados y conflicto padre/hijo")
def r07() -> dict:
    preparar()
    n = Note(title="t0").save()
    GRABADORA.vaciar()
    Note.objects(id=n.id).update_one(set__title="t1", set__body="b1", set__internal_tag="z")
    u = GRABADORA.vaciar()[-1]["updates"][0]["u"]
    r = intento(lambda: Note.objects(id=n.id).update_one(set__info=Meta(source="x"), set__info__rating=5))
    return {"dos_set": u, "padre_e_hijo": r, "llego_al_servidor": bool(GRABADORA.vaciar())}


@caso("R08", "Cambios disjuntos de dos lectores y campos desconocidos")
def r08() -> dict:
    db = preparar()
    out: dict[str, Any] = {}
    n = Plain(title="t", body="b").save()
    db.plain.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
    a, b = Plain.objects.get(id=n.id), Plain.objects.get(id=n.id)
    a.title, b.body = "de A", "de B"
    GRABADORA.vaciar()
    a.save()
    out["comando_de_save"] = GRABADORA.vaciar()[-1]
    b.save()
    out["save_por_defecto"] = db.plain.find_one({"_id": n.id})
    out["leer_campo_desconocido_en_modo_strict"] = intento(lambda: Strict.objects.first())
    k = Note(title="t").save()
    a, b = Note.objects.get(id=k.id), Note.objects.get(id=k.id)
    a.info.source, b.info.rating = "A", 9
    a.save()
    b.save()
    out["submodelo_disjunto"] = db.notes.find_one({"_id": k.id})["info"]
    z = Plain(title="borrado", body="cuerpo").save()
    z = Plain.objects.get(id=z.id)
    db.plain.delete_one({"_id": z.id})
    z.title = "cambio"
    out["save_de_documento_borrado"] = [intento(z.save), db.plain.find_one({"_id": z.id})]
    out["revision_optimista"] = "manual con save(save_condition={...})"
    return out


@caso("R09", "Índices parciales con las mismas claves")
def r09() -> dict:
    avisos = capturar_logs()
    db = preparar()
    out: dict[str, Any] = {
        "ensure_indexes": intento(Partial.ensure_indexes),
        "en_el_servidor": sorted(db.partial.index_information()),
        "compare_indexes": intento(Partial.compare_indexes),
    }
    db.mail.create_index("email", name="email_1")
    out["mismo_nombre_otras_opciones"] = intento(Mail.ensure_indexes)
    db = preparar()
    Mail.objects.first()
    out["comandos_del_primer_uso"] = [next(iter(c)) for c in GRABADORA.vaciar()]
    out["avisos_en_el_log"] = avisos
    return out


@caso("R10", "Fechas administradas y codificación")
def r10() -> dict:
    db = preparar()
    n = Note(title="a").save()
    previo = db.notes.find_one({"_id": n.id})["updated_at"]
    time.sleep(0.005)
    n.body = "x"
    n.save()
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    m = Note(title="f", created_at=local).save()
    return {
        "save()": "NO actualiza updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] == previo
        else "actualiza updated_at",
        "hora_-06:00_leida": repr(Note.objects.get(id=m.id).created_at),
        "submodelo_en_coleccion_cruda": intento(
            lambda: Note._get_collection().update_one({"_id": n.id}, {"$set": {"info": Meta()}})),
    }


@caso("R11", "Referencia por id sin carga implícita")
def r11() -> dict:
    db = preparar()
    tags = [Tag(label=f"x{i}").save() for i in range(3)]
    for t in tags:
        Linked(title=t.label, tag=t).save()
    out: dict[str, Any] = {"bson": db.linked.find_one()}
    GRABADORA.vaciar()
    docs = list(Linked.objects)
    out["consultas_al_leer_3"] = len(GRABADORA.vaciar())
    [d.tag.label for d in docs]
    out["consultas_extra_al_acceder_.tag"] = len(GRABADORA.vaciar())
    [d.tag for d in Lazy.objects]
    out["LazyReferenceField_consultas"] = len(GRABADORA.vaciar())
    db.tags.delete_many({})
    out["referencia_huerfana"] = intento(lambda: Linked.objects.first().tag)
    return out


@caso("R12", "Filtro, orden, proyección y conteo con alias")
def r12() -> dict:
    preparar()
    for i in range(6):
        Note(title=f"n{i}", internal_tag="ab"[i % 2]).save()
    GRABADORA.vaciar()
    q = Note.objects(internal_tag="a").order_by("-title").limit(2)
    out = {"titulos": [d.title for d in q], "conteo": q.count(),
           "conteo_con_limit": q.count(with_limit_and_skip=True)}
    p = Note.objects(internal_tag="a").only("title").first()
    out["only()_campo_no_leido"] = repr(p.internal_tag)
    out["orden_con_alias"] = [d.title for d in Note.objects.order_by("-internal_tag", "title")]
    out["comandos"] = GRABADORA.vaciar()
    return out


@caso("R13", "find_one_and_update y reclamación concurrente")
def r13() -> dict:
    preparar()
    for i in range(10):
        Note(title=f"n{i}").save()
    GRABADORA.vaciar()

    def reclamar(_: int) -> Any:
        return Note.objects(status="new").order_by("title").modify(set__status="taken", new=True)

    with ThreadPoolExecutor(25) as ex:
        r = list(ex.map(reclamar, range(25)))
    ok = [d.title for d in r if d]
    return {"comandos": sorted({next(iter(c)) for c in GRABADORA.vaciar()}),
            "ganados": len(ok), "distintos": len(set(ok))}


@caso("R14", "Transacción real, rollback y servidor sin soporte")
def r14() -> dict:
    """Sin API propia en 0.29.3: se abre la transacción con PyMongo."""
    db = preparar()
    Plain(title="previo").save()
    cliente = me.get_connection()
    with cliente.start_session() as ses:
        try:
            with ses.start_transaction():
                Plain(title="save() dentro del bloque").save()
                raise RuntimeError("forzar rollback")
        except RuntimeError:
            pass
        out = {"quedan_tras_rollback": db.plain.distinct("title")}
        out["save_acepta_session"] = intento(lambda: Plain(title="x").save(session=ses))
    return out


if __name__ == "__main__":
    ejecutar("mongoengine", ["mongoengine"])
