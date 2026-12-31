# odeem-migrations

Data migrations and seeds for MongoDB, on top of [Odeem](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem). Each
migration is a file that is applied, continued and reverted on its own. It is an alpha, like Odeem itself.

```bash
pip install --pre odeem-migrations
```

```toml
# pyproject.toml
[tool.odeem-migrations]
database = "shop"
models = ["shop.models"]
```

```bash
export MONGODB_URL=mongodb://localhost:27017

odeem-migrations check                       # which documents the models cannot read, and why
odeem-migrations new price_in_cents --from-models   # draft what changed in the models
odeem-migrations up 0002_price_in_cents --dry-run   # what it would change
odeem-migrations up 0002_price_in_cents      # apply only that one; without an id, all
odeem-migrations down 0002_price_in_cents    # revert only that one
odeem-migrations status
odeem-migrations indexes --create            # create the declared indexes that are missing
```

```python
# migrations/0002_price_in_cents.py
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

- `pending` tells which documents are left, so a run that dies halfway only has to be repeated. It needs no
  transactions, and works on a standalone server.
- Steps: `AddField`, `Rename`, `Update`, `Transform` (a Python function), `Run` (your own code, for several
  collections), `DropField` and `DropIndex`.
- What removes data or an index needs `--confirm` with the id of the migration. So does `Run`, unless it says
  `destructive=False`.
- Only one process migrates a database at a time.
- Everything is also a Python function: `migrate()`, `revert()`, `inspect_migrations()`, `check_documents()`.
- Nothing runs on import, on connection or on the first query.

## Seeds

Data that must exist, such as roles or examples, is kept apart from migrations, in `seeds/`:

```python
# seeds/roles.py
from odeem_migrations import Seed
from shop.models import Role

environments = ["*"]  # everywhere; ["dev", "test"], only there

seeds = [Seed(Role, [Role(id="admin", name="Administrator")])]
```

```bash
odeem-migrations environment dev   # record once which environment this database is
odeem-migrations seed              # add what is missing: what is for everywhere, and for dev
```

It can be repeated, and leaves the documents that exist as they are unless you name the fields to
update. With `once = True` it does not run again after it finishes.
