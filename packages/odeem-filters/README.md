# odeem-filters

Declares what an external client may filter and sort by, on top of
[Odeem](https://github.com/UrielCuriel/odeem/tree/main/packages/odeem). It is an alpha, like Odeem itself.

```bash
pip install --pre odeem-filters
```

```python
from datetime import datetime

from odeem_filters import PagedFilters, filter_by, sort_by


class NoteFilters(PagedFilters[Note]):
    title: str = filter_by(Note.title.eq)
    since: datetime = filter_by(Note.created_at.gte)
    sort: str = sort_by(Note.created_at.desc(), Note.title.asc())


filters = NoteFilters.model_validate({"since": "2026-01-01T00:00:00Z", "sort": "title"})
page = await filters.page(Note.find())
```

- Each parameter is one condition, and its text is converted by the type of the field.
- Whatever is not declared is rejected. An `Internal()` field cannot be declared.
- Conditions are added to those of the query, so a client can only narrow it.
- It does not depend on a web framework. In FastAPI, use it as `Annotated[NoteFilters, Query()]`.
