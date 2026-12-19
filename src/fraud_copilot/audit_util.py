"""Audit helpers."""
from .tools import AuditLog


def silent_audit() -> AuditLog:
    """In-memory audit (no file). Used by bulk evaluation so logs/ stays readable."""
    return AuditLog(path=None)
