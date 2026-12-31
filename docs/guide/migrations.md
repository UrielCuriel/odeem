# Migrations

The package `odeem-migrations` changes documents that are already stored. Each migration is a file that can be applied,
continued and reverted on its own. Install it with `pip install --pre odeem-migrations`.

You may not need one: a new field with a default can be read from old documents without touching them.

To add data that must exist, such as roles or examples, use a [seed](seeds.md) instead.

## Set it up

```toml
# pyproject.toml
[tool.odeem-migrations]
database = "shop"
models = ["shop.models"]
```

| Setting | Meaning | Default |
| --- | --- | --- |
| `directory` | Where the migrations are | `migrations` |
| `seeds` | Where the [seeds](seeds.md) are | `seeds` |
| `database` | Name of the database | The one in the URL |
| `url-env` | Environment variable with the MongoDB URL | `MONGODB_URL` |
| `models` | Modules with your models, for `check`, `indexes` and `new --from-models` | |

`--directory`, `--seeds`, `--database` and `--url-env` replace them for one run. The URL itself is never an argument, because
other users of the machine could see its password.

## The command

| Command | What it does |
| --- | --- |
| `odeem-migrations check` | Finds the documents that your models cannot read, by field and error. `--sample 1000` reads only some |
| `odeem-migrations new NAME` | Creates an empty migration |
| `odeem-migrations new NAME --from-models` | Drafts one from what changed in the models |
| `odeem-migrations status` | Shows which are applied. `--count` counts the documents left |
| `odeem-migrations up` | Applies everything that is pending |
| `odeem-migrations up ID` | Applies only that one, and those it requires. `--dry-run` only shows it |
| `odeem-migrations down ID` | Reverts only that one |
| `odeem-migrations environment` | Shows or records which environment the database is, for the [seeds](seeds.md#choose-where-it-runs) |
| `odeem-migrations indexes` | Compares the declared indexes. `--create` creates the missing ones |

## Draft from the models

`new NAME --from-models` compares your models with `migrations/models.json`, which describes them as they were the last
time. Run it once before changing anything, and commit that file.

A draft has a step for each change that old documents need. It does not guess: a value that only you know is a `TODO`,
and the file does not load until you replace it. It also cannot tell a rename from a removal, so it says so in a
comment. When several models share a collection with `Kind()`, a step only looks for the kinds that changed. What removes
data goes in a second file, to be applied later. A new constraint, such as a maximum length, is
not detected; `check` finds the documents that break it.

`models.json` describes the models of the last draft, not what is applied in a database. If you discard a draft, restore
that file too, or the next draft will not have its changes.

## Write a migration

The name of the file is its id. This one is `migrations/0001_price_in_cents.py`:

```py
"""Store prices as whole cents."""

from odeem_migrations import Update

requires = []

up = [
    Update(
        "products",
        pending={"price": {"$type": "double"}},
        set={"price": {"$toInt": {"$round": {"$multiply": ["$price", 100]}}}},
    )
]
down = [
    Update(
        "products",
        pending={"price": {"$type": "int"}},
        set={"price": {"$divide": [{"$toDouble": "$price"}, 100]}},
    )
]
```

- `requires` has the ids of those that must be applied before. Without them, a migration is independent.
- `up` and `down` are lists of steps. Without `down` it cannot be reverted, unless all its steps know how to undo
  themselves.

| Step | What it does | Undoes itself |
| --- | --- | --- |
| `AddField` | Gives a value to the documents without a field | Yes |
| `Rename` | Renames a field, and fails if a document has both names | Yes |
| `Update` | Computes fields inside MongoDB. It is the fastest | |
| `Transform` | Computes fields with a Python function | |
| `Run` | Calls your own asynchronous code, for example to use two collections | |
| `DropField`, `DropIndex` | Remove a field or an index | |

`pending` is a MongoDB filter for the documents that are left. Once changed, a document must stop matching it. That is
what lets a stopped migration continue without repeating anything, so a step that breaks the rule fails.

Name collections and fields as they are stored, and do not import your models: a migration must keep its meaning when
they change. Once it starts in a database, do not edit it: a different one under the same id is refused. See
[If something goes wrong](#if-something-goes-wrong).

## From Python

The same can be done from a script or a test. Migrations may come from files, with `load_migrations("migrations")`, or
be declared in code:

```python
from pymongo import AsyncMongoClient

from odeem import Attr, Model, OdeemContext
from odeem_migrations import (
    AddField,
    DropField,
    Migration,
    Transform,
    check_documents,
    create_indexes,
    inspect_migrations,
    migrate,
    revert,
)


class Product(Model, collection="products"):
    id: Attr[int]
    name: Attr[str]
    slug: Attr[str]
    stock: Attr[int]


def add_slug(document):
    return {"slug": document["name"].lower().replace(" ", "-")}


migrations = [
    Migration("0001_stock", AddField("products", "stock", 0)),
    Migration(
        "0002_slug",
        Transform(
            "products",
            pending={"slug": {"$exists": False}},
            fields=["name", "slug"],
            apply=add_slug,
        ),
        down=[DropField("products", "slug")],
    ),
]

client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])
await client["guide"]["products"].insert_many(
    [{"_id": 1, "name": "Red mug"}, {"_id": 2, "name": "Tea pot"}]
)

async with db:
    [products] = await check_documents([Product])
    print(products.unreadable, dict(products.problems))

    await migrate(migrations, only=["0002_slug"])
    plan = await inspect_migrations(migrations, count=True)
    print([(s.migration.id, s.state, s.counts) for s in plan.migrations])

    await migrate(migrations)
    print(await Product.find().where(Product.id.eq(1)).one())

    await revert(migrations, "0002_slug", confirm=["0002_slug"])
    await create_indexes(await Product.inspect_indexes())
# 2 {('slug', 'missing'): 2, ('stock', 'missing'): 2}
# [('0001_stock', 'pending', (2,)), ('0002_slug', 'applied', None)]
# id=1 name='Red mug' slug='red-mug' stock=0
```

A `Transform` receives the `_id` and the `fields` you declare, and returns the ones to set. If one of them changes in the
meantime, the document is computed again instead of being overwritten.

## Before and after

`--dry-run` counts what each step has pending now. It does not simulate them one after another, so a step that depends on
another one may count zero. It does import your files, and calls the `pending` of a `Run`: they are code that you trust.

At the end, `up` and `down` count again. If they say that some documents are pending again, something wrote them in the old
form in the meantime, or a later step undid it, such as removing a temporary field. Zero does not mean that there will not be
more: stop the old code first, and use `check` to be sure. This count is made once the migration is recorded, so if it fails the
migration is applied all the same, and the command says that it could not count.

## What needs to be confirmed

| Step | Needs `--confirm ID` |
| --- | --- |
| `DropField`, `DropIndex` | Always |
| `Run` | Yes, unless you write `Run(copy, pending, destructive=False)` |
| `Update`, `Transform` | Only with `destructive=True`, for example if it overwrites a value that is not kept anywhere |
| `AddField`, `Rename` | No, but undoing an `AddField` does |

`--dry-run` shows which ones. Confirming is telling that you know what you do, not a protection: nothing checks that
`destructive=False` is true. Migrations are code with all the permissions of who runs them, also with `--dry-run`, and who
writes them answers for what they do.

## If something goes wrong

- **MongoDB or your code fails:** the command shows the kind of error, its code or the line that raised it, and the step, but
  not the message, which may have stored values. From Python you get the original error.
- **It stops halfway:** run the same command again. The same goes for `down`.
- **You had to edit it after it started:** what it already did may not fit with the new steps, so `up` and `down` refuse.
  If you know that it does, pass `--accept-edit ID`. The same goes for changing `requires` or `down` in one that is applied,
  which does not run again, and for one recorded by an older version, which did not keep what it requires. Of a function only the name is compared: if you change its code, nothing notices.
- **It may remove data:** `up` and `down` refuse until you name the migration with `--confirm ID`, and also the ones that it
  requires if they need it. See [what needs to be confirmed](#what-needs-to-be-confirmed). Reverting cannot recover
  what was removed. Undoing an `AddField` removes the field from every document, also from those that had it before or got
  another value later.
- **A field was not copied everywhere:** `DropField(..., requires={"new": {"$exists": True}})` fails instead of losing the
  value of those documents.
- **Two processes start at once:** the second fails with `MigrationLockedError`. If the first died, its lock expires in a
  minute. One that stalls for longer than that stops instead of writing, but what it had already sent to MongoDB, or the
  code of a `Run`, may still finish. Before reverting right after such a stop, check that nothing is running.

`create_indexes()` and `indexes --create` never change or remove an index. If one differs from its declaration, declare
the new one with another name, create it, and remove the old one with `DropIndex`.

If creating several stops halfway, repeat it: only the missing ones are created. MongoDB also lists an index while it builds
it, so it may appear as present before it is ready.

## While the application is running

The application may have read a document before the migration changed it, and save it afterwards. `save()` only writes the
fields that it changed, but one of them may be the one you migrated, with a value in the old form.

If the model has `Revision()`, give its field to each step, such as `AddField("products", "stock", 0, revision="revision")`.
The step raises it, so that `save()` fails with `StaleDocumentError` instead of overwriting. `--from-models` writes it for you.

It protects only from what checks the revision. An `update()`, another driver, a model without `Revision()` and your own code in
a `Run` do not. For those, stop the writers, or use a new field as below.

Migrations never change `UpdatedAt()`.

## Deploy without stopping

Changing or renaming a field in place breaks the code that is running. Without a maintenance window, use a new field:

1. Deploy code that writes both fields, and can read documents without the new one.
2. Fill the new field with `Update` or `Transform`, and create the indexes.
3. Deploy code that only uses the new field.
4. Later, remove the old one with `DropField`.

Until step 3 every document keeps both fields, so the previous code can be deployed again.

From step 4 on it is better to go forward with another migration than to revert.
