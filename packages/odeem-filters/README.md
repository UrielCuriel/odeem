# odeem-filters

Declares what an external client may filter and sort by, on top of
[Odeem](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem). The client sends a JSON document, so it can be
written in any language. It is an alpha, like Odeem itself.

```bash
pip install --pre odeem-filters
```

```python
from odeem_filters import PagedFilters, filter_by, sort_by


class NoteFilters(PagedFilters[Note]):
    open = filter_by(Note.open.eq)
    created_at = filter_by(Note.created_at.gte, Note.created_at.lt)
    sort = sort_by(Note.created_at.desc(), Note.title.asc())


filters = NoteFilters.model_validate_json(body)
page = await filters.page(Note.find())
```

```json
{
  "where": {"open": true, "created_at": {"gte": "2026-01-01T00:00:00Z"}},
  "sort": ["title"],
  "size": 20
}
```

- `and`, `or` and `not` combine conditions, up to the depth and number that you allow.
- `NoteFilters.model_json_schema()` describes the document to any client.
- Whatever is not declared is rejected. An `Internal()` field cannot be declared.
- Conditions are added to those of the query, so a client can only narrow it.
- It does not depend on a web framework. It is made for the HTTP `QUERY` method, and works with `POST` and `GET` too.
