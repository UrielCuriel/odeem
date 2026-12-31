# Aggregations

An aggregation summarizes documents inside MongoDB, so they are not sent to your program. Odeem has two ways to write
one: groups, which are typed and checked, and pipelines written by hand for everything else.

```python
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel
from pymongo import AsyncMongoClient

from odeem import Attr, Embedded, Group, Model, OdeemContext, count, default


class Line(Embedded):
    sku: Attr[str]
    quantity: Attr[int]


class Order(Model, collection="orders"):
    id: Attr[int]
    status: Attr[str]
    total: Attr[int]
    created_at: Attr[datetime]
    lines: Attr[list[Line]]
    coupon: Attr[str | None] = default(None)


class ByStatus(Group[Order]):
    status: Attr[str] = Order.status.key()
    orders: Attr[int] = count()
    revenue: Attr[int] = Order.total.sum()


client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])

async with db:
    for order in (
        Order(
            id=1,
            status="paid",
            total=30,
            created_at=datetime(2026, 1, 5, 9, tzinfo=UTC),
            lines=[Line(sku="pen", quantity=3), Line(sku="ink", quantity=1)],
        ),
        Order(
            id=2,
            status="paid",
            total=50,
            created_at=datetime(2026, 1, 31, 23, 30, tzinfo=UTC),
            lines=[Line(sku="pen", quantity=5)],
            coupon="WINTER",
        ),
        Order(
            id=3,
            status="open",
            total=20,
            created_at=datetime(2026, 2, 3, 9, tzinfo=UTC),
            lines=[Line(sku="ink", quantity=2)],
        ),
    ):
        await Order.insert(order)

    for row in await Order.find().group(ByStatus).sort(ByStatus.revenue.desc()).to_list():
        print(row)
# status='paid' orders=2 revenue=80
# status='open' orders=1 revenue=20
```

A `Group` declares what the result looks like and where each field comes from. It is a Pydantic model, so it can be
returned from an API. The declared type must be the one of the result: `revenue: Attr[str] = Order.total.sum()` is a
type error, and it also fails when the class is defined.

| Declaration | Gives |
| --- | --- |
| `field.key()` | One group for each value |
| `field.trunc("month")` | One group for each day, week, month, etc. of a date |
| `count()` | How many documents there are |
| `field.sum()`, `field.avg()` | Sum and average of an `int`, a `float` or a `Decimal` |
| `field.min()`, `field.max()` | Lowest and highest value |

With several keys there is one group for each combination. Without any, there is a single group with everything:

```python
class Totals(Group[Order]):
    orders: Attr[int] = count()
    average: Attr[float] = Order.total.avg()


async with db:
    paid = Order.find().where(Order.status.eq("paid")).group(Totals)
    print(await paid.one())  # orders=2 average=40.0
    lost = Order.find().where(Order.status.eq("lost")).group(Totals)
    print(await lost.one_or_none())  # None
```

If no document matches there are no groups, not a group with zeros.

## Before and after grouping

What comes before `group()` chooses documents, and what comes after it chooses groups:

```python
query = (
    Order.find()
    .where(Order.total.gte(10))
    .group(ByStatus)
    .where(ByStatus.orders.gt(1))
    .sort(ByStatus.revenue.desc())
    .limit(10)
)
print(query.compile().pipeline[0])  # {'$match': {'total': {'$gte': 10}}}
print(query.compile().pipeline[-3])  # {'$match': {'orders': {'$gt': 1}}}
```

`where()` before the group can use an index, and it reduces what MongoDB has to read. `await query.explain()` shows
the plan.

## Dates

A date is truncated to the instant when its day, month, etc. starts in a time zone, which is UTC by default. Weeks
start on Monday.

```python
MADRID = ZoneInfo("Europe/Madrid")


class Monthly(Group[Order]):
    month: Attr[datetime] = Order.created_at.trunc("month", MADRID)
    orders: Attr[int] = count()


async with db:
    for row in await Order.find().group(Monthly).sort(Monthly.month.asc()).to_list():
        print(row.month.astimezone(MADRID).date(), row.orders)
# 2026-01-01 1
# 2026-02-01 2
```

## Items of a list

`unwind=` names a list, and its items are grouped instead of the documents:

```python
class BySku(Group[Order], unwind=Order.lines):
    sku: Attr[str] = Order.lines.at(Line.sku).key()
    quantity: Attr[int] = Order.lines.at(Line.quantity).sum()
    lines: Attr[int] = count()


async with db:
    for row in await Order.find().group(BySku).sort(BySku.sku.asc()).to_list():
        print(row)
# sku='ink' quantity=3 lines=2
# sku='pen' quantity=8 lines=2
```

For a list of plain values, such as `tags: Attr[list[str]]`, use `Article.tags.key()`.

`count()` counts items here, and a document with an empty list has none. `key()`, `trunc()`, `min()` and `max()` can
also use the fields of the document. `sum()` and `avg()` cannot, because they would add the total of an order once for
each of its lines: that fails when the class is defined.

## Null and missing values

If the type of the field allows null:

- `sum()`, `avg()`, `min()` and `max()` ignore it. With nothing else in the group, `sum()` gives 0 and the
  others `None`.
- For `key()`, null and missing are the same group, whose value is `None`.

If it does not, a null or missing value fails, even if the model has a default: MongoDB groups what is stored, and the
default is not.

Type checkers see `Note.author.at(Author.name)` as a `str` even if the author may be null. Say so with `nullable()`:
`name: Attr[str | None] = Note.author.at(Author.name).nullable().key()`. It also works in `unwind=`.

## Stored values of another type

MongoDB does not fail when it adds a text or a list: it leaves it out, and the total looks right. A group fails instead,
with a `StoredTypeError` that names the field and the type it found. There is no way to turn this off. Leave such
documents out with `where()`, or correct them.

```python
from odeem.errors import StoredTypeError

async with db:
    await db.database["orders"].insert_one({"_id": 4, "status": "paid", "total": "15"})
    try:
        await Order.find().group(ByStatus).to_list()
    except StoredTypeError as error:
        print(error)
    await db.database["orders"].delete_one({"_id": 4})
# ByStatus.revenue: Order.total is stored as string in some document, and its type does not allow it
```

| Type in the model | Accepted in MongoDB |
| --- | --- |
| `int` | `int` and `long`, but not a `double`, even if it is 2.0 |
| `float` | `double`, `int` and `long` |
| `Decimal` | `decimal` |
| Any other | The type that Odeem writes for it |

- It fails even if a filter, an order or a limit of the groups would leave out the one with the wrong value.
- A key is only checked if its group is returned, so that MongoDB can use an index. The other groups are still right.
- With `unwind=`, anything stored in place of the list fails too, and so does an item of another type.
- Only the type is checked, not the constraints of the field.
- Inside a transaction, this error aborts it, as any other error of the server.

Some results are exact and others are not:

- A sum of `int` is exact. If it does not fit in 64 bits, it fails.
- A sum of `Decimal` is exact while its total, and those on the way to it, fit in 34 digits. After that MongoDB rounds
  without saying so.
- A sum of `float` and every average are approximate.

Text is compared with the collation of the collection. If it ignores case, `"a"` and `"A"` are one group.

## Kinds

A model with `kind=` groups only its own documents. The base model fails with `UnknownKindError` if the query chooses a
document of a kind it does not know, as `count()` does. This takes one more query. `any_kind()` before `group()` avoids
it and groups the whole collection.

## Internal fields

A group cannot use an `Internal()` field unless it is declared with `internal=True`, as in a contract.

## Pipelines written by hand

`aggregate()` adds your own stages after the query, and validates each result with a model:

```python
class Coupon(BaseModel):
    coupon: str
    orders: list[int]


stages: list[dict[str, Any]] = [
    {"$group": {"_id": "$coupon", "orders": {"$push": "$_id"}}},
    {"$project": {"_id": 0, "coupon": "$_id", "orders": 1}},
]

async with db:
    print(await Order.find().where(Order.coupon.ne(None)).aggregate(stages, Coupon).to_list())
# [Coupon(coupon='WINTER', orders=[2])]
```

- The pipeline runs in the active context, and in its transaction if there is one.
- Stages use the names in MongoDB, such as `_id`, and Odeem does not check them or the values they use. Only the
  result is validated, and Pydantic may convert it.
- A `BaseModel` ignores the fields that it does not declare, unless it has `extra="forbid"`. An Odeem model rejects
  them.
- Values are encoded as in the rest of Odeem: an `Enum`, a `Decimal` or a `Ref` can be used directly.
- An entity read this way cannot be saved with `save()`, because the stages may have changed it.
- `$out` and `$merge` are rejected: they write without updating the managed fields. So is `$changeStream`, which never
  ends. Use PyMongo for them.
- MongoDB decides about the rest. For example, `$geoNear` has to be the first stage, so it does not work after
  `where()`.

Write the stages in your code, and never take a stage, an operator or the name of a field from outside. A value from
outside must be where MongoDB cannot read it as an operator or a path:

| Place | Unsafe | Safe |
| --- | --- | --- |
| Filter of the first documents | `{"$match": {"name": value}}` | `.where(User.name.eq(value))` |
| A later `$match` | `{"name": value}` | `{"name": {"$eq": value}}` |
| An expression | `{"$concat": ["$name", value]}` | `{"$concat": ["$name", {"$literal": value}]}` |

The first `where()` is not a permission: a later `$lookup` or `$unionWith` can read other documents.
