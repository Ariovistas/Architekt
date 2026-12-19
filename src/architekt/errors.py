"""Typed errors. Every error carries a stable code so the API and CLI can report it the same way."""

from __future__ import annotations


class ArchitektError(Exception):
    """Base error with a stable machine-readable code."""

    code = "architekt_error"
    http_status = 400

    def __init__(self, message: str, *, path: str | None = None, code: str | None = None):
        super().__init__(message)
        self.message = message
        self.path = path
        if code:
            self.code = code

    def to_dict(self) -> dict:
        out = {"code": self.code, "message": self.message}
        if self.path:
            out["path"] = self.path
        return out


class InvalidInput(ArchitektError):
    """Input failed schema, size or reference checks. Nothing was written."""

    code = "invalid_input"
    http_status = 422


class CatalogError(ArchitektError):
    code = "catalog_error"
    http_status = 500


class NotFound(ArchitektError):
    code = "not_found"
    http_status = 404


class Conflict(ArchitektError):
    """Optimistic concurrency failure or a state that forbids the action."""

    code = "conflict"
    http_status = 409


class ExportBlocked(ArchitektError):
    code = "export_blocked"
    http_status = 409

    def __init__(self, message: str, reasons: list[str]):
        super().__init__(message)
        self.reasons = reasons

    def to_dict(self) -> dict:
        out = super().to_dict()
        out["reasons"] = self.reasons
        return out
