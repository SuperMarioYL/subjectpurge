[简体中文](./README.md) · [Website](https://subjectpurge.lei6393.com) · [GitHub](https://github.com/SuperMarioYL/subjectpurge)

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/hero-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/hero-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/hero-dark.svg">
  <img src="./assets/presentation/hero-light.svg" width="960" alt="Hero diagram">
</picture>

# subjectpurge

**Locate, purge and sign a deletion proof for a subject identifier across your configured stores.**

SubjectPurge scans registered stores for an explicit subject identifier and collects matching locations into a residue map. After confirmation it deletes each hit, appends a hash-chained lineage ledger, and issues an ed25519-signed 等保2.0 audit proof that verifies offline.

## Why use it

A contact identifier can appear in a note row and a trace line. One store registry lets an operator locate those references together, confirm a deletion workflow, and keep an offline-checkable deletion record.

- **One store registry** — Configured adapters share locate and purge interfaces.
- **Traceable locations** — Each hit carries a store locator and evidence hash.
- **Chained lineage** — Each purge appends a record with prior_hash/self_hash and before/after counts per store.
- **Offline audit proof** — ed25519 detached signature, 等保2.0 report and offline verify.

## Architecture

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/architecture-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/architecture-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/architecture-dark.svg">
  <img src="./assets/presentation/architecture-light.svg" width="960" alt="Architecture diagram">
</picture>

StoreConfig constructs a supported adapter for each entry. Scanner calls locate, collects ResidueHit objects and closes adapters; Purger calls purge per hit and appends lineage.jsonl; AuditSigner signs the latest purge record and renders the 等保2.0 report.

| Component | Responsibility |
| --- | --- |
| `Store registry` | subjectpurge/config.py |
| `Adapters` | SQLite / trace / optional Chroma (locate + purge) |
| `Subject scanner` | subjectpurge/scanner.py |
| `Purger` | subjectpurge/purger.py — per-hit delete + chained lineage |
| `Audit signer` | subjectpurge/audit.py — ed25519 sign + 等保2.0 report + verify |

## Install and quickstart

Build with the version declared in the repository manifest. Run the example from the repository root.

```bash
git clone https://github.com/SuperMarioYL/subjectpurge.git
cd subjectpurge
uv venv .venv
uv pip install --python .venv/bin/python -e ".[audit,chroma]"
source .venv/bin/activate
```

The `audit` extra provides ed25519 signing and the 等保2.0 report; the `chroma` extra is used by the seeded Chroma store. Install `.[audit]` only if you work with SQLite and trace stores.

Create temporary SQLite and trace inputs containing demo@example.com, scan two hits, purge with confirmation and re-scan to 0, then sign and verify the audit proof offline.

```bash
.venv/bin/python examples/presentation-demo.py
```

Run the full three-store seeded fixture (SQLite 3 residues, Chroma 2, trace 2 — 7 hits total):

```bash
python examples/seed_demo.py /tmp/subjectpurge-demo
subjectpurge scan --subject 13800138000 --config /tmp/subjectpurge-demo/stores.yaml --out /tmp/subjectpurge-demo/residue_map.json
subjectpurge purge --subject 13800138000 --config /tmp/subjectpurge-demo/stores.yaml --confirm --residue /tmp/subjectpurge-demo/residue_map.json --out /tmp/subjectpurge-demo/lineage.jsonl
SUBJECTPURGE_AUDIT_KEY=/tmp/subjectpurge-demo/audit_key.pem subjectpurge audit --subject 13800138000 --residue /tmp/subjectpurge-demo/residue_map.json --lineage /tmp/subjectpurge-demo/lineage.jsonl --out /tmp/subjectpurge-demo/audit_proof.json
subjectpurge verify /tmp/subjectpurge-demo/audit_proof.json
```

## Recorded demo

The text example below comes from `examples/presentation-demo.py` (temporary SQLite + trace); the terminal recording comes from the three-store seeded fixture in `examples/seed_demo.py` (7 hits).

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/process-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/process-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/process-dark.svg">
  <img src="./assets/presentation/process-light.svg" width="960" alt="Process diagram">
</picture>

The scan locates two hits, purge removes them and re-scan reports 0 while the non-matching row remains; the audit proof verifies offline.

```text
{
  "subject": "demo@example.com",
  "hits": [
    {
      "store": "notes",
      "adapter": "sqlite",
      "kind": "embedded"
    },
    {
      "store": "traces",
      "adapter": "trace_text",
      "kind": "trace_ref"
    }
  ]
}
database rows after scan: 2
residue hits after purge: 0
database rows after purge: 1
audit verified: True
```

The complete command and output are recorded in [docs/demo-results.json](./docs/demo-results.json). Inputs and reproduction code are included in the repository.

![Terminal recording of the seeded three-store fixture: 7 hits located, purged with confirmation, then audited and verified offline](./assets/demo.gif)

## Usage

The CLI exposes the following operations. Commands after the example use your own paths or identifiers.

```bash
subjectpurge scan --subject demo@example.com --config stores.yaml --out residue_map.json
subjectpurge purge --subject demo@example.com --config stores.yaml --confirm --residue residue_map.json --out lineage.jsonl
subjectpurge audit --subject demo@example.com --residue residue_map.json --lineage lineage.jsonl --out audit_proof.json
subjectpurge verify audit_proof.json
```

## Configuration

stores.yaml lists id, kind, path or glob and adapter settings. SQLite uses table and text_columns (resolved case-insensitively against the actual schema columns); Chroma uses collection and requires the optional `chroma` extra; trace_text uses a glob (relative globs anchor to the directory containing stores.yaml). graph is declared in the schema but no built-in adapter is registered. operator and law_ref are metadata, not compliance validation.

Configuration and store reads fail loud so a broken registry never reads as a clean 0-hit scan:

- Unknown keys, duplicate store ids or missing required fields (`path` for SQLite/Chroma, `glob` for trace_text) raise during load.
- A missing SQLite database file, Chroma directory or trace literal path raises without creating stray files; an existing directory without a persisted `chroma.sqlite3` also raises.
- A trace root must be a directory; unreadable directories or matched files raise. Trace locators use the absolute realpath.
- An unreadable SQLite table or a configured `text_columns` list matching no schema column raises. `residue_map.json` is written via a temp file, fsync and atomic replace so a failed write preserves the prior map.

## Integrations and responsibilities

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="./assets/presentation/integrations-mobile-dark.svg">
  <source media="(max-width: 600px)" srcset="./assets/presentation/integrations-mobile-light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="./assets/presentation/integrations-dark.svg">
  <img src="./assets/presentation/integrations-light.svg" width="960" alt="Integrations diagram">
</picture>

The following routes are implemented in the source. Choose the input that matches your task and keep the resulting artifact with your project.

| Route | Implemented role |
| --- | --- |
| SQLite | Configured columns: locate + row purge |
| Trace text | Configured glob: locate + subject-byte purge |
| Chroma optional extra | Stored document locate + id purge |
| Residue JSON / lineage / audit | Reviewable map, hash-chained ledger, signed proof |

## Limits and next steps

- `purge` deletes matched SQLite rows, Chroma vector records and subject bytes in trace files using the locators from the scan map; deletion is not reversible (auto-rollback is out of scope). It refuses to run without `--confirm`. Re-scan before purging if the underlying stores changed after the scan.
- `verify` checks the detached signature offline using the ed25519 public key supplied in the companion `.sig` file. The signature covers `purge_record_hash`; proof metadata fields such as `subject_id`, `law_ref` and `signed_at` are outside the signed bytes. Compare the key fingerprint out of band when you need an independent trust anchor.
- Exact identifier matching can miss paraphrases or transformed identifiers. A scan cannot establish that every personal-data residue has been found.
- A misspelled Chroma collection name still returns 0 hits because an absent collection is indistinguishable from an empty one — check the collection name in stores.yaml.
- The demo only uses temporary SQLite and text files with a reserved example email. No live store is accessed.

`audit` requires the optional `audit` extra (`cryptography` + `jinja2`). Rewriting trace files and deleting database rows are destructive; direct tampering with the underlying files is outside the tool's protection.

## License and contributions

See [LICENSE](./LICENSE). Copyright (c) 2026 SuperMarioYL. When reporting an issue, include a minimal input, the command, and the observed output.
