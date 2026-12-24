"""Storage layout, policy, migration, and startup coordination.

Implementations live in this package.  The historical ``utils.storage_*``
modules remain as compatibility aliases so existing imports and monkeypatch
targets keep referring to the same module objects.
"""

# Character recovery journals are handed over separately from runtime data.
CHARACTER_BACKUP_DIRNAME = ".rollback_tmp"
