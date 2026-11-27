"""Test defaults. Schema is never created with metadata.create_all()."""

import os

os.environ.setdefault(
    "DATABASE_URL",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
)
os.environ.setdefault(
    "DATABASE_URL_MIGRATOR",
    "postgresql+psycopg://rentmate:change-me@127.0.0.1:5432/rentmate",
)
