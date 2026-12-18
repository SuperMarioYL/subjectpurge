"""``subjectpurge`` CLI — typer app with scan / purge / audit / verify subcommands.

``scan`` locates every PII residue of a subject across the registered stores and
writes ``residue_map.json``. ``purge`` deletes each hit and appends the
hash-chained ``lineage.jsonl`` ledger. ``audit`` signs the latest purge record
into ``audit_proof.json`` + ``.sig`` + a 等保2.0 report, and ``verify`` checks the
proof offline.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import typer
import yaml

from subjectpurge import __version__
from subjectpurge import audit as audit_mod
from subjectpurge import purger as purger_mod
from subjectpurge.scanner import scan as scan_fn

app = typer.Typer(
    name="subjectpurge",
    help="清痕 — per-subject deletion-lineage mapper across agent-memory stores.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode="rich",
)


def _print_summary(subject_id: str, out: str) -> None:
    payload = json.loads(Path(out).read_text(encoding="utf-8"))
    hits = payload.get("hits", [])
    by_store: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for hit in hits:
        by_store[hit["store_id"]] = by_store.get(hit["store_id"], 0) + 1
        by_kind[hit["residue_kind"]] = by_kind.get(hit["residue_kind"], 0) + 1
    typer.echo(f"scan complete: subject={subject_id}")
    typer.echo(f"  total residue hits: {len(hits)}")
    for sid, count in sorted(by_store.items()):
        typer.echo(f"  {sid}: {count} hit(s)")
    for kind, count in sorted(by_kind.items()):
        typer.echo(f"  residue_kind={kind}: {count}")
    typer.echo(f"  residue map -> {out}")


@app.command()
def scan(
    subject: str = typer.Option(
        ..., "--subject", "-s", help="subject id (phone / id-card / email)"
    ),
    config: str = typer.Option("stores.yaml", "--config", "-c", help="path to stores.yaml"),
    out: str = typer.Option("residue_map.json", "--out", "-o", help="output residue map path"),
) -> None:
    """Locate every PII residue of <subject> across the registered stores."""
    try:
        residue = scan_fn(subject, config, out)
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        # operator-facing surface: one named error line, exit 1 — a raw
        # traceback buries the named cause (store id / field / path) a
        # 合规/SRE operator needs, and is not automation-parseable
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(
        f"scanned subject={residue.subject_id} with residue in "
        f"{len(residue.by_store())} store(s), operator={residue.operator}"
    )
    _print_summary(subject, out)


def _fail(exc: Exception) -> None:
    # operator-facing surface: one named error line, exit 1 — a raw traceback
    # buries the named cause (store id / field / path) a 合规/SRE operator
    # needs, and is not automation-parseable.
    typer.echo(f"error: {exc}", err=True)
    raise typer.Exit(code=1) from exc


@app.command()
def purge(
    subject: str = typer.Option(..., "--subject", "-s", help="subject id to purge"),
    config: str = typer.Option("stores.yaml", "--config", "-c"),
    confirm: bool = typer.Option(False, "--confirm", help="confirm the destructive delete"),
    residue_path: str = typer.Option(
        "residue_map.json", "--residue", help="residue map produced by scan"
    ),
    out: str = typer.Option("lineage.jsonl", "--out", "-o", help="lineage ledger path"),
) -> None:
    """Delete every located residue of <subject> and append hash-chained lineage."""
    try:
        result = purger_mod.purge(
            subject, config, confirm=confirm, residue_path=residue_path, out=out
        )
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        _fail(exc)
    typer.echo(f"purge complete: subject={subject}")
    for store_id, before in sorted(result.before_counts.items()):
        after = result.after_counts.get(store_id, 0)
        typer.echo(f"  {store_id}: {before} -> {after} hit(s)")
    typer.echo(f"  removed: {result.removed} hit(s)")
    if result.lineage_written:
        typer.echo(f"  lineage -> {out}")
    else:
        typer.echo("  nothing to purge (already clean); lineage unchanged")


@app.command()
def audit(
    subject: str = typer.Option(
        ..., "--subject", "-s", help="subject id to issue an audit proof for"
    ),
    residue: str = typer.Option("residue_map.json", "--residue", help="residue map from scan"),
    lineage: str = typer.Option("lineage.jsonl", "--lineage", help="lineage ledger from purge"),
    out: str = typer.Option("audit_proof.json", "--out", "-o", help="audit proof path"),
) -> None:
    """Issue an ed25519-signed 等保2.0 audit proof for <subject>."""
    try:
        proof = audit_mod.audit(subject, residue=residue, lineage=lineage, out=out)
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        _fail(exc)
    report_path = Path(out).with_name(Path(out).stem + "_report.md")
    typer.echo(f"audit complete: subject={proof.subject_id}")
    typer.echo(f"  law_ref: {proof.law_ref}")
    typer.echo(f"  purge_record_hash: {proof.purge_record_hash}")
    typer.echo(f"  proof -> {out} ({out}.sig)")
    typer.echo(f"  report -> {report_path}")


@app.command()
def verify(
    proof: str = typer.Argument("audit_proof.json", help="audit proof json path"),
) -> None:
    """Verify an audit proof offline (ed25519 signature + companion .sig)."""
    try:
        ok = audit_mod.verify(proof)
    except (OSError, ValueError, sqlite3.Error, yaml.YAMLError) as exc:
        _fail(exc)
    if not ok:
        typer.echo(f"error: audit proof verification failed: {proof}", err=True)
        raise typer.Exit(code=1)
    typer.echo(f"audit proof verified: {proof}")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"subjectpurge {__version__}")
        raise typer.Exit(code=0)


@app.callback()
def main(
    version: bool = typer.Option(
        None,
        "--version",
        "-V",
        help="show version and exit",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """清痕 — per-subject deletion-lineage mapper. 数据不出境."""
    return None


if __name__ == "__main__":  # pragma: no cover
    app()
