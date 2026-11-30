#!/usr/bin/env python3
"""Deterministic calibration.lock staleness check (FR-014 slice 3).

Kit-CI's half of judge-calibration governance: compare each validator's
live prompt file against the sha pinned in the kit's ``calibration.lock``.
String hashing only -- this path never builds an adapter and never calls
an LLM (constraint ``hash_compare_only`` in
``aieos-schema/schema/calibration-lock.yaml``). The expensive gold-set
run happens only via ``harness calibrate`` on its three triggers (model
change, prompt change, schedule).

Scope note: kit CI can check the PROMPT half of staleness only. The
MODEL half lives in harness config, which a kit checkout does not have;
the harness (``--check-only``) and the dark-factory conductor
(slice 4 precondition) check both halves.

FR-025 (lock v1.1): each entry also lists ``inputs`` (kit-relative path
-> sha256 of every file the verdict depends on) and an ``expires_at``.
A missing or changed input fails, like a changed prompt. Expiry alone
only WARNS here (Todd, 2026-11-29): an aging lock must not turn unrelated
PRs red. The harness ``--check-only`` and the conductor still treat an
expired lock as stale, so unattended walks refuse. A v1.0 entry without
inputs or expiry fails as outdated.

Adoption-gated by design: a kit without a ``calibration.lock`` exits 0
with a note. Calibration coverage arrives per-validator; absence is not
failure at the kit-CI layer (the conductor is stricter for unattended
walks, per ratified decision 6).

Hashing MUST match the harness (``src/calibration.py``): decode utf-8,
normalize CRLF/CR to LF, sha256. Python text-mode reads already apply
universal newlines, but we normalize explicitly so the result is
byte-for-byte identical regardless of how the file was checked out
(autocrlf working copies -- the G-19 lesson).

Usage:
    python3 check-calibration-lock.py <kit-root>

Exit codes:
    0 -- no lock present (adoption-gated no-op), or every entry fresh
         apart from expiry warnings
    1 -- stale entry (prompt or input changed, outdated entry), missing
         prompt file, or malformed lock
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


def _prompt_sha256(path: Path) -> str:
    text = path.read_bytes().decode("utf-8")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _changed_input(kit_root: Path, inputs: dict) -> str | None:
    """First listed input that is missing or hashes differently, else None."""
    for rel, pinned in sorted(inputs.items()):
        path = kit_root / rel
        if not path.is_file() or _prompt_sha256(path) != str(pinned).strip().lower():
            return rel
    return None


def _expired(expires_at: str) -> bool:
    expiry = datetime.strptime(expires_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expiry


def _resolve_prompt_file(kit_root: Path, validator: str) -> Path | None:
    """Locate the validator prompt file for a lock entry.

    Convention: ``docs/validators/<validator>.md``. A lock entry may name
    the validator with or without the ``-validator`` suffix; try both
    spellings (the harness CLI does the same -- unify in a later slice).
    """
    candidates = [
        kit_root / "docs" / "validators" / f"{validator}.md",
    ]
    if not validator.endswith("-validator"):
        candidates.append(kit_root / "docs" / "validators" / f"{validator}-validator.md")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: check-calibration-lock.py <kit-root>", file=sys.stderr)
        return 1
    kit_root = Path(argv[1])
    lock_path = kit_root / "calibration.lock"

    if not lock_path.is_file():
        print("calibration.lock not present -- calibration not yet adopted for this kit (OK)")
        return 0

    try:
        lock = json.loads(lock_path.read_bytes().decode("utf-8"))
        validators = lock["validators"]
        if not isinstance(validators, dict):
            raise TypeError("validators is not a map")
    except Exception as exc:  # malformed lock is a hard failure, not a skip
        print(f"STALE: calibration.lock is malformed ({exc})")
        return 1

    failures = 0
    warnings = 0
    for validator, entry in sorted(validators.items()):
        pinned = str(entry.get("prompt_sha256", "")).strip().lower()
        if not pinned:
            print(f"STALE: {validator} -- lock entry has no prompt_sha256")
            failures += 1
            continue
        prompt_file = _resolve_prompt_file(kit_root, validator)
        if prompt_file is None:
            print(f"STALE: {validator} -- no prompt file under docs/validators/")
            failures += 1
            continue
        live = _prompt_sha256(prompt_file)
        if live != pinned:
            print(
                f"STALE: {validator} -- prompt changed since calibration "
                f"(pinned {pinned[:12]}..., live {live[:12]}...); "
                f"recalibration required (harness calibrate)"
            )
            failures += 1
            continue
        inputs = entry.get("inputs")
        expires_at = entry.get("expires_at")
        if not isinstance(inputs, dict) or not inputs or not isinstance(expires_at, str):
            print(
                f"STALE: {validator} -- outdated lock entry (no inputs or "
                f"expires_at; lock v1.0); recalibration required (harness calibrate)"
            )
            failures += 1
            continue
        changed = _changed_input(kit_root, inputs)
        if changed is not None:
            print(
                f"STALE: {validator} -- input changed: {changed}; "
                f"recalibration required (harness calibrate)"
            )
            failures += 1
            continue
        try:
            expired = _expired(expires_at)
        except ValueError:
            print(f"STALE: {validator} -- unreadable expires_at {expires_at!r}")
            failures += 1
            continue
        if expired:
            warnings += 1
            print(
                f"WARN: {validator} -- calibration expired at {expires_at}; "
                f"unattended walks refuse until recalibrated (harness calibrate)"
            )
        else:
            print(f"OK: {validator} (prompt {live[:12]}..., expires {expires_at})")

    if failures:
        print(f"{failures} stale calibration entr{'y' if failures == 1 else 'ies'}")
        return 1
    noun = "entry" if len(validators) == 1 else "entries"
    if warnings:
        print(f"all {len(validators)} calibration {noun} match their inputs; {warnings} expired (warning only)")
    else:
        print(f"all {len(validators)} calibration {noun} fresh")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
