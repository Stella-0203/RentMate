"""API development entry: ``uvicorn app.main:app``.

The production entry is ``python -m app.production`` (see ``app/production.py``),
which loads explicit configuration and requires built frontend assets.
"""

from app.application import create_app

app = create_app()

__all__ = ["app", "create_app"]
