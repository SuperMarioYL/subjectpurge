"""Purger — m2 milestone: per-hit deletion + hash-chained lineage.

The purger takes the ``ResidueMap`` produced by ``scan`` (m1), asks the matched
adapter to delete each hit, re-scans each affected store for its after count,
and appends one ``PurgeRecord`` to the append-only, hash-chained
``lineage.jsonl`` ledger (``prior_hash`` / ``self_hash`` plus before/after
counts per store). A re-run after the residue is gone is a no-op and does not
append a duplicate record.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

from subjectpurge.config import SubjectPurgeConfig
from subjectpurge.models import (
    GENESIS_HASH,
    PurgeRecord,
    ResidueHit,
    ResidueMap,
    utcnow,
)
from subjectpurge.scanner import build_adapter


@dataclass
class PurgeResult:
    """Outcome of one ``purge`` invocation, including the written lineage record."""

    subject_id: str
    removed: int
    before_counts: dict[str, int] = field(default_factory=dict)
    after_counts: dict[str, int] = field(default_factory=dict)
    record: PurgeRecord | None = None
    lineage_written: bool = False


def _last_self_hash(lineage_path: Path) -> str:
    """Return the head hash of an existing lineage chain (genesis if absent)."""
    if not lineage_path.exists():
        return GENESIS_HASH
    lines = [line for line in lineage_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not lines:
        return GENESIS_HASH
    try:
        last = json.loads(lines[-1])
    except json.JSONDecodeError as exc:
        raise ValueError(f"lineage ledger {str(lineage_path)!r} has a corrupt last line") from exc
    head = last.get("self_hash")
    if not head:
        raise ValueError(f"lineage ledger {str(lineage_path)!r} last record has no self_hash")
    return head


def _trace_sort_key(hit: ResidueHit) -> tuple[str, int]:
    """Process trace hits in descending offset order per file so earlier offsets
    stay valid after each byte-range deletion."""
    file_part, _, offset_text = hit.locator.rpartition(":offset=")
    try:
        offset = int(offset_text)
    except ValueError:
        offset = 0
    return file_part, -offset


class Purger:
    """m2: per-hit deletion + append-only hash-chained lineage."""

    def __init__(
        self,
        residue_map: ResidueMap,
        operator: str | None = None,
        config: SubjectPurgeConfig | None = None,
        lineage_path: str | Path = "lineage.jsonl",
    ) -> None:
        self.residue_map = residue_map
        self.operator = operator or residue_map.operator or "operator"
        self.config = config
        self.lineage_path = Path(lineage_path)

    def _adapters(self) -> dict[str, object]:
        if self.config is None:
            return {}
        return {store.id: build_adapter(store) for store in self.config.stores}

    def purge(self, confirm: bool = False) -> PurgeResult:
        if not confirm:
            raise ValueError("purge deletes data and requires --confirm (confirm=True)")
        subject_id = self.residue_map.subject_id
        if not (subject_id or "").strip():
            raise ValueError("subject id must be a non-empty string")
        if not self.residue_map.hits:
            return PurgeResult(subject_id=subject_id, removed=0)

        adapters = self._adapters()
        before_counts: dict[str, int] = {}
        after_counts: dict[str, int] = {}
        removed_hits: list[ResidueHit] = []
        try:
            for store_id in self.residue_map.by_store():
                store_hits = [h for h in self.residue_map.hits if h.store_id == store_id]
                adapter = adapters.get(store_id)
                if adapter is None:
                    raise ValueError(
                        f"no registered store config for store id {store_id!r} — "
                        "purge needs the stores.yaml the scan used"
                    )
                before_counts[store_id] = len(store_hits)
                ordered = sorted(store_hits, key=_trace_sort_key)
                for hit in ordered:
                    if adapter.purge(hit, subject_id=subject_id):
                        removed_hits.append(hit)
                after_counts[store_id] = len(adapter.locate(subject_id))
        finally:
            for adapter in adapters.values():
                adapter.close()

        result = PurgeResult(
            subject_id=subject_id,
            removed=len(removed_hits),
            before_counts=before_counts,
            after_counts=after_counts,
        )
        if not removed_hits:
            # idempotent re-run: the residue was already deleted; keep the
            # lineage ledger append-only without a duplicate no-op record.
            return result

        record = PurgeRecord(
            subject_id=subject_id,
            hits=removed_hits,
            purged_at=utcnow(),
            operator=self.operator,
            prior_hash=_last_self_hash(self.lineage_path),
            before_counts=before_counts,
            after_counts=after_counts,
        )
        record.self_hash = record.rehash()
        self._append_record(record)
        result.record = record
        result.lineage_written = True
        return result

    def _append_record(self, record: PurgeRecord) -> None:
        self.lineage_path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)
        with open(self.lineage_path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())


def purge(
    subject_id: str,
    config_path: str = "stores.yaml",
    *,
    confirm: bool = False,
    residue_path: str = "residue_map.json",
    out: str = "lineage.jsonl",
) -> PurgeResult:
    """``subjectpurge purge`` entrypoint: load config + map, delete, append lineage."""
    config = SubjectPurgeConfig.from_yaml(config_path)
    map_path = Path(residue_path)
    if not map_path.exists():
        raise FileNotFoundError(f"no residue map at {str(map_path)!r} — run scan first")
    try:
        residue_map = ResidueMap.model_validate_json(map_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"residue map {str(map_path)!r} is invalid: {exc}") from exc
    if residue_map.subject_id != subject_id:
        raise ValueError(
            f"residue map subject {residue_map.subject_id!r} does not match "
            f"requested subject {subject_id!r}"
        )
    purger = Purger(
        residue_map,
        operator=config.operator,
        config=config,
        lineage_path=out,
    )
    return purger.purge(confirm=confirm)
