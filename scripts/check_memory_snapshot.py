#!/usr/bin/env python3
"""Local preflight: is a shared memory checkout exactly an approved Git commit?

Run it before a reader starts on the checkout:

    python scripts/check_memory_snapshot.py --root MEMORY --commit FULL_ID --require-rule RULE_ID

The check itself lives in `memory_snapshot.py`, which `memobank serve
--federation` also runs for a registry that carries `memory_snapshot`. On its
own this script is a point-in-time check and cannot stop a later edit. Any
check that cannot run is a refusal.
"""
from __future__ import annotations

import sys
from pathlib import Path

ENGINE = Path(__file__).resolve().parents[1]
if str(ENGINE) not in sys.path:
    sys.path.insert(0, str(ENGINE))

from memory_snapshot import SnapshotError, check_snapshot, main  # noqa: E402,F401

if __name__ == "__main__":
    raise SystemExit(main())
