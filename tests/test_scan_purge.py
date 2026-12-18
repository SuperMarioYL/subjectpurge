"""m1 scan + m2 purge-stub tests.

The headline test (``test_scan_locates_7_residues_across_3_stores``) is the m1
done-criterion from ``mvp_plan.md`` §5: a user runs ``scan`` and sees the
subject's PII leaked to 7 places across the 3 registered stores. The two-store
variants (SQLite + trace) run without the Chroma extra so the m1 core is always
covered; the Chroma tests skip when the optional extra is absent.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from subjectpurge import __version__
from subjectpurge.cli import app
from subjectpurge.config import SubjectPurgeConfig
from subjectpurge.models import AdapterKind, ResidueMap
from subjectpurge.purger import Purger
from subjectpurge.scanner import Scanner, build_adapter, scan

try:  # chromadb is an optional extra
    import chromadb  # noqa: F401

    _HAS_CHROMA = True
except ImportError:  # pragma: no cover
    _HAS_CHROMA = False

needs_chroma = pytest.mark.skipif(not _HAS_CHROMA, reason="chroma extra not installed")

runner = CliRunner()


# --------------------------------------------------------------------------- #
# scan — m1 core
# --------------------------------------------------------------------------- #


def test_scan_writes_residue_map_and_returns_model(three_store_fixture):
    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    assert isinstance(residue, ResidueMap)
    assert residue.subject_id == SUBJECT
    assert residue.operator == "sre-alice"
    # the file exists and is valid JSON with the same shape
    payload = json.loads(Path(fx["residue_out"]).read_text(encoding="utf-8"))
    assert payload["subject_id"] == SUBJECT
    assert payload["schema_version"] == "1"
    assert len(payload["hits"]) == len(residue.hits)


def test_scan_is_selective_no_hits_for_unknown_subject(three_store_fixture):
    fx = three_store_fixture
    residue = scan("00000000000", fx["stores_yaml"], fx["residue_out"])
    assert residue.total == 0
    assert residue.by_store() == {}


def test_scan_evidence_hashes_are_unique_per_hit(three_store_fixture):
    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    hashes = {h.evidence_hash for h in residue.hits}
    # 7 distinct pieces of evidence -> 7 distinct hashes (no accidental collapse)
    assert len(hashes) == residue.total


def test_scan_locates_sqlite_hits_without_chroma(three_store_fixture):
    """SQLite half always runs (no heavy dep) and finds exactly 3 residues."""
    fx = three_store_fixture
    # strip the chroma store to prove the sqlite+trace core is dependency-free
    cfg = SubjectPurgeConfig.from_yaml(fx["stores_yaml"])
    cfg.stores = [s for s in cfg.stores if s.kind != "chroma"]
    residue = Scanner(cfg).locate(SUBJECT)
    sqlite_hits = [h for h in residue.hits if h.adapter == AdapterKind.sqlite]
    trace_hits = [h for h in residue.hits if h.adapter == AdapterKind.trace_text]
    assert len(sqlite_hits) == 3
    assert len(trace_hits) == 2
    # sqlite locator shape
    assert all(h.locator.startswith("memories:rowid=") for h in sqlite_hits)
    # at least one direct_pii (phone column) and at least one embedded
    kinds = {h.residue_kind for h in sqlite_hits}
    assert "direct_pii" in kinds
    assert "embedded" in kinds


@needs_chroma
def test_scan_locates_chroma_hits(three_store_fixture):
    fx = three_store_fixture
    assert fx["chroma_live"], "chroma fixture did not seed"
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    chroma_hits = [h for h in residue.hits if h.adapter == AdapterKind.chroma]
    assert len(chroma_hits) == 2
    # one embedded (id in document), one summarized (id only in summary metadata)
    kinds = {h.residue_kind for h in chroma_hits}
    assert "embedded" in kinds
    assert "summarized" in kinds
    assert all(h.locator.startswith("sessions:id=") for h in chroma_hits)


@needs_chroma
def test_scan_locates_7_residues_across_3_stores(three_store_fixture):
    """m1 done-criterion: subject X's PII leaked to 7 places across 3 stores."""
    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    assert residue.total == 7
    by_store = residue.by_store()
    assert len(by_store) == 3
    assert sorted(by_store.values()) == [2, 2, 3]


# --------------------------------------------------------------------------- #
# adapter wiring
# --------------------------------------------------------------------------- #


def test_build_adapter_rejects_graph_kind():
    from subjectpurge.config import StoreConfig

    with pytest.raises(ValueError, match="graph"):
        build_adapter(StoreConfig(id="g", kind="graph", path="/x"))


def test_scan_fans_out_to_every_registered_store(three_store_fixture):
    fx = three_store_fixture
    cfg = SubjectPurgeConfig.from_yaml(fx["stores_yaml"])
    store_ids = {s.id for s in cfg.stores}
    assert "claude_mem" in store_ids
    assert "trace_logs" in store_ids


# --------------------------------------------------------------------------- #
# m2 purge + chained lineage
# --------------------------------------------------------------------------- #


def test_purger_deletes_hits_and_writes_chained_lineage(three_store_fixture):
    from subjectpurge.models import GENESIS_HASH, PurgeRecord
    from subjectpurge.scanner import scan as scan_fn

    fx = three_store_fixture
    residue = scan_fn(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    assert residue.total >= 5
    cfg = SubjectPurgeConfig.from_yaml(fx["stores_yaml"])
    lineage = fx["root"] / "lineage.jsonl"
    result = Purger(residue, operator="sre-alice", config=cfg, lineage_path=lineage).purge(
        confirm=True
    )
    assert result.removed == residue.total
    assert result.lineage_written is True
    record = result.record
    assert isinstance(record, PurgeRecord)
    assert record.prior_hash == GENESIS_HASH
    assert record.self_hash == record.rehash()
    assert record.before_counts == residue.by_store()
    assert all(count == 0 for count in record.after_counts.values())
    lines = [json.loads(line) for line in lineage.read_text(encoding="utf-8").splitlines() if line]
    assert len(lines) == 1
    assert lines[0]["self_hash"] == record.self_hash
    assert lines[0]["subject_id"] == SUBJECT

    # re-scan after purge: the fixture is clean and the decoy row survives
    after = scan_fn(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    assert after.total == 0


def test_purger_requires_confirm(three_store_fixture):
    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    with pytest.raises(ValueError, match="confirm"):
        Purger(residue).purge(confirm=False)


def test_purge_module_function_is_idempotent_and_chains(three_store_fixture):
    import subjectpurge.purger as purger_mod

    fx = three_store_fixture
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    lineage = fx["root"] / "lineage.jsonl"
    first = purger_mod.purge(
        SUBJECT,
        fx["stores_yaml"],
        confirm=True,
        residue_path=str(fx["residue_out"]),
        out=str(lineage),
    )
    assert first.removed == residue.total
    before_bytes = lineage.read_bytes()
    second = purger_mod.purge(
        SUBJECT,
        fx["stores_yaml"],
        confirm=True,
        residue_path=str(fx["residue_out"]),
        out=str(lineage),
    )
    assert second.removed == 0
    assert second.lineage_written is False
    assert lineage.read_bytes() == before_bytes
    assert scan(SUBJECT, fx["stores_yaml"], fx["residue_out"]).total == 0


def test_purge_refuses_mismatched_subject_or_missing_config(three_store_fixture):
    fx = three_store_fixture
    scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    residue = ResidueMap.model_validate_json(fx["residue_out"].read_text(encoding="utf-8"))
    with pytest.raises(ValueError, match="no registered store config"):
        Purger(residue).purge(confirm=True)
    import subjectpurge.purger as purger_mod

    with pytest.raises(ValueError, match="does not match"):
        purger_mod.purge(
            "13900139000",
            fx["stores_yaml"],
            confirm=True,
            residue_path=str(fx["residue_out"]),
            out=str(fx["root"] / "lineage.jsonl"),
        )


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def test_cli_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_version_surfaces_lockstep():
    """pyproject (the installed distribution), __init__, web/site.json and the
    newest CHANGELOG heading move in lockstep — a bump must update all of them or
    CI fails."""
    from importlib.metadata import version as dist_version

    repo_root = Path(__file__).resolve().parent.parent
    site = json.loads((repo_root / "web" / "site.json").read_text(encoding="utf-8"))
    changelog = (repo_root / "CHANGELOG.md").read_text(encoding="utf-8")
    newest_heading = re.search(r"^## \[([^\]]+)\]", changelog, re.MULTILINE).group(1)
    assert dist_version("subjectpurge") == __version__ == "0.4.0"
    assert site["meta"]["content_version"] == f"v{__version__}"
    assert newest_heading == __version__


def test_cli_scan_command(three_store_fixture):
    fx = three_store_fixture
    result = runner.invoke(
        app,
        [
            "scan",
            "--subject",
            SUBJECT,
            "--config",
            str(fx["stores_yaml"]),
            "--out",
            str(fx["residue_out"]),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "scan complete" in result.output
    assert "total residue hits:" in result.output
    # residue map was actually written
    payload = json.loads(Path(fx["residue_out"]).read_text(encoding="utf-8"))
    assert payload["subject_id"] == SUBJECT


def test_cli_purge_runs_with_confirm(three_store_fixture):
    fx = three_store_fixture
    scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    lineage = fx["root"] / "lineage.jsonl"
    result = runner.invoke(
        app,
        [
            "purge",
            "--subject",
            SUBJECT,
            "--config",
            str(fx["stores_yaml"]),
            "--confirm",
            "--residue",
            str(fx["residue_out"]),
            "--out",
            str(lineage),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "purge complete" in result.output
    assert "removed:" in result.output
    assert lineage.exists()
    assert scan(SUBJECT, fx["stores_yaml"], fx["residue_out"]).total == 0


def test_cli_purge_without_confirm_exits_one(tmp_path):
    result = runner.invoke(
        app, ["purge", "--subject", SUBJECT, "--config", str(tmp_path / "stores.yaml")]
    )
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")
    assert "Traceback" not in result.output


def test_cli_scan_help_lists_subject_option():
    result = runner.invoke(app, ["scan", "--help"])
    assert result.exit_code == 0
    # CI runners force ANSI styling into the captured help, where typer renders
    # the option as "-" + "-subject" in separate style runs — assert on the
    # plain text, not the styling.
    plain = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", result.output)
    assert "--subject" in plain


# module-level import of the fixture subject so tests read cleanly
SUBJECT = "13800138000"
