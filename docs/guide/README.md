# Odeem guide

How to use Odeem, one topic per page. For installation and a complete first program, see the
[package README](../../packages/odeem/README.md).

| Page | Read it to |
| --- | --- |
| [Models](models.md) | Declare documents, defaults, managed values and MongoDB names |
| [Contracts](contracts.md) | Define what goes in and out: create, patch and public views |
| [Context and transactions](context.md) | Choose the database, and group writes |
| [Queries](queries.md) | Filter, sort, project, paginate and stream |
| [Aggregations](aggregations.md) | Count, add and group documents inside MongoDB |
| [Writes](writes.md) | Insert, update, save, replace and delete |
| [References and indexes](references-and-indexes.md) | Point to other documents, and check indexes |
| [Filters](filters.md) | Declare what an external client may filter and sort by (`odeem-filters`) |
| [FastAPI](fastapi.md) | Use Odeem in an HTTP API (`odeem-adapters[fastapi]`) |
| [Migrations](migrations.md) | Change stored documents and create indexes (`odeem-migrations`) |
| [Seeds](seeds.md) | Add the data that must exist, everywhere or only to develop (`odeem-migrations`) |
| [Background tasks](tasks.md) | Run work outside the request, stored with your data (`odeem-tasks`) |

## Running the examples

Each page is one program: its blocks run in order, and a comment after `print()` is the output. The test suite runs
every page. The examples use `await` outside a function, which works in `python -m asyncio`. In your own program, put
that code in an `async def` function.

Transactions need a replica set. For the rest, a standalone MongoDB is enough.
