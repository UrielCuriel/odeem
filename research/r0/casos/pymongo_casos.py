"""Casos R0 para PyMongo + Pydantic con una capa propia mínima.

`capa` (abajo) es la línea base que Odeem tiene que superar: lo que se consigue
con unas decenas de líneas propias, sólo con API pública de Pydantic y PyMongo.
"""


import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Annotated, Any, Self

from bson import ObjectId
from pydantic import BaseModel, ConfigDict, Field, create_model
from pymongo import AsyncMongoClient, IndexModel, ReturnDocument

from comun import GRABADORA, RS_URI, SOLO_URI, aintento, caso, ejecutar, intento, limpiar

# --- inicio de la capa propia -------------------------------------------------
_AMBITO: ContextVar[tuple[Any, Any] | None] = ContextVar("ambito", default=None)


@asynccontextmanager
async def usar(db: Any, sesion: Any = None) -> AsyncIterator[None]:
    ficha = _AMBITO.set((db, sesion))
    try:
        yield
    finally:
        _AMBITO.reset(ficha)


def bson(valor: Any) -> Any:
    """Codifica modelos con alias; deja intactos los tipos que BSON ya conoce."""
    if isinstance(valor, BaseModel):
        return {(f.alias or k): bson(getattr(valor, k)) for k, f in type(valor).model_fields.items()}
    if isinstance(valor, Mapping):
        return {k: bson(v) for k, v in valor.items()}
    if isinstance(valor, list | tuple | set):
        return [bson(v) for v in valor]
    return valor


class Modelo(BaseModel):
    model_config = ConfigDict(populate_by_name=True, arbitrary_types_allowed=True)
    __coleccion__: str = ""

    id: Annotated[ObjectId, Field(alias="_id", default_factory=ObjectId)]

    @classmethod
    def ruta(cls, camino: str) -> str:
        """Traduce 'meta.rating' a claves BSON; falla si el campo no existe."""
        actual: Any = cls
        partes = []
        for nombre in camino.split("."):
            campo = actual.model_fields[nombre]
            partes.append(campo.alias or nombre)
            actual = campo.annotation
        return ".".join(partes)

    @classmethod
    def donde(cls, **iguales: Any) -> dict[str, Any]:
        return {cls.ruta(k.replace("__", ".")): bson(v) for k, v in iguales.items()}

    @classmethod
    def _col(cls) -> tuple[Any, Any]:
        ambito = _AMBITO.get()
        if ambito is None:
            raise RuntimeError(f"{cls.__name__}: no hay ámbito activo")
        return ambito[0][cls.__coleccion__], ambito[1]

    async def insertar(self) -> Self:
        col, s = self._col()
        await col.insert_one(bson(self), session=s)
        return self

    @classmethod
    async def buscar(cls, filtro: dict[str, Any], **kw: Any) -> list[Self]:
        col, s = cls._col()
        return [cls.model_validate(d) async for d in col.find(filtro, session=s, **kw)]

    @classmethod
    async def modificar(cls, filtro: dict[str, Any], poner: dict[str, Any], *,
                        despues: bool = True, **kw: Any) -> Self | None:
        col, s = cls._col()
        d = await col.find_one_and_update(
            filtro, {"$set": {cls.ruta(k): bson(v) for k, v in poner.items()}}, session=s,
            return_document=ReturnDocument.AFTER if despues else ReturnDocument.BEFORE, **kw)
        return cls.model_validate(d) if d else None

    @classmethod
    def contrato(cls, nombre: str, *campos: str, parcial: bool = False) -> type[BaseModel]:
        defs: dict[str, Any] = {}
        for c in campos:
            f = cls.model_fields[c]
            tipo = Annotated[f.annotation, *f.metadata] if f.metadata else f.annotation
            defs[c] = (tipo, None) if parcial else (tipo, f)
        return create_model(nombre, __config__=ConfigDict(extra="forbid"), **defs)
# --- fin de la capa propia ----------------------------------------------------


class Meta(BaseModel):
    source: str = "web"
    rating: int = 0


class Note(Modelo):
    __coleccion__ = "notes"
    title: Annotated[str, Field(min_length=1, max_length=80)]
    body: str = ""
    internal_tag: Annotated[str, Field(alias="itag")] = "default"
    status: str = "new"
    meta: Meta = Meta()
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


CONTROL: Any = None
CLIENTE: Any = None


def preparar() -> Any:
    global CONTROL, CLIENTE
    CONTROL = limpiar()
    if CLIENTE is None:
        CLIENTE = AsyncMongoClient(RS_URI, event_listeners=[GRABADORA], tz_aware=True)
    GRABADORA.vaciar()
    return CONTROL["r0_a"]


@caso("R01", "Modelo completo válido/inválido sin MongoDB")
def r01() -> dict:
    return {"valido": intento(lambda: Note(title="Hola")), "invalido": intento(lambda: Note(title=""))}


@caso("R02", "Metadatos públicos sin conexión")
def r02() -> dict:
    return {"ruta": Note.ruta("meta.rating"), "alias": Note.ruta("internal_tag"),
            "restricciones": repr(Note.model_fields["title"].metadata)}


@caso("R03", "Contratos con create_model")
def r03() -> dict:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    Crear = Note.contrato("NoteCreate", "title", "body")
    Parche = Note.contrato("NotePatch", "title", "body", parcial=True)
    app = FastAPI()

    @app.post("/notes")
    def crear(n: Crear) -> Any:  # type: ignore[valid-type]
        return n

    @app.patch("/notes")
    def parchar(n: Parche) -> Any:  # type: ignore[valid-type]
        return n.model_dump(exclude_unset=True)

    c = TestClient(app)
    return {
        "restriccion_heredada": c.post("/notes", json={"title": ""}).status_code,
        "campo_interno_rechazado": c.post("/notes", json={"title": "a", "internal_tag": "x"}).status_code,
        "patch_omitido": c.patch("/notes", json={"body": "b"}).json(),
        "patch_null_no_permitido": c.patch("/notes", json={"body": None}).status_code,
        "openapi": {k: sorted(v.get("properties", {})) for k, v in
                    c.get("/openapi.json").json()["components"]["schemas"].items() if "Error" not in k},
    }


@caso("R04", "Mismo modelo en dos bases simultáneas")
async def r04() -> dict:
    preparar()

    async def en(b: str) -> None:
        async with usar(CLIENTE[b]):
            await asyncio.sleep(0)
            await Note(title=f"en {b}").insertar()

    await asyncio.gather(*(en(b) for b in ("r0_a", "r0_b") * 5))
    return {"concurrente": {b: CONTROL[b].notes.distinct("title") for b in ("r0_a", "r0_b")},
            "sin_ambito": await aintento(Note(title="x").insertar())}


@caso("R06", "Inspección de filtro sin ejecutar")
def r06() -> dict:
    return {"filtro": intento(lambda: Note.donde(internal_tag="x", meta__rating=3)),
            "campo_inexistente": intento(lambda: Note.donde(titel="a")),
            "valor_de_tipo_incorrecto": intento(lambda: Note.donde(meta__rating="no int"))}


@caso("R08", "Cambios disjuntos")
async def r08() -> dict:
    db = preparar()
    async with usar(CLIENTE["r0_a"]):
        n = await Note(title="t", body="b").insertar()
        db.notes.update_one({"_id": n.id}, {"$set": {"otro_servicio": 1}})
        await Note.modificar(Note.donde(id=n.id), {"title": "de A"})
        await Note.modificar(Note.donde(id=n.id), {"body": "de B"})
        d = db.notes.find_one({"_id": n.id})
        return {"final": {k: d[k] for k in ("title", "body", "otro_servicio")},
                "documento_borrado": await aintento(Note.modificar({"_id": ObjectId()}, {"title": "z"}))}


@caso("R09", "Índices parciales con las mismas claves")
async def r09() -> dict:
    db = preparar()
    await CLIENTE["r0_a"].partial.create_indexes([
        IndexModel([("code", 1)], name=f"code_{k}", unique=True, partialFilterExpression={"kind": k})
        for k in "ab"])
    return {"en_el_servidor": sorted(db.partial.index_information())}


@caso("R12", "Filtro, orden y conteo con alias")
async def r12() -> dict:
    preparar()
    async with usar(CLIENTE["r0_a"]):
        for i in range(6):
            await Note(title=f"n{i}", internal_tag="ab"[i % 2]).insertar()
        r = await Note.buscar(Note.donde(internal_tag="a"), sort=[(Note.ruta("title"), -1)], limit=2)
        return {"titulos": [x.title for x in r]}


@caso("R13", "find_one_and_update y reclamación concurrente")
async def r13() -> dict:
    preparar()
    async with usar(CLIENTE["r0_a"]):
        for i in range(10):
            await Note(title=f"n{i}").insertar()
        r = await asyncio.gather(*(Note.modificar(Note.donde(status="new"), {"status": "taken"},
                                                  sort=[("title", 1)]) for _ in range(25)))
    ok = [n.title for n in r if n]
    return {"ganados": len(ok), "distintos": len(set(ok))}


@caso("R14", "Transacción con sesión en el ámbito")
async def r14() -> dict:
    db = preparar()
    db.create_collection("notes")
    base = CLIENTE["r0_a"]
    async with CLIENTE.start_session() as s:
        try:
            async with await s.start_transaction():
                async with usar(base, s):
                    await Note(title="sin pasar sesión").insertar()
                    raise RuntimeError("forzar rollback")
        except RuntimeError:
            pass
    limpiar(SOLO_URI)
    solo = AsyncMongoClient(SOLO_URI)

    async def sin_soporte() -> None:
        async with solo.start_session() as s:
            async with await s.start_transaction(), usar(solo["r0_a"], s):
                await Note(title="standalone").insertar()

    out = {"quedan_tras_rollback": db.notes.distinct("title"), "standalone": await aintento(sin_soporte())}
    await solo.close()
    return out


if __name__ == "__main__":
    ejecutar("pymongo_pydantic", ["fastapi"])
