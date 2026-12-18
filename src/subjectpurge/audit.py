"""Audit — m3 milestone: ed25519 signed 等保2.0 proof + offline verify.

The audit signer seals the latest purge record for a subject in an
``AuditProof`` envelope: an ed25519 detached signature over the purge-record
hash, a ``runtime_env_hash`` binding the proof to the on-prem box it was issued
on, and a 等保2.0-style report rendered with jinja2 (CN-primary). ``verify``
checks the detached signature offline using the public key stored in the
companion ``.sig`` file — no network call is made.

``cryptography`` and ``jinja2`` are the optional ``[audit]`` extra; a missing
extra raises a named ``ValueError`` instead of an import traceback.
"""

from __future__ import annotations

import base64
import json
import os
import platform
from pathlib import Path

from subjectpurge.models import (
    GENESIS_HASH,
    AuditProof,
    PurgeRecord,
    ResidueMap,
    sha256_hex,
    utcnow,
)

DEFAULT_LAW_REF = "PIPL-47"

# CN-primary 等保2.0-style audit report template (rendered with jinja2).
_REPORT_TEMPLATE = """# 等保2.0 审计证明 / 删除溯源报告

- 主体标识 (subject_id): {{ proof.subject_id }}
- 适用法规 (law_ref): {{ proof.law_ref }}
- 签发时间 (signed_at): {{ proof.signed_at }}
- 清痕记录哈希 (purge_record_hash): {{ proof.purge_record_hash }}
- 运行环境哈希 (runtime_env_hash): {{ proof.runtime_env_hash }}
- 签名算法: ed25519 (detached)
- 签名 (signature): {{ proof.signature }}

## 删除条目 (per-subject deletion lineage)

| 存储 (store) | 定位 (locator) | 类别 (kind) | 证据哈希 (evidence_hash) |
| --- | --- | --- | --- |
{% for hit in hits -%}
| {{ hit.store_id }} | {{ hit.locator }} | {{ hit.residue_kind }} | {{ hit.evidence_hash }} |
{% endfor %}
{% if not hits %}
本次审计证明对应的清痕记录中没有命中条目。
{% endif %}

## 各存储前后计数 (before/after counts per store)

| 存储 (store) | 删除前 (before) | 删除后 (after) |
| --- | --- | --- |
{% for store_id, before in before_counts.items() -%}
| {{ store_id }} | {{ before }} | {{ after_counts.get(store_id, 0) }} |
{% endfor %}

本报告由 SubjectPurge 在本机离线生成（数据不出境）。审计员可使用
`subjectpurge verify <audit_proof.json>` 离线校验 `audit_proof.json` 与
`audit_proof.json.sig`。
"""


def _audit_deps():  # type: ignore[no-untyped-def]
    try:
        import jinja2
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
            Ed25519PublicKey,
        )
    except ImportError as exc:
        raise ValueError(
            "audit support requires the optional 'audit' extra (pip install subjectpurge[audit])"
        ) from exc
    return {
        "jinja2": jinja2,
        "InvalidSignature": InvalidSignature,
        "serialization": serialization,
        "Ed25519PrivateKey": Ed25519PrivateKey,
        "Ed25519PublicKey": Ed25519PublicKey,
    }


def runtime_env_hash() -> str:
    """Hash the on-prem environment the proof is issued on (等保2.0 binding)."""
    env = {
        "hostname": platform.node(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
    }
    return sha256_hex(json.dumps(env, ensure_ascii=False, sort_keys=True))


def _load_records(lineage_path: Path) -> list[PurgeRecord]:
    if not lineage_path.exists():
        raise FileNotFoundError(f"no lineage ledger at {str(lineage_path)!r} — run purge first")
    records: list[PurgeRecord] = []
    prior = GENESIS_HASH
    for lineno, line in enumerate(lineage_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = PurgeRecord.model_validate_json(line)
        except ValueError as exc:
            raise ValueError(
                f"lineage ledger {str(lineage_path)!r} line {lineno} is invalid: {exc}"
            ) from exc
        if record.prior_hash != prior:
            raise ValueError(
                f"lineage chain broken at line {lineno}: prior_hash does not "
                "match the previous self_hash"
            )
        if record.rehash() != record.self_hash:
            raise ValueError(f"lineage record at line {lineno} failed self_hash verification")
        records.append(record)
        prior = record.self_hash
    return records


def _key_path(key_path: str | Path | None) -> Path:
    if key_path is not None:
        return Path(key_path)
    return Path(os.environ.get("SUBJECTPURGE_AUDIT_KEY", "audit_key.pem"))


class AuditSigner:
    """m3: ed25519 detached signer + 等保2.0 jinja2 report."""

    def __init__(
        self,
        residue_map_path: str = "residue_map.json",
        lineage_path: str = "lineage.jsonl",
        operator: str = "operator",
        key_path: str | Path | None = None,
        law_ref: str = DEFAULT_LAW_REF,
    ) -> None:
        self.residue_map_path = residue_map_path
        self.lineage_path = lineage_path
        self.operator = operator
        self.key_path = _key_path(key_path)
        self.law_ref = law_ref

    def _private_key(self):  # type: ignore[no-untyped-def]
        deps = _audit_deps()
        private_cls = deps["Ed25519PrivateKey"]
        serialization = deps["serialization"]
        if self.key_path.exists():
            try:
                return serialization.load_pem_private_key(self.key_path.read_bytes(), password=None)
            except Exception as exc:
                raise ValueError(f"cannot load audit key at {str(self.key_path)!r}: {exc}") from exc
        private_key = private_cls.generate()
        pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        self.key_path.write_bytes(pem)
        try:
            self.key_path.chmod(0o600)
        except OSError:
            pass
        return private_key

    def public_key_b64(self) -> str:
        deps = _audit_deps()
        serialization = deps["serialization"]
        key = self._private_key()
        raw = key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return base64.b64encode(raw).decode("ascii")

    def sign(self, subject_id: str) -> AuditProof:
        deps = _audit_deps()
        _ = deps  # fail early with a named error if the audit extra is missing
        map_path = Path(self.residue_map_path)
        if not map_path.exists():
            raise FileNotFoundError(f"no residue map at {str(map_path)!r} — run scan first")
        residue_map = ResidueMap.model_validate_json(map_path.read_text(encoding="utf-8"))
        if residue_map.subject_id != subject_id:
            raise ValueError(
                f"residue map subject {residue_map.subject_id!r} does not match "
                f"requested subject {subject_id!r}"
            )
        records = _load_records(Path(self.lineage_path))
        subject_records = [record for record in records if record.subject_id == subject_id]
        if not subject_records:
            raise ValueError(
                f"no purge lineage record for subject {subject_id!r} in "
                f"{str(self.lineage_path)!r} — run purge first"
            )
        purge_record_hash = subject_records[-1].self_hash
        proof = AuditProof(
            purge_record_hash=purge_record_hash,
            subject_id=subject_id,
            law_ref=self.law_ref,
            signed_at=utcnow(),
            signature="",
            runtime_env_hash=runtime_env_hash(),
        )
        key = self._private_key()
        signature_bytes = key.sign(purge_record_hash.encode("utf-8"))
        proof.signature = base64.b64encode(signature_bytes).decode("ascii")
        return proof


def _records_for_subject(lineage_path: str | Path, subject_id: str) -> list[PurgeRecord]:
    return [
        record for record in _load_records(Path(lineage_path)) if record.subject_id == subject_id
    ]


def render_report(
    proof: AuditProof,
    records: list[PurgeRecord],
    *,
    template: str = _REPORT_TEMPLATE,
) -> str:
    """Render the 等保2.0-style CN-primary report with jinja2."""
    deps = _audit_deps()
    plantilla = deps["jinja2"].Template(template)
    hits = []
    before_counts: dict[str, int] = {}
    after_counts: dict[str, int] = {}
    for record in records:
        hits.extend(record.hits)
        for store_id, count in record.before_counts.items():
            before_counts[store_id] = before_counts.get(store_id, 0) + count
        for store_id, count in record.after_counts.items():
            after_counts[store_id] = after_counts.get(store_id, 0) + count
    return plantilla.render(
        proof=proof,
        hits=hits,
        before_counts=before_counts,
        after_counts=after_counts,
    )


def audit(
    subject_id: str,
    residue: str = "residue_map.json",
    lineage: str = "lineage.jsonl",
    out: str = "audit_proof.json",
    *,
    key_path: str | Path | None = None,
    law_ref: str = DEFAULT_LAW_REF,
    report_out: str | Path | None = None,
) -> AuditProof:
    """``subjectpurge audit`` entrypoint: sign, write proof + .sig + report."""
    signer = AuditSigner(
        residue_map_path=residue,
        lineage_path=lineage,
        key_path=key_path,
        law_ref=law_ref,
    )
    proof = signer.sign(subject_id)
    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(proof.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    sig_path = Path(str(out_path) + ".sig")
    sig_payload = {
        "algorithm": "ed25519",
        "public_key": signer.public_key_b64(),
        "signature": proof.signature,
    }
    sig_path.write_text(
        json.dumps(sig_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    records = _records_for_subject(lineage, subject_id)
    report_path = (
        Path(report_out)
        if report_out is not None
        else out_path.with_name(out_path.stem + "_report.md")
    )
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(render_report(proof, records), encoding="utf-8")
    return proof


def verify(proof_path: str = "audit_proof.json") -> bool:
    """Verify an audit proof offline against its companion ``.sig`` file."""
    deps = _audit_deps()
    path = Path(proof_path)
    if not path.exists():
        raise FileNotFoundError(f"no audit proof at {str(path)!r}")
    try:
        proof = AuditProof.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"audit proof {str(path)!r} is invalid: {exc}") from exc
    sig_path = Path(str(path) + ".sig")
    if not sig_path.exists():
        raise FileNotFoundError(
            f"no detached signature file at {str(sig_path)!r} for {str(path)!r}"
        )
    try:
        sig_payload = json.loads(sig_path.read_text(encoding="utf-8"))
        public_raw = base64.b64decode(sig_payload["public_key"])
        signature = base64.b64decode(sig_payload["signature"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"detached signature file {str(sig_path)!r} is invalid: {exc}") from exc
    if proof.signature != sig_payload.get("signature"):
        return False
    try:
        public_key = deps["Ed25519PublicKey"].from_public_bytes(public_raw)
        public_key.verify(signature, proof.purge_record_hash.encode("utf-8"))
    except deps["InvalidSignature"]:
        return False
    except ValueError:
        return False
    return True
