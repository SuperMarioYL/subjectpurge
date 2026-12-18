"""SQLite adapter — locates a subject's PII in an agent-memory SQLite DB.

Target schema: the claude-mem style ``memories`` table, but the adapter is
schema-flexible — it scans every configured text column of the configured table
for the subject id and classifies each hit as ``direct_pii`` (the value lives in
a PII-named column and matches) or ``embedded`` (the id is embedded in a
free-text / summary column). Matching is deterministic (literal substring +
PII-pattern); no LLM is invoked.
"""

from __future__ import annotations

import os
import sqlite3
from typing import Any

from subjectpurge.adapters.base import Adapter
from subjectpurge.models import AdapterKind, ResidueHit, sha256_hex

# Column-name fragments that signal a *direct* PII field rather than free text.
_DIRECT_PII_COLUMN_HINTS = (
    "phone",
    "mobile",
    "tel",
    "email",
    "mail",
    "id_card",
    "idcard",
    "identity",
    "cert",
    "id_number",
    "ssn",
)

# Alias under which the implicit rowid is surfaced by the row select. `SELECT *`
# never returns it, so without the alias tables lacking an explicit rowid column
# would fall back to a non-unique first-column identity in their locators.
_ROWID_ALIAS = "__sp_rowid__"

# SQLite's three names for the hidden true rowid, in lookup order. A table may
# declare an ordinary column named rowid (or _rowid_ / oid); that column shadows
# the corresponding hidden name, so pick the first name no declared column uses.
_ROWID_CANDIDATES = ("rowid", "_rowid_", "oid")


def _is_direct_pii_column(column: str) -> bool:
    lc = column.lower()
    return any(hint in lc for hint in _DIRECT_PII_COLUMN_HINTS)


class SQLiteAdapter(Adapter):
    """Reverse-locate a subject's PII residue in a SQLite agent-memory table."""

    kind = "sqlite"
    required_fields = ("path",)

    def __init__(
        self,
        store_id: str,
        path: str,
        table: str = "memories",
        text_columns: list[str] | None = None,
        **_: object,
    ) -> None:
        super().__init__(store_id)
        self.path = path
        self.table = table
        self.text_columns = text_columns or ["content", "summary", "text"]
        self._conn: sqlite3.Connection | None = None

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            # Fail loudly on a typo'd path: sqlite3.connect would silently
            # create an empty database and the scan would report a false-clean
            # 0-hit store.
            if not os.path.exists(self.path):
                raise FileNotFoundError(
                    f"sqlite store {self.store_id!r}: no database file at {self.path!r}"
                )
            self._conn = sqlite3.connect(self.path)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _columns(self) -> list[str]:
        conn = self._connect()
        try:
            cur = conn.execute(f'SELECT * FROM "{self.table}" LIMIT 0')
            return [d[0] for d in cur.description or []]
        except sqlite3.Error:
            return []

    def _rowid_selector(self, columns: list[str]) -> tuple[str, str] | None:
        """Choose an unshadowed true-rowid expression and a collision-free alias."""
        declared = {column.lower() for column in columns}
        expression = next((name for name in _ROWID_CANDIDATES if name not in declared), None)
        if expression is None:
            return None
        alias = _ROWID_ALIAS
        while alias.lower() in declared:
            alias = f"{alias}_"
        return expression, alias

    def _select_rows(
        self, conn: sqlite3.Connection, selector: tuple[str, str] | None
    ) -> tuple[list[sqlite3.Row], str | None]:
        # Reading the hidden rowid through an unshadowed name keeps locators
        # unique even when the table declares an ordinary column named rowid or
        # __sp_rowid__. WITHOUT-ROWID tables reject every rowid name; for those
        # the plain SELECT * falls back to the first-column identity in _rowid_of.
        if selector is not None:
            expression, alias = selector
            try:
                cur = conn.execute(f'SELECT *, {expression} AS "{alias}" FROM "{self.table}"')
                return cur.fetchall(), alias
            except sqlite3.OperationalError:
                pass
        cur = conn.execute(f'SELECT * FROM "{self.table}"')
        return cur.fetchall(), None

    def _rowid_of(self, row: sqlite3.Row, true_rowid_alias: str | None) -> Any:
        if true_rowid_alias is not None and true_rowid_alias in row.keys():
            return row[true_rowid_alias]
        # WITHOUT ROWID table (or no accessible rowid name): use the first column
        return row[0]

    def locate(self, subject_id: str) -> list[ResidueHit]:
        conn = self._connect()
        present = self._columns()
        if not present:
            # every sqlite table has >= 1 column, so this means the table is
            # missing or unreadable — never a legitimate "no residue" answer
            raise ValueError(
                f"sqlite store {self.store_id!r}: cannot read table "
                f"{self.table!r} from {self.path!r} — does the table exist?"
            )
        # Resolve configured column names against the real schema spelling,
        # case-insensitively, preserving configured order and dropping duplicates.
        column_by_lower = {name.lower(): name for name in present}
        scan_cols: list[str] = []
        for configured in self.text_columns:
            schema_name = column_by_lower.get(configured.lower())
            if schema_name is not None and schema_name not in scan_cols:
                scan_cols.append(schema_name)
        if not scan_cols:
            raise ValueError(
                f"sqlite store {self.store_id!r}: configured text_columns "
                f"{self.text_columns!r} match no column in table {self.table!r}"
            )
        rows, rowid_alias = self._select_rows(conn, self._rowid_selector(present))
        hits: list[ResidueHit] = []
        for row in rows:
            rowid = self._rowid_of(row, rowid_alias)
            for col in scan_cols:
                if col not in row.keys():
                    continue
                value = row[col]
                if value is None:
                    continue
                value_str = str(value)
                if subject_id not in value_str:
                    continue
                evidence = value_str.encode("utf-8")
                residue_kind = "direct_pii" if _is_direct_pii_column(col) else "embedded"
                hits.append(
                    ResidueHit(
                        store_id=self.store_id,
                        adapter=AdapterKind.sqlite,
                        locator=f"{self.table}:rowid={rowid}:{col}",
                        residue_kind=residue_kind,
                        confidence=1.0,
                        evidence_hash=sha256_hex(evidence),
                    )
                )
        return hits

    def purge(self, hit: ResidueHit, subject_id: str | None = None) -> bool:
        """Delete the row carrying ``hit``; return False if it was already gone."""
        prefix = f"{self.table}:rowid="
        if not hit.locator.startswith(prefix):
            raise ValueError(
                f"sqlite store {self.store_id!r}: locator {hit.locator!r} does not "
                f"belong to table {self.table!r}"
            )
        rowid_text, _, _column = hit.locator[len(prefix) :].rpartition(":")
        if not rowid_text:
            raise ValueError(f"sqlite store {self.store_id!r}: malformed locator {hit.locator!r}")
        conn = self._connect()
        present = self._columns()
        if not present:
            raise ValueError(
                f"sqlite store {self.store_id!r}: cannot read table "
                f"{self.table!r} from {self.path!r} — does the table exist?"
            )
        selector = self._rowid_selector(present)
        if selector is not None:
            expression, _alias = selector
            try:
                # confirm the hidden rowid name is usable (WITHOUT ROWID rejects it)
                conn.execute(f'SELECT {expression} FROM "{self.table}" LIMIT 1')
            except sqlite3.OperationalError:
                selector = None
        if selector is not None:
            expression = selector[0]
            value: Any = int(rowid_text) if rowid_text.lstrip("-").isdigit() else rowid_text
            cur = conn.execute(f'DELETE FROM "{self.table}" WHERE {expression} = ?', (value,))
        else:
            # WITHOUT ROWID fallback: the locator carries the first-column value
            first_column = present[0]
            cur = conn.execute(
                f'DELETE FROM "{self.table}" WHERE "{first_column}" = ?', (rowid_text,)
            )
        conn.commit()
        return cur.rowcount > 0

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
