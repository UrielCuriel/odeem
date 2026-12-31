"""The documents agree with each other: statuses of the design docs, and relative links."""

import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
DESIGNS = ROOT / "docs" / "design-docs"


def test_index_has_the_status_of_each_design() -> None:
    rows = dict(
        re.findall(
            r"^\| \[.+\]\((.+\.md)\) \| ([^|:]+)", DESIGNS.joinpath("index.md").read_text(), re.M
        )
    )
    found = {}
    for path in DESIGNS.glob("*.md"):
        status = re.search(r"^status: (.+)$", path.read_text(), re.M)
        assert status, f"{path.name} has no status"
        found[path.name] = status[1]
    del found["index.md"]
    assert {name: status.strip() for name, status in rows.items()} == found


def test_relative_links_work() -> None:
    broken = []
    for path in [*ROOT.glob("*.md"), *ROOT.glob("docs/**/*.md"), *ROOT.glob("packages/*/*.md")]:
        text = re.sub(r"^```.*?^```", "", path.read_text(), flags=re.M | re.S)
        for link in re.findall(r"\]\(([^)\s]+)\)", text):
            target = link.split("#")[0]
            if target and ":" not in target and not (path.parent / target).exists():
                broken.append(f"{path.relative_to(ROOT)}: {link}")
    assert not broken
