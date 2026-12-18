"""m3 audit/verify tests + core data-model round-trip tests.

The audit signer seals the latest purge record with an ed25519 detached
signature, renders a 等保2.0 jinja2 report and verifies offline. The data models
(``AuditProof``, ``PurgeRecord``, ``ResidueHit``) are shared across m1/m2/m3 and
their serialisation + hash-chain payload are tested for real too.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from subjectpurge import audit as audit_mod
from subjectpurge import purger as purger_mod
from subjectpurge.cli import app
from subjectpurge.models import (
    GENESIS_HASH,
    AdapterKind,
    AuditProof,
    PurgeRecord,
    ResidueHit,
    sha256_hex,
    utcnow,
)
from subjectpurge.scanner import scan

runner = CliRunner()


def _run_pipeline(fx, key_path: Path | None = None):
    residue = scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    lineage = fx["root"] / "lineage.jsonl"
    purger_mod.purge(
        SUBJECT,
        fx["stores_yaml"],
        confirm=True,
        residue_path=str(fx["residue_out"]),
        out=str(lineage),
    )
    proof_path = fx["root"] / "audit_proof.json"
    proof = audit_mod.audit(
        SUBJECT,
        residue=str(fx["residue_out"]),
        lineage=str(lineage),
        out=str(proof_path),
        key_path=key_path or (fx["root"] / "audit_key.pem"),
    )
    return residue, proof_path, proof


# --------------------------------------------------------------------------- #
# m3 audit / verify round-trip
# --------------------------------------------------------------------------- #


def test_audit_roundtrip_writes_proof_sig_report_and_verifies(three_store_fixture):
    fx = three_store_fixture
    residue, proof_path, proof = _run_pipeline(fx)
    assert isinstance(proof, AuditProof)
    assert proof.subject_id == SUBJECT
    assert proof.law_ref == "PIPL-47"
    assert proof.purge_record_hash
    assert proof.runtime_env_hash
    assert proof.signature
    sig_path = Path(str(proof_path) + ".sig")
    assert sig_path.exists()
    sig = json.loads(sig_path.read_text(encoding="utf-8"))
    assert sig["algorithm"] == "ed25519"
    assert sig["signature"] == proof.signature
    report_path = proof_path.with_name("audit_proof_report.md")
    assert report_path.exists()
    report = report_path.read_text(encoding="utf-8")
    assert "等保2.0" in report
    assert SUBJECT in report
    assert proof.purge_record_hash in report
    # proof hashes the purge record itself
    lineage_record = json.loads(
        (fx["root"] / "lineage.jsonl").read_text(encoding="utf-8").splitlines()[0]
    )
    assert proof.purge_record_hash == lineage_record["self_hash"]
    assert audit_mod.verify(str(proof_path)) is True


def test_verify_detects_tampered_proof_or_signature(three_store_fixture):
    fx = three_store_fixture
    _, proof_path, proof = _run_pipeline(fx)
    sig_path = Path(str(proof_path) + ".sig")

    tampered = json.loads(proof_path.read_text(encoding="utf-8"))
    tampered["purge_record_hash"] = "0" * 64
    proof_path.write_text(json.dumps(tampered), encoding="utf-8")
    assert audit_mod.verify(str(proof_path)) is False

    # restore proof, tamper signature file
    proof_path.write_text(
        json.dumps(proof.model_dump(mode="json"), ensure_ascii=False), encoding="utf-8"
    )
    sig = json.loads(sig_path.read_text(encoding="utf-8"))
    sig["signature"] = "A" * 88
    sig_path.write_text(json.dumps(sig), encoding="utf-8")
    assert audit_mod.verify(str(proof_path)) is False


def test_audit_without_purge_lineage_is_refused(three_store_fixture):
    fx = three_store_fixture
    scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    with pytest.raises(FileNotFoundError, match="lineage"):
        audit_mod.audit(
            SUBJECT,
            residue=str(fx["residue_out"]),
            lineage=str(fx["root"] / "missing.jsonl"),
            out=str(fx["root"] / "audit_proof.json"),
            key_path=fx["root"] / "audit_key.pem",
        )


def test_audit_detects_tampered_lineage_chain(three_store_fixture):
    fx = three_store_fixture
    scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    lineage = fx["root"] / "lineage.jsonl"
    purger_mod.purge(
        SUBJECT,
        fx["stores_yaml"],
        confirm=True,
        residue_path=str(fx["residue_out"]),
        out=str(lineage),
    )
    record = json.loads(lineage.read_text(encoding="utf-8").splitlines()[0])
    record["operator"] = "tampered"
    lineage.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="self_hash"):
        audit_mod.audit(
            SUBJECT,
            residue=str(fx["residue_out"]),
            lineage=str(lineage),
            out=str(fx["root"] / "audit_proof.json"),
            key_path=fx["root"] / "audit_key.pem",
        )


def test_cli_audit_and_verify_roundtrip(three_store_fixture, monkeypatch):
    fx = three_store_fixture
    monkeypatch.setenv("SUBJECTPURGE_AUDIT_KEY", str(fx["root"] / "cli_key.pem"))
    scan(SUBJECT, fx["stores_yaml"], fx["residue_out"])
    lineage = fx["root"] / "lineage.jsonl"
    purge_result = runner.invoke(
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
    assert purge_result.exit_code == 0, purge_result.output
    proof_path = fx["root"] / "proof.json"
    audit_result = runner.invoke(
        app,
        [
            "audit",
            "--subject",
            SUBJECT,
            "--residue",
            str(fx["residue_out"]),
            "--lineage",
            str(lineage),
            "--out",
            str(proof_path),
        ],
    )
    assert audit_result.exit_code == 0, audit_result.output
    assert "audit complete" in audit_result.output
    assert proof_path.exists()
    assert Path(str(proof_path) + ".sig").exists()
    verify_result = runner.invoke(app, ["verify", str(proof_path)])
    assert verify_result.exit_code == 0, verify_result.output
    assert "verified" in verify_result.output


def test_cli_verify_failure_exits_nonzero(tmp_path):
    proof_path = tmp_path / "audit_proof.json"
    proof = AuditProof(
        purge_record_hash=sha256_hex("purge-record"),
        subject_id=SUBJECT,
        law_ref="PIPL-47",
        signed_at=utcnow(),
        signature="bad",
        runtime_env_hash=sha256_hex("box"),
    )
    proof_path.write_text(proof.model_dump_json(), encoding="utf-8")
    result = runner.invoke(app, ["verify", str(proof_path)])
    assert result.exit_code == 1
    assert result.stderr.startswith("error:")


# --------------------------------------------------------------------------- #
# core data models (real, shared across milestones)
# --------------------------------------------------------------------------- #


def _sample_hit(store_id: str = "claude_mem", residue_kind: str = "direct_pii") -> ResidueHit:
    return ResidueHit(
        store_id=store_id,
        adapter=AdapterKind.sqlite,
        locator="memories:rowid=1:phone",
        residue_kind=residue_kind,
        confidence=1.0,
        evidence_hash=sha256_hex(b"evidence-bytes"),
    )


def test_residue_hit_roundtrip_json():
    hit = _sample_hit()
    dumped = hit.model_dump(mode="json")
    assert dumped["adapter"] == "sqlite"
    assert dumped["residue_kind"] == "direct_pii"
    # round-trip via model_validate
    rebuilt = ResidueHit.model_validate(dumped)
    assert rebuilt == hit


def test_audit_proof_roundtrip_json():
    proof = AuditProof(
        purge_record_hash=sha256_hex("purge-record"),
        subject_id=SUBJECT,
        law_ref="PIPL-47",
        signed_at=utcnow(),
        signature="ed25519:deadbeef",
        runtime_env_hash=sha256_hex("on-prem-box"),
    )
    dumped = proof.model_dump(mode="json")
    assert dumped["law_ref"] == "PIPL-47"
    assert dumped["schema_version"] == "1"
    rebuilt = AuditProof.model_validate(dumped)
    assert rebuilt == proof


def test_purge_record_chain_payload_excludes_self_hash():
    record = PurgeRecord(
        subject_id=SUBJECT,
        hits=[_sample_hit()],
        purged_at=utcnow(),
        operator="sre-alice",
        prior_hash=GENESIS_HASH,
    )
    payload = record.chain_payload()
    # the hash payload must NOT contain the (uninitialised) self_hash field
    assert "self_hash" not in payload
    assert record.prior_hash == GENESIS_HASH


def test_purge_record_rehash_is_deterministic_and_sensitive():
    record = PurgeRecord(
        subject_id=SUBJECT,
        hits=[_sample_hit()],
        purged_at=utcnow(),
        operator="sre-alice",
    )
    h1 = record.rehash()
    h2 = record.rehash()
    assert h1 == h2  # deterministic
    assert h1 != GENESIS_HASH  # not the genesis sentinel
    # tampering with the subject changes the hash (tamper-evidence)
    record.subject_id = "tampered"
    assert record.rehash() != h1


def test_chained_records_link_prior_to_self_hash():
    """Genesis record -> follow-on record: prior_hash == previous self_hash."""
    r1 = PurgeRecord(
        subject_id=SUBJECT,
        hits=[_sample_hit()],
        purged_at=utcnow(),
        operator="sre-alice",
        prior_hash=GENESIS_HASH,
    )
    r1.self_hash = r1.rehash()
    r2 = PurgeRecord(
        subject_id=SUBJECT,
        hits=[_sample_hit(store_id="vec_index", residue_kind="embedded")],
        purged_at=utcnow(),
        operator="sre-alice",
        prior_hash=r1.self_hash,
    )
    r2.self_hash = r2.rehash()
    assert r2.prior_hash == r1.self_hash
    assert r2.self_hash != r1.self_hash


# module-level subject id used by the tests above
SUBJECT = "13800138000"
