---
title: "Odeem: Research on authorization awareness and least privilege"
date: 2026-12-31
status: Proposed
---

# Authorization awareness and least-privilege execution

This document asks whether *Native Authorization Awareness & Least-Privilege Execution* is viable, who has it already and
what it costs. The proposal is in the [design doc](../design-docs/least-privilege.md).

Uriel fixed its limits on 2026-12-31: Odeem uses MongoDB's own access control through a context per identity, and does not
define or replace roles.

## Answer

| Part | Viable | Who has it |
| --- | --- | --- |
| A context per identity, each with its client | Yes. It works today, and MongoDB holds the line | Rails and Shackles recommend it for SQL. Mongoid can change client by block |
| Declaring what each identity does with each model | Yes, about 40 ns per operation | Not found in the ODMs examined |
| Comparing it with the real privileges | Yes, one command of about 1 ms | Data connectors do, looking for what is missing. No ODM examined |
| Separating requests from indexes and migrations | Yes. Odeem needs nothing when it starts | Shackles separates migrations. Beanie and Mongoose ask for more at startup |
| Permissions by user, document or field | No, in MongoDB | Out of the proposal |

- **The strong part is that the barrier is real.** With the right user, the server rejected all the attempts to alter an audit
  log, also with PyMongo and without Odeem. With `readWrite` it accepted all of them.
- **The architecture of Odeem fits.** Models do not hold a connection, so the same model works with several identities at once.
  In Beanie 2 the class is bound to the last database that was initialized
  ([R0](R0-COMPARISON.md), 4.3).
- **It is not a performance improvement,** and it does not replace the rules of the application.
- **It can be said that no ODM examined compares privileges.** It cannot be said that nobody separates identities.

## What each Odeem operation needs

Found by running every operation with every combination of up to three actions, from the smallest, until it worked. The
result is the same in MongoDB 8.3.18 and 6.0.28
([`minimal_privileges.py`](../../research/authorization/minimal_privileges.py)).

| Operation | Actions on its collection |
| --- | --- |
| `find()` with `to_list()`, `one()`, `page()`, `stream()`, `count()`, `explain()`; `load_refs()` | `find` |
| `insert()`, `insert_many()`, also when the collection does not exist yet, or in a transaction | `insert` |
| `update()` with `one()` and `many()`; `save()`, `save_many()` | `update` |
| `save()` when the document is no longer there, which reads it to explain why; `one_and_return()`; `replace()` | `find`, `update` |
| `delete()` | `remove` |
| `inspect_indexes()` | `listIndexes`, and `listCollections` on the **whole database** |

What this shows:

- **The manual is not enough.** It lists `listIndexes` among the commands that `find` allows
  ([privilege actions](https://www.mongodb.com/docs/manual/reference/privilege-actions.md)). In 8.3.18 it is rejected.
  Trying is the only reliable source.
- **A need can hide in a failure.** `save()` works with `update` alone until a document disappears. Then the user would
  see "not authorized" instead of `NotFoundError`. Watching a program run would miss it; a table does not.
- **Odeem already asks for little,** because nothing runs at startup. With a user that can only `find`, `init_beanie()` of
  Beanie 2.4.0 fails even for a model without indexes, because it lists them. Mongoose 9.14.1 reads, but `Model.init()`
  fails because it tries to create the collection.
- `inspect_indexes()` belongs to a deployment identity, not to the one that serves requests.

## What MongoDB offers

Measured with [`server_behaviour.py`](../../research/authorization/server_behaviour.py) on MongoDB 8.3.18, in a local
container. Times are medians and only show the order of magnitude.

| Question | Result |
| --- | --- |
| How fine is a role? | [A collection](https://www.mongodb.com/docs/manual/core/collection-level-access-control/). Not a document or a field |
| Can a user ask what it may do? | Yes: [`connectionStatus` with `showPrivileges`](https://www.mongodb.com/docs/manual/reference/command/connectionStatus.md). It worked for a user with one action |
| What does asking cost? | 0.6 ms with one privilege, 1.1 ms with 200 collections. A `ping` takes 0.5 to 0.7 ms |
| Can the answer be interpreted? | Yes. A rule of about ten lines agreed with the server in 40 of 40 cases: ten roles, eight of them built-in, and four operations |
| And without access control? | The three lists come empty and everything is allowed. Empty must not be read as "nothing is allowed" |
| When does a change of role apply? | At once on this single replica set, also on open connections. A `mongos` [caches it](https://www.mongodb.com/docs/v8.0/reference/command/invalidateUserCache/). So an answer from startup can become old |
| Can one client change identity? | No. PyMongo needs [a client per user](https://pymongo.readthedocs.io/en/4.9/migrate-to-pymongo4.html) |
| What does a client per user cost? | 11 ms to connect, authenticate, read and close, against 0.7 ms on an open one. Each idle client held 3 connections |
| Can one transaction use two identities? | No: `InvalidOperation`, the session belongs to its client |
| Is `update` without `find` blind? | No. The number of matched documents tells whether a guessed value is right |
| Does "not authorized" show data? | Yes in `find`, `count` and `find_one_and_update`: the message repeats the filter with its values. Not in the other writes |

### Fields: views with `$$USER_ROLES`

Since MongoDB 7 a view can [hide fields by role](https://www.mongodb.com/docs/manual/core/views/create-view.md). It works
with Odeem today, by declaring a model on the view:

- The hidden field arrives as missing, and filtering by it finds nothing. The user cannot read the original collection.
- Reading by `_id` took 1.0 ms instead of 0.8 ms. Reading 100 documents by an index took 1.7 to 1.8 ms instead of 1.6 to
  1.7 ms.
- A view cannot be written, its definition is visible to those who can list collections, and `USER_ROLES` does not work
  in Atlas M0 and Flex clusters.

It separates programs, such as an API and a reporting job. It does not separate end users, because each would need its own
MongoDB user and its own client.

## Who does something similar

### ODMs for MongoDB

The published packages were searched for the commands that any awareness needs: `connectionStatus`, `showPrivileges`,
`rolesInfo`, `usersInfo` and `createRole`. **None appears** in Beanie 2.4.0, Bunnet 1.3.0, MongoEngine 0.29.3, ODMantic
1.1.0, uMongo 4.0.0, Ming 0.18.1, mongodb-odm 1.2.0, mongospecs 0.2.0, django-mongodb-backend 6.1.0, Mongoose 9.14.1,
Typegoose 13.6.0, Papr 17.1.1, Monguito 6.1.3, the MongoDB driver of MikroORM 7.2.17 or TypeORM 1.1.4. That proves
absence in those versions, not in every ODM or plugin.

### Comparing privileges

| Tool | What it does | Lesson |
| --- | --- | --- |
| [Atlan](https://docs.atlan.com/apps/connectors/database/mongodb/references/preflight-checks-for-mongodb-atlas) | Checks four privileges with `showPrivileges` before crawling, and lists the missing ones | The same command, in production |
| [MongoDB's Kafka connector](https://jira.mongodb.org/browse/KAFKA-332) | Checks permissions when configured. It failed on Cosmos DB, which lacked the command, and an option to skip it was refused | The check must be optional and must be able to answer "unknown" |

Both look for what is missing. Neither is described as reporting what is **left over**, which is what least privilege is
about.

### An identity per responsibility

| Tool | What it does | What it teaches |
| --- | --- | --- |
| [Rails](https://guides.rubyonrails.org/v7.2/active_record_multiple_databases.html) | `connected_to(role: :reading)`, and says that the replica's user should be another one that only reads | The idea is accepted. `prevent_writes` also refuses writes before the database |
| [Shackles](https://www.rubydoc.info/gems/shackles/1.4.2/file/README.md) (Rails) | A `deploy` user for migrations and one with fewer permissions for the application | The same separation, presented as least privilege |
| [Mongoid](https://www.mongodb.com/docs/mongoid/current/databases-collections/persistence-config/) | `with(client: :name)` changes the client in a block | The closest among ODMs. Its page does not mention users or permissions |
| Beanie 2 | One database per class in the process | Two identities for one model do not fit |

Rails can also choose the connection by the HTTP method. Its own guide calls that "relatively primitive", and it needs a
delay so that users can read what they just wrote.

### Deriving the permissions from the program

Discarded, because defining roles is MongoDB's responsibility. For reference,
[Encore](https://encore.dev/docs/platform/infrastructure/iam.md) and
[IAM Policy Autopilot](https://aws.amazon.com/blogs/aws/simplify-iam-policy-creation-with-iam-policy-autopilot-a-new-open-source-mcp-server-for-builders)
do it by reading the code, and
[Oracle Privilege Analysis](https://www.oracle.com/a/tech/docs/dbsec/pa/faq-pa-19c.pdf) by recording what is used. The last
two warn that their result must be reviewed.

### Application authorization

| Tool | How | Where it leaks or stops |
| --- | --- | --- |
| [ZenStack](https://zenstack.dev/docs/orm/access-control/query) | Policies in the schema, added to every query | Raw SQL, cascades and triggers |
| [CASL for Mongoose](https://unpkg.com/@casl/mongoose@9.0.0/README.md) | A filter that the program adds to each query | Merging it with `...` can erase the restriction |
| [MikroORM](https://mikro-orm.io/docs/filters), [EF Core](https://learn.microsoft.com/ef/core/querying/filters) | Filters that are on by default | `upsert()` ignores those of MikroORM; both can be turned off per query |
| [Spring Data](https://docs.spring.io/spring-security/reference/7.0-SNAPSHOT/features/integrations/data.html) | The user is available inside each query | It is written by hand in each one |
| [mongo-oso](https://github.com/jreyesr/mongo-oso) | Oso policies as MongoDB filters, with PyMongo and Pydantic | Four commits; its author calls it "extremely untested" |
| [Parse Server](https://osv.dev/vulnerability/GHSA-r2m8-pxm9-9c4g) | Permissions by class and field over MongoDB | In 2026, protected fields could be guessed by filtering and sorting on their subfields (CVE-2026-31872, high) |
| [Stratum](https://stratum-docs.pages.dev/guides/mongodb/) | Adds the tenant to each Mongoose query | The native driver sees every tenant |
| Atlas App Services | Rules by document and field, by MongoDB itself | [Deprecated](https://www.mongodb.com/docs/app-services-deprecation/) |

PostgreSQL has a second barrier behind the ORM, and even there it is
[often skipped](https://www.guardlayer.io/blog/orm-bypasses-supabase-rls) because the ORM connects as the owner (this
source sells a scanner). In MongoDB there is no such barrier: one forgotten path is a silent leak. A promise like that needs
permanent security work that a small ODM cannot sustain, and `docs/REFERENCE.md` already leaves it out.

What Odeem has is enough to build it explicitly: a policy that returns an expression for `where()`,
[`odeem-filters`](../design-docs/external-filters.md) with an allowlist for what clients may filter, contracts for what
goes out, and a context per tenant database.

## One identity per responsibility, tried

With [`identities.py`](../../research/authorization/identities.py). The behaviour is the same on MongoDB 8.3.18 and 6.0.28.

**The table of models.** `runtime` could do exactly this, and `reporting` only read. It was tried with PyMongo directly.

| Model | Read | Insert | Update | Delete |
| --- | --- | --- | --- | --- |
| Product | Yes | Yes | Yes | Rejected |
| AuditLog | Yes | Yes | Rejected | Rejected |
| Report | Yes | Rejected | Rejected | Rejected |
| Payment | Yes | Yes | Yes | Rejected |

**An audit log.** A change and its record were written in one transaction. Then the first record was attacked:

| Attempt | Only `find` and `insert` | `readWrite` |
| --- | --- | --- |
| Update, or replace | Rejected | Allowed |
| Overwrite it with `$merge` | Rejected | Allowed |
| Delete | Rejected | Allowed |
| Create a TTL index | Rejected | Allowed |
| Rename, or drop the collection | Rejected | Allowed |

**`remove` is not the only way to delete.** A user with `find`, `insert` and `createIndex` could not delete, but created a TTL
index and MongoDB emptied the log. So comparing only the four basic actions would give false confidence.

**Identities do not mix.** Forty tasks at once, with two identities, each kept its own. Inside `runtime`, `using=reporting`
raises `ContextMismatchError`. Opening another context in a transaction raises `TransactionError`. Odeem already does both.

**Deployment.** What it used was recorded, and then it was repeated with a user that had exactly that:

| Function | Needs |
| --- | --- |
| `create_indexes()`, after `inspect_indexes()` | `createIndex` and `listIndexes` on the collection, `listCollections` on the database |
| `migrate()` | `find`, `insert` and `update` on `odeem_migrations` and `odeem_migrations_lock`, and what its steps do. Adding a field: `find` and `update`. Removing an index: `listIndexes` and `dropIndex` |
| `inspect_migrations()` | `find` on `odeem_migrations` |

**Without a user.** `connectionStatus` answers the same, empty, on a server without access control and for a client without
credentials on a server that has it. In the first everything is allowed, and in the second nothing is. The answer alone does
not tell them apart.

**Checking before each operation** costs 42 ns with a declaration and 9 ns without one, measured apart from an operation. It
does not repeat MongoDB's check: it compares with what was declared, so it also warns where the server has no access
control.

## Not checked

- Atlas, sharded clusters, Amazon DocumentDB and Azure DocumentDB. Microsoft lists `connectionStatus` as
  [supported](https://learn.microsoft.com/en-us/azure/documentdb/compatibility-query-language), and AWS
  [offers roles by collection](https://aws.amazon.com/blogs/database/introducing-amazon-documentdb-with-mongodb-compatibility-user-defined-roles-for-access-control);
  neither was tried.
- The other steps of migrations, `revert()` and seeds.
- Real demand. No user has asked for this, and no search was made for requests in other ODMs.
- Encryption in the client (CSFLE and Queryable Encryption), which protects fields even from the database administrator. It
  is another feature.

## Repeating it

```bash
openssl rand -base64 300 > /tmp/key && chmod 400 /tmp/key && sudo chown 999:999 /tmp/key
docker run -d --name odeem-auth -p 127.0.0.1:27217:27017 -v /tmp/key:/key:ro \
  mongo:8 --replSet rs0 --bind_ip_all --auth --keyFile /key --setParameter ttlMonitorSleepSecs=1
docker exec odeem-auth mongosh --quiet --eval \
  'rs.initiate({_id:"rs0",members:[{_id:0,host:"localhost:27017"}]})'
docker exec odeem-auth mongosh --quiet admin --eval \
  'db.createUser({user:"root",pwd:"root",roles:["root"]})'

export ODEEM_AUTH_ADMIN='mongodb://root:root@127.0.0.1:27217/?directConnection=true'
uv run python research/authorization/minimal_privileges.py
uv run python research/authorization/recorded_access.py
uv run python research/authorization/server_behaviour.py
uv run python research/authorization/identities.py
```

The scripts create and delete users and roles whose names start with `t_`, `p_` and `i_`, and three databases: use a disposable
server. The output of these runs is in `research/authorization/results/`, with the long server messages cut.
