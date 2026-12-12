"""Compatibility code for the v2 sources.

One entry point, and only this folder needs to be deleted when the last v2 source is gone:

- `adapter.py` — a v2 crawl's objects → a v3 `Record`. It can go when the registry lint
  reaches 0 sources still using the v2 interface. That count is what
  `hasattr(cls, 'build_record')` measures until the 475 custom sources move to v3.
"""
