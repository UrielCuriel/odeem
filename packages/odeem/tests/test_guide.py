"""Las páginas de docs/guide se ejecutan tal cual, y sus salidas son las que muestran."""

import ast
import inspect
import os
import re
import sys
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest
from pymongo import AsyncMongoClient

GUIDE = Path(__file__).parents[3] / "docs" / "guide"
PAGES = {p.name: text for p in sorted(GUIDE.glob("*.md")) if "```python" in (text := p.read_text())}


def expected_output(source: str) -> list[str]:
    """Comentarios tras un `print()`, y las líneas de comentario al final de un bloque."""
    lines = []
    for block in re.findall(r"```python\n(.*?)```", source, re.S):
        body = block.splitlines()
        tail = len(body)
        while tail and body[tail - 1].startswith("# "):
            tail -= 1
        lines += [m[1] for line in body[:tail] if (m := re.search(r"\bprint\(.*\)  # (.+)$", line))]
        lines += [line.removeprefix("# ") for line in body[tail:]]
    return lines


@pytest.mark.parametrize("page", PAGES)
async def test_guide_page(
    page: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    text = PAGES[page]
    source = "\n".join(re.findall(r"```python\n(.*?)```", text, re.S))
    name = f"odeem_guide_{uuid4().hex[:12]}"
    url = os.environ.get("ODEEM_MONGO_RS")
    connects = "mongodb://" in source
    if connects and not url:
        pytest.skip("define ODEEM_MONGO_RS para esta prueba")
    source = re.sub(r'"mongodb://[^"]*"', repr(url), source).replace(
        'client["guide', f'client["{name}'
    )
    module = ModuleType("guide")
    monkeypatch.setitem(sys.modules, "guide", module)
    code = compile(source, page, "exec", flags=ast.PyCF_ALLOW_TOP_LEVEL_AWAIT)
    try:
        result = eval(code, module.__dict__)
        if inspect.isawaitable(result):
            await result
    finally:
        if connects:
            async with AsyncMongoClient(url) as cleaner:
                for suffix in ("", "_archive"):
                    await cleaner.drop_database(name + suffix)
            if "client" in module.__dict__:
                await module.client.close()
    expected = expected_output(text)
    assert expected
    assert capsys.readouterr().out.splitlines() == expected


def test_guide_links() -> None:
    for page in GUIDE.glob("*.md"):
        for link in re.findall(r"\]\(([^)#:]+)\)", page.read_text()):
            assert (page.parent / link).exists(), f"{page.name}: {link}"
