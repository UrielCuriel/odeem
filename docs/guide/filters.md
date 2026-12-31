# Filters

The package `odeem-filters` lets an external client filter and sort, within what you declare. The client sends a JSON
document, so it can be written in any language. Install it with `pip install --pre odeem-filters`. It works with any
framework, or with none.

```python
from datetime import datetime
from typing import Annotated

from pydantic import Field, ValidationError

from odeem import Attr, Internal, Model, default, default_factory
from odeem_filters import Filters, InvalidFilterError, PagedFilters, filter_by, sort_by


class Note(Model, collection="notes"):
    id: Attr[int]
    title: Attr[str]
    open: Attr[bool] = default(True)
    tags: Attr[list[str]] = default_factory(list[str])
    owner: Attr[Annotated[str, Internal()]]
    created_at: Attr[datetime]


class NoteFilters(PagedFilters[Note]):
    open = filter_by(Note.open.eq)
    tags = filter_by(Note.tags.contains)
    title = filter_by(Note.title.eq, Note.title.in_, max_values=20)
    created_at = filter_by(Note.created_at.gte, Note.created_at.lt)
    sort = sort_by(Note.created_at.desc(), Note.title.asc())
```

Each attribute lists the operators allowed on one field. The type of the value is that of the field, so you do not repeat
it. The client calls the field like the attribute; `filter_by(..., name="created")` gives it another name.

## The document

This part is for whoever writes the client:

```json
{
  "where": {
    "open": true,
    "or": [
      {"title": {"in": ["Plan", "Notes"]}},
      {"created_at": {"gte": "2026-01-01T00:00:00Z"}}
    ]
  },
  "sort": ["-created_at"],
  "size": 20,
  "after": null
}
```

Every key is optional.

| Key | Meaning |
| --- | --- |
| `where` | Conditions by field. All of them must be met |
| `sort` | Orders, from those allowed. `-` means descending |
| `size` | Results per page |
| `after` | The `next` of the previous page, with the same `where` and `sort` |

| In `where` | Meaning |
| --- | --- |
| `{"open": true}` | Short for `{"open": {"eq": true}}` |
| `eq`, `ne` | Equal, not equal. `ne` also matches documents without the field |
| `gt`, `gte`, `lt`, `lte` | Greater, greater or equal, less, less or equal |
| `in` | Equal to any value of a list |
| `contains` | The field is a list, a set or a `tuple[X, ...]` that has the value |
| `and`, `or` | A list of groups like `where`: all of them, or at least one |
| `not` | One group, which must not be met |

It is made for the HTTP `QUERY` method, and also works as the body of a `POST`. In the URL of a `GET`, `where` is the same
JSON as text. [FastAPI](fastapi.md#lists-with-filters) shows the three.

`NoteFilters.model_json_schema()` returns the JSON Schema of the document, with the fields, operators and types that this
API allows. Give it to other teams, or generate a client from it:

```python
schema = NoteFilters.model_json_schema()
print(schema["properties"]["sort"]["items"]["enum"])  # ['-created_at', 'title']
print(list(schema["$defs"]["NoteFiltersTitle"]["properties"]))  # ['eq', 'in']
```

## Applying it

Validate the document, then apply it to a query:

```python
filters = NoteFilters.model_validate_json(
    '{"where": {"open": true, "or": [{"tags": {"contains": "work"}}, {"title": "Plan"}]}}'
)

mine = Note.find().where(Note.owner.eq("ada"))
command = filters.apply(mine).compile()
print(command.filter["$and"][0])  # {'owner': {'$eq': 'ada'}}
print(command.filter["$and"][1])  # {'open': {'$eq': True}}
print(command.filter["$and"][2])  # {'$or': [{'tags': {'$elemMatch': {'$eq': 'work'}}}, {'title': {'$eq': 'Plan'}}]}
print(command.sort)  # (('created_at', -1),)
```

Conditions are always added with `$and`: a client can narrow your query, and never widen it.

- `await filters.page(mine)` applies them and returns a [page](queries.md#pages). It reads `size` and `after`, which
  `PagedFilters` adds. `Filters` is the same without pages.
- `filters.predicates()` returns the conditions, for `update()` or `delete()`.

## What is rejected

Anything that you did not declare, and any value that is not of the type of the field:

```python
for document in (
    {"where": {"owner": "bob"}},
    {"where": {"title": {"gt": "a"}}},
    {"where": {"created_at": {"gte": "2026-01-01"}}},
    {"sort": ["owner"]},
    {"size": 500},
):
    try:
        NoteFilters.model_validate(document)
    except ValidationError as error:
        print(".".join(map(str, error.errors()[0]["loc"])), error.errors()[0]["type"])
# where.owner extra_forbidden
# where.title.gt extra_forbidden
# where.created_at.gte value_error
# sort.0 literal_error
# size less_than_equal
```

A date without a time zone is rejected, because it would be ambiguous. The constraints of the model do not apply to the
value searched for.

## Limits

A client chooses how conditions are combined, so the class limits how much work a document may ask for:

```python
class SmallFilters(NoteFilters):
    max_conditions = 5  # 20 by default.
    max_depth = 0  # Nested levels of and, or and not: 3 by default, and with 0 there are none.
    size: Annotated[int, Field(ge=1, le=50)] = 10
```

`in` accepts 100 values unless `max_values` says otherwise. MongoDB needs an index for each branch of an `or`, so leave
`max_depth = 0` if you cannot provide them.

## Order

`sort_by()` lists the orders that are allowed, and the first is the default. A client may ask for one, or for as many as
`max_orders` says. Give each one an index, as [Pages](queries.md#pages) explains.

## What cannot be declared

The class is checked when Python creates it. An `Internal()` field is rejected, because filtering or sorting by a value
reveals it:

```python
try:

    class Leaky(Filters[Note]):
        owner = filter_by(Note.owner.eq)

except InvalidFilterError as error:
    print(error)  # Leaky.owner: Note.owner is internal
```

So are a whole embedded model, and conditions over different fields in the same `filter_by()`. For a field of an embedded
model, use `Note.author.at(Author.name).eq`.

## Adding parameters

An attribute with a type is a parameter for your application, and filters nothing:

```python
class MyFilters(NoteFilters):
    locale: str = "en"


print(MyFilters(locale="es").locale)  # es
```
