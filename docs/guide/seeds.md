# Seeds

A seed is data that must exist: the roles of an application, a list of countries, or examples to develop with. Seeds are
part of `odeem-migrations`, but they are not migrations:

| | Migration | Seed |
| --- | --- | --- |
| What it does | Changes documents that are already stored | Adds documents that must exist |
| Where it is | `migrations/` | `seeds/` |
| How it runs | `odeem-migrations up` | `odeem-migrations seed` |
| When | Once in each database, and it is recorded | As many times as you want, without a record |
| Models | Does not use them, so that it keeps its meaning | Uses the current ones, and validates with them |
| Going back | `down` | It never removes anything |

`up` never runs seeds, and `seed` never runs migrations. In a deployment, run `up` first: seeds write documents as the
models are now.

## Write a seed

`odeem-migrations new roles --seed` creates `seeds/roles.py`:

```py
"""Roles that the application needs."""

from odeem_migrations import Seed
from shop.models import Role

environments = []

seeds = [
    Seed(
        Role,
        [
            Role(id="admin", name="Administrator"),
            Role(id="reader", name="Reader"),
        ],
    )
]
```

Files run by name, and those that start with `_` are ignored. The setting `seeds` in `[tool.odeem-migrations]` changes
the directory.

## Choose where it runs

`environments = []` means everywhere. With `environments = ["dev", "test"]`, the seed is for those environments only:

| Command | What it runs |
| --- | --- |
| `odeem-migrations seed` | The seeds for every environment. It says which ones it skips |
| `odeem-migrations seed --env dev` | Those, and the ones for `dev` |
| `odeem-migrations seed roles` | Only that one |
| `odeem-migrations seed --dry-run` | Nothing. It counts what it would do |

So examples do not reach production unless someone asks for them.

## If the document exists

This is the same from Python, where a `SeedGroup` takes the place of a file:

```python
from typing import Annotated

from pymongo import AsyncMongoClient

from odeem import Attr, Contract, Generated, Id, Model, OdeemContext, UniqueIndex, default
from odeem_migrations import Seed, SeedGroup, create_indexes, seed


class Role(Model, collection="roles"):
    id: Attr[str]
    name: Attr[str]
    level: Attr[int] = default(1)


class Country(Model, collection="countries"):
    id: Attr[Annotated[Id, Generated()]]
    code: Attr[Annotated[str, UniqueIndex()]]
    name: Attr[str]


class CountryCreate(Contract[Country]):
    code: str
    name: str


roles = [Role(id="admin", name="Administrator"), Role(id="reader", name="Reader")]
countries = [CountryCreate(code="mx", name="Mexico")]

client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])

async with db:
    await Role.insert(Role(id="admin", name="Boss", level=9))

    [result] = await seed([SeedGroup("roles", Seed(Role, roles))])
    print(result)

    [result] = await seed([SeedGroup("roles", Seed(Role, roles, update=True))])
    print(result)
    print(await Role.find().where(Role.id.eq("admin")).one())

    await create_indexes(await Country.inspect_indexes())
    [result] = await seed([SeedGroup("countries", Seed(Country, countries, key=[Country.code]))])
    print(result.inserted)
# SeedResult(id='roles', inserted=1, updated=0, unchanged=1)
# SeedResult(id='roles', inserted=0, updated=1, unchanged=1)
# id='admin' name='Administrator' level=9
# 1
```

- By default, a document that exists is left as it is, even if it differs.
- With `update=True`, it gets the fields that the seed gives, but not the ones left at their default, and keeps the others. Odeem still manages its revision and
  dates.
- A document is recognised by its `id`. If the `id` is generated, `key` says which fields identify it. Without that, the
  seed fails, because it would add the document again each time.
- The fields of `key` need a unique index in the database. The application may add the same document while the seed runs,
  and only the index prevents having it twice. Create it first, with `odeem-migrations indexes --create`.

When several models share a collection with `Kind()`, write a `Seed` for each kind, not for their base.

`documents` may also be a function that returns them, for example to create many. It is only called when the seed runs.

Every document of every seed is validated before writing any. MongoDB may still reject some, for example because of another
unique index. Then the seed fails and says how many, the others stay, and running it again continues. The
error also says what the previous seeds did.

`--dry-run` does not write or take the lock, but it does run your files, so what it counts may have changed by the time you
run it. Seeds are code: run only the ones you trust.

Two groups cannot have the same id. Removing a document from a seed does not remove it from the database.
Do not put passwords or keys in a seed: read them from the environment.
