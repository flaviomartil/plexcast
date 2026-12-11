"""PlexCast — Uvicorn entrypoint shim (`uvicorn app:app`)."""

from plexcast.routes import create_app

app = create_app()
