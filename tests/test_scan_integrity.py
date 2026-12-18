"""v0.2.0 scan-integrity tests — unique/byte-true locators + fail-loud stores.

Regressions for the v0.2.0 fix milestones:

- m4: every locator in ``residue_map.json`` must uniquely identify its hit
  (true sqlite rowid) and trace offsets must be true byte offsets into the
  raw file, even when the content is not valid UTF-8.
- m5: a misregistered store must fail loudly (store id + field named) instead
  of crashing with a raw TypeError, silently reporting a false-clean 0-hit
  store, or leaving a stray empty database behind.
- m6: the ``audit`` subcommand must thread its documented options through.
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from subjectpurge import audit as audit_mod
from subjectpurge import scanner as scanner_mod
from subjectpurge.cli import app
from subjectpurge.config import StoreConfig, SubjectPurgeConfig
from subjectpurge.models import sha256_hex
from subjectpurge.scanner import build_adapter, scan

try:  # chromadb is an optional extra
    import chromadb  # noqa: F401

    _HAS_CHROMA = True
except ImportError:  # pragma: no cover
    _HAS_CHROMA = False

needs_chroma = pytest.mark.skipif(not _HAS_CHROMA, reason="chroma extra not installed")

runner = CliRunner()
SUBJECT = "13800138000"


def _write_stores_yaml(path: Path, stores: list[dict]) -> Path:
    path.write_text(
        yaml.safe_dump(
            {"operator": "sre-alice", "law_ref": "PIPL-47", "stores": stores},
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return path


# --------------------------------------------------------------------------- #
# m4 — sqlite locators carry the true rowid
# --------------------------------------------------------------------------- #


def test_sqlite_locators_unique_without_explicit_rowid_column(tmp_path):
    """Two distinct rows sharing a first-column value must not collapse into
    one locator — v0.1.0 emitted ``notes:rowid=sess-A:content`` twice."""
    db = tmp_path / "agent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE notes (session TEXT, content TEXT)")  # no rowid col
    conn.executemany(
        "INSERT INTO notes (session, content) VALUES (?, ?)",
        [
            ("sess-A", f"ticket opened by {SUBJECT}"),
            ("sess-A", f"follow-up from {SUBJECT}"),
        ],
    )
    conn.commit()
    conn.close()

    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "notes_db",
                "kind": "sqlite",
                "path": str(db),
                "table": "notes",
                "text_columns": ["content"],
            }
        ],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert residue.total == 2
    locators = [h.locator for h in residue.hits]
    # one unique locator per row, carrying the true implicit rowids 1 and 2
    assert len(set(locators)) == 2
    assert sorted(locators) == ["notes:rowid=1:content", "notes:rowid=2:content"]


# --------------------------------------------------------------------------- #
# m4 — trace offsets are true byte offsets
# --------------------------------------------------------------------------- #


def test_trace_offset_true_on_non_utf8_content(tmp_path):
    """A non-UTF-8 byte before the match must not skew the reported offset —
    v0.1.0 reported offset=13 for a subject actually sitting at byte 11."""
    trace_dir = tmp_path / "trace"
    trace_dir.mkdir()
    log = trace_dir / "agent.log"
    payload = b"\xff" + b"x" * 10 + SUBJECT.encode() + b" tail\n"
    log.write_bytes(payload)

    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "trace_logs", "kind": "trace_text", "glob": str(trace_dir / "*.log")}],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert residue.total == 1
    assert residue.hits[0].locator == (
        f"{os.path.realpath(log)}:offset={payload.find(SUBJECT.encode())}"
    )


def test_trace_offsets_true_on_utf8_fixture(three_store_fixture):
    """Byte-level search reproduces the v0.1.0 behaviour on clean UTF-8 files:
    each reported offset is exactly where the subject sits in the raw bytes."""
    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    trace_hits = [h for h in residue.hits if h.adapter == "trace_text"]
    assert len(trace_hits) == 2
    for hit in trace_hits:
        file_path, _, offset = hit.locator.rpartition(":offset=")
        raw = Path(file_path).read_bytes()
        assert int(offset) == raw.find(SUBJECT.encode())
        # evidence window is byte-exact around the match
        idx = int(offset)
        expected = raw[max(0, idx - 48) : idx + len(SUBJECT) + 48]
        assert hit.evidence_hash == sha256_hex(expected)


# --------------------------------------------------------------------------- #
# m5 — misregistered stores fail loudly
# --------------------------------------------------------------------------- #


def test_sqlite_store_missing_path_raises_value_error_naming_store(tmp_path):
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml", [{"id": "broken", "kind": "sqlite", "table": "memories"}]
    )
    with pytest.raises(ValueError, match=r"store 'broken'.*missing required field.*path"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")


def test_trace_store_missing_glob_raises_value_error_naming_store(tmp_path):
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml", [{"id": "broken", "kind": "trace_text"}]
    )
    with pytest.raises(ValueError, match=r"store 'broken'.*missing required field.*glob"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")


def test_build_adapter_missing_path_error_names_store_and_field():
    with pytest.raises(ValueError, match=r"'broken'.*path"):
        build_adapter(StoreConfig(id="broken", kind="sqlite", table="memories"))


def test_missing_sqlite_db_file_raises_and_creates_no_stray_file(tmp_path):
    """v0.1.0 silently created an empty db and reported a false-clean 0-hit
    store; scan must refuse instead."""
    missing_db = tmp_path / "typo.db"  # parent exists, file does not
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "claude_mem", "kind": "sqlite", "path": str(missing_db)}],
    )
    with pytest.raises(FileNotFoundError, match="claude_mem"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert not missing_db.exists()


def test_missing_sqlite_table_raises_instead_of_silent_clean(tmp_path):
    db = tmp_path / "agent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE memories (session TEXT, content TEXT)")
    conn.execute("INSERT INTO memories VALUES ('sess-A', 'clean')")
    conn.commit()
    conn.close()
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "typo_table",
            }
        ],
    )
    with pytest.raises(ValueError, match="typo_table"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")


@needs_chroma
def test_missing_chroma_dir_raises_and_creates_no_stray_dir(tmp_path):
    missing_dir = tmp_path / "no-chroma"
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "vec_index", "kind": "chroma", "path": str(missing_dir), "collection": "sessions"}],
    )
    with pytest.raises(FileNotFoundError, match="vec_index"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert not missing_dir.exists()


def test_cli_scan_missing_store_file_fails_loud(tmp_path):
    """The CLI surfaces the loud failure as a one-line error + exit 1, not a
    0-hit map and not a raw Python traceback."""
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "claude_mem", "kind": "sqlite", "path": str(tmp_path / "typo.db")}],
    )
    result = runner.invoke(app, ["scan", "--subject", SUBJECT, "--config", str(stores_yaml)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "claude_mem" in result.stderr
    assert "Traceback" not in result.output
    # no residue map was written for the failed scan
    assert not (tmp_path / "residue_map.json").exists()


def test_cli_scan_missing_config_file_one_line_error(tmp_path):
    """A missing stores.yaml exits 1 naming the path — no traceback."""
    result = runner.invoke(
        app, ["scan", "--subject", SUBJECT, "--config", str(tmp_path / "nope.yaml")]
    )
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "nope.yaml" in result.stderr
    assert "Traceback" not in result.output


def test_cli_scan_malformed_yaml_one_line_error(tmp_path):
    stores_yaml = tmp_path / "stores.yaml"
    stores_yaml.write_text("operator: [unclosed\n", encoding="utf-8")
    result = runner.invoke(app, ["scan", "--subject", SUBJECT, "--config", str(stores_yaml)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "Traceback" not in result.output


def test_cli_scan_schema_invalid_stores_one_line_error(tmp_path):
    """A schema violation (stores not a list) exits 1 with the validation error."""
    stores_yaml = tmp_path / "stores.yaml"
    stores_yaml.write_text("operator: alice\nstores: 5\n", encoding="utf-8")
    result = runner.invoke(app, ["scan", "--subject", SUBJECT, "--config", str(stores_yaml)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "validation error" in result.stderr
    assert "Traceback" not in result.output


def test_cli_scan_corrupt_sqlite_one_line_error_names_store(tmp_path):
    """A file that is not a database exits 1 naming the store — no traceback."""
    db = tmp_path / "corrupt.db"
    db.write_bytes(b"not a sqlite database" * 4)
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml", [{"id": "claude_mem", "kind": "sqlite", "path": str(db)}]
    )
    result = runner.invoke(app, ["scan", "--subject", SUBJECT, "--config", str(stores_yaml)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "claude_mem" in result.stderr
    assert "Traceback" not in result.output


def test_cli_scan_directory_as_db_path_one_line_error(tmp_path):
    """A path that is a directory (sqlite3.OperationalError, which names no
    store itself) still exits 1 with the cause, not a raw traceback."""
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml", [{"id": "claude_mem", "kind": "sqlite", "path": str(tmp_path)}]
    )
    result = runner.invoke(app, ["scan", "--subject", SUBJECT, "--config", str(stores_yaml)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "Traceback" not in result.output


# --------------------------------------------------------------------------- #
# m6 — audit CLI threads its documented options
# --------------------------------------------------------------------------- #


def test_audit_entrypoint_accepts_and_uses_paths(tmp_path):
    """m3: the entrypoint accepts the CLI's residue/lineage/out paths."""
    with pytest.raises(FileNotFoundError, match="residue map"):
        audit_mod.audit(
            SUBJECT,
            residue=str(tmp_path / "missing-map.json"),
            lineage=str(tmp_path / "lineage.jsonl"),
            out=str(tmp_path / "proof.json"),
        )


def test_cli_audit_threads_options_into_entrypoint(monkeypatch):
    seen: dict[str, str] = {}

    def fake_audit(subject_id, residue="r", lineage="l", out="o"):
        seen.update(subject=subject_id, residue=residue, lineage=lineage, out=out)
        raise RuntimeError("stop-here")  # prove the CLI called through

    monkeypatch.setattr(audit_mod, "audit", fake_audit)
    result = runner.invoke(
        app,
        [
            "audit",
            "--subject",
            SUBJECT,
            "--residue",
            "custom-map.json",
            "--lineage",
            "custom-lineage.jsonl",
            "--out",
            "custom-proof.json",
        ],
    )
    assert isinstance(result.exception, RuntimeError)
    assert seen == {
        "subject": SUBJECT,
        "residue": "custom-map.json",
        "lineage": "custom-lineage.jsonl",
        "out": "custom-proof.json",
    }


# --------------------------------------------------------------------------- #
# v0.5.0 — residue_map.json writes are atomic
# --------------------------------------------------------------------------- #


def _seed_sqlite_and_config(tmp_path: Path) -> Path:
    db = tmp_path / "agent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE memories (session TEXT, content TEXT)")
    conn.execute("INSERT INTO memories VALUES ('sess-A', ?)", (f"transcript: {SUBJECT}",))
    conn.commit()
    conn.close()
    return _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "memories",
                "text_columns": ["content"],
            }
        ],
    )


def _seed_valid_residue_map(path: Path) -> bytes:
    payload = {
        "schema_version": "1",
        "subject_id": SUBJECT,
        "scanned_at": "2026-12-18T00:00:00Z",
        "operator": "sre-alice",
        "hits": [],
    }
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    path.write_bytes(raw)
    return raw


def test_residue_map_replace_failure_preserves_previous_map(tmp_path, monkeypatch):
    """A failing atomic replace must leave the seeded valid map byte-identical
    and clean up the temp file."""
    stores_yaml = _seed_sqlite_and_config(tmp_path)
    out = tmp_path / "residue_map.json"
    prior = _seed_valid_residue_map(out)

    def fail_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(scanner_mod.os, "replace", fail_replace)
    with pytest.raises(OSError, match="simulated replace failure"):
        scan(SUBJECT, stores_yaml, out)

    assert out.read_bytes() == prior
    assert json.loads(out.read_text(encoding="utf-8"))["subject_id"] == SUBJECT
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "agent.db",
        "residue_map.json",
        "stores.yaml",
    ]


def test_residue_map_fsync_failure_preserves_previous_map_and_removes_temp(tmp_path, monkeypatch):
    """A failure after writing the temp file (e.g. fsync) must not touch the
    previous map and must remove the temp file."""
    stores_yaml = _seed_sqlite_and_config(tmp_path)
    out = tmp_path / "residue_map.json"
    prior = _seed_valid_residue_map(out)

    def fail_fsync(fd):
        raise OSError("simulated fsync failure")

    monkeypatch.setattr(scanner_mod.os, "fsync", fail_fsync)
    with pytest.raises(OSError, match="simulated fsync failure"):
        scan(SUBJECT, stores_yaml, out)

    assert out.read_bytes() == prior
    assert json.loads(out.read_text(encoding="utf-8"))["subject_id"] == SUBJECT
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]


def test_residue_map_write_bytes_match_legacy_format_and_leave_no_temp(
    three_store_fixture,
):
    """A successful scan keeps the exact pretty-JSON UTF-8 bytes and leaves no
    temp file behind."""
    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    expected = json.dumps(residue.model_dump(mode="json"), ensure_ascii=False, indent=2).encode(
        "utf-8"
    )
    assert fx["residue_out"].read_bytes() == expected
    assert json.loads(expected)["subject_id"] == SUBJECT
    assert not list(fx["root"].glob("*.tmp"))


def test_scan_failure_before_write_leaves_seeded_map_byte_identical(tmp_path):
    stores_yaml = _seed_sqlite_and_config(tmp_path)
    out = tmp_path / "residue_map.json"
    prior = _seed_valid_residue_map(out)

    with pytest.raises(ValueError, match="non-empty"):
        scan("   ", stores_yaml, out)

    assert out.read_bytes() == prior


# --------------------------------------------------------------------------- #
# v0.5.0 — SQLite true rowid through an unshadowed alias
# --------------------------------------------------------------------------- #


def _seed_sqlite_table(db: Path, create_sql: str, rows: list[tuple]) -> None:
    conn = sqlite3.connect(db)
    try:
        conn.execute(create_sql)
        if rows:
            placeholders = ", ".join("?" for _ in rows[0])
            conn.executemany(
                f"INSERT INTO {create_sql.split('(')[0].split()[-1]} VALUES ({placeholders})",
                rows,
            )
        conn.commit()
    finally:
        conn.close()


def test_sqlite_declared_rowid_column_emits_true_rowid_locators(tmp_path):
    """An ordinary TEXT column named rowid must not shadow the true rowid."""
    db = tmp_path / "agent.db"
    _seed_sqlite_table(
        db,
        "CREATE TABLE memories (rowid TEXT, content TEXT)",
        [
            ("dup", f"transcript for {SUBJECT}"),
            ("dup", f"follow-up for {SUBJECT}"),
        ],
    )
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "memories",
                "text_columns": ["content"],
            }
        ],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert sorted(h.locator for h in residue.hits) == [
        "memories:rowid=1:content",
        "memories:rowid=2:content",
    ]


def test_sqlite_declared_sp_rowid_alias_column_emits_true_rowid_locators(tmp_path):
    """A declared __sp_rowid__ column must not collide with the rowid alias."""
    db = tmp_path / "agent.db"
    _seed_sqlite_table(
        db,
        "CREATE TABLE memories (__sp_rowid__ TEXT, content TEXT)",
        [
            ("same", f"transcript for {SUBJECT}"),
            ("same", f"follow-up for {SUBJECT}"),
        ],
    )
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "memories",
                "text_columns": ["content"],
            }
        ],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert sorted(h.locator for h in residue.hits) == [
        "memories:rowid=1:content",
        "memories:rowid=2:content",
    ]


def test_sqlite_without_rowid_table_keeps_first_column_fallback(tmp_path):
    """A genuinely WITHOUT ROWID table keeps the documented first-column identity."""
    db = tmp_path / "agent.db"
    _seed_sqlite_table(
        db,
        "CREATE TABLE kv (k TEXT PRIMARY KEY, content TEXT) WITHOUT ROWID",
        [
            ("a", f"transcript for {SUBJECT}"),
            ("b", f"follow-up for {SUBJECT}"),
        ],
    )
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "kv",
                "text_columns": ["content"],
            }
        ],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert sorted(h.locator for h in residue.hits) == [
        "kv:rowid=a:content",
        "kv:rowid=b:content",
    ]


# --------------------------------------------------------------------------- #
# v0.5.0 — unknown stores.yaml keys fail schema validation
# --------------------------------------------------------------------------- #


def test_config_rejects_unknown_sqlite_store_key(tmp_path):
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "notes_db",
                "kind": "sqlite",
                "path": str(tmp_path / "agent.db"),
                "table": "notes",
                "tabel": "notes",
            }
        ],
    )
    with pytest.raises(ValidationError, match="tabel"):
        SubjectPurgeConfig.from_yaml(stores_yaml)


def test_config_rejects_unknown_chroma_store_key(tmp_path):
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "vec_index",
                "kind": "chroma",
                "path": str(tmp_path / "chroma"),
                "collecton": "agent_memory",
            }
        ],
    )
    with pytest.raises(ValidationError, match="collecton"):
        SubjectPurgeConfig.from_yaml(stores_yaml)


def test_config_rejects_unknown_top_level_key(tmp_path):
    stores_yaml = tmp_path / "stores.yaml"
    stores_yaml.write_text(
        yaml.safe_dump({"operator": "sre-alice", "stores": [], "extra_key": 1}),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="extra_key"):
        SubjectPurgeConfig.from_yaml(stores_yaml)


def test_cli_scan_misspelled_table_key_fails_loud_and_control_hits(tmp_path):
    db = tmp_path / "agent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE memories (content TEXT)")
    conn.execute("INSERT INTO memories VALUES ('clean default table')")
    conn.execute("CREATE TABLE notes (content TEXT)")
    conn.execute("INSERT INTO notes VALUES (?)", (f"contact {SUBJECT}",))
    conn.commit()
    conn.close()

    out = tmp_path / "residue_map.json"
    misspelled = _write_stores_yaml(
        tmp_path / "wrong.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "memories",
                "tabel": "notes",
                "text_columns": ["content"],
            }
        ],
    )
    result = runner.invoke(
        app,
        ["scan", "--subject", SUBJECT, "--config", str(misspelled), "--out", str(out)],
    )
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "tabel" in result.stderr
    assert "Traceback" not in result.output
    assert not out.exists()

    correct = _write_stores_yaml(
        tmp_path / "right.yaml",
        [
            {
                "id": "claude_mem",
                "kind": "sqlite",
                "path": str(db),
                "table": "notes",
                "text_columns": ["content"],
            }
        ],
    )
    residue = scan(SUBJECT, correct, out)
    assert residue.total == 1
    assert residue.hits[0].locator == "notes:rowid=1:content"


# --------------------------------------------------------------------------- #
# v0.5.0 — SQLite text_columns resolve case-insensitively
# --------------------------------------------------------------------------- #


def _seed_case_db(tmp_path: Path) -> Path:
    db = tmp_path / "agent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE memories (content TEXT, phone TEXT, summary TEXT)")
    conn.execute(
        "INSERT INTO memories VALUES (?, ?, ?)",
        (f"contact {SUBJECT}", "n/a", f"summary mentions {SUBJECT}"),
    )
    conn.commit()
    conn.close()
    return db


def _scan_with_text_columns(tmp_path: Path, db: Path, columns: list[str]):
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [
            {
                "id": "notes_db",
                "kind": "sqlite",
                "path": str(db),
                "table": "memories",
                "text_columns": columns,
            }
        ],
    )
    return scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")


def test_sqlite_text_columns_resolve_case_insensitively(tmp_path):
    db = _seed_case_db(tmp_path)
    for columns in (["Content", "phone"], ["content", "phone"], ["CONTENT", "PHONE"]):
        residue = _scan_with_text_columns(tmp_path, db, columns)
        assert residue.total == 1, columns
        hit = residue.hits[0]
        assert hit.locator == "memories:rowid=1:content"
        assert hit.residue_kind == "embedded"


def test_sqlite_text_columns_duplicate_case_variants_emit_one_locator(tmp_path):
    db = tmp_path / "agent.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE memories (content TEXT, phone TEXT)")
    conn.execute("INSERT INTO memories VALUES (?, ?)", (f"contact {SUBJECT}", f"call {SUBJECT}"))
    conn.commit()
    conn.close()

    residue = _scan_with_text_columns(tmp_path, db, ["Content", "content"])
    assert residue.total == 1
    assert residue.hits[0].locator == "memories:rowid=1:content"

    ordered = _scan_with_text_columns(tmp_path, db, ["Phone", "content"])
    assert [h.locator for h in ordered.hits] == [
        "memories:rowid=1:phone",
        "memories:rowid=1:content",
    ]


def test_sqlite_text_columns_matching_no_schema_column_raise(tmp_path):
    db = _seed_case_db(tmp_path)
    with pytest.raises(ValueError, match=r"'notes_db'.*text_columns.*memories"):
        _scan_with_text_columns(tmp_path, db, ["not_a_real_column"])


# --------------------------------------------------------------------------- #
# v0.5.0 — relative trace globs anchor to the config directory
# --------------------------------------------------------------------------- #


def test_relative_trace_glob_anchors_to_config_directory(tmp_path):
    proj = tmp_path / "proj"
    trace_dir = proj / "traces" / "sub"
    trace_dir.mkdir(parents=True)
    log = trace_dir / "a.log"
    log.write_text("user 13800138000 arrived\n", encoding="utf-8")
    stores_yaml = proj / "stores.yaml"
    _write_stores_yaml(
        stores_yaml,
        [{"id": "traces", "kind": "trace_text", "glob": "traces/**/*.log"}],
    )
    config = SubjectPurgeConfig.from_yaml(stores_yaml)
    assert config.stores[0].glob == os.path.join(str(proj.resolve()), "traces/**/*.log")

    other = tmp_path / "other"
    other.mkdir()
    cwd = Path.cwd()
    try:
        os.chdir(proj)
        first = scan(SUBJECT, stores_yaml, tmp_path / "map1.json")
        os.chdir(other)
        second = scan(SUBJECT, stores_yaml, tmp_path / "map2.json")
    finally:
        os.chdir(cwd)
    assert first.total == 1 and second.total == 1
    assert first.hits[0].locator == second.hits[0].locator
    file_part, _, offset = first.hits[0].locator.rpartition(":offset=")
    assert file_part == os.path.realpath(log)
    assert int(offset) == log.read_bytes().find(SUBJECT.encode())


# --------------------------------------------------------------------------- #
# v0.5.0 — trace locators are absolute, symlink-resolved and cwd-independent
# --------------------------------------------------------------------------- #


def test_trace_locator_resolves_symlinked_file_path(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    log = real_dir / "a.log"
    log.write_text(f"user {SUBJECT} arrived\n", encoding="utf-8")
    link = tmp_path / "link"
    link.symlink_to(real_dir, target_is_directory=True)
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "traces", "kind": "trace_text", "glob": str(link / "*.log")}],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert residue.total == 1
    file_part, _, offset = residue.hits[0].locator.rpartition(":offset=")
    assert file_part == os.path.abspath(os.path.realpath(log))
    assert int(offset) == log.read_bytes().find(SUBJECT.encode())


def test_absolute_trace_glob_emits_same_locator_from_any_cwd(tmp_path):
    proj = tmp_path / "proj"
    trace_dir = proj / "traces"
    trace_dir.mkdir(parents=True)
    log = trace_dir / "a.log"
    log.write_text(f"user {SUBJECT} arrived\n", encoding="utf-8")
    stores_yaml = proj / "stores.yaml"
    _write_stores_yaml(
        stores_yaml,
        [{"id": "traces", "kind": "trace_text", "glob": str(trace_dir / "**" / "*.log")}],
    )
    other = tmp_path / "other"
    other.mkdir()
    cwd = Path.cwd()
    try:
        os.chdir(proj)
        first = scan(SUBJECT, stores_yaml, tmp_path / "map1.json")
        os.chdir(other)
        second = scan(SUBJECT, stores_yaml, tmp_path / "map2.json")
    finally:
        os.chdir(cwd)
    assert first.total == 1 and second.total == 1
    assert first.hits[0].locator == second.hits[0].locator
    file_part, _, offset = first.hits[0].locator.rpartition(":offset=")
    assert file_part == os.path.realpath(log)
    assert int(offset) == log.read_bytes().find(SUBJECT.encode())


# --------------------------------------------------------------------------- #
# v0.5.0 — trace non-directory / unreadable roots fail loudly
# --------------------------------------------------------------------------- #


def test_trace_non_directory_literal_root_fails_loud(tmp_path):
    root_file = tmp_path / "trace_file"
    root_file.write_text("not a directory\n", encoding="utf-8")
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "traces", "kind": "trace_text", "glob": str(root_file / "*.log")}],
    )
    with pytest.raises(FileNotFoundError, match=r"traces.*trace_file.*not a directory"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert not (tmp_path / "residue_map.json").exists()


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses file permissions",
)
def test_trace_unreadable_directory_fails_loud_and_recovers(tmp_path):
    trace_dir = tmp_path / "trace"
    locked = trace_dir / "locked"
    locked.mkdir(parents=True)
    log = locked / "agent.log"
    log.write_text(f"user {SUBJECT} here\n", encoding="utf-8")
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "traces", "kind": "trace_text", "glob": str(trace_dir / "**" / "*.log")}],
    )
    locked.chmod(0o000)
    try:
        with pytest.raises(OSError, match=r"traces.*locked"):
            scan(SUBJECT, stores_yaml, tmp_path / "api_map.json")
        assert not (tmp_path / "api_map.json").exists()

        cli_out = tmp_path / "cli_map.json"
        result = runner.invoke(
            app,
            ["scan", "--subject", SUBJECT, "--config", str(stores_yaml), "--out", str(cli_out)],
        )
        assert result.exit_code == 1
        assert result.stderr.startswith("error:")
        assert "traces" in result.stderr
        assert "locked" in result.stderr
        assert "Traceback" not in result.output
        assert not cli_out.exists()
    finally:
        locked.chmod(0o755)

    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert residue.total == 1
    assert residue.hits[0].locator.endswith(f":offset={log.read_bytes().find(SUBJECT.encode())}")


# --------------------------------------------------------------------------- #
# v0.5.0 — a non-Chroma directory must not become a stray empty Chroma store
# --------------------------------------------------------------------------- #


@needs_chroma
def test_chroma_existing_empty_directory_fails_loud_and_creates_nothing(tmp_path):
    store_dir = tmp_path / "empty_store"
    store_dir.mkdir()
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "vec_index", "kind": "chroma", "path": str(store_dir), "collection": "sessions"}],
    )
    with pytest.raises(FileNotFoundError, match=r"vec_index.*empty_store"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert list(store_dir.iterdir()) == []

    cli_out = tmp_path / "cli_residue.json"
    result = runner.invoke(
        app,
        ["scan", "--subject", SUBJECT, "--config", str(stores_yaml), "--out", str(cli_out)],
    )
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "vec_index" in result.stderr
    assert "Traceback" not in result.output
    assert not cli_out.exists()
    assert list(store_dir.iterdir()) == []


@needs_chroma
def test_chroma_unrelated_existing_directory_is_left_byte_identical(tmp_path):
    store_dir = tmp_path / "unrelated"
    store_dir.mkdir()
    keep = store_dir / "notes.txt"
    keep.write_bytes(b"operator data that must not be touched\n")
    before = {p.name: p.read_bytes() for p in store_dir.iterdir()}
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "vec_index", "kind": "chroma", "path": str(store_dir), "collection": "sessions"}],
    )
    with pytest.raises(FileNotFoundError, match=r"vec_index.*unrelated"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    after = {p.name: p.read_bytes() for p in store_dir.iterdir()}
    assert after == before


@needs_chroma
def test_chroma_persisted_store_with_absent_collection_stays_clean(tmp_path, monkeypatch):
    store_dir = tmp_path / "chroma_store"
    store_dir.mkdir()
    (store_dir / "chroma.sqlite3").write_bytes(b"")

    class EmptyClient:
        def list_collections(self):
            return []

    monkeypatch.setattr(chromadb, "PersistentClient", lambda path: EmptyClient())
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "vec_index", "kind": "chroma", "path": str(store_dir), "collection": "sessions"}],
    )
    residue = scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
    assert residue.total == 0


@needs_chroma
def test_chroma_client_open_error_is_wrapped_with_store_and_path(tmp_path, monkeypatch):
    store_dir = tmp_path / "chroma_store"
    store_dir.mkdir()
    (store_dir / "chroma.sqlite3").write_bytes(b"")

    def broken_client(path):
        raise RuntimeError("cannot open backend")

    monkeypatch.setattr(chromadb, "PersistentClient", broken_client)
    stores_yaml = _write_stores_yaml(
        tmp_path / "stores.yaml",
        [{"id": "vec_index", "kind": "chroma", "path": str(store_dir), "collection": "sessions"}],
    )
    with pytest.raises(ValueError, match=r"vec_index.*chroma_store.*cannot open backend"):
        scan(SUBJECT, stores_yaml, tmp_path / "residue_map.json")
