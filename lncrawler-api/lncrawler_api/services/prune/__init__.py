"""Support code for library pruning, split by concern: the ``prune_library`` phases
(0-2) and Purge v2 — the evaluator, ``purge_v2``, and its apply step, ``purge_apply``.
The scheduler runs the purge through ``purge_library``, the command that evaluates
and (with ``--apply``) applies."""
