"""``stores.yaml`` configuration — the registry of agent-memory stores.

A 信创/政企 合规 officer authors one ``stores.yaml`` pointing at their
on-prem agent-memory runtime (claude-mem SQLite path, persisted Chroma dir,
trace-text glob) and SubjectPurge never leaves that box (数据不出境).

Example::

    operator: sre-alice
    law_ref: PIPL-47
    stores:
      - id: claude_mem
        kind: sqlite
        path: /var/agent/claude-mem.db
        table: memories
        text_columns: [content, summary]
      - id: vec_index
        kind: chroma
        path: /var/agent/chroma
        collection: sessions
      - id: trace_logs
        kind: trace_text
        glob: "/var/agent/trace/**/*.log"
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

StoreKind = Literal["sqlite", "chroma", "trace_text", "graph"]


class StoreConfig(BaseModel):
    """One registered store the scanner fans out to."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="short id used in residue_map.json + lineage")
    kind: StoreKind = Field(description="adapter kind: sqlite | chroma | trace_text | graph")
    path: str | None = Field(default=None, description="file/dir path (sqlite, chroma)")
    collection: str | None = Field(default=None, description="chroma collection name")
    glob: str | None = Field(
        default=None, description="trace-text glob (supports ** for recursion)"
    )
    table: str = Field(default="memories", description="sqlite table holding agent-memory rows")
    text_columns: list[str] = Field(
        default_factory=lambda: ["content", "summary", "text"],
        description="sqlite text columns scanned for the subject id",
    )


class SubjectPurgeConfig(BaseModel):
    """Top-level ``stores.yaml`` model."""

    model_config = ConfigDict(extra="forbid")

    operator: str = Field(default="operator", description="合规/SRE account on the on-prem box")
    law_ref: str = Field(default="PIPL-47", description="regulation the audit proof cites")
    stores: list[StoreConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _unique_store_ids(self) -> SubjectPurgeConfig:
        """A store id keys the residue map and lineage, so it must be unique."""
        seen: set[str] = set()
        duplicates: list[str] = []
        for store in self.stores:
            if store.id in seen:
                duplicates.append(store.id)
            seen.add(store.id)
        if duplicates:
            raise ValueError(f"duplicate store id(s): {', '.join(sorted(set(duplicates)))}")
        return self

    def _anchor_trace_globs(self, config_path: Path) -> None:
        """Resolve relative trace globs against the directory holding ``stores.yaml``.

        A relative glob would otherwise depend on the caller's cwd, so the same
        config scanned from another directory would point at a different (or
        missing) set of files. Absolute globs are kept as-is; ``~`` is expanded.
        """
        base_dir = config_path.resolve().parent
        for store in self.stores:
            if store.kind != "trace_text" or not store.glob:
                continue
            expanded = os.path.expanduser(store.glob)
            if not os.path.isabs(expanded):
                store.glob = os.path.normpath(os.path.join(str(base_dir), expanded))
            elif expanded != store.glob:
                store.glob = expanded

    @classmethod
    def from_yaml(cls, path: str | Path) -> SubjectPurgeConfig:
        config_path = Path(path)
        data = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        config = cls.model_validate(data)
        config._anchor_trace_globs(config_path)
        return config

    @classmethod
    def from_dict(cls, data: dict) -> SubjectPurgeConfig:
        return cls.model_validate(data)
