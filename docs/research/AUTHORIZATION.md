---
title: "Odeem: Research on authorization awareness and least privilege"
date: 2026-12-30
status: Proposed
---

# Authorization awareness and least-privilege execution

Uriel proposed the feature by its name: *Native Authorization Awareness & Least-Privilege Execution*. This document asks
whether it is viable, who has it already and what it would cost. What to build, if anything, is in the
[design doc](../design-docs/least-privilege.md).

## Answer

The name covers four different things. They do not deserve the same answer.

| Part | What it means | Viable | Someone has it | Recommendation |
| --- | --- | --- | --- | --- |
| A. Awareness | Compare what the program needs from MongoDB with what its user may do | Yes, one command | Connectors do; no ODM examined does | Worth it, outside the core |
| B. Derived role | Write the smallest MongoDB role from the models and the declared use | Yes, exactly, per collection | Not found for MongoDB. Encore and IAM Policy Autopilot do it for other systems | Worth it, together with A |
| C. Least-privilege execution | Run each operation with an identity that can do only that | Yes, by context. Not automatically | Nobody examined does it automatically | Document it; do not automate it |
| D. Application authorization | Which user or tenant may see which document or field | Only in the application: MongoDB has no row-level security | ZenStack, CASL, Parse, filters of MikroORM and EF Core | Not in Odeem |

- **No ODM examined has A or B, and they are cheap.** They add nothing to a read or a write. Odeem is in a good position:
  its operations are few, typed and explicit, so what each one needs is a short table that can be tested.
- **They do not make anything faster**, and MongoDB already rejects what a role does not allow. What they give is that
  writing the right role stops being guesswork, and that an excess of privileges becomes visible.
- **A useful part costs almost nothing:** the table of the next section, in the user guide.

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

### Where a role is created

Atlas [rolls back](https://www.mongodb.com/docs/atlas/security-add-mongodb-roles.md) roles that are not created with its
own tools, and takes them as
[`FIND@database.collection`](https://www.mongodb.com/docs/atlas/cli/v1.57/command/atlas-customdbroles-create/). All the
actions in the table above [exist there](https://www.mongodb.com/docs/atlas/reference/custom-role-actions.md). So a library
must write the role for a person to apply, in both formats, and not create it. Creating it would also need an
administrator's credentials inside the program, which is the opposite of the goal.

## Who does something similar

### ODMs for MongoDB

The published packages were searched for the commands that any awareness needs: `connectionStatus`, `showPrivileges`,
`rolesInfo`, `usersInfo` and `createRole`. **None appears** in Beanie 2.4.0, Bunnet 1.3.0, MongoEngine 0.29.3, ODMantic
1.1.0, uMongo 4.0.0, Ming 0.18.1, mongodb-odm 1.2.0, mongospecs 0.2.0, django-mongodb-backend 6.1.0, Mongoose 9.14.1,
Typegoose 13.6.0, Papr 17.1.1, Monguito 6.1.3, the MongoDB driver of MikroORM 7.2.17 or TypeORM 1.1.4. That proves
absence in those versions, not in every ODM or plugin.

### Awareness (A)

| Tool | What it does | Lesson |
| --- | --- | --- |
| [Atlan](https://docs.atlan.com/apps/connectors/database/mongodb/references/preflight-checks-for-mongodb-atlas) | Checks four privileges with `showPrivileges` before crawling, and lists the missing ones | The same command, in production |
| [MongoDB's Kafka connector](https://jira.mongodb.org/browse/KAFKA-332) | Checks permissions when configured. It failed on Cosmos DB, which lacked the command, and an option to skip it was refused | The check must be optional and must be able to answer "unknown" |

Both look for what is missing. Neither is described as reporting what is **left over**, which is what least privilege is
about.

### Derived permissions (B)

| Tool | Source | Precision |
| --- | --- | --- |
| [Encore](https://encore.dev/docs/platform/infrastructure/iam.md) | Its parser reads the code at each deploy | Object storage per operation. In PostgreSQL, a service that uses a database can read and write **every table** |
| [IAM Policy Autopilot](https://aws.amazon.com/blogs/aws/simplify-iam-policy-creation-with-iam-policy-autopilot-a-new-open-source-mcp-server-for-builders) | Static analysis of AWS SDK calls | Prefers that the program works to the minimum; asks for a review |
| [Oracle Privilege Analysis](https://www.oracle.com/a/tech/docs/dbsec/pa/faq-pa-19c.pdf) | Records what is used | Warns that unused does not mean safe to revoke |
| [Agent Least-Privilege Kit](https://dev.to/leandrocaladoapiglitch/agent-least-privilege-kit-grants-from-the-sql-your-ai-agent-actually-ran-4epf) | The SQL that ran, from logs | A monthly job is missing from last week's log |
| [Prisma](https://www.prisma.io/docs/orm/contract-authoring/advanced-postgresql.md) | Declares row policies | It does not create roles or grants |
| [Drizzle](https://orm.drizzle.team/docs/rls) | Declares roles and row policies | Its page on this does not mention grants |
| [SQLAlchemy Declarative Extensions](https://sqlalchemy-declarative-extensions.readthedocs.io/en/stable/) | Roles and grants written by hand next to the models | The closest to what is proposed, for PostgreSQL |

There are three possible sources for what a program needs:

1. **Reading the code.** Python is too dynamic: a model can arrive in a variable. It would be wrong without saying so.
2. **Watching it run.** A PyMongo listener, without touching Odeem, gave the same answer as the trial in the 21 operations
   ([`recorded_access.py`](../../research/authorization/recorded_access.py)). But it only knows what ran.
3. **Declaring it.** Short, reviewable in a pull request and complete. It can go out of date.

The best is to declare, and use what was seen in the tests to find what the declaration lacks.

### Application authorization (D)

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

## Running with the least privilege (C)

It works today, because the context already carries the client:

```python
reading = OdeemContext(AsyncMongoClient(READER_URI)["shop"])
writing = OdeemContext(AsyncMongoClient(WRITER_URI)["shop"])

async with reading:
    orders = await Order.find().to_list()
```

Choosing the identity automatically for each operation was considered and discarded:

- A block with reads and writes could not be a transaction, because two clients cannot share a session.
- Two clients do not share sessions, so reading what was just written would no longer be guaranteed on a secondary.
- It multiplies connections.
- The program would hold every credential anyway. If someone takes control of it, nothing has been protected.
- It hides which target is used, against [ADR-0005](../adr/0005-execution-context.md).

What does protect is that **each process** has only its credential: the API, the reporting job and the migrations. That is
also what the [OWASP guide](https://cheatsheetseries.owasp.org/cheatsheets/Database_Security_Cheat_Sheet.html) asks for:
only the needed privileges, and a separate account that only reads for reports and AI agents.

A check inside the process before each operation would cost about 25 ns, but MongoDB already does it, and does it right when
the role changes. It would only repeat the answer, possibly an old one.

## Costs and risks of A and B

- **Performance:** nothing per operation. One command when someone asks.
- **Maintenance:** each new operation needs its row and its test. Upsert and aggregations are being designed and will add
  some: an upsert also needs `insert`, and a stage that reads another collection needs `find` there.
- **Tests:** they need a MongoDB with access control. CI does not have one today.
- **False confidence:** a minimal role limits the damage of an error or a leaked credential. It does not decide what each
  end user may see. The documentation must say so.
- **Models that share a collection** (`Kind()`) share privileges: allowing one allows all of them.
- **What bypasses Odeem,** such as PyMongo used directly, is not in the declaration.

## Not checked

- Atlas, sharded clusters, Amazon DocumentDB and Azure DocumentDB. Microsoft lists `connectionStatus` as
  [supported](https://learn.microsoft.com/en-us/azure/documentdb/compatibility-query-language), and AWS
  [offers roles by collection](https://aws.amazon.com/blogs/database/introducing-amazon-documentdb-with-mongodb-compatibility-user-defined-roles-for-access-control);
  neither was tried.
- What each migration command needs. It must be measured before a role for deployments is offered.
- Real demand. No user has asked for this, and no search was made for requests in other ODMs.
- Encryption in the client (CSFLE and Queryable Encryption), which protects fields even from the database administrator. It
  is another feature.

## Repeating it

```bash
openssl rand -base64 300 > /tmp/key && chmod 400 /tmp/key && sudo chown 999:999 /tmp/key
docker run -d --name odeem-auth -p 127.0.0.1:27217:27017 -v /tmp/key:/key:ro \
  mongo:8 --replSet rs0 --bind_ip_all --auth --keyFile /key
docker exec odeem-auth mongosh --quiet --eval \
  'rs.initiate({_id:"rs0",members:[{_id:0,host:"localhost:27017"}]})'
docker exec odeem-auth mongosh --quiet admin --eval \
  'db.createUser({user:"root",pwd:"root",roles:["root"]})'

export ODEEM_AUTH_ADMIN='mongodb://root:root@127.0.0.1:27217/?directConnection=true'
uv run python research/authorization/minimal_privileges.py
uv run python research/authorization/recorded_access.py
uv run python research/authorization/server_behaviour.py
```

The scripts create and delete users and roles whose names start with `t_` and `p_`, and two databases: use a disposable
server. The output of these runs is in `research/authorization/results/`, with the long server messages cut.
