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

## Markers

| Marker | Effect |
| --- | --- |
| `Generated()` | Odeem creates the `ObjectId` when inserting from a contract |
| `CreatedAt()` | Set when inserting from a contract |
| `UpdatedAt()` | Set when inserting from a contract, and on every update |
| `Revision()` | Counter that every update increments; `save()` checks it ([Writes](writes.md)) |
| `BsonName("t")` | Name of the field in MongoDB |
| `Internal()` | The field cannot appear in a contract or an external filter by accident |
| `UniqueIndex()` | Declares a unique index, without creating it |

`Internal()` controls exposure. It does not encrypt the value or check permissions.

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
