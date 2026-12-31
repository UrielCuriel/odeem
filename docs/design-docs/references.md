---
title: Explicit references
description: "Ref and load_refs(), without hidden queries"
author: Claude, for Uriel
created: 2026-12-25
updated: 2026-12-29
status: Implemented
tags:
  - queries
---

# Explicit references

- Approved by Uriel (2026-12-28)
- Date: 2026-12-25
- Evidence: `packages/odeem/tests/test_refs.py`, against MongoDB 6 and 8 (A15)

## Decision

```python
class Member(Model):
    id: Attr[Annotated[Id, Generated()]]
    user: Attr[Ref[User]]

member = await Member.insert(Member(id=ObjectId(), user=Ref.to(user)))
members = await Member.find().where(Member.user.eq(Ref(User, user_id))).to_list()
users = await load_refs(m.user for m in members)   # a single query
users.get(members[0].user)                         # None if the user does not exist
```

- `Ref[User]` only stores the identifier, with the type that `User.id` declares. It is not a `DBRef`.
- A `Ref` field always contains a `Ref`. It does not turn into the entity depending on how it is queried, and reading it
  never launches another query.
- Pyright, mypy and ty tell `Ref[User]` from `Ref[Team]`. The identifier itself (`ref.id`) is `Any`, because Python cannot
  deduce its type from the model; it is checked when the reference is built.
- In JSON it is the identifier, so a contract with `Ref[User]` receives and returns a text or a number.
- It accepts `Ref[X] | None`, lists, embedded models, the model itself and models defined further down.

## Consequences

- There are no foreign keys and no cascading deletes. A reference may point to something that no longer exists, and
  `load_refs()` leaves it out of the result instead of failing.
- `load_refs()` receives references to a single model and returns complete entities. To project a contract, the model is
  queried directly with `in_`.
- `$lookup` and expanded views are left for later.
