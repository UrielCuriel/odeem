# Publishing a version

Each folder in `packages/` is a package with its own version, changelog and git tag. They are published separately, and
`odeem` always before those that depend on it.

Publishing is final: PyPI does not allow replacing a version. Nothing is published unless the maintainer merges the release
pull request and approves the `pypi` environment.

## Only once

1. On GitHub, create the environments `testpypi` and `pypi` (Settings → Environments). In `pypi`, turn on *Required
   reviewers* with the maintainer. **Without that step there is no manual approval:** GitHub creates the environment
   without protection the first time it is used.
2. On [PyPI](https://pypi.org/manage/account/publishing/) and on
   [TestPyPI](https://test.pypi.org/manage/account/publishing/), register a *pending publisher* for each package: project
   with the package's name, owner `UrielCuriel`, repository `odeem`, workflow `release.yml` and environment `pypi` or
   `testpypi`. It does not reserve the name, which stays free until the first publication.
   All the packages share repository, workflow and environment, and each index accepts only one *pending publisher* with
   that combination. They are registered one at a time: the next one, once the previous has been used to publish.
3. Turn on *Private vulnerability reporting* (Settings → Advanced Security), which is the channel in `SECURITY.md`.
4. Turn on *Allow GitHub Actions to create and approve pull requests* (Settings → Actions → General). Without that
   permission the release pull request cannot be opened.
5. Optional: require the `changelog` check in the rules of the `main` branch, so that nothing is merged without a label.

## How the version is decided

Each pull request has a `change:` label and, if users will notice it, a "Changelog" section in its description
([CONTRIBUTING.md](../CONTRIBUTING.md#changelog-and-version)). When something reaches `main`, `prepare-release.yml` gathers
what was merged since the last tag of each package, stacked pull requests included, and opens or updates one **Release**
pull request per package, with the version, `uv.lock` and the changelog. Only what the "Changelog" section assigns to that
package counts.

| Current version | Changes | Next |
| --- | --- | --- |
| None published yet | any | the one already in `pyproject.toml` |
| `0.1.0a1` | any | `0.1.0a2` |
| `0.1.0` | only `change: fix` or `change: internal` | `0.1.1` |
| `0.1.0` | some `change: feature` or `change: breaking` | `0.2.0` |

To change stage, add a label to the release pull request: `release: alpha`, `release: beta`, `release: rc` or
`release: stable`. For example, `release: beta` goes from `0.1.0a3` to `0.1.0b1`, and `release: alpha` goes from `0.1.0` to
`0.2.0a1`. The rules from 1.0 on are not decided, and the script stops there.

Those that depend on the core declare a range, such as `odeem>=0.1.0a1,<0.2`. If the core's next version falls outside it,
the preparation fails when it resolves `uv.lock`: the range must first be widened in a pull request.

If a package has no entries, there is no release. A pull request merged without a label stops the preparation with an error
that says which one it is. Correct it in that pull request and run *Prepare release* again by hand, as when touching up a
changelog text. A commit pushed to `main` without a pull request does not appear in the changelog.

## Each version

1. Review the **Release `package` X** pull request. If the package needs something new from the core, publish the core
   first and raise its minimum version. GitHub does not start its CI by itself, because a workflow opens it: press
   *Approve workflows to run*.
2. Merge it. That creates the tag `package-vX` on that commit and starts `release.yml`, which repeats the CI, builds only
   once, tests the wheel, also with each extra, with the dependencies on PyPI, and publishes to TestPyPI. If the tag was
   created but `release.yml` did not start, start it by hand choosing that tag.
3. Try it there, with the package's name and version:

   ```bash
   uv run --isolated --no-project --with odeem==0.1.0a1 --prerelease allow \
     --index https://test.pypi.org/simple/ --index-strategy unsafe-best-match \
     packages/odeem/tests/smoke.py 0.1.0a1
   ```

4. Approve the `pypi` environment. Those same files are published. The workflow then creates the GitHub release with the
   text of the changelog.
5. Repeat the test against PyPI.

If a version goes wrong, publish another one and, if needed, *yank* the previous one on PyPI.
