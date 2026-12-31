# Seeds

A seed is data that must exist: the roles of an application, a list of countries, or examples to develop with. Seeds are
part of `odeem-migrations`, but they are not migrations:

| | Migration | Seed |
| --- | --- | --- |
| What it does | Changes documents that are already stored | Adds documents that must exist |
| Where it is | `migrations/` | `seeds/` |
| How it runs | `odeem-migrations up` | `odeem-migrations seed` |
| When | Once in each database, and it is recorded | As many times as you want, or [only once](#run-it-only-once) |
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

environments = ["*"]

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
the directory. A new file does not load until you say where it runs.

## Choose where it runs

`environments = ["*"]` means everywhere. With `environments = ["dev", "test"]`, the seed is for those environments only. An
empty list is an error, so that examples do not reach production because someone forgot to fill it in.

Each database keeps which environment it is. Record it once, when you create the database:

| Command | What it does |
| --- | --- |
| `odeem-migrations environment dev` | Records that this database is `dev`. A name only has `a-z`, `0-9`, `_` and `-` |
| `odeem-migrations environment` | Shows it |
| `odeem-migrations environment staging --replace dev` | Changes it, if it is still `dev` |
| `odeem-migrations seed` | Runs the seeds for everywhere, and those for its environment. It says which ones it skips |
| `odeem-migrations seed --env dev` | The same, but nothing runs if the database is not `dev` |
| `odeem-migrations seed roles` | Runs only that one, and fails if it is for another environment |
| `odeem-migrations seed --dry-run` | Writes nothing. It counts what it would do |

A database without a record only gets the seeds for everywhere.

This prevents mistakes, such as using the URL of production by accident. It is not a permission: who can write in the
database can change it. To protect it, give the user that runs `seed` a role that can only read the collection
`odeem_migrations_environment`.

The record is part of the data, so it is also in the backups. **After restoring a copy in another database, check it** with
`odeem-migrations environment`: a copy of development restored over production says `dev`.

## If the document exists

This is the same from Python, where a `SeedGroup` takes the place of a file:

```python
from typing import Annotated

from pymongo import AsyncMongoClient

from odeem import Attr, Contract, Generated, Id, Model, OdeemContext, UniqueIndex, default
from odeem_migrations import Seed, SeedGroup, create_indexes, seed, set_environment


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

    [result] = await seed([SeedGroup("roles", Seed(Role, roles), environments=["*"])])
    print(result)

    renamed = Seed(Role, roles, update=[Role.name])
    [result] = await seed([SeedGroup("roles", renamed, environments=["*"])])
    print(result)
    print(await Role.find().where(Role.id.eq("admin")).one())

    await create_indexes(await Country.inspect_indexes())
    examples = Seed(Country, countries, key=[Country.code])
    group = SeedGroup("countries", examples, environments=["dev"], once=True)
    [result] = await seed([group])
    print(result.skipped)

    await set_environment("dev")
    [result] = await seed([group])
    print(result.inserted)
    [result] = await seed([group])
    print(result.skipped)
# SeedResult(id='roles', inserted=1, updated=0, unchanged=1, skipped=None)
# SeedResult(id='roles', inserted=0, updated=1, unchanged=1, skipped=None)
# id='admin' name='Administrator' level=9
# environment
# 1
# finished
```

- By default, a document that exists is left as it is, even if it differs.
- With `update=[Role.name]`, it gets those fields if the seed gives them, and keeps the others. Odeem still manages its
  revision and dates. They are whole fields of the model, not paths inside them.
- `update=True` means every field that the seed gives, but not the ones left at their default. It fails if one of them is
  `Internal()`, or has an `Internal()` field inside, because it would bring back an old value such as the first password. To
  write it on purpose, name it.
- The stored document is loaded to update it. If it does not fit the model, the seed fails and says where, and changes no
  document of that batch. Correct it first with a [migration](migrations.md).
- A document is recognised by its `id`. If the `id` is generated, `key` says which fields identify it. Without that, the
  seed fails, because it would add the document again each time.
- The fields of `key` need a unique index in the database. The application may add the same document while the seed runs,
  and only the index prevents having it twice. Create it first, with `odeem-migrations indexes --create`.

When several models share a collection with `Kind()`, write a `Seed` for each kind, not for their base.

`documents` may also be a function that returns them, for example to create many. It is only called when the seed runs.

Every document of every seed is validated before writing any. MongoDB may still reject some, for example because of another
unique index. Then the seed fails and says how many, the others stay, and running it again continues. The
error also says what the previous seeds did.

## Run it only once

A seed adds what is missing, so it also brings back what someone deleted on purpose. Write `once = True` in the file to
prevent it. When it finishes, the database records it in `odeem_migrations_seeds`, and the next runs skip it.

- **If it stops halfway,** the next run goes over the whole file again and adds what is missing. Until it finishes, a document
  that someone deletes is added again.
- **Do not edit it once it finished.** If you add or remove documents, or change their keys or `update`, `seed` fails and
  runs nothing: restore the file and write another one. Changing any other value is not noticed, and does nothing.
- **If it only started,** an edited one is refused until you pass `--accept-edit ID`, when you know that what it already did is
  still right.
- Its documents are still created in each run, to compare their keys. If they need a variable, it has to be there.

## Create the first account

Do not put passwords or keys in a seed. Read them from the environment, in a function so that it only happens when the seed
runs:

```py
"""The first administrator."""

import os

from odeem_migrations import Seed
from shop.models import Account
from shop.security import hash_password

environments = ["*"]
once = True


def administrator():
    password = hash_password(os.environ["ADMIN_PASSWORD"])
    return [Account(id="admin", name="Administrator", password=password)]


seeds = [Seed(Account, administrator)]
```

Without `update`, running it never brings the first password back, and with `once` it does not bring back the account
either. To change the password later, do it in the application: a seed is not the place to rotate a secret.

## Before running it

`--dry-run` does not write or take the lock, but it does run your files, so what it counts may have changed by the time you
run it. Seeds are code, with all the permissions of who runs them: run only the ones you trust.

Two groups cannot have the same id. Removing a document from a seed does not remove it from the database.
