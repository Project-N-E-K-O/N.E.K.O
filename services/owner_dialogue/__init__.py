"""Headless owner text dialogue; no desktop session, transport or task execution."""
from .service import OwnerDialogue, OwnerRequest, OwnerAccessDenied

__all__ = ["OwnerDialogue", "OwnerRequest", "OwnerAccessDenied"]
