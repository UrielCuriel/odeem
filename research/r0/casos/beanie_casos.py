"""Casos R0 para Beanie 2.x y 3.x (mismo script; sólo API pública)."""

from __future__ import annotations

import asyncio
import warnings
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

import beanie
from beanie import (
    Document,
    Indexed,
    Insert,
    Link,
    PydanticObjectId,
    Replace,
    Save,
    SaveChanges,
    Update,
    before_event,
    init_beanie,
)
from beanie.odm.operators.update.general import Inc, Set
from beanie.odm.queries.update import UpdateResponse
from pydantic import BaseModel, ConfigDict, Field
from pymongo import ASCENDING, DESCENDING, AsyncMongoClient, IndexModel

from comun import GRABADORA, RS_URI, SOLO_URI, aintento, capturar_logs, caso, ejecutar, intento, limpiar

warnings.simplefilter("ignore", DeprecationWarning)
V3 = int(beanie.__version__.split(".")[0]) >= 3


def ahora() -> datetime:
    return datetime.now(timezone.utc)


class Meta(BaseModel):
    source: str = "web"
    rating: int = 0


class Tag(Document):
    label: str

    class Settings:
        name = "tags"


class Note(Document):
    title: Annotated[str, Field(min_length=1, max_length=80)]
    body: str = ""
    internal_tag: Annotated[str, Field(alias="itag")] = "default"
    status: str = "new"
    meta: Meta = Meta()
    created_at: datetime = Field(default_factory=ahora)
    updated_at: datetime = Field(default_factory=ahora)

    model_config = ConfigDict(populate_by_name=True)

    @before_event([Insert, Replace, Save, SaveChanges, Update])
    def tocar(self) -> None:
        self.updated_at = ahora()

    class Settings:
        name = "notes"


class Plain(Document):
    """Sin hooks: aísla el comportamiento propio de save()."""

    title: str
    body: str = ""

    class Settings:
        name = "plain"


class Tracked(Document):
    title: str
    body: str = ""
    meta: Meta = Meta()

    class Settings:
        name = "tracked"
        use_state_management = True


class Revised(Document):
    title: str
    body: str = ""

    class Settings:
        name = "revised"
        use_revision = True


class Linked(Document):
    title: str
    tag: Link[Tag]

    class Settings:
        name = "linked"


class Secret(Document):
    title: str
    password_hash: Annotated[str, Field(exclude=True)] = "x"

    class Settings:
        name = "secrets"


class Partial(Document):
    kind: str
    code: str

    class Settings:
        name = "partial"
        indexes = [
            IndexModel([("code", 1)], name="code_a", unique=True,
                       partialFilterExpression={"kind": "a"}),
            IndexModel([("code", 1)], name="code_b", unique=True,
                       partialFilterExpression={"kind": "b"}),
        ]


class Ordered(Document):
    a: int = 0
    b: int = 0

    class Settings:
        name = "ordered"
        indexes = [
            IndexModel([("a", ASCENDING), ("b", ASCENDING)], name="ab"),
            IndexModel([("b", ASCENDING), ("a", ASCENDING)], name="ba"),
            IndexModel([("a", ASCENDING), ("b", DESCENDING)], name="a_bdesc"),
        ]


class Mail(Document):
    email: Annotated[str, Indexed(unique=True)]

    class Settings:
        name = "mail"


MODELOS = [Tag, Note, Plain, Tracked, Revised, Linked, Secret, Mail]
CONTROL = None
CLIENTE: AsyncMongoClient | None = None


async def preparar(base: str = "r0_a") -> Any:
    global CONTROL, CLIENTE
    CONTROL = limpiar()
    if CLIENTE is None:
        CLIENTE = AsyncMongoClient(RS_URI, event_listeners=[GRABADORA], tz_aware=True)
    await init_beanie(database=CLIENTE[base], document_models=MODELOS)
    GRABADORA.vaciar()
    return CONTROL[base]


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
def r01() -> dict:
    return {
        "valido_sin_init": intento(lambda: Note(title="Hola")),
        "invalido_sin_init": intento(lambda: Note(title="")),
        "con_Link_sin_init": intento(lambda: Linked(title="x", tag=PydanticObjectId())),
        "model_validate_sin_init": intento(lambda: Note.model_validate({"title": "a"})),
    }


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {
        "campos_pydantic": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
        "Clase.title_sin_init": intento(lambda: Note.title),
        "get_settings_sin_init": intento(lambda: Note.get_settings()),
        "get_collection_name_sin_init": intento(lambda: Note.get_collection_name()),
        "link_fields_sin_init": intento(lambda: Linked.get_link_fields()),
        "Settings.indexes_crudo": intento(lambda: [i.document for i in Partial.Settings.indexes]),
    }


@caso("R06", "Inspección de filtro/update sin ejecutar")
async def r06() -> dict:
    out = {"filtro_sin_init": intento(lambda: Note.find(Note.title == "a").get_filter_query())}
    await preparar()
    q = Note.find(Note.internal_tag == "x", Note.meta.rating > 3)
    out["filtro_con_init"] = intento(q.get_filter_query)
    u = Note.find(Note.title == "a").update(Set({Note.internal_tag: "z"}))
    out["update_con_init"] = intento(lambda: u.update_query)
    out["comandos_enviados"] = GRABADORA.vaciar()
    out["valor_de_tipo_incorrecto"] = intento(
        Note.find(Note.meta.rating > "no soy int").get_filter_query)
    out["campo_inexistente"] = intento(lambda: Note.find(Note.titel == "a"))
    out["campo_anidado_inexistente"] = intento(
        lambda: Note.find(Note.meta.ratign == 1).get_filter_query())
    return out


@caso("R03", "Contratos: modelo como entrada y salida en FastAPI")
async def r03() -> dict:
    await preparar()
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.post("/notes", response_model=Note)
    def crear(n: Note) -> Any:
        return n

    c = TestClient(app)
    r = c.post("/notes", json={"title": "a", "itag": "inyectado", "_id": "5f" * 12,
                               "created_at": "2000-01-01T00:00:00Z", "extra": 1})
    esquemas = c.get("/openapi.json").json()["components"]["schemas"]
    s = await Secret(title="s", password_hash="hash-real").insert()
    return {
        "status_con_id_interno_y_extra": r.status_code,
        "respuesta": r.json(),
        "campos_en_openapi": {k: sorted(v.get("properties", {})) for k, v in esquemas.items()
                              if "Error" not in k},
        "Field(exclude=True)_en_bson": CONTROL["r0_a"].secrets.find_one({"_id": s.id}),
    }


@caso("R04", "Mismo modelo en dos bases simultáneas")
async def r04() -> dict:
    await preparar("r0_a")
    antes = Plain.get_pymongo_collection().full_name
    out: dict[str, Any] = {"tras_init_a": antes}
    await init_beanie(database=CLIENTE["r0_b"], document_models=MODELOS)
    out["tras_init_b"] = Plain.get_pymongo_collection().full_name
    if V3:
        from beanie import Database

        async def en(base: str) -> None:
            async with Database(CLIENTE[base]):
                await asyncio.sleep(0)
                await Plain(title=f"en {base}").insert()

        await asyncio.gather(*(en(b) for b in ("r0_a", "r0_b") * 5))
        out["concurrente"] = {b: CONTROL[b].plain.distinct("title") for b in ("r0_a", "r0_b")}
        await Plain(title="sin bloque").insert()
        out["sin_bloque_escribe_en"] = [
            b for b in ("r0_a", "r0_b") if CONTROL[b].plain.count_documents({"title": "sin bloque"})]
        async with Database(CLIENTE["r0_a"]):
            q = Plain.find(Plain.title != "sin bloque")
        out["consulta_construida_en_a_ejecutada_fuera"] = sorted({d.title for d in await q.to_list()})

        async def no_registrada() -> Any:
            async with Database(CLIENTE["r0_c"]):
                return await Plain.find().to_list()

        out["base_no_registrada"] = await aintento(no_registrada())

        async def hija() -> str:
            await asyncio.sleep(0.05)
            await Plain(title="tarea tardía").insert()
            return next(b for b in ("r0_a", "r0_b")
                        if CONTROL[b].plain.count_documents({"title": "tarea tardía"}))

        async with Database(CLIENTE["r0_a"]):
            t = asyncio.create_task(hija())
        out["tarea_hija_tras_cerrar_el_bloque_escribe_en"] = await aintento(t)
    else:
        sub = type("PlainB", (Plain,), {"__module__": __name__})
        out["workaround"] = f"una subclase por base ({sub.__name__}) registrada con otro init_beanie"
    return out


@caso("R07", "Dos set encadenados y conflicto padre/hijo")
async def r07() -> dict:
    db = await preparar()
    n = await Plain(title="t0", body="b0").insert()
    out: dict[str, Any] = {}
    GRABADORA.vaciar()
    await Plain.find_one(Plain.id == n.id).update(Set({Plain.title: "t1"}), Set({Plain.body: "b1"}))
    out["dos_Set_en_una_llamada"] = {
        "update": GRABADORA.vaciar()[0]["updates"][0]["u"], "final": db.plain.find_one({"_id": n.id})}
    await Plain.find_one(Plain.id == n.id).set({Plain.title: "t2"}).set({Plain.body: "b2"})
    out["set().set()"] = {
        "update": GRABADORA.vaciar()[0]["updates"][0]["u"], "final": db.plain.find_one({"_id": n.id})}
    m = await Note(title="p").insert()
    GRABADORA.vaciar()
    out["padre_e_hijo"] = await aintento(Note.find_one(Note.id == m.id).update(
        Set({Note.meta: Meta(source="x"), Note.meta.rating: 5})))
    out["padre_e_hijo_llego_al_servidor"] = bool(GRABADORA.vaciar())
    return out


@caso("R08", "Cambios disjuntos de dos lectores y campos desconocidos")
async def r08() -> dict:
    db = await preparar()
    out: dict[str, Any] = {}
    n = await Plain(title="t", body="b").insert()
    db.plain.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
    a, b = await Plain.get(n.id), await Plain.get(n.id)
    a.title, b.body = "de A", "de B"
    GRABADORA.vaciar()
    await a.save()
    out["comando_de_save"] = GRABADORA.vaciar()[0]
    await b.save()
    out["save_por_defecto"] = db.plain.find_one({"_id": n.id})
    db.plain.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
    r = await Plain.get(n.id)
    await r.replace()
    out["replace_conserva_desconocidos"] = "otro_servicio" in db.plain.find_one({"_id": n.id})
    k = await Tracked(title="t", body="b").insert()
    a, b = await Tracked.get(k.id), await Tracked.get(k.id)
    a.title, b.body = "de A", "de B"
    GRABADORA.vaciar()
    await a.save_changes()
    out["comando_save_changes"] = GRABADORA.vaciar()[0]
    await b.save_changes()
    out["save_changes_con_state_management"] = db.tracked.find_one({"_id": k.id})
    a, b = await Tracked.get(k.id), await Tracked.get(k.id)
    a.meta.source, b.meta.rating = "A", 9
    await a.save_changes()
    await b.save_changes()
    out["save_changes_anidado_disjunto"] = db.tracked.find_one({"_id": k.id})["meta"]
    v = await Revised(title="t").insert()
    a, b = await Revised.get(v.id), await Revised.get(v.id)
    a.title, b.body = "A", "B"
    await a.save()
    out["use_revision_segundo_save"] = await aintento(b.save())
    out["save_de_documento_borrado"] = None
    z = await Plain(title="borrado").insert()
    db.plain.delete_one({"_id": z.id})
    await z.save()
    out["save_de_documento_borrado"] = (
        "lo reinserta" if db.plain.find_one({"_id": z.id}) else "no lo reinserta")
    return out


@caso("R09", "Índices parciales con las mismas claves")
async def r09() -> dict:
    avisos = capturar_logs()
    await preparar()
    out: dict[str, Any] = {}
    for modelo in (Partial, Ordered):
        out[modelo.__name__] = {
            "declarados": [i.document["name"] for i in modelo.Settings.indexes],
            "init": await aintento(init_beanie(database=CLIENTE["r0_a"], document_models=[modelo])),
        }
        col = CONTROL["r0_a"][modelo.Settings.name]
        out[modelo.__name__]["en_el_servidor"] = sorted(col.index_information())
    CONTROL["r0_a"].drop_collection("mail")
    CONTROL["r0_a"].mail.create_index("email", name="email_1")
    out["mismo_nombre_otras_opciones"] = await aintento(
        init_beanie(database=CLIENTE["r0_a"], document_models=[Mail]))
    out["avisos_en_el_log"] = [str(a)[:300] for a in avisos]
    return out


@caso("R10", "Fechas administradas y codificación")
async def r10() -> dict:
    db = await preparar()
    n = await Note(title="a").insert()
    base = db.notes.find_one({"_id": n.id})["updated_at"]
    out: dict[str, Any] = {}

    async def cambia(nombre: str, coro: Any) -> None:
        previo = db.notes.find_one({"_id": n.id})["updated_at"]
        await asyncio.sleep(0.005)
        r = await aintento(coro)
        out[nombre] = ("actualiza updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] != previo
                       else "NO actualiza updated_at") + ("" if r.startswith("ok") else f" ({r})")

    async def guardar() -> None:
        n.body = "x"
        await n.save()

    await cambia("save()", guardar())
    await cambia("documento.set()", n.set({Note.body: "y"}))
    await cambia("consulta.update()", Note.find_one(Note.id == n.id).update(Set({Note.body: "z"})))
    await cambia("find_many.update()", Note.find(Note.id == n.id).update(Set({Note.body: "z2"})))
    out["tipo_en_bson"] = type(base).__name__
    ing = datetime(2026, 1, 1, 12, 0, 0, 123456)
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    m = await Note(title="f", created_at=ing, updated_at=ing).insert()
    out["naive_con_microsegundos_leido"] = repr((await Note.get(m.id)).created_at)
    m2 = await Note(title="g", created_at=local).insert()
    out["hora_-06:00_leida"] = repr((await Note.get(m2.id)).created_at)
    await Note.find_one(Note.id == n.id).update({"$set": {"meta": Meta(source="raw", rating=2)}})
    out["submodelo_en_update_crudo_del_odm"] = db.notes.find_one({"_id": n.id})["meta"]
    out["submodelo_en_coleccion_cruda"] = await aintento(
        Note.get_pymongo_collection().update_one({"_id": n.id}, {"$set": {"meta": Meta()}}))
    return out


@caso("R11", "Referencia por id sin carga implícita")
async def r11() -> dict:
    db = await preparar()
    t = await Tag(label="x").insert()
    ids = [(await Linked(title=str(i), tag=t).insert()).id for i in range(3)]
    out: dict[str, Any] = {"bson": db.linked.find_one({"_id": ids[0]})}
    GRABADORA.vaciar()
    docs = await Linked.find().to_list()
    out["consultas_al_leer_3"] = len(GRABADORA.vaciar())
    out["tipo_sin_fetch"] = type(docs[0].tag).__name__
    docs = await Linked.find(fetch_links=True).to_list()
    out["comandos_con_fetch_links"] = [next(iter(c)) for c in GRABADORA.vaciar()]
    out["tipo_con_fetch"] = type(docs[0].tag).__name__
    db.tags.delete_many({})
    d = await aintento(Linked.find(fetch_links=True).to_list())
    out["fetch_links_con_referencia_huerfana"] = d
    return out


@caso("R12", "Filtro, orden, proyección y conteo con alias")
async def r12() -> dict:
    await preparar()
    await Note.insert_many([Note(title=f"n{i}", internal_tag="ab"[i % 2]) for i in range(6)])
    GRABADORA.vaciar()
    q = Note.find(Note.internal_tag == "a").sort(-Note.title).limit(2)
    docs = await q.to_list()
    n = await q.count()

    class Vista(BaseModel):
        title: str
        internal_tag: Annotated[str, Field(alias="itag")]

    p = await Note.find(Note.internal_tag == "a").project(Vista).sort("+title").to_list()
    return {
        "titulos": [d.title for d in docs], "conteo_con_limit_2": n,
        "proyeccion": [repr(x) for x in p[:1]],
        "orden_por_nombre_python": [
            d.title for d in await Note.find().sort("-internal_tag", "+title").to_list()],
        "comandos": GRABADORA.vaciar(),
    }


@caso("R13", "find_one_and_update y reclamación concurrente")
async def r13() -> dict:
    await preparar()
    await Note.insert_many([Note(title=f"n{i}") for i in range(10)])
    GRABADORA.vaciar()

    async def reclamar() -> Any:
        return await Note.find_one(Note.status == "new").update(
            Set({Note.status: "taken"}), response_type=UpdateResponse.NEW_DOCUMENT)

    r = await asyncio.gather(*(reclamar() for _ in range(25)))
    ok = [d.title for d in r if d is not None]
    cmds = GRABADORA.vaciar()
    antes = await Note.find_one(Note.title == "n0").update(
        Inc({Note.meta.rating: 1}), response_type=UpdateResponse.OLD_DOCUMENT)
    out = {
        "comandos": sorted({next(iter(c)) for c in cmds}), "enviados": len(cmds),
        "ganados": len(ok), "distintos": len(set(ok)), "sin_documento": r.count(None),
        "devuelve_antes": antes.meta.rating,
    }
    GRABADORA.vaciar()
    out["con_sort"] = await aintento(
        Note.find(Note.status == "taken").sort("-title").first_or_none())
    return out


@caso("R14", "Transacción real, rollback y servidor sin soporte")
async def r14() -> dict:
    db = await preparar()
    db.create_collection("plain") if "plain" not in db.list_collection_names() else None
    out: dict[str, Any] = {}
    async with CLIENTE.start_session() as s:
        try:
            async with await s.start_transaction():
                await Plain(title="con sesión").insert(session=s)
                await Plain(title="olvidé la sesión").insert()
                raise RuntimeError("forzar rollback")
        except RuntimeError:
            pass
    out["quedan_tras_rollback"] = db.plain.distinct("title")
    solo = AsyncMongoClient(SOLO_URI)
    limpiar(SOLO_URI)
    await init_beanie(database=solo["r0_a"], document_models=[Plain])

    async def sin_soporte() -> None:
        async with solo.start_session() as s:
            async with await s.start_transaction():
                await Plain(title="standalone").insert(session=s)

    out["standalone"] = await aintento(sin_soporte())
    await solo.close()
    return out


if __name__ == "__main__":
    ejecutar("beanie3" if V3 else "beanie2", ["beanie", "beanie-core", "fastapi", "lazy-model"])
