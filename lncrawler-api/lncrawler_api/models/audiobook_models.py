"""Deliberately empty.

Historical migration 0100 imports this module by name, so it must stay
importable even though the models it created were dropped by the later
removal migration. Nothing in here is a model any more, and nothing in the
app imports this module (see ``models/__init__.py``).
"""
