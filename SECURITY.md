# Security

Only the latest release gets security fixes while Odeem is in 0.x.

Please do not open a public issue for a vulnerability. Report it
[privately on GitHub](https://github.com/UrielCuriel/odeem/security/advisories/new) with the affected version and the
steps to reproduce it.

`Internal()` keeps a field out of contracts. It does not encrypt the field, and Odeem does not authenticate or
authorize anyone: that belongs to your application.
