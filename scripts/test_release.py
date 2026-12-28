import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import release
from release import PullRequest, ReleaseError


def pull(number, *labels, body="", base="main", head=None, merged_at=None, sha=None):
    return PullRequest(
        number=number,
        base=base,
        head=head or f"branch-{number}",
        labels=labels,
        body=body,
        url=f"https://example.test/{number}",
        merged_at=merged_at,
        merge_sha=sha,
    )


def test_a_stacked_pull_request_lands_with_its_squashed_parent():
    pulls = [
        pull(1, head="work", merged_at="2026-01-01", sha="old"),
        pull(5, base="work", merged_at="2026-01-02", sha="inner"),
        pull(6, base="branch-5", merged_at="2026-01-01T12", sha="inner-2"),
        pull(4, head="work", merged_at="2026-01-03", sha="new"),
        # Merged into the branch after the branch had reached main.
        pull(7, base="work", merged_at="2026-01-04", sha="lost"),
        pull(8, sha="open"),
        pull(9, head=release.BRANCH, merged_at="2026-01-03", sha="new"),
    ]
    main = {"old", "new"}
    assert [p.number for p in release.unreleased(pulls, main, {"old"})] == [4, 5, 6]
    assert [p.number for p in release.unreleased(pulls, main, set())] == [1, 4, 5, 6]


def test_a_stack_merged_at_once_keeps_its_original_bases():
    pulls = [
        pull(4, head="work", merged_at="2026-01-01", sha="m4"),
        pull(5, base="work", merged_at="2026-01-01", sha="m5"),
        pull(6, base="branch-5", merged_at="2026-01-02", sha="m6"),
    ]
    main = {"m4", "m5", "m6"}
    assert [p.number for p in release.unreleased(pulls, main, set())] == [4, 5, 6]
    assert [p.number for p in release.unreleased(pulls, main, {"m4", "m5"})] == [6]


def test_a_fork_branch_is_not_part_of_a_stack():
    data = {
        "number": 1,
        "base": {"ref": "main"},
        "head": {"ref": "release/next", "repo": {"full_name": "someone/odeem"}},
        "labels": [],
        "body": None,
        "html_url": "",
        "merged_at": None,
        "merge_commit_sha": None,
    }
    assert release.parse_pull(data, "owner/odeem").head != release.BRANCH


def test_entries_are_grouped_and_linked():
    first = pull(
        1,
        "change: breaking",
        body="## Why\n\n- no\n\n## Changelog\n<!-- help -->\n- New thing\n  on two lines.\n"
        "- **Breaking:** rename it:\n\n  ```python\n  # not a heading\n  ```\n\n## Signature\n- no",
    )
    second = pull(2, "bug", "change: fix", body="## Changelog\r\n\r\n- Repaired.\r\n")
    assert release.render([first, second, pull(3, "change: internal")]) == (
        "### Breaking changes\n\n"
        "- Rename it:\n\n  ```python\n  # not a heading\n  ```"
        " ([#1](https://example.test/1))\n\n"
        "### New and changed\n\n"
        "- New thing\n  on two lines. ([#1](https://example.test/1))\n\n"
        "### Fixed\n\n"
        "- Repaired. ([#2](https://example.test/2))"
    )


@pytest.mark.parametrize(
    ("labels", "body", "message"),
    [
        ([], "", "exactly one"),
        (["change: fix", "change: feature"], "", "exactly one"),
        (["change: fix"], "## Changelog\n\n<!-- help -->\n", "needs a Changelog"),
        (["change: internal"], "## Changelog\n- Something", "but has a Changelog"),
        (["change: feature"], "## Changelog\n- **Breaking:** x", "if, and only if"),
        (["change: breaking"], "## Changelog\n- x", "if, and only if"),
        (["change: feature"], "## Changelog\nJust text", "as a list"),
        (["change: feature"], "## Changelog\n- x\n### More", "headings"),
    ],
)
def test_an_ambiguous_pull_request_is_rejected(labels, body, message):
    with pytest.raises(ReleaseError, match=message):
        release.entries(pull(1, *labels, body=body))


@pytest.mark.parametrize(
    ("current", "labels", "stages", "expected"),
    [
        ("0.1.0a1", ["change: breaking"], [], ["alpha"]),
        ("0.1.0b2", ["change: fix"], ["change: internal"], ["beta"]),
        ("0.1.0a3", ["change: fix"], ["release: rc"], ["rc"]),
        ("0.1.0rc1", ["change: fix"], ["release: stable"], ["stable"]),
        ("0.1.0", ["change: fix", "change: internal"], [], ["patch"]),
        ("0.1.0", ["change: fix", "change: feature"], [], ["minor"]),
        ("0.1.0", ["change: breaking"], ["release: alpha"], ["minor", "alpha"]),
    ],
)
def test_version_bumps(current, labels, stages, expected):
    assert release.version_bumps(current, labels, stages) == expected


@pytest.mark.parametrize(
    ("current", "stages"),
    [("1.0.0", []), ("0.1.0.dev1", []), ("0.1.0a1", ["release: beta", "release: rc"])],
)
def test_undecided_versions_are_rejected(current, stages):
    with pytest.raises(ReleaseError):
        release.version_bumps(current, ["change: fix"], stages)


def test_changelog_absorbs_the_unreleased_section():
    text = (
        "# Changelog\n\nIntro.\n\n## 0.1.0a1 — Unreleased\n\nBy hand.\n\n"
        "## 0.0.1 — 2025-01-01\n\nOld.\n"
    )
    updated = release.update_changelog(text, "0.1.0a1", "2026-01-01", "### Fixed\n\n- x")
    assert updated == (
        "# Changelog\n\nIntro.\n\n## 0.1.0a1 — 2026-01-01\n\nBy hand.\n\n### Fixed\n\n- x\n\n"
        "## 0.0.1 — 2025-01-01\n\nOld.\n"
    )
    assert release.section(updated, "0.1.0a1") == "By hand.\n\n### Fixed\n\n- x"
    again = release.update_changelog(updated, "0.1.0a2", "2026-02-01", "- y")
    assert again.index("0.1.0a2") < again.index("0.1.0a1")
    with pytest.raises(ReleaseError):
        release.update_changelog(text + "\n## Unreleased\n", "0.1.0a1", "2026-01-01", "")


def test_release_cycle(tmp_path, monkeypatch):
    """Prepare, merge, tag and prepare again on a real repository; only `gh` is simulated."""
    root = Path(release.__file__).parent.parent
    origin, clone = tmp_path / "origin.git", tmp_path / "clone"

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=clone, check=True, capture_output=True, text=True
        ).stdout.strip()

    subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", clone], check=True)
    package = clone / "packages/odeem"
    package.mkdir(parents=True)
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copy(root / name, clone / name)
    pyproject = (root / release.PYPROJECT).read_text()
    pyproject = release.re.sub(r'(?m)^version = ".+"$', 'version = "0.1.0a1"', pyproject)
    (package / "pyproject.toml").write_text(pyproject)
    (package / "CHANGELOG.md").write_text("# Changelog\n\n## 0.1.0a1 — Unreleased\n\nFirst.\n")
    git("config", "user.name", "test")
    git("config", "user.email", "test@example.test")
    git("remote", "add", "origin", str(origin))
    git("add", ".")
    git("commit", "-qm", "start")
    git("push", "-q", "origin", "main")

    pulls, open_pulls, calls = [], [], []
    monkeypatch.chdir(clone)
    monkeypatch.setitem(os.environ, "GITHUB_REPOSITORY", "owner/odeem")
    monkeypatch.setattr(release, "fetch_pulls", lambda repository: pulls)
    real_run = release.run

    def run(*command):
        if command[0] != "gh":
            return real_run(*command)
        calls.append(command[1:])
        return json.dumps(open_pulls) if command[1:3] == ("pr", "list") else ""

    monkeypatch.setattr(release, "run", run)

    release.prepare()
    assert calls[-1][:2] == ("pr", "create")
    assert "Release 0.1.0a1" in calls[-1]
    assert "First." in (package / "CHANGELOG.md").read_text()

    git("switch", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "merge", release.BRANCH)
    pulls.append(pull(1, head=release.BRANCH, merged_at="1", sha=git("rev-parse", "HEAD")))
    release.tag()
    assert calls[-1] == ("workflow", "run", "release.yml", "--ref", "odeem-v0.1.0a1")
    assert "odeem-v0.1.0a1" in git("ls-remote", "--tags", "origin")
    before = len(calls)
    release.tag()
    assert len(calls) == before

    release.prepare()
    assert calls[-1][:2] == ("pr", "list")

    git("commit", "-q", "--allow-empty", "-m", "feature")
    body = "## Changelog\n- Shiny."
    pulls.append(pull(2, "change: feature", body=body, merged_at="2", sha=git("rev-parse", "HEAD")))
    open_pulls.append({"number": 3, "labels": [{"name": "release: beta"}]})
    release.prepare()
    assert calls[-1][:3] == ("pr", "edit", "3")
    assert "Release 0.1.0b1" in calls[-1]
    assert 'version = "0.1.0b1"' in git("show", "origin/release/next:uv.lock")
    assert git("show", "origin/release/next:packages/odeem/CHANGELOG.md").index("Shiny") < 200
