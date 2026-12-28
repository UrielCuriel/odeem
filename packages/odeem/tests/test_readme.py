"""El ejemplo del README se ejecuta tal cual."""

import os
import re
import sys
from pathlib import Path
from types import ModuleType

import pytest
from odeem import OdeemContext

README = Path(__file__).parent.parent / "README.md"


async def test_readme_example(
    db: OdeemContext, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    blocks = re.findall(r"```python\n(.*?)```", README.read_text(), re.S)
    assert len(blocks) == 1
    # Usa la base de la prueba, que se borra al terminar.
    source = blocks[0].replace('client["example"]', f'client["{db.database.name}"]')
    module = ModuleType("readme")
    monkeypatch.setitem(sys.modules, "readme", module)
    exec(compile(source, "README.md", "exec"), module.__dict__)
    await module.main(os.environ["ODEEM_MONGO_RS"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "{'name': {'$eq': 'Ada'}}"
    assert '"name":"Ada"' in lines[1] and "hash" not in lines[1]
    assert "name='Ada L.' logins=1" in lines[2]
    stored = await db.database["users"].find_one({})
    assert stored is not None and (stored["name"], stored["logins"]) == ("Grace", 1)
