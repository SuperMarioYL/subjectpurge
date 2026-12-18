"""清痕 SubjectPurge — per-subject deletion-lineage mapper.

Locate a data subject's PII residue across heterogeneous agent-memory stores
(SQLite / Chroma vector / compressed trace text), so a deletion request can be
answered surgically and audited. Reverse direction (recall -> delete), scoped per
subject, on-prem only (数据不出境).

``subjectpurge`` locates a subject's PII residue (scan), deletes it and appends
the hash-chained lineage ledger (purge), then issues a signed 等保2.0 audit proof
and verifies it offline (audit / verify).
"""

from __future__ import annotations

__version__ = "0.5.0"

__all__ = ["__version__"]
