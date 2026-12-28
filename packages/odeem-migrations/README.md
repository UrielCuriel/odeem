# odeem-migrations

Data migrations that can stop at any point and continue, and explicit index creation, on top of
[Odeem](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem). It is an alpha, like Odeem itself.

```bash
pip install --pre odeem-migrations
```

```python
from odeem_migrations import (
    DropField,
    Migration,
    Update,
    create_indexes,
    inspect_migrations,
    migrate,
)

MIGRATIONS = (
    Migration(
        "0001_price_cents",
        Update(
            "products",
            pending={"price_cents": {"$exists": False}},
            set={"price_cents": {"$toLong": {"$round": {"$multiply": ["$price", 100]}}}},
        ),
    ),
    Migration(
        "0002_drop_price",
        DropField("products", "price", requires={"price_cents": {"$exists": True}}),
    ),
)

async with db:
    plan = await inspect_migrations(MIGRATIONS)  # only reads
    await migrate(MIGRATIONS, confirm=["0002_drop_price"])
    await create_indexes(await Product.inspect_indexes())
```

- `pending` tells which documents are left. A run that dies halfway only has to be repeated, without transactions or
  saved positions, also on a standalone server.
- `Update` runs inside MongoDB. `Transform` runs a Python function and never overwrites a concurrent change.
- Whatever removes data or an index needs its migration to be named in `confirm`.
- A lock lets only one process migrate a database. It expires if that process dies.
- Nothing runs on import, on connection or on the first query, and no index is created or removed unless you ask.
- There is no automatic way back: undoing a migration is another migration.
