"""Trace-text adapter — locates a subject's PII in compressed trace logs.

Agent runtimes write compressed session traces (appended text logs, JSONL turn
logs, etc.) to a glob of files. This adapter scans every matched file for the
subject id, emitting hits with byte-offset locators (``<file>:offset=<n>``) and
``trace_ref`` residue kind. Matching is deterministic literal substring; the
optional LLM fuzzy pass for ambiguous trace references is off by default.
"""

from __future__ import annotations

import fnmatch
import os
import re
import tempfile

from subjectpurge.adapters.base import Adapter
from subjectpurge.models import AdapterKind, ResidueHit, sha256_hex

# bytes of context captured around each match for the evidence hash
_EVIDENCE_CONTEXT = 48

# First glob metacharacter — everything before it is a literal path.
_GLOB_MAGIC = re.compile(r"[*?\[]")


def _static_root(pattern: str) -> str | None:
    """Deepest literal path before the first glob metacharacter.

    Used to tell a misregistered path (root missing -> fail loud) from a
    legitimately empty store (root exists, no matching files -> 0 hits).
    """
    match = _GLOB_MAGIC.search(pattern)
    if match is None:
        return pattern  # exact path — it must exist
    return os.path.dirname(pattern[: match.start()]) or None


def _match_transitions(states: set[tuple[str, ...]], name: str) -> set[tuple[str, ...]]:
    """Advance glob pattern states over one directory entry name."""
    next_states: set[tuple[str, ...]] = set()
    for remaining in states:
        if not remaining:
            continue
        first = remaining[0]
        if first == "**":
            # ``**`` may consume this entry (kept for directory descent, or
            # completes a match when it is the last pattern segment) or match
            # zero segments and let the rest of the pattern see this same name.
            next_states.add(remaining)
            if len(remaining) == 1:
                next_states.add(())
            else:
                next_states |= _match_transitions({remaining[1:]}, name)
        elif fnmatch.fnmatchcase(name, first):
            next_states.add(remaining[1:])
    return next_states


def _iter_glob_files(pattern: str, root: str, store_id: str):  # type: ignore[no-untyped-def]
    """Yield regular files matching ``pattern`` under ``root``.

    Directory listing errors are propagated (wrapped with the store id and
    offending path) instead of swallowed like ``glob.glob`` does — an
    unreadable directory must never read as a clean store.
    """
    rel = pattern[len(root) :].lstrip(os.sep)
    initial_state = {tuple(part for part in rel.split(os.sep) if part)}

    def scan_dir(dir_path: str, states: set[tuple[str, ...]]):  # type: ignore[no-untyped-def]
        try:
            with os.scandir(dir_path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            raise OSError(
                f"trace store {store_id!r}: cannot list directory {dir_path!r}: {exc}"
            ) from exc
        for entry in entries:
            next_states = _match_transitions(states, entry.name)
            if not next_states:
                continue
            if entry.is_file():
                if any(not state for state in next_states):
                    yield entry.path
            elif entry.is_dir(follow_symlinks=False):
                rec_states = {state for state in next_states if state}
                if rec_states:
                    yield from scan_dir(entry.path, rec_states)

    yield from scan_dir(root, initial_state)


class TraceTextAdapter(Adapter):
    """Reverse-locate a subject's PII residue across a glob of trace text files."""

    kind = "trace_text"
    required_fields = ("glob",)

    def __init__(self, store_id: str, glob: str, **_: object) -> None:
        super().__init__(store_id)
        self.glob = glob

    def locate(self, subject_id: str) -> list[ResidueHit]:
        hits: list[ResidueHit] = []
        needle = subject_id.encode("utf-8")
        if not needle:
            return hits
        # Normalise to an absolute pattern so the static-root check, matching
        # and the emitted locator do not depend on the caller's cwd or ``~``.
        pattern = os.path.normpath(os.path.abspath(os.path.expanduser(self.glob)))
        if _GLOB_MAGIC.search(pattern) is None:
            if not os.path.exists(pattern):
                raise FileNotFoundError(
                    f"trace store {self.store_id!r}: no path at {pattern!r} (glob {self.glob!r})"
                )
            candidates = [pattern] if os.path.isfile(pattern) else []
        else:
            root = _static_root(pattern)
            if root is not None:
                if not os.path.exists(root):
                    # Fail loudly on a typo'd path: an empty match would otherwise read
                    # as a false-clean 0-hit store (same rule as the sqlite/chroma
                    # adapters). A root that exists with no files stays a clean store.
                    raise FileNotFoundError(
                        f"trace store {self.store_id!r}: no path at {root!r} (glob {self.glob!r})"
                    )
                if not os.path.isdir(root):
                    # A regular file or other non-directory cannot hold matches;
                    # reporting a clean 0-hit store would hide the misregistration.
                    raise FileNotFoundError(
                        f"trace store {self.store_id!r}: trace root {root!r} is not "
                        f"a directory (glob {self.glob!r})"
                    )
                candidates = list(_iter_glob_files(pattern, root, self.store_id))
            else:
                candidates = []
        for file_path in candidates:
            try:
                with open(file_path, "rb") as fh:
                    raw = fh.read()
            except OSError as exc:
                # A matched file we cannot read is evidence we failed to
                # examine — it must never be silently skipped.
                raise OSError(
                    f"trace store {self.store_id!r}: cannot read {file_path!r}: {exc}"
                ) from exc
            # Persist an absolute, symlink-resolved file path so the locator
            # identifies the same scanned file from any later cwd.
            resolved_path = os.path.abspath(os.path.realpath(file_path))
            # search the raw bytes so the reported offset is a true byte offset
            # into the file (decoding with errors="replace" then re-encoding
            # would skew offsets on non-UTF-8 content)
            search_from = 0
            while True:
                idx = raw.find(needle, search_from)
                if idx == -1:
                    break
                ctx_start = max(0, idx - _EVIDENCE_CONTEXT)
                ctx_end = min(len(raw), idx + len(needle) + _EVIDENCE_CONTEXT)
                evidence = raw[ctx_start:ctx_end]
                hits.append(
                    ResidueHit(
                        store_id=self.store_id,
                        adapter=AdapterKind.trace_text,
                        locator=f"{resolved_path}:offset={idx}",
                        residue_kind="trace_ref",
                        confidence=1.0,
                        evidence_hash=sha256_hex(evidence),
                    )
                )
                search_from = idx + len(needle)
        return hits

    def purge(self, hit: ResidueHit, subject_id: str | None = None) -> bool:
        """Remove the subject's bytes at the locator offset; False if gone."""
        if not subject_id:
            raise ValueError(
                f"trace store {self.store_id!r}: purging a trace hit needs the subject id"
            )
        file_part, marker, offset_text = hit.locator.rpartition(":offset=")
        if not marker or not file_part:
            raise ValueError(f"trace store {self.store_id!r}: malformed locator {hit.locator!r}")
        try:
            offset = int(offset_text)
        except ValueError as exc:
            raise ValueError(
                f"trace store {self.store_id!r}: malformed offset in {hit.locator!r}"
            ) from exc
        if not os.path.isfile(file_part):
            raise FileNotFoundError(
                f"trace store {self.store_id!r}: no trace file at {file_part!r}"
            )
        needle = subject_id.encode("utf-8")
        try:
            with open(file_part, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            raise OSError(
                f"trace store {self.store_id!r}: cannot read {file_part!r}: {exc}"
            ) from exc
        if offset < 0 or raw[offset : offset + len(needle)] != needle:
            # already purged (or the locator no longer matches the bytes)
            return False
        new_raw = raw[:offset] + raw[offset + len(needle) :]
        directory = os.path.dirname(os.path.abspath(file_part))
        fd, tmp_name = tempfile.mkstemp(dir=directory, prefix=".trace-purge-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(new_raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, file_part)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return True
