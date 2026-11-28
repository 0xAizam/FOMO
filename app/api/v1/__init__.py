"""Versioned REST API (/api/v1). The older un-versioned routes keep working unchanged."""

from app.api.v1.routes import router

__all__ = ["router"]
