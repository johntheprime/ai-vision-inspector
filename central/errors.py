"""Typed errors carrying the HTTP status the API should return."""

from __future__ import annotations


class CentralError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class NotFoundError(CentralError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 404)


class ConflictError(CentralError):
    def __init__(self, message: str) -> None:
        super().__init__(message, 409)
