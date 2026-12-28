"""Derive the next version and its changelog from the labels of merged pull requests.

The release workflows run this file; docs/RELEASING.md explains the process. It uses only the
standard library, `git`, `gh` and `uv`.
"""

import datetime
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

BRANCH = "release/next"
TAG_PREFIX = "odeem-v"
CHANGELOG = Path("packages/odeem/CHANGELOG.md")
PYPROJECT = Path("packages/odeem/pyproject.toml")

CHANGES = ("change: breaking", "change: feature", "change: fix", "change: internal")
INTERNAL = "change: internal"
STAGES = ("release: alpha", "release: beta", "release: rc", "release: stable")

BREAKING_PREFIX = "**Breaking:**"
HEADINGS = ("Breaking changes", "New and changed", "Fixed")
UNRELEASED = re.compile(r"^## (?:\S+ — )?Unreleased$", re.MULTILINE)


class ReleaseError(Exception):
    """The labels, the descriptions or the repository do not allow a release."""


@dataclass(frozen=True)
class PullRequest:
    number: int
    base: str
    head: str
    labels: tuple[str, ...]
    body: str
    url: str = ""
    merged_at: str | None = None
    merge_sha: str | None = None


def parse_pull(data: dict[str, Any], repository: str) -> PullRequest:
    """Read a pull request as the GitHub API returns it."""
    # A fork may use any branch name, so its branches never count as part of a stack.
    head_repository = (data["head"]["repo"] or {}).get("full_name")
    local = head_repository == repository
    return PullRequest(
        number=data["number"],
        base=data["base"]["ref"],
        head=data["head"]["ref"] if local else f"{head_repository}:{data['head']['ref']}",
        labels=tuple(label["name"] for label in data["labels"]),
        body=data["body"] or "",
        url=data["html_url"],
        merged_at=data["merged_at"],
        merge_sha=data["merge_commit_sha"],
    )


def landing(pull: PullRequest, merged: Sequence[PullRequest], main: set[str]) -> PullRequest | None:
    """Return the pull request whose merge commit took `pull` to main.

    It is `pull` itself when its merge commit is in `main`, whatever its base says: GitHub keeps the
    original base when it merges a whole stack at once. Otherwise its parent was squashed or
    rebased. A branch name can be reused, so the parent is the first pull request merged from that
    branch once `pull` was in it.
    """
    seen = {pull.number}
    while pull.merge_sha not in main:
        merged_at = pull.merged_at or ""
        parents = [
            parent
            for parent in merged
            if parent.head == pull.base
            and parent.number not in seen
            and (parent.merged_at or "") >= merged_at
        ]
        if not parents:
            return None
        pull = min(parents, key=lambda parent: parent.merged_at or "")
        seen.add(pull.number)
    return pull


def unreleased(
    pulls: Iterable[PullRequest], main: set[str], released: set[str]
) -> list[PullRequest]:
    """Return the pull requests in `main` that are not in `released`, oldest first."""
    merged = [pull for pull in pulls if pull.merged_at]
    found = []
    for pull in merged:
        landed = landing(pull, merged, main)
        if landed and landed.merge_sha not in released and pull.head != BRANCH:
            found.append(pull)
    return sorted(found, key=lambda pull: pull.number)


def _pick(labels: Iterable[str], known: Sequence[str]) -> list[str]:
    return [label for label in labels if label in known]


def change_label(pull: PullRequest) -> str:
    found = _pick(pull.labels, CHANGES)
    if len(found) != 1:
        raise ReleaseError(
            f"#{pull.number} needs exactly one of these labels: {', '.join(CHANGES)}. "
            f"It has {', '.join(found) or 'none'}."
        )
    return found[0]


def changelog_items(pull: PullRequest) -> list[str]:
    """Return the top-level list items of the "Changelog" section of the description."""
    body = re.sub(r"<!--.*?-->", "", pull.body.replace("\r\n", "\n"), flags=re.DOTALL)
    lines: list[str] = []
    inside = fenced = False
    for line in body.split("\n"):
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            if inside and not line.startswith(("# ", "## ")):
                raise ReleaseError(f"#{pull.number}: the Changelog section cannot have headings.")
            inside = line.strip().lower() == "## changelog"
            continue
        if inside:
            lines.append(line.rstrip())
    text = "\n".join(lines).strip()
    if not text:
        return []
    items: list[str] = []
    for line in text.split("\n"):
        if line.startswith(("- ", "* ")):
            items.append(line[2:])
        elif items and (not line or line.startswith("  ")):
            items[-1] += f"\n{line}"
        else:
            raise ReleaseError(
                f"#{pull.number}: write the Changelog section as a list with `- `, and indent "
                "the lines that continue an item."
            )
    return [item.strip() for item in items]


def _sentence(item: str) -> str:
    text = item.removeprefix(BREAKING_PREFIX).strip()
    return text[:1].upper() + text[1:]


def entries(pull: PullRequest) -> dict[str, list[str]]:
    """Check one pull request and return its changelog items by heading."""
    label = change_label(pull)
    items = changelog_items(pull)
    if label == INTERNAL:
        if items:
            raise ReleaseError(f"#{pull.number} is `{INTERNAL}` but has a Changelog section.")
        return {}
    if not items:
        raise ReleaseError(f"#{pull.number} is `{label}` and needs a Changelog section.")
    breaking = [item for item in items if item.startswith(BREAKING_PREFIX)]
    if bool(breaking) != (label == "change: breaking"):
        raise ReleaseError(
            f"#{pull.number}: use `change: breaking` if, and only if, a Changelog item starts "
            f"with `{BREAKING_PREFIX}`."
        )
    other = "Fixed" if label == "change: fix" else "New and changed"
    return {
        "Breaking changes": [_sentence(item) for item in breaking],
        other: [item for item in items if item not in breaking],
    }


def version_bumps(current: str, labels: Iterable[str], stages: Iterable[str]) -> list[str]:
    """Return the `uv version --bump` values that lead from `current` to the next version."""
    match = re.fullmatch(r"(\d+)\.\d+\.\d+(?:(a|b|rc)\d+)?", current)
    if not match:
        raise ReleaseError(f"Cannot bump version {current}.")
    if int(match[1]) > 0:
        raise ReleaseError("The version rules after 1.0 are not decided. See docs/RELEASING.md.")
    chosen = _pick(stages, STAGES)
    if len(chosen) > 1:
        raise ReleaseError(f"Choose one stage, not {', '.join(chosen)}.")
    stage = chosen[0].removeprefix("release: ") if chosen else None
    if match[2]:
        return [stage or {"a": "alpha", "b": "beta", "rc": "rc"}[match[2]]]
    level = "patch" if set(labels) <= {"change: fix", INTERNAL} else "minor"
    return [level] if stage in (None, "stable") else [level, stage]


def render(pulls: Iterable[PullRequest]) -> str:
    """Write the changelog of `pulls`, grouped by heading."""
    groups: dict[str, list[str]] = {heading: [] for heading in HEADINGS}
    for pull in pulls:
        for heading, items in entries(pull).items():
            groups[heading] += [f"- {item} ([#{pull.number}]({pull.url}))" for item in items]
    return "\n\n".join(
        f"### {heading}\n\n" + "\n".join(items) for heading, items in groups.items() if items
    )


def update_changelog(text: str, version: str, date: str, notes: str) -> str:
    """Add the section of `version`, absorbing a hand-written "Unreleased" one."""
    pending = list(UNRELEASED.finditer(text))
    if len(pending) > 1:
        raise ReleaseError("The changelog has more than one Unreleased section.")
    heading = f"## {version} — {date}"
    if pending:
        start, end = pending[0].span()
        following = re.search(r"^## ", text[end:], re.MULTILINE)
        stop = end + following.start() if following else len(text)
        written = text[end:stop].strip()
        rest = text[stop:]
    else:
        first = re.search(r"^## ", text, re.MULTILINE)
        start = first.start() if first else len(text)
        written, rest = "", text[start:]
    parts = [text[:start].rstrip(), heading, written, notes, rest.strip()]
    return "\n\n".join(part for part in parts if part) + "\n"


def section(text: str, version: str) -> str:
    """Return the changelog section of `version`, without its heading."""
    match = re.search(
        rf"^## {re.escape(version)} — [^\n]+\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL
    )
    if not match:
        raise ReleaseError(f"The changelog has no section for {version}.")
    return match[1].strip()


def run(*command: str) -> str:
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def fetch_pulls(repository: str) -> list[PullRequest]:
    pages = json.loads(
        run(
            "gh", "api", "--paginate", "--slurp",
            f"repos/{repository}/pulls?state=closed&per_page=100",
        )
    )  # fmt: skip
    return [parse_pull(data, repository) for page in pages for data in page]


def check() -> None:
    """Validate the labels and the description of the pull request that started the workflow."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pull = parse_pull(event["pull_request"], os.environ["GITHUB_REPOSITORY"])
    notes = render([pull])
    print(notes or "Nothing for the changelog.")


def tag() -> None:
    """Tag the last merged release pull request, unless it is tagged, and start publishing."""
    pulls = fetch_pulls(os.environ["GITHUB_REPOSITORY"])
    releases = [
        pull for pull in pulls if pull.head == BRANCH and pull.base == "main" and pull.merged_at
    ]
    if not releases:
        return
    commit = max(releases, key=lambda pull: pull.merged_at or "").merge_sha or ""
    project = run("git", "show", f"{commit}:{PYPROJECT}")
    version = re.search(r'^version = "(.+)"$', project, re.MULTILINE)
    if not version:
        raise ReleaseError(f"{PYPROJECT} has no version.")
    name = f"{TAG_PREFIX}{version[1]}"
    if run("git", "tag", "--list", name):
        return
    run("git", "tag", name, commit)
    run("git", "push", "origin", name)
    # A tag pushed with the workflow token does not start other workflows; a dispatch does.
    run("gh", "workflow", "run", "release.yml", "--ref", name)
    print(f"Tagged {name}.")


def prepare() -> None:
    """Open or update the release pull request with everything merged since the last tag."""
    repository = os.environ["GITHUB_REPOSITORY"]
    tags = run("git", "tag", "--list", f"{TAG_PREFIX}*", "--merged", "HEAD", "--sort=-creatordate")
    last = tags.split("\n")[0]
    main = set(run("git", "rev-list", "HEAD").split())
    released = set(run("git", "rev-list", last).split()) if last else set[str]()
    pulls = unreleased(fetch_pulls(repository), main, released)
    notes = render(pulls)
    text = CHANGELOG.read_text()

    open_pulls = json.loads(
        run("gh", "pr", "list", "--head", BRANCH, "--base", "main", "--json", "number,labels")
    )
    if not notes and not UNRELEASED.search(text):
        if open_pulls:
            run("gh", "pr", "close", str(open_pulls[0]["number"]))
        print("Nothing to release.")
        return

    stages = [label["name"] for pull in open_pulls for label in pull["labels"]]
    current = run("uv", "version", "--package", "odeem", "--short")
    # The version in the repository has not been released while there is no tag at all.
    if last or _pick(stages, STAGES):
        bumps = version_bumps(current, [change_label(pull) for pull in pulls], stages)
        options = [option for bump in bumps for option in ("--bump", bump)]
        run("uv", "version", "--package", "odeem", "--no-sync", *options)
    version = run("uv", "version", "--package", "odeem", "--short")
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    updated = update_changelog(text, version, today, notes)
    CHANGELOG.write_text(updated)

    title = f"Release {version}"
    body = (
        f"Merging this pull request publishes `odeem {version}`: it creates the tag "
        f"`{TAG_PREFIX}{version}` and starts the release workflow.\n\n"
        "It is rewritten after every merge, so do not edit its branch. To fix an entry, edit the "
        "description of the pull request it links to and run the *Prepare release* workflow. "
        f"To change the stage, add one of: {', '.join(f'`{stage}`' for stage in STAGES)}.\n\n"
        f"---\n\n{section(updated, version)}\n"
    )
    run("git", "switch", "--force-create", BRANCH)
    run("git", "commit", "--all", "--message", title)
    run("git", "push", "--force", "origin", BRANCH)
    if open_pulls:
        run("gh", "pr", "edit", str(open_pulls[0]["number"]), "--title", title, "--body", body)
    else:
        run(
            "gh", "pr", "create", "--base", "main", "--head", BRANCH,
            "--title", title, "--body", body, "--label", INTERNAL,
        )  # fmt: skip
    print(f"{title} is ready for review.")


def main() -> None:
    commands = {"check": check, "tag": tag, "prepare": prepare}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(f"Usage: release.py {{{','.join(commands)}}}")
    try:
        commands[sys.argv[1]]()
    except ReleaseError as error:
        sys.exit(f"::error::{error}")


if __name__ == "__main__":
    main()
