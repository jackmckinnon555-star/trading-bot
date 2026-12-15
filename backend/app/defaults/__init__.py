"""P.49 — build-time-injected default values.

Currently holds the optional built-in Alpaca **data-only** key (a paper
account key used solely as a market-data source so DEMO shows real-time
prices out of the box). The secret is NEVER a source literal — it is
injected at build time via a gitignored `builtin_data_key.json` or env
vars. See `builtin_data.py`.
"""
from __future__ import annotations

from app.defaults.builtin_data import builtin_data_credentials

__all__ = ["builtin_data_credentials"]
