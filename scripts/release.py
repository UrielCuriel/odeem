"""Derive the version and changelog of each package from the labels of merged pull requests.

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

CORE = "odeem"
PACKAGES = Path("packages")
BRANCH_PREFIX = "release/"
NEW_CHANGELOG = """\
# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/). During 0.x any
release can break the API; breaking changes are listed here with how to migrate.
"""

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
        if landed and landed.merge_sha not in released and not pull.head.startswith(BRANCH_PREFIX):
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


def changelog_items(pull: PullRequest, packages: Sequence[str]) -> dict[str, list[str]]:
    """Return the list items of the "Changelog" section of the description, by package.

    Items belong to the core until a `### package` heading names another package.
    """
    body = re.sub(r"<!--.*?-->", "", pull.body.replace("\r\n", "\n"), flags=re.DOTALL)
    items: dict[str, list[str]] = {}
    package = CORE
    inside = fenced = False
    for line in body.split("\n"):
        line = line.rstrip()
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            if not inside or line.startswith(("# ", "## ")):
                inside = line.lower() == "## changelog"
                package = CORE
                continue
            package = line.removeprefix("### ")
            if package not in packages:
                raise ReleaseError(
                    f"#{pull.number}: the only headings in the Changelog section are "
                    f"{', '.join(f'`### {name}`' for name in packages)}."
                )
            items.setdefault(package, [])
            continue
        if not inside:
            continue
        current = items.get(package, [])
        if line.startswith(("- ", "* ")):
            items.setdefault(package, []).append(line[2:])
        elif current and (not line or line.startswith("  ")):
            current[-1] += f"\n{line}"
        elif line:
            raise ReleaseError(
                f"#{pull.number}: write the Changelog section as a list with `- `, and indent "
                "the lines that continue an item."
            )
    empty = [name for name, found in items.items() if not found]
    if empty:
        raise ReleaseError(f"#{pull.number}: the Changelog has nothing under {', '.join(empty)}.")
    return {name: [item.strip() for item in found] for name, found in items.items()}


def _sentence(item: str) -> str:
    text = item.removeprefix(BREAKING_PREFIX).strip()
    return text[:1].upper() + text[1:]


def entries(pull: PullRequest, packages: Sequence[str]) -> dict[str, dict[str, list[str]]]:
    """Check one pull request and return its changelog items by package and heading."""
    label = change_label(pull)
    items = changelog_items(pull, packages)
    if label == INTERNAL:
        if items:
            raise ReleaseError(f"#{pull.number} is `{INTERNAL}` but has a Changelog section.")
        return {}
    if not items:
        raise ReleaseError(f"#{pull.number} is `{label}` and needs a Changelog section.")
    is_breaking = any(
        item.startswith(BREAKING_PREFIX) for found in items.values() for item in found
    )
    if is_breaking != (label == "change: breaking"):
        raise ReleaseError(
            f"#{pull.number}: use `change: breaking` if, and only if, a Changelog item starts "
            f"with `{BREAKING_PREFIX}`."
        )
    other = "Fixed" if label == "change: fix" else "New and changed"
    return {
        package: {
            "Breaking changes": [_sentence(i) for i in found if i.startswith(BREAKING_PREFIX)],
            other: [item for item in found if not item.startswith(BREAKING_PREFIX)],
        }
        for package, found in items.items()
    }


def version_bumps(current: str, only_fixes: bool, stages: Iterable[str]) -> list[str]:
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
    level = "patch" if only_fixes else "minor"
    return [level] if stage in (None, "stable") else [level, stage]


def collect(
    pulls: Iterable[PullRequest], package: str, packages: Sequence[str]
) -> dict[str, list[str]]:
    """Return the linked changelog items of `package` by heading, without empty headings."""
    groups: dict[str, list[str]] = {heading: [] for heading in HEADINGS}
    for pull in pulls:
        for heading, items in entries(pull, packages).get(package, {}).items():
            groups[heading] += [f"- {item} ([#{pull.number}]({pull.url}))" for item in items]
    return {heading: items for heading, items in groups.items() if items}


def render(groups: dict[str, list[str]]) -> str:
    return "\n\n".join(f"### {heading}\n\n" + "\n".join(items) for heading, items in groups.items())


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
        rf"^## {re.escape(version)} — \d{{4}}-\d\d-\d\d\n(.*?)(?=^## |\Z)",
        text,
        re.MULTILINE | re.DOTALL,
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


def package_names() -> list[str]:
    """Return the packages of the workspace, with the core first."""
    names = [path.parent.name for path in PACKAGES.glob("*/pyproject.toml")]
    return sorted(names, key=lambda name: (name != CORE, name))


def declared_version(package: str, commit: str) -> str:
    path = PACKAGES / package / "pyproject.toml"
    match = re.search(r'^version = "(.+)"$', run("git", "show", f"{commit}:{path}"), re.MULTILINE)
    if not match:
        raise ReleaseError(f"{path} has no version.")
    return match[1]


def check() -> None:
    """Validate the labels and the description of the pull request that started the workflow."""
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    pull = parse_pull(event["pull_request"], os.environ["GITHUB_REPOSITORY"])
    packages = package_names()
    change_label(pull)
    if not entries(pull, packages):
        print("Nothing for the changelog.")
    for package in packages:
        if groups := collect([pull], package, packages):
            print(f"## {package}\n\n{render(groups)}\n")


def tag() -> None:
    """Tag the last merged release of each package, unless it is tagged, and start publishing."""
    pulls = fetch_pulls(os.environ["GITHUB_REPOSITORY"])
    for package in package_names():
        releases = [
            pull
            for pull in pulls
            if pull.head == f"{BRANCH_PREFIX}{package}" and pull.base == "main" and pull.merged_at
        ]
        if not releases:
            continue
        commit = max(releases, key=lambda pull: pull.merged_at or "").merge_sha or ""
        name = f"{package}-v{declared_version(package, commit)}"
        if run("git", "tag", "--list", name):
            continue
        run("git", "tag", name, commit)
        run("git", "push", "origin", name)
        # A tag pushed with the workflow token does not start other workflows; a dispatch does.
        run("gh", "workflow", "run", "release.yml", "--ref", name)
        print(f"Tagged {name}.")


def package_of(tag: str) -> tuple[str, str]:
    """Split a tag such as `odeem-filters-v0.1.0a1` into package and version."""
    package, separator, version = tag.rpartition("-v")
    if not separator or package not in package_names():
        raise ReleaseError(f"{tag} is not the tag of a package.")
    return package, version


def verify() -> None:
    """Check the tag that is being published and tell the workflow which package it is."""
    name = os.environ["GITHUB_REF_NAME"]
    if os.environ["GITHUB_REF_TYPE"] != "tag":
        raise ReleaseError(f"{name} is not a tag.")
    package, version = package_of(name)
    declared = declared_version(package, "HEAD")
    if version != declared:
        raise ReleaseError(f"{name} does not match the version of {package}, {declared}.")
    section((PACKAGES / package / "CHANGELOG.md").read_text(), version)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        output.write(f"package={package}\n")


def announce() -> None:
    """Create the GitHub release of the published tag with its changelog section."""
    name = os.environ["GITHUB_REF_NAME"]
    package, version = package_of(name)
    notes = section(run("git", "show", f"{name}:{PACKAGES / package / 'CHANGELOG.md'}"), version)
    options = [] if re.fullmatch(r"[\d.]+", version) else ["--prerelease"]
    if package != CORE:
        options.append("--latest=false")
    run(
        "gh", "release", "create", name, "--verify-tag",
        "--title", f"{package} {version}",
        "--notes", f"https://pypi.org/project/{package}/{version}/\n\n{notes}",
        *options,
    )  # fmt: skip
    print(f"Announced {name}.")


def prepare() -> None:
    """Open or update one release pull request per package with everything since its last tag."""
    base = run("git", "rev-parse", "HEAD")
    main = set(run("git", "rev-list", base).split())
    pulls = fetch_pulls(os.environ["GITHUB_REPOSITORY"])
    packages = package_names()
    for package in packages:
        run("git", "switch", "--detach", base)
        prepare_package(package, packages, pulls, main)


def prepare_package(
    package: str, packages: Sequence[str], pulls: Sequence[PullRequest], main: set[str]
) -> None:
    tags = run(
        "git", "tag", "--list", f"{package}-v*", "--merged", "HEAD", "--sort=-creatordate"
    )  # fmt: skip
    last = tags.split("\n")[0]
    released = set(run("git", "rev-list", last).split()) if last else set[str]()
    groups = collect(unreleased(pulls, main, released), package, packages)
    changelog = PACKAGES / package / "CHANGELOG.md"
    text = changelog.read_text() if changelog.exists() else NEW_CHANGELOG

    branch = f"{BRANCH_PREFIX}{package}"
    open_pulls = json.loads(
        run("gh", "pr", "list", "--head", branch, "--base", "main", "--json", "number,labels")
    )
    if not groups and not UNRELEASED.search(text):
        if open_pulls:
            run("gh", "pr", "close", str(open_pulls[0]["number"]))
        print(f"Nothing to release in {package}.")
        return

    stages = [label["name"] for pull in open_pulls for label in pull["labels"]]
    # The version in the repository has not been released while the package has no tag at all.
    if last or _pick(stages, STAGES):
        current = declared_version(package, "HEAD")
        bumps = version_bumps(current, set(groups) <= {"Fixed"}, stages)
        options = [option for bump in bumps for option in ("--bump", bump)]
        run("uv", "version", "--package", package, "--no-sync", *options)
    version = run("uv", "version", "--package", package, "--short")
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    updated = update_changelog(text, version, today, render(groups))
    changelog.write_text(updated)

    title = f"Release {package} {version}"
    body = (
        f"Merging this pull request publishes `{package} {version}`: it creates the tag "
        f"`{package}-v{version}` and starts the release workflow.\n\n"
        "It is rewritten after every merge, so do not edit its branch. To fix an entry, edit the "
        "description of the pull request it links to and run the *Prepare release* workflow. "
        f"To change the stage, add one of: {', '.join(f'`{stage}`' for stage in STAGES)}.\n\n"
        f"---\n\n{section(updated, version)}\n"
    )
    run("git", "switch", "--force-create", branch)
    run("git", "add", "--update")
    run("git", "add", str(changelog))
    run("git", "commit", "--message", title)
    run("git", "push", "--force", "origin", branch)
    if open_pulls:
        run("gh", "pr", "edit", str(open_pulls[0]["number"]), "--title", title, "--body", body)
    else:
        run(
            "gh", "pr", "create", "--base", "main", "--head", branch,
            "--title", title, "--body", body, "--label", INTERNAL,
        )  # fmt: skip
    print(f"{title} is ready for review.")


def main() -> None:
    commands = {
        "check": check,
        "tag": tag,
        "prepare": prepare,
        "verify": verify,
        "announce": announce,
    }
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        sys.exit(f"Usage: release.py {{{','.join(commands)}}}")
    try:
        commands[sys.argv[1]]()
    except ReleaseError as error:
        sys.exit(f"::error::{error}")


if __name__ == "__main__":
    main()
