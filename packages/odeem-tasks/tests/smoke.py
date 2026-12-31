"""Checks an installed package, without development dependencies or MongoDB.

uv run --isolated --no-project --with dist/*.whl packages/odeem-tasks/tests/smoke.py 0.1.0a1
"""

import asyncio
import sys
from importlib.metadata import metadata
from importlib.resources import files

from odeem import Attr, declared_indexes
from odeem.errors import NoActiveContextError
from odeem_tasks import Task, TaskRecord

info = metadata("odeem-tasks")
assert info["Version"] == sys.argv[1], info["Version"]
assert info["License-Expression"] == "Apache-2.0" and info["License-File"] == "LICENSE"
assert "site-packages" in str(files("odeem_tasks")), "the source code was imported"
assert files("odeem_tasks").joinpath("py.typed").is_file()


class Note(Task, kind="note"):
    text: Attr[str]


assert len(declared_indexes(TaskRecord)) == 3
try:
    asyncio.run(Note(text="a").enqueue())
except NoActiveContextError:
    print("ok", info["Version"])
else:
    raise AssertionError("a task was enqueued without a context")
