# Queries

A query is immutable: each method returns a new one. It can be built, reused and inspected without a connection.

```python
from pymongo import AsyncMongoClient

from odeem import (
    Attr,
    Contract,
    Embedded,
    Model,
    OdeemContext,
    default,
    default_factory,
)
from odeem.errors import MultipleResultsError


class Author(Embedded):
    name: Attr[str]


class Article(Model, collection="articles"):
    id: Attr[int]
    title: Attr[str]
    views: Attr[int] = default(0)
    tags: Attr[list[str]] = default_factory(list[str])
    author: Attr[Author | None] = default(None)


popular = Article.find().where(Article.views.gte(100)).sort(Article.views.desc())
command = popular.compile()
print(command.filter)  # {'views': {'$gte': 100}}
print(command.sort)  # (('views', -1),)
```

`compile()` shows exactly what will be sent.

## Conditions

| Method | Matches |
| --- | --- |
| `eq`, `ne` | Equal, or not equal |
| `gt`, `gte`, `lt`, `lte` | Greater or less |
| `in_([...])` | Any of the values |
| `contains(value)` | A list, `set`, `frozenset` or `tuple[X, ...]` that has the value |

Conditions are methods and not operators such as `==`, because type checkers could not check the operand of `==`.
`Article.views.eq("100")` is a type error, and it also fails when the query is compiled.

Several conditions in `where()` must all match. Combine them in other ways with `&`, `|` and `~`:

```python
query = Article.find().where(
    Article.tags.contains("python") | Article.tags.contains("mongodb"),
    ~Article.title.eq("Draft"),
)
print(query.compile().filter["$and"][1])  # {'$nor': [{'title': {'$eq': 'Draft'}}]}
```

Use `at()` for a field of an embedded model:

```python
by_ada = Article.author.at(Author.name).eq("Ada")
print(Article.find().where(by_ada).compile().filter)  # {'author.name': {'$eq': 'Ada'}}
```

### Several conditions on one embedded value

With a list, `at()` lets a different item meet each condition. `matches()` asks for one item that meets all of them:

```python
class Review(Embedded):
    author: Attr[str]
    stars: Attr[int]


class Book(Model, collection="books"):
    id: Attr[int]
    reviews: Attr[list[Review]] = default_factory(list[Review])


liked_by_ada = Book.reviews.matches(Review.author.eq("Ada"), Review.stars.gte(4))
print(Book.find().where(liked_by_ada).compile().filter["reviews"]["$elemMatch"])
# {'$and': [{'author': {'$eq': 'Ada'}}, {'stars': {'$gte': 4}}]}
```

- It always means that the value exists. In a field with a single embedded model, `matches()` leaves out the documents
  where it is null or missing, even with `ne()`.
- `matches(~c)` is "some item does not meet `c`", and `~matches(c)` is "no item meets `c`", which includes an empty list.
- In a [union](models.md#one-of-several-subdocuments), the value is also of the variant that the conditions are about.
- It can go inside another `matches()`, for a list inside an item.
- With an index on `(reviews.author, reviews.stars)`, MongoDB uses both fields. With `at()`, it can only use the first.

## Reading results

```python
client = AsyncMongoClient("mongodb://localhost:27017")
db = OdeemContext(client["guide"])

async with db:
    for number in range(1, 6):
        await Article.insert(
            Article(id=number, title=f"Article {number}", views=number * 50, tags=["python"])
        )

    print(len(await popular.to_list()))  # 4
    print(await popular.count())  # 4
    print((await Article.find().where(Article.id.eq(1)).one()).title)  # Article 1
    print(await Article.find().where(Article.id.eq(9)).one_or_none())  # None

    try:
        await popular.one_or_none()
    except MultipleResultsError:
        print("more than one")  # more than one
```

`one()` raises `NotFoundError` when there is no result. Neither method picks one of several results without telling
you: to get the first, use `limit(1)`.

## Only some fields

`select()` takes a [contract](contracts.md), and MongoDB only sends its fields:

```python
class ArticleTitle(Contract[Article]):
    title: str


async with db:
    first = await popular.select(ArticleTitle).limit(1).one()
    print(first)  # title='Article 5'
```

## Pages

```python
async with db:
    page = await popular.page(3)
    print([a.id for a in page.items])  # [5, 4, 3]
    page = await popular.page(3, page.next)
    print([a.id for a in page.items], page.next)  # [2] None
```

`page.next` is the cursor for the following page. The identity breaks ties, so a document that does not change is neither
repeated nor skipped, even if others are inserted or deleted in between.

- With an index on the fields of the filter, those of the order and `_id` last, the last page costs the same as the
  first. `skip()` reads everything it skips.
- The cursor is not encrypted. It contains the values of the sort fields, so sorting by an `Internal()` field is
  rejected.

## Many documents

`stream()` reads documents as you use them, instead of loading the whole list:

```python
async with db:
    total = 0
    async with Article.find().stream() as articles:
        async for article in articles:
            total += article.views
    print(total)  # 750
```

## Is it using an index?

`await query.explain()` returns the plan that MongoDB chooses.

## What is not covered

To summarize documents, or to write a pipeline by hand, see [Aggregations](aggregations.md).

There is no builder for text search or regular expressions. For those, use PyMongo directly: `db.database["articles"]`
is its collection. Odeem's validation does not apply there.
