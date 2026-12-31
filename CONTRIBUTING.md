# Contributing

Issues and pull requests are welcome. Issues may be in English or Spanish. Open an issue before a large change:
Odeem keeps a small scope on purpose, described in [docs/REFERENCE.md](docs/REFERENCE.md).

Use the issue forms: a bug needs an example that someone else can run. Report vulnerabilities
[privately](SECURITY.md).

Everything in the repository is in English, including comments, tests, design documents and pull requests.
Contributions must be your own work, or work you may submit under [Apache-2.0](LICENSE).

A new feature needs an approved design before any code. Open a pull request with only its design doc, as
[docs/design-docs/index.md](docs/design-docs/index.md) explains.

## Setup

You need [uv](https://docs.astral.sh/uv/) and Docker.

```bash
uv sync --all-packages --locked

docker run -d --name odeem-rs -p 127.0.0.1:27117:27017 mongo:8 --replSet rs0 --bind_ip_all
docker run -d --name odeem-sa -p 127.0.0.1:27118:27017 mongo:8
sleep 5
docker exec odeem-rs mongosh --quiet --eval \
  'rs.initiate({_id:"rs0",members:[{_id:0,host:"localhost:27017"}]})'

export ODEEM_MONGO_RS='mongodb://127.0.0.1:27117/?directConnection=true'
export ODEEM_MONGO_STANDALONE='mongodb://127.0.0.1:27118'
```

## Checks

```bash
uv run pytest                                     # skips the MongoDB tests without the variables
uv run ruff format packages scripts research/p0
uv run ruff check .
uv run pyright
uv run mypy
uv run ty check packages/*/src
uv run python research/p0/typing/run.py --strict  # typing guarantees
```

Behaviour that depends on MongoDB is tested against a real server, never an in-memory imitation. A change to a
public guarantee needs a test.

## Changelog and version

Do not edit the version or the `CHANGELOG.md` of a package: both are derived from pull requests when a
release is prepared. Each pull request has exactly one of these labels, and a check fails without it. If you cannot
add labels, a maintainer does it.

| Label | Use it when | "Changelog" section of the description |
| --- | --- | --- |
| `change: breaking` | Existing code must change | Required, with an item that starts with `**Breaking:**` |
| `change: feature` | Users can do something new | Required |
| `change: fix` | Something works as it should have | Required |
| `change: internal` | Users notice nothing | Empty |

Items belong to the core, `odeem`. Put those of another package under a heading with its name:

```markdown
## Changelog

- What changes in `odeem`.

### odeem-filters

- What changes in `odeem-filters`.
```

A pull request may be stacked on another one. Its entry appears in the release that takes the whole stack to `main`.
Maintainers can find the release steps in [docs/RELEASING.md](docs/RELEASING.md).

## Sign your pull request

Every pull request ends with a signature written by a person, whether or not an agent helped:

1. A sentence or two, in your own words, on what the code does and what it could break.
2. `Signed-off-by: Your Name (@your-github-user)`.

By signing you state that you have read the whole diff, that you can explain it, and that you may submit it under
the terms of the [Developer Certificate of Origin](https://developercertificate.org/). An unsigned pull request
stays a draft and is not reviewed. When a maintainer asks an agent for a change, merging it is their signature.

## Contributing with AI agents

Agents and coding harnesses are welcome. What matters is that a person stands behind the result.

- **You are the author.** Sign the pull request yourself, and answer the review yourself. An agent must never write
  the signature or its explanation.
- **Say so.** Name the agent and what it did in the pull request or issue. It does not count against you.
- **Show evidence.** Paste the commands that were run and their result. "The agent says it passes" is not a check,
  and skipped MongoDB tests are not passing tests.
- **Start from an accepted issue** for anything beyond a small fix. Unattended or bulk pull requests are closed.
- **Protect your data.** Do not give an agent, or paste into an issue, credentials or production documents.

[AGENTS.md](AGENTS.md) has the project map, the rules the code must keep and what agents leave to a person. Many
tools read it on their own, and Claude Code reads it through `CLAUDE.md`; for others, point them to it.
