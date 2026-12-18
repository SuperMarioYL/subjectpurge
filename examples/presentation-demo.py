import json
import sqlite3
import tempfile
from pathlib import Path

import yaml

from subjectpurge.audit import audit, verify
from subjectpurge.purger import purge
from subjectpurge.scanner import scan

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    db = root / "memory.db"
    trace = root / "trace.log"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE memories (content TEXT)")
        conn.executemany(
            "INSERT INTO memories VALUES (?)",
            [("Contact demo@example.com",), ("Unrelated note",)],
        )
    trace.write_text("Read contact demo@example.com\nUnrelated event\n")
    config_path = root / "stores.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "operator": "demo",
                "law_ref": "PIPL-47",
                "stores": [
                    {
                        "id": "notes",
                        "kind": "sqlite",
                        "path": str(db),
                        "table": "memories",
                        "text_columns": ["content"],
                    },
                    {"id": "traces", "kind": "trace_text", "glob": str(trace)},
                ],
            }
        )
    )
    residue_path = root / "residue_map.json"
    lineage_path = root / "lineage.jsonl"
    proof_path = root / "audit_proof.json"

    residue = scan("demo@example.com", config_path, residue_path)
    print(
        json.dumps(
            {
                "subject": residue.subject_id,
                "hits": [
                    {"store": h.store_id, "adapter": h.adapter, "kind": h.residue_kind}
                    for h in residue.hits
                ],
            },
            indent=2,
        )
    )
    with sqlite3.connect(db) as conn:
        count = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        print("database rows after scan:", count)

    purge(
        "demo@example.com",
        config_path,
        confirm=True,
        residue_path=str(residue_path),
        out=str(lineage_path),
    )
    recheck = scan("demo@example.com", config_path, residue_path)
    print("residue hits after purge:", recheck.total)
    with sqlite3.connect(db) as conn:
        count = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        print("database rows after purge:", count)

    audit(
        "demo@example.com",
        residue=str(residue_path),
        lineage=str(lineage_path),
        out=str(proof_path),
        key_path=root / "audit_key.pem",
    )
    print("audit verified:", verify(str(proof_path)))
