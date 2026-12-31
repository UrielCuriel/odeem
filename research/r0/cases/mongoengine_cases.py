"""R0 cases for MongoEngine (sync)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import mongoengine as me
from mongoengine.context_managers import switch_db
from mongoengine.connection import disconnect_all

from common import (
    RECORDER, RS_URI, capture_logs, case, run_cases, attempt, clean,
)


def now() -> datetime:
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
    created_at = me.DateTimeField(default=now)
    updated_at = me.DateTimeField(default=now)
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


def prepare(uri: str = RS_URI) -> Any:
    global CONTROL
    disconnect_all()
    CONTROL = clean(uri)
    me.connect("r0_a", host=uri, event_listeners=[RECORDER], uuidRepresentation="standard")
    me.connect("r0_b", alias="b", host=uri, event_listeners=[RECORDER],
               uuidRepresentation="standard")
    RECORDER.drain()
    return CONTROL["r0_a"]


@case("R01", "Complete model, valid/invalid, without MongoDB")
def r01() -> dict:
    return {
        "valid": attempt(lambda: Note(title="Hello").validate()),
        "constructor_accepts_invalid": attempt(lambda: Note(title="", info=Meta(rating="x"))),
        "validate_of_invalid": attempt(lambda: Note(title="").validate()),
        "unknown_field": attempt(lambda: Note(titel="a")),
    }


@case("R02", "Public metadata without a connection")
def r02() -> dict:
    return {
        "fields": {k: (type(f).__name__, f.db_field, f.required) for k, f in Note._fields.items()},
        "collection": attempt(Note._get_collection_name),
        "indexes": attempt(lambda: [dict(s) for s in Partial._meta["index_specs"]]),
        "note": "_fields and _meta have an underscore; there is no documented public API",
    }


@case("R06", "Inspecting a filter/update without running it")
def r06() -> dict:
    disconnect_all()
    without = attempt(lambda: Note.objects(title="a")._query)
    prepare()
    return {
        "filter_without_connection": without,
        "filter_with_connection": attempt(lambda: Note.objects(internal_tag="x", info__rating__gt=3)._query),
        "commands": RECORDER.drain(),
        "value_of_wrong_type": attempt(lambda: Note.objects(info__rating__gt="not int")._query),
        "missing_field": attempt(lambda: Note.objects(titel="a")._query),
        "missing_nested_field": attempt(lambda: Note.objects(info__ratign=1)._query),
        "inspectable_update": "no public way; transform.update is internal",
    }


@case("R03", "Contracts")
def r03() -> dict:
    return {"pydantic_integration": "none",
            "to_json": attempt(lambda: Note(title="a").to_json()),
            "json_schema": attempt(lambda: Note.schema())}


@case("R04", "Same model in two databases at once")
def r04() -> dict:
    prepare()

    def write_in(alias: str) -> None:
        with switch_db(Plain, alias) as P:
            time.sleep(0.02)
            P(title=f"in {alias}").save()

    with ThreadPoolExecutor(2) as ex:
        list(ex.map(write_in, ["default", "b"] * 5))
    out = {"switch_db_in_2_threads": {b: sorted(CONTROL[b].plain.distinct("title")) for b in ("r0_a", "r0_b")}}
    for b in ("r0_a", "r0_b"):
        CONTROL[b].plain.delete_many({})
    out["query_with_using"] = attempt(lambda: Plain.objects.using("b").create(title="using b"))
    out["using_saves_to"] = [b for b in ("r0_a", "r0_b") if CONTROL[b].plain.count_documents({})]
    return out


@case("R07", "Two chained sets and a parent/child conflict")
def r07() -> dict:
    prepare()
    n = Note(title="t0").save()
    RECORDER.drain()
    Note.objects(id=n.id).update_one(set__title="t1", set__body="b1", set__internal_tag="z")
    u = RECORDER.drain()[-1]["updates"][0]["u"]
    r = attempt(lambda: Note.objects(id=n.id).update_one(set__info=Meta(source="x"), set__info__rating=5))
    return {"two_sets": u, "parent_and_child": r, "reached_the_server": bool(RECORDER.drain())}


@case("R08", "Disjoint changes from two readers, and unknown fields")
def r08() -> dict:
    db = prepare()
    out: dict[str, Any] = {}
    n = Plain(title="t", body="b").save()
    db.plain.update_one({"_id": n.id}, {"$set": {"other_service": 1}})
    a, b = Plain.objects.get(id=n.id), Plain.objects.get(id=n.id)
    a.title, b.body = "from A", "from B"
    RECORDER.drain()
    a.save()
    out["save_command"] = RECORDER.drain()[-1]
    b.save()
    out["default_save"] = db.plain.find_one({"_id": n.id})
    out["reading_an_unknown_field_in_strict_mode"] = attempt(lambda: Strict.objects.first())
    k = Note(title="t").save()
    a, b = Note.objects.get(id=k.id), Note.objects.get(id=k.id)
    a.info.source, b.info.rating = "A", 9
    a.save()
    b.save()
    out["disjoint_submodel"] = db.notes.find_one({"_id": k.id})["info"]
    z = Plain(title="deleted", body="text_body").save()
    z = Plain.objects.get(id=z.id)
    db.plain.delete_one({"_id": z.id})
    z.title = "change"
    out["save_of_a_deleted_document"] = [attempt(z.save), db.plain.find_one({"_id": z.id})]
    out["optimistic_revision"] = "by hand, with save(save_condition={...})"
    return out


@case("R09", "Partial indexes with the same keys")
def r09() -> dict:
    logged = capture_logs()
    db = prepare()
    out: dict[str, Any] = {
        "ensure_indexes": attempt(Partial.ensure_indexes),
        "on_the_server": sorted(db.partial.index_information()),
        "compare_indexes": attempt(Partial.compare_indexes),
    }
    db.mail.create_index("email", name="email_1")
    out["same_name_other_options"] = attempt(Mail.ensure_indexes)
    db = prepare()
    Mail.objects.first()
    out["commands_on_first_use"] = [next(iter(c)) for c in RECORDER.drain()]
    out["log_warnings"] = logged
    return out


@case("R10", "Managed dates and encoding")
def r10() -> dict:
    db = prepare()
    n = Note(title="a").save()
    previous = db.notes.find_one({"_id": n.id})["updated_at"]
    time.sleep(0.005)
    n.body = "x"
    n.save()
    local = datetime(2026, 1, 1, 12, tzinfo=timezone(timedelta(hours=-6)))
    m = Note(title="f", created_at=local).save()
    return {
        "save()": "does NOT update updated_at" if db.notes.find_one({"_id": n.id})["updated_at"] == previous
        else "updates updated_at",
        "time_-06:00_read": repr(Note.objects.get(id=m.id).created_at),
        "submodel_in_raw_collection": attempt(
            lambda: Note._get_collection().update_one({"_id": n.id}, {"$set": {"info": Meta()}})),
    }


@case("R11", "Reference by id without implicit loading")
def r11() -> dict:
    db = prepare()
    tags = [Tag(label=f"x{i}").save() for i in range(3)]
    for t in tags:
        Linked(title=t.label, tag=t).save()
    out: dict[str, Any] = {"bson": db.linked.find_one()}
    RECORDER.drain()
    docs = list(Linked.objects)
    out["queries_when_reading_3"] = len(RECORDER.drain())
    [d.tag.label for d in docs]
    out["extra_queries_when_accessing_.tag"] = len(RECORDER.drain())
    [d.tag for d in Lazy.objects]
    out["LazyReferenceField_queries"] = len(RECORDER.drain())
    db.tags.delete_many({})
    out["orphan_reference"] = attempt(lambda: Linked.objects.first().tag)
    return out


@case("R12", "Filter, sort, projection and count with an alias")
def r12() -> dict:
    prepare()
    for i in range(6):
        Note(title=f"n{i}", internal_tag="ab"[i % 2]).save()
    RECORDER.drain()
    q = Note.objects(internal_tag="a").order_by("-title").limit(2)
    out = {"titles": [d.title for d in q], "count": q.count(),
           "count_with_limit": q.count(with_limit_and_skip=True)}
    p = Note.objects(internal_tag="a").only("title").first()
    out["only()_field_not_read"] = repr(p.internal_tag)
    out["sort_with_alias"] = [d.title for d in Note.objects.order_by("-internal_tag", "title")]
    out["commands"] = RECORDER.drain()
    return out


@case("R13", "find_one_and_update and concurrent claiming")
def r13() -> dict:
    prepare()
    for i in range(10):
        Note(title=f"n{i}").save()
    RECORDER.drain()

    def claim(_: int) -> Any:
        return Note.objects(status="new").order_by("title").modify(set__status="taken", new=True)

    with ThreadPoolExecutor(25) as ex:
        r = list(ex.map(claim, range(25)))
    ok = [d.title for d in r if d]
    return {"commands": sorted({next(iter(c)) for c in RECORDER.drain()}),
            "won": len(ok), "distinct": len(set(ok))}


@case("R14", "Real transaction, rollback and a server without support")
def r14() -> dict:
    """No API of its own in 0.29.3: the transaction is opened with PyMongo."""
    db = prepare()
    Plain(title="previous").save()
    client = me.get_connection()
    with client.start_session() as ses:
        try:
            with ses.start_transaction():
                Plain(title="save() inside the block").save()
                raise RuntimeError("force rollback")
        except RuntimeError:
            pass
        out = {"left_after_rollback": db.plain.distinct("title")}
        out["save_accepts_session"] = attempt(lambda: Plain(title="x").save(session=ses))
    return out


if __name__ == "__main__":
    run_cases("mongoengine", ["mongoengine"])
