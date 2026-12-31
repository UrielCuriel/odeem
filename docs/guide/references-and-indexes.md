# References and indexes

## References

`Ref[User]` stores the identity of another document, and nothing else.

```python
from pymongo import AsyncMongoClient

from odeem import (
    Attr,
    Index,
    Model,
    OdeemContext,
    Ref,
    UniqueIndex,
    declared_indexes,
    default,
    load_refs,
)


class User(Model, collection="users"):
    id: Attr[str]
    name: Attr[str]


class Task(Model, collection="tasks"):
    id: Attr[int]
    title: Attr[str]
    owner: Attr[Ref[User] | None] = default(None)


client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])

async with db:
    ada = await User.insert(User(id="ada", name="Ada"))
    await Task.insert(Task(id=1, title="Write", owner=Ref.to(ada)))
    await Task.insert(Task(id=2, title="Review", owner=Ref(User, "bob")))

    tasks = await Task.find().sort(Task.id.asc()).to_list()
    print(tasks[0].owner)  # Ref(User, 'ada')

    # One query, however many tasks there are.
    users = await load_refs(task.owner for task in tasks)
    for task in tasks:
        owner = users.get(task.owner) if task.owner else None
        print(task.title, owner.name if owner else "no owner")
# Write Ada
# Review no owner
```

Reading a reference never runs a query, so a loop over tasks cannot turn into a query per task. MongoDB has no foreign
keys: a reference may point to a document that does not exist, as the second one does, and deleting a user does not
delete its tasks.

Filter by a reference like by any other value:

```python
print(Task.find().where(Task.owner.eq(Ref(User, "ada"))).compile().filter)
# {'owner': {'$eq': 'ada'}}
```

In JSON, a reference is the identity.

## Indexes

`UniqueIndex()` declares an index over one field. For the rest, override `indexes()`:

```python
from typing import Annotated


class Session(Model, collection="sessions"):
    id: Attr[str]
    token: Attr[Annotated[str, UniqueIndex()]]
    user: Attr[str]
    open: Attr[bool] = default(True)

    @classmethod
    def indexes(cls):
        return [Index(cls.user.asc(), cls.id.asc(), name="open_by_user", where=cls.open.eq(True))]


print([spec.name for spec in declared_indexes(Session)])  # ['token_1', 'open_by_user']
```

`Index` also takes `unique`, `sparse`, `expire_after` and `collation`.

**Declaring an index does not create it.** `inspect_indexes()` compares the declaration with the collection, and changes
nothing:

```python
async with db:
    plan = await Session.inspect_indexes()
    print([c.declared.name for c in plan.missing if c.declared])  # ['token_1', 'open_by_user']
    print(plan.satisfied)  # False
```

Creating it is a decision of yours, for example in a deployment script. Building an index on a large collection takes
time and resources.

```python
async with db:
    missing = [c.declared.to_pymongo() for c in plan.missing if c.declared]
    await db.database["sessions"].create_indexes(missing)
    print((await Session.inspect_indexes()).satisfied)  # True
```

`satisfied` means that MongoDB lists every declared index with the same definition. An index that is being built is
listed too, and a unique one can still fail if there are duplicates, so wait for `create_indexes()` to finish before
relying on it. Options that Odeem cannot compare do not count either: they are in `unverified` of each check.

`plan.different` and `plan.conflicts` are indexes that MongoDB would refuse to create, because another one is in the
way. `plan.additional` are not declared, and another application may need them.
