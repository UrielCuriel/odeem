# Models

A model is a Pydantic class. Its fields are declared with `Attr`, and nothing on this page needs a connection.

```python
from datetime import datetime
from typing import Annotated, Literal

from bson import ObjectId
from pydantic import Field

from odeem import (
    Attr,
    BsonName,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Internal,
    Kind,
    Model,
    UniqueIndex,
    UpdatedAt,
    default,
    default_factory,
    metadata,
)


class Author(Embedded):
    name: Attr[str]
    email: Attr[Annotated[str, Internal()]]


class Article(Model, collection="articles"):
    id: Attr[Annotated[Id, Generated()]]
    slug: Attr[Annotated[str, UniqueIndex()]]
    title: Attr[Annotated[str, Field(max_length=80), BsonName("t")]]
    views: Attr[int] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    author: Attr[Author | None] = default(None)
    created_at: Attr[Annotated[datetime, CreatedAt()]]
    updated_at: Attr[Annotated[datetime, UpdatedAt()]]
```

- Every `Model` needs an `id`, stored as `_id`. It can have any type: use `Attr[str]` to provide it yourself.
- `Embedded` is a subdocument, with no identity or collection of its own.
- Without `collection=`, the name of the collection is the class name in lower case.

## Two ways to read a field

On the class, a field is a typed reference for queries. On an instance, it is the value.

```python
print(Article.title)  # Article.title
print(Article.find().where(Article.title.eq("Hello")).compile().filter)  # {'t': {'$eq': 'Hello'}}

ada = Author(name="Ada", email="ada@example.org")
print(ada.name)  # Ada
```

That is why fields are written `Attr[str]` and not `str`: type checkers see both uses without a plugin.

## Defaults

Use `default(value)`, or `default_factory(factory)` for a mutable value. Put constraints and descriptions in
`Annotated`, with Pydantic's `Field()` or any of its validators.

A validator runs more than once on the same value: when it is received, when the entity is created, when it is read and
when it is saved. So it must accept its own result and leave it as it is. `str.strip` does; adding a prefix does not, and
would change the document on every `save()`. For the same reason it must not have side effects.

## Markers

| Marker | Effect |
| --- | --- |
| `Generated()` | Odeem creates the `ObjectId` when inserting from a contract |
| `CreatedAt()` | Set when inserting from a contract |
| `UpdatedAt()` | Set when inserting from a contract, and on every update |
| `Revision()` | Counter that every update increments; `save()` checks it ([Writes](writes.md)) |
| `Kind()` | Tells apart the models that share a collection ([below](#several-models-in-a-collection)) |
| `BsonName("t")` | Name of the field in MongoDB |
| `Internal()` | The field cannot appear in a contract or an external filter by accident |
| `UniqueIndex()` | Declares a unique index, without creating it |

`Internal()` controls exposure. It does not encrypt the value or check permissions.

Pydantic's `Field(alias=...)`, or an `alias_generator`, names a field in the data that comes from outside, such as JSON. It
does not change the name in MongoDB, which is that of the field or its `BsonName()`. When a document is read or saved,
a `mode="before"` validator receives the names of the fields, not the aliases:

```python
class Address(Embedded):
    postal_code: Attr[str] = Field(alias="postalCode")


address = Address.model_validate({"postalCode": "00100"})  # Stored as {"postal_code": "00100"}
```

## One of several subdocuments

A field can hold one of several embedded models, as long as a field of theirs tells them apart:

```python
class Card(Embedded):
    kind: Attr[Literal["card"]] = default("card")
    last4: Attr[str]


class Transfer(Embedded):
    kind: Attr[Literal["transfer"]] = default("transfer")
    iban: Attr[str]


type Method = Annotated[Card | Transfer, Field(discriminator="kind")]


class Payment(Model, collection="payments"):
    id: Attr[Annotated[Id, Generated()]]
    method: Attr[Method]


payment = Payment(id=ObjectId(), method=Transfer(iban="ES91"))
if isinstance(payment.method, Transfer):
    print(payment.method.iban)  # ES91
```

- `kind` is a normal field, stored in MongoDB. You choose its name and its values, a `Literal` of `str` or `int`.
- `list[Method]` and `Method | None` work too. A union without a discriminator is rejected when the class is defined.
- In a query or an update, `at()` takes a field of the variant:

```python
card = Payment.method.at(Card.last4)
print(Payment.find().where(card.eq("4242")).compile().filter)  # {'method.last4': {'$eq': '4242'}}
```

An update that writes to a field of `Card` only reaches the payments made by card: Odeem adds that condition to the
filter.

A query does not: `at()` is a path, and another variant may use the same one. To ask only about cards, use `matches()`,
which adds the variant:

```python
by_card = Payment.method.matches(Card.last4.ne("4242"))  # no transfers
```

It also asks for several things of the same item of a list. See
[Several conditions on one embedded value](queries.md#several-conditions-on-one-embedded-value).

## Several models in a collection

A subclass of a model inherits its fields. By default it has a collection of its own:

```python
class Archived(Article, collection="archived_articles"):
    reason: Attr[str]


print(Archived.find().compile().collection)  # archived_articles
```

To keep several models in the same collection, mark a field of the base model with `Kind()`, and give each subclass its
value:

```python
class Event(Model, collection="events"):
    id: Attr[Annotated[Id, Generated()]]
    kind: Attr[Annotated[str, Kind()]]
    user: Attr[str]


class Click(Event, kind="click"):
    x: Attr[int]


class Visit(Event, kind="visit"):
    url: Attr[str]


print(Click.find().compile().filter)  # {'kind': {'$eq': 'click'}}
print(Event.find().where(Event.kind.in_(["click", "visit"])).compile().collection)  # events
```

- `Click` only finds, updates and deletes clicks. `Event` reaches all of them, and returns each document as a `Click` or
  a `Visit`: use `isinstance()` to tell them apart.
- `Event` has no documents of its own. Insert a `Click`, from a contract of `Click` or of `Event`.
- The value is stored, so it is written by hand: renaming the class does not affect your data. It cannot be changed.
- Import the modules of all the models before reading `Event`. A document of an unknown kind raises
  `UnknownKindError`; it is never skipped. `count()`, `select()`, `update()` and `delete()` of `Event` fail too, before
  writing anything. For a write, the check is one more query, so index what you filter by.
- To add a kind to an application that is running, deploy the class everywhere first, and then the code that inserts it.
  Until then, the operations of `Event` that reach those documents fail in the old version.
- To clean up a kind whose class no longer exists, ask for the whole collection with `any_kind()`:
  `Event.delete().any_kind().where(Event.kind.eq("old"))`. It also works in `update()`, `count()` and `select()`.
- A subclass can add fields, and change the default or the description of an inherited one, but nothing else about it.
- A class between the two, without `kind=`, only shares fields. A model with a kind cannot be extended.

An index that only one kind declares covers just its documents. Declare one that starts with `Event.kind` if you often
read a single kind.

## Metadata

What Odeem knows about a model is public.

```python
meta = metadata(Article)
print(meta.collection)  # articles
print(meta["title"].bson_name)  # t
print(meta["created_at"].managed)  # created_at
print(meta.resolve("author.name")[1])  # author.name
print([f["name"] for f in meta.describe()["fields"] if f["unique"]])  # ['slug']
```

`describe()` returns data that can be serialized to JSON, for your own tools.

## Dates and other types

Datetimes must have a time zone. They are stored in UTC with millisecond precision, as BSON does. `Decimal`, `UUID` and
`Enum` are supported; `date` is not, because BSON has no such type.

```python
from datetime import UTC

article = Article(
    id=ObjectId(),
    slug="hello",
    title="Hello",
    created_at=datetime.now(UTC),
    updated_at=datetime.now(UTC),
)
print(article.views, article.tags, article.author)  # 0 [] None
```
