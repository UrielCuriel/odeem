# Contracts

A contract is the part of a model that crosses a boundary, such as the body of a request or a response. It is a Pydantic
model that repeats the name and type of each field, and inherits the rest from the model.

```python
from datetime import datetime
from typing import Annotated

from pydantic import Field, ValidationError

from odeem import (
    Attr,
    Contract,
    CreatedAt,
    Embedded,
    Generated,
    Id,
    Internal,
    Model,
    default,
    omitted,
)
from odeem.errors import InvalidContractError


class Author(Embedded):
    name: Attr[str]
    email: Attr[Annotated[str, Internal()]]


class Article(Model, collection="articles"):
    id: Attr[Annotated[Id, Generated()]]
    title: Attr[Annotated[str, Field(max_length=20)]]
    subtitle: Attr[str | None] = default(None)
    author: Attr[Author]
    review_notes: Attr[Annotated[str, Internal()]] = default("")
    created_at: Attr[Annotated[datetime, CreatedAt()]]


class ArticleCreate(Contract[Article]):
    title: str
```

The maximum length comes from the model, and unknown fields are rejected:

```python
for data in ({"title": "x" * 21}, {"title": "Hello", "views": 9}):
    try:
        ArticleCreate.model_validate(data)
    except ValidationError as error:
        print(error.errors()[0]["type"])
# string_too_long
# extra_forbidden
```

The declaration is checked when Python creates the class. A misspelled field, another type or an internal field fails
there, and not in a request:

```python
try:

    class Leaky(Contract[Article]):
        review_notes: str

except InvalidContractError as error:
    print(error)  # Leaky.review_notes is internal; pass internal=True if this is deliberate
```

## Partial changes

`omitted()` makes a field optional without accepting `None`. `provided()` tells a field that was not sent from one that
was sent as `None`:

```python
class ArticlePatch(Contract[Article]):
    title: str = omitted()
    subtitle: str | None = omitted()


print(ArticlePatch.model_validate({}).provided())  # {}
print(ArticlePatch.model_validate({"subtitle": None}).provided())  # {'subtitle': None}
```

Reading a field that was not sent raises `AttributeError`.

## Embedded models

To expose an embedded model that has internal fields, give it its own contract:

```python
class AuthorPublic(Contract[Author]):
    name: str


class ArticlePublic(Contract[Article]):
    id: Id
    title: str
    author: AuthorPublic


print(Article.find().select(ArticlePublic).compile().projection)
# {'_id': 1, 'title': 1, 'author.name': 1}
```

MongoDB only sends those fields.

## Other cases

- **Another name outside.** `Annotated[str, Field(alias="heading")]` in the contract changes the name in JSON, not in
  MongoDB.
- **A field the model does not have.** Mark it with `NotPersisted()`. Odeem validates it and never stores it.
- **A `@field_validator` in the model.** It cannot be inherited, so the contract is rejected. Write the validator in
  `Annotated` instead, for example with `AfterValidator`.
- **A contract built at runtime.** `Article.contract("TitleOnly", include=("title",))` works, but type checkers do not
  know its fields.
