"""Explicit, packaged PostgreSQL migration resources."""

from importlib.resources import files


def migration_sql(version=1):
    if version != 1:
        raise ValueError("Unsupported metadata migration version")
    return files(__package__).joinpath("001_metadata.sql").read_text()
