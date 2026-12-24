# Contributing

Issues and pull requests are welcome, in English or Spanish. Open an issue before a large change: Odeem keeps a
small scope on purpose, described in [docs/REFERENCE.md](docs/REFERENCE.md) (Spanish).

Code, public documentation and error messages are in English. Contributions must be your own work, or work you
may submit under [Apache-2.0](LICENSE).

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
uv run ruff format packages research/p0
uv run ruff check .
uv run pyright
uv run mypy
uv run ty check packages/odeem/src
uv run python research/p0/typing/run.py --strict  # typing guarantees
```

Behaviour that depends on MongoDB is tested against a real server, never an in-memory imitation. A change to a
public guarantee needs a test and a line in the [changelog](packages/odeem/CHANGELOG.md). Maintainers can find
the release steps in [docs/RELEASING.md](docs/RELEASING.md) (Spanish).
