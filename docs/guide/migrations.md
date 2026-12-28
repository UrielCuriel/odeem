# Migrations

The package `odeem-migrations` changes documents that are already stored, and creates the indexes that your models
declare. Install it with `pip install --pre odeem-migrations`. Nothing runs by itself: you call it from a script or a
deployment job.

You may not need a migration. A new field with a default can be read from old documents without touching them.

## Declare a migration

This shop stored prices as decimal numbers and now wants whole cents:

```python
from collections.abc import Iterable

from pymongo import AsyncMongoClient

from odeem import Attr, Index, Model, OdeemContext
from odeem_migrations import (
    DropField,
    Migration,
    Transform,
    Update,
    create_indexes,
    inspect_migrations,
    migrate,
)


class Product(Model, collection="products"):
    id: Attr[int]
    name: Attr[str]
    slug: Attr[str]
    price_cents: Attr[int]

    @classmethod
    def indexes(cls) -> Iterable[Index]:
        return (Index(cls.slug.asc(), unique=True),)


def add_slug(document):
    return {"slug": document["name"].lower().replace(" ", "-")}


MIGRATIONS = [
    Migration(
        "0001_price_cents",
        Update(
            "products",
            pending={"price_cents": {"$exists": False}},
            set={"price_cents": {"$toInt": {"$round": {"$multiply": ["$price", 100]}}}},
        ),
    ),
    Migration(
        "0002_slug",
        Transform(
            "products",
            pending={"slug": {"$exists": False}},
            fields=["name", "slug"],
            apply=add_slug,
        ),
    ),
]
```

- `Update` runs inside MongoDB, so it is the fastest. `set` has an
  [aggregation expression](https://www.mongodb.com/docs/manual/reference/operator/aggregation/) for each field.
- `Transform` calls a Python function for each document, with its `_id` and the `fields` you declare. It returns the
  ones to set. If one of them changes in the meantime, the document is computed again.
- `pending` is a MongoDB filter for the documents that are left. Once changed, a document must stop matching it. That is
  what lets a stopped migration continue without repeating anything, so a step that breaks the rule fails. To change
  a value in place, write it to a new field, or mark the document with a version field.

Name collections and fields as they are stored, and do not import your models: a migration must keep its meaning when
the models change. Keep the list in order and add new migrations at the end.

## Run it

```python
client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])
await client["guide"]["products"].insert_many(
    [{"_id": 1, "name": "Red mug", "price": 7.5}, {"_id": 2, "name": "Tea pot", "price": 19.99}]
)

async with db:
    plan = await inspect_migrations(MIGRATIONS)
    print([(p.migration.id, p.steps[0].count) for p in plan.pending])

    print([(m.id, m.changed) for m in await migrate(MIGRATIONS)])
    print(await migrate(MIGRATIONS))
# [('0001_price_cents', 2), ('0002_slug', 2)]
# [('0001_price_cents', (2,)), ('0002_slug', (2,))]
# ()
```

`inspect_migrations()` only reads. `migrate()` runs what is pending and records it in the collection
`odeem_migrations`. If it stops halfway, run it again.

Only one process migrates a database at a time: the others fail with `MigrationLockedError`. The lock of a process that
died expires in a minute.

## Create indexes

Indexes are declared in the model, not in a migration. Create the missing ones after migrating the data they need:

```python
async with db:
    print(await create_indexes(await Product.inspect_indexes()))
# ('slug_1',)
```

It never changes or removes an index. If one differs from its declaration, declare the new one with another name, create
it, and remove the old one with a `DropIndex` step.

## Remove data

Removing a field cannot be undone, so its migration must be named when it runs:

```python
MIGRATIONS.append(
    Migration(
        "0003_drop_price",
        DropField("products", "price", requires={"price_cents": {"$exists": True}}),
    )
)

async with db:
    await migrate(MIGRATIONS, confirm=["0003_drop_price"])
    print(await client["guide"]["products"].find_one({"_id": 1}))
# {'_id': 1, 'name': 'Red mug', 'price_cents': 750, 'slug': 'red-mug'}
```

With `requires`, documents that do not match keep the field and the migration fails, instead of losing a value that was
never copied.

## Deploy without stopping

1. Deploy code that writes both the old and the new field, and can read documents without the new one.
2. Run the migration that fills the new field, and create the indexes.
3. Deploy code that only uses the new field.
4. Later, run the migration that removes the old one.

There is no automatic way back. Until step 3 every document keeps both fields, so the previous code can be deployed
again. To undo a migration, add another one.

Migrations do not raise `Revision()` or change `UpdatedAt()`.
