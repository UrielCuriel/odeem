"""`python -m odeem_migrations`, the same as the `odeem-migrations` command."""

import sys

from .cli import main

sys.exit(main())
