# Odeem

The metadata-first MongoDB ODM for modern Python. It is an alpha, not ready for production.

```bash
pip install --pre odeem
```

- [What it does and how to use it](packages/odeem/README.md)
- [Guide](docs/guide/README.md), one topic per page
- [odeem-filters](packages/odeem-filters/README.md): filters, orders and pages for external clients
- [odeem-adapters](packages/odeem-adapters/README.md): adapters for web frameworks, such as `odeem-adapters[fastapi]`
- [odeem-migrations](packages/odeem-migrations/README.md): data migrations and seeds as files, with a command to run them
- [odeem-tasks](packages/odeem-tasks/README.md): background tasks stored in the same transaction as your data
- [Contributing](CONTRIBUTING.md) and [security](SECURITY.md)
- Design documents: [reference](docs/REFERENCE.md), [design](docs/DESIGN.md),
  [feature designs](docs/design-docs/index.md), [architecture decisions](docs/adr/index.md) and [comparison with other ODMs](docs/research/R0-COMPARISON.md)

Licensed under [Apache-2.0](LICENSE).
