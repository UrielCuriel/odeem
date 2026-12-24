"""Casos R0 para LightODM (API asíncrona).

La conexión propia sale de variables de entorno y exige usuario y contraseña.
Aquí se usa la extensión documentada: redefinir get_async_collection().
"""

from __future__ import annotations

import asyncio
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any

from lightodm import MongoBaseModel
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel, ConfigDict, Field

from comun import GRABADORA, RS_URI, aintento, caso, ejecutar, intento, limpiar

BASE: ContextVar[str] = ContextVar("base", default="r0_a")
CONTROL: Any = None
CLIENTE: Any = None


def ahora() -> datetime:
    return datetime.now(timezone.utc)


class Raiz(MongoBaseModel):
    """Toda la extensión que hace falta para varias bases: un ContextVar."""

    model_config = ConfigDict(populate_by_name=True)

    @classmethod
    async def get_async_collection(cls) -> Any:
        return CLIENTE[BASE.get()][cls._get_collection_name()]


class Meta(BaseModel):
    source: str = "web"
    rating: int = 0


class Note(Raiz):
    title: Annotated[str, Field(min_length=1, max_length=80)]
    body: str = ""
    internal_tag: Annotated[str, Field(alias="itag")] = "default"
    info: Meta = Meta()
    created_at: datetime = Field(default_factory=ahora)
    updated_at: datetime = Field(default_factory=ahora)

    class Settings:
        name = "notes"


class Plain(Raiz):
    title: str
    body: str = ""

    class Settings:
        name = "plain"


class Secret(Raiz):
    title: str
    password_hash: Annotated[str, Field(exclude=True)] = "x"

    class Settings:
        name = "secrets"


class SinConfigurar(MongoBaseModel):
    title: str

    class Settings:
        name = "plain"


def preparar() -> Any:
    global CONTROL, CLIENTE
    CONTROL = limpiar()
    if CLIENTE is None:
        CLIENTE = AsyncIOMotorClient(RS_URI, event_listeners=[GRABADORA], tz_aware=True)
    GRABADORA.vaciar()
    return CONTROL["r0_a"]


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
async def r01() -> dict:
    return {"valido": intento(lambda: Note(title="Hola")), "invalido": intento(lambda: Note(title="")),
            "tipo_del_id": type(Note(title="a").id).__name__,
            "operar_sin_configurar": await aintento(SinConfigurar.afind({}))}


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {"campos_pydantic": {k: (str(f.annotation), f.alias) for k, f in Note.model_fields.items()},
            "coleccion": Note.Settings.name, "indices": "no existe el concepto"}


@caso("R06", "Inspección de filtro/update sin ejecutar")
def r06() -> dict:
    return {"constructor": "no hay: los filtros son diccionarios de MongoDB",
            "Clase.title": intento(lambda: Note.title)}


@caso("R03", "Contratos")
async def r03() -> dict:
    db = preparar()
    await Secret(title="s", password_hash="hash-real").asave()
    return {"contratos": "ninguno; modelo Pydantic normal",
            "Field(exclude=True)_en_bson": db.secrets.find_one()}


@caso("R04", "Mismo modelo en dos bases simultáneas (con la extensión ContextVar)")
async def r04() -> dict:
    preparar()

    async def en(b: str) -> None:
        BASE.set(b)
        await asyncio.sleep(0)
        await Plain(title=f"en {b}").asave()

    await asyncio.gather(*(en(b) for b in ("r0_a", "r0_b") * 5))
    return {"concurrente": {b: CONTROL[b].plain.distinct("title") for b in ("r0_a", "r0_b")},
            "de_fabrica": "una sola base por proceso (singleton y variables de entorno)"}


@caso("R08", "Cambios disjuntos de dos lectores y campos desconocidos")
async def r08() -> dict:
    db = preparar()
    n = Plain(title="t", body="b")
    await n.asave()
    db.plain.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
    a, b = await Plain.aget(n.id), await Plain.aget(n.id)
    a.title, b.body = "de A", "de B"
    GRABADORA.vaciar()
    await a.asave()
    cmd = GRABADORA.vaciar()[0]
    await b.asave()
    out = {"comando_de_save": cmd, "save_por_defecto": db.plain.find_one({"_id": n.id})}
    db.plain.delete_one({"_id": n.id})
    await b.asave()
    out["save_de_documento_borrado"] = "lo reinserta" if db.plain.find_one({"_id": n.id}) else "no"
    return out


@caso("R10", "Fechas y codificación")
async def r10() -> dict:
    db = preparar()
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    n = Note(title="a", created_at=local)
    await n.asave()
    previo = db.notes.find_one({"_id": n.id})["updated_at"]
    await n.asave()
    return {"save()": "NO actualiza updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] == previo
            else "actualiza updated_at",
            "hora_-06:00_leida": repr((await Note.aget(n.id)).created_at),
            "submodelo_en_update": await aintento(Note.aupdate_one({"_id": n.id}, {"$set": {"info": Meta()}}))}


@caso("R12", "Filtro, orden, proyección y conteo con alias")
async def r12() -> dict:
    preparar()
    await Note.ainsert_many([Note(title=f"n{i}", internal_tag="ab"[i % 2]) for i in range(6)])
    por_nombre = await Note.afind({"internal_tag": "a"})
    por_clave = await Note.afind({"itag": "a"}, sort=[("title", -1)], limit=2)
    return {"filtro_por_nombre_python": len(por_nombre), "filtro_por_clave_bson": [d.title for d in por_clave],
            "conteo": await Note.acount({"itag": "a"}),
            "proyeccion_parcial": await aintento(Note.afind({}, projection={"body": 1}))}


@caso("R13", "find_one_and_update")
def r13() -> dict:
    return {"metodo": [m for m in dir(MongoBaseModel) if "and_update" in m] or "no existe; se usa la colección cruda"}


@caso("R14", "Transacciones")
async def r14() -> dict:
    preparar()
    async with await CLIENTE.start_session() as s:
        return {"asave(session=)": await aintento(_con_sesion(s))}


async def _con_sesion(s: Any) -> Any:
    return await Plain(title="x").asave(session=s)


if __name__ == "__main__":
    ejecutar("lightodm", ["lightodm", "motor"])
