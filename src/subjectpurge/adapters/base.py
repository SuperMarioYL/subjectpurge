"""Adapter base — the reverse-direction plugin contract.

Every store kind implements ``locate(subject_id) -> list[ResidueHit]`` and
``purge(hit, subject_id) -> bool`` so the scanner, purger and audit signer can
treat SQLite, trace-text and Chroma stores through one interface. The base
``purge`` raises ``NotImplementedError`` so an adapter that has not implemented
deletion fails loudly instead of pretending a hit was removed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from subjectpurge.models import ResidueHit


class Adapter(ABC):
    """Reverse-direction agent-runtime store adapter."""

    kind: str = "base"
    # StoreConfig fields every hit of this kind needs before the adapter can be
    # constructed — build_adapter validates them so a malformed stores.yaml
    # entry fails with the store id + field name, not a raw TypeError.
    required_fields: tuple[str, ...] = ()

    def __init__(self, store_id: str, **opts: object) -> None:
        self.store_id = store_id
        self.opts = opts

    @abstractmethod
    def locate(self, subject_id: str) -> list[ResidueHit]:
        """Return every PII residue of ``subject_id`` found in this store."""
        raise NotImplementedError

    def purge(self, hit: ResidueHit, subject_id: str | None = None) -> bool:
        """Delete one located residue and return True if residue was removed.

        ``subject_id`` lets adapters whose locator is an offset (trace text)
        remove the exact bytes of the subject; row/vector adapters use the
        locator alone. A hit that is already gone returns False so a re-run is
        idempotent.
        """
        raise NotImplementedError(f"purge() is not implemented for {self.kind!r}")

    def close(self) -> None:
        """Release any file handles / connections. Default: no-op."""
        return None

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return f"<{type(self).__name__} store_id={self.store_id!r} kind={self.kind!r}>"
