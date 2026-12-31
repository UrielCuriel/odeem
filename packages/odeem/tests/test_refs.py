"""P4: explicit references (A15)."""

import copy
import os
import pickle
from typing import Annotated, Any

import pytest
from bson import ObjectId
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from odeem import (
    Attr,
    BsonName,
    Contract,
    Embedded,
    Generated,
    Id,
    Model,
    OdeemContext,
    Ref,
    default,
    default_factory,
    load_refs,
    metadata,
)
from odeem.errors import InvalidQueryError, InvalidValueError, NoActiveContextError
from pydantic import ValidationError
from pymongo import AsyncMongoClient
from pymongo.monitoring import CommandListener


class User(Model, collection="users"):
    id: Attr[Annotated[Id, Generated()]]
    name: Attr[str]


class Admin(User, collection="users"):
    pass


class Team(Model, collection="teams"):
    id: Attr[str]


class Step(Embedded):
    by: Attr[Annotated[Ref[User], BsonName("b")]]


class Member(Model, collection="members"):
    id: Attr[Annotated[Id, Generated()]]
    user: Attr[Annotated[Ref[User], BsonName("u")]]
    team: Attr[Ref[Team] | None] = default(None)
    friends: Attr[list[Ref[User]]] = default_factory(list[Ref[User]])
    steps: Attr[list[Step]] = default_factory(list[Step])
    # Self-reference, and a model defined further down.
    parent: Attr[Ref[Member] | None] = default(None)
    badge: Attr[Ref[Badge] | None] = default(None)


class Badge(Model):
    id: Attr[int]


class UserCreate(Contract[User]):
    name: str


class MemberCreate(Contract[Member]):
    user: Ref[User]
    team: Ref[Team] | None


def test_only_matching_identities_are_accepted() -> None:
    identity = ObjectId()
    member = Member.model_validate({"id": ObjectId(), "user": str(identity), "badge": 3})
    assert member.user == Ref(User, identity) and member.badge == Ref(Badge, 3)
    assert copy.deepcopy(member) == pickle.loads(pickle.dumps(member)) == member
    with pytest.raises(AttributeError):
        member.user.id = 1
    # A subclass points to the same collection and is normalized to the declared model.
    assert Member(id=ObjectId(), user=Ref(Admin, identity)).user == Ref(User, identity)
    for wrong in ("nope", 5, None, Ref(Team, "a")):
        with pytest.raises(ValidationError):
            Member.model_validate({"id": ObjectId(), "user": wrong})
    with pytest.raises(InvalidValueError) as error:
        Ref(User, "secret")
    assert "secret" not in str(error.value)
    with pytest.raises(InvalidValueError):
        Member.find().where(Member.user.eq(Ref(Team, "a"))).compile()  # type: ignore[arg-type]


def test_metadata_describes_the_relation() -> None:
    fields = metadata(Member).fields
    assert (fields["user"].references, fields["friends"].references) == (User, User)
    assert fields["parent"].references is Member and fields["user"].embedded is None
    described = {f["name"]: f["references"] for f in metadata(Member).describe()["fields"]}
    assert described["badge"] == "Badge" and described["id"] is None


async def test_http_boundary() -> None:
    app = FastAPI()

    @app.post("/")
    async def create(data: MemberCreate) -> MemberCreate:
        assert isinstance(data.user, Ref)
        return data

    body = {"user": str(ObjectId()), "team": "t"}
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as http:
        assert (await http.post("/", json=body)).json() == body
        assert (await http.post("/", json={"user": "x", "team": None})).status_code == 422
    schema = app.openapi()["components"]["schemas"]["MemberCreate"]["properties"]
    assert schema["user"]["type"] == "string"


async def test_only_the_identity_is_stored(db: OdeemContext) -> None:
    async with db:
        user = await User.insert(UserCreate(name="Ada"))
        me = Ref.to(user)
        member = await Member.insert(
            Member(id=ObjectId(), user=me, friends=[me], steps=[Step(by=me)], badge=Ref(Badge, 1))
        )
        stored = await db.database["members"].find_one({})
        assert stored == {
            "_id": member.id,
            "u": user.id,
            "team": None,
            "friends": [user.id],
            "steps": [{"b": user.id}],
            "parent": None,
            "badge": 1,
        }
        assert await Member.find().where(Member.user.eq(me)).one() == member
        assert await Member.find().where(Member.friends.contains(me)).count() == 1

        member.parent = Ref.to(member)
        assert await member.save() is True and await member.save() is False
        assert await Member.find().where(Member.parent.eq(Ref.to(member))).one() == member


async def test_a15_reading_does_not_query_the_related_collection(db: OdeemContext) -> None:
    commands: list[str] = []

    class Listener(CommandListener):
        def started(self, event: Any) -> None:
            if event.command_name == "find":
                commands.append(event.command["find"])

        def succeeded(self, event: Any) -> None: ...
        def failed(self, event: Any) -> None: ...

    url = os.environ["ODEEM_MONGO_RS"]
    async with AsyncMongoClient[Any](url, event_listeners=[Listener()]) as client:
        async with OdeemContext(client[db.database.name]).scope():
            users = [await User.insert(UserCreate(name=n)) for n in ("a", "b")]
            orphan = Ref(User, ObjectId())
            for ref in (Ref.to(users[0]), Ref.to(users[1]), Ref.to(users[0]), orphan):
                await Member.insert(Member(id=ObjectId(), user=ref))
            members = await Member.find().to_list()
            assert [repr(m.user) for m in members] and commands == ["members"]

            loaded = await load_refs([*(m.user for m in members), None])
            assert commands == ["members", "users"]
            assert [loaded.get(m.user) for m in members] == [users[0], users[1], users[0], None]
            assert await load_refs([None]) == {} and len(commands) == 2


async def test_load_refs_rejects_what_it_cannot_do(db: OdeemContext) -> None:
    with pytest.raises(NoActiveContextError):
        await load_refs([])
    mixed: list[Any] = [Ref(Team, "a"), Ref(Badge, 1)]
    with pytest.raises(InvalidQueryError, match="Badge, Team"):
        await load_refs(mixed, using=db)
    assert await load_refs([Ref(Team, "a")], using=db) == {}
