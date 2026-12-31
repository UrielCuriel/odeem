# Architecture decisions

An ADR explains why Odeem's architecture is the way it is: a choice that affects the whole project and is hard to
reverse. The design of each feature goes in [`docs/design-docs/`](../design-docs/index.md).

An accepted ADR is not modified. If the decision changes, another one replaces it.

| ADR | Decision |
| --- | --- |
| [0002](0002-field-selector.md) | Fields are declared with `Attr[T]` |
| [0005](0005-execution-context.md) | The database is resolved when the operation runs, with no default |
| [0007](0007-license-distribution-and-compatibility.md) | License, separate packages and supported versions |
| [0009](0009-go-after-p0.md) | Odeem is an independent ODM, not a layer over another one |

## Numbers no longer in use

These described features and are now design docs. What they decide has not changed, and their numbers are not reused.

| Before | Now |
| --- | --- |
| 0003 | [Contracts and creation](../design-docs/contracts-and-creation.md) |
| 0006 | [Indexes](../design-docs/indexes.md) |
| 0010 | [Saving and revision](../design-docs/saving-and-revision.md) |
| 0011 | [References](../design-docs/references.md) |
| 0012 | [Pagination](../design-docs/pagination.md) |
| 0013 | [External filters](../design-docs/external-filters.md) |
| 0014 | [Adapters](../design-docs/adapters.md) |
| 0015 | [Bulk writes](../design-docs/bulk-writes.md) |
| 0016 | [Discriminated unions](../design-docs/discriminated-unions.md) |
| 0017 | [Inheritance](../design-docs/inheritance.md) |
| 0018 | [Migrations](../design-docs/migrations.md) |

Numbers 0001, 0004 and 0008 were reserved and never written.
