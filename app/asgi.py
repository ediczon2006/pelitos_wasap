"""ASGI module export (`uvicorn app.asgi:app` or `uvicorn app.main:create_app --factory`)."""

from app.main import create_app

app = create_app()
