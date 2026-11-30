"""Tests for scripts/check-calibration-lock.py (FR-014 slice 3).

Runs the script as a subprocess (its real CI invocation shape). All
fixtures are built in tmp_path; no LLM, no network, stdlib-only script.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from datetime import datetime, timedelta, timezone

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "check-calibration-lock.py"

PROMPT_TEXT = "You are an AI quality gate.\nEvaluate the SAD.\n"
SPEC_TEXT = "# SAD spec\nRules live here.\n"


def _sha(text: str) -> str:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _run(kit_root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(kit_root)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


@pytest.fixture()
def kit(tmp_path: Path) -> Path:
    validators = tmp_path / "docs" / "validators"
    validators.mkdir(parents=True)
    (validators / "sad-validator.md").write_text(
        PROMPT_TEXT, encoding="utf-8", newline="\n"
    )
    specs = tmp_path / "docs" / "specs"
    specs.mkdir(parents=True)
    (specs / "sad-spec.md").write_text(SPEC_TEXT, encoding="utf-8", newline="\n")
    return tmp_path


def _stamp(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_lock(
    kit_root: Path,
    prompt_sha: str,
    validator: str = "sad-validator",
    expires_in: timedelta = timedelta(days=7),
) -> None:
    now = datetime.now(timezone.utc)
    lock = {
        "lock_version": "1.1",
        "validators": {
            validator: {
                "prompt_sha256": prompt_sha,
                "model": "claude-sonnet-4-20250514",
                "gate_agreement": 0.95,
                "false_pass_count": 0,
                "calibrated_at": _stamp(now),
                "expires_at": _stamp(now + expires_in),
                "inputs": {"docs/specs/sad-spec.md": _sha(SPEC_TEXT)},
                "report_ref": "tests/gold/sad/reports/sad-validator-2026-08-15.json",
            }
        },
    }
    (kit_root / "calibration.lock").write_text(
        json.dumps(lock, indent=2), encoding="utf-8", newline="\n"
    )


class TestNoLock:
    def test_missing_lock_is_adoption_gated_ok(self, kit: Path) -> None:
        result = _run(kit)
        assert result.returncode == 0
        assert "not yet adopted" in result.stdout


class TestFreshLock:
    def test_matching_sha_is_fresh(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT))
        result = _run(kit)
        assert result.returncode == 0
        assert "OK: sad-validator" in result.stdout

    def test_crlf_working_copy_still_fresh(self, kit: Path) -> None:
        # autocrlf checkout: prompt on disk is CRLF, pin was computed on LF.
        prompt = kit / "docs" / "validators" / "sad-validator.md"
        prompt.write_bytes(PROMPT_TEXT.replace("\n", "\r\n").encode("utf-8"))
        _write_lock(kit, _sha(PROMPT_TEXT))
        result = _run(kit)
        assert result.returncode == 0, result.stdout

    def test_suffixless_lock_entry_resolves(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT), validator="sad")
        result = _run(kit)
        assert result.returncode == 0
        assert "OK: sad" in result.stdout


class TestStaleLock:
    def test_edited_prompt_is_stale(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT))
        prompt = kit / "docs" / "validators" / "sad-validator.md"
        prompt.write_text(PROMPT_TEXT + "New rule.\n", encoding="utf-8", newline="\n")
        result = _run(kit)
        assert result.returncode == 1
        assert "STALE: sad-validator" in result.stdout
        assert "recalibration required" in result.stdout

    def test_missing_prompt_file_is_stale(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT), validator="tdd-validator")
        result = _run(kit)
        assert result.returncode == 1
        assert "no prompt file" in result.stdout

    def test_entry_without_sha_is_stale(self, kit: Path) -> None:
        lock = {"lock_version": "1.0", "validators": {"sad-validator": {"model": "m"}}}
        (kit / "calibration.lock").write_text(
            json.dumps(lock), encoding="utf-8", newline="\n"
        )
        result = _run(kit)
        assert result.returncode == 1
        assert "no prompt_sha256" in result.stdout


class TestInputs:
    """FR-025: every listed input is re-hashed; any change fails CI."""

    def test_edited_input_is_stale(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT))
        (kit / "docs/specs/sad-spec.md").write_text("edited\n", encoding="utf-8")
        result = _run(kit)
        assert result.returncode == 1
        assert "input changed: docs/specs/sad-spec.md" in result.stdout

    def test_deleted_input_is_stale(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT))
        (kit / "docs/specs/sad-spec.md").unlink()
        result = _run(kit)
        assert result.returncode == 1
        assert "input changed: docs/specs/sad-spec.md" in result.stdout

    def test_crlf_input_checkout_still_fresh(self, kit: Path) -> None:
        (kit / "docs/specs/sad-spec.md").write_bytes(
            SPEC_TEXT.replace("\n", "\r\n").encode("utf-8")
        )
        _write_lock(kit, _sha(PROMPT_TEXT))
        assert _run(kit).returncode == 0

    def test_v1_0_entry_without_inputs_or_expiry_is_stale(self, kit: Path) -> None:
        lock = {
            "lock_version": "1.0",
            "validators": {
                "sad-validator": {"prompt_sha256": _sha(PROMPT_TEXT), "model": "m"}
            },
        }
        (kit / "calibration.lock").write_text(json.dumps(lock), encoding="utf-8")
        result = _run(kit)
        assert result.returncode == 1
        assert "outdated" in result.stdout


class TestExpiry:
    """FR-025, Todd 2026-11-29: kit-ci warns on age alone and stays green."""

    def test_expired_lock_warns_and_passes(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT), expires_in=timedelta(days=-1))
        result = _run(kit)
        assert result.returncode == 0
        assert "WARN: sad-validator" in result.stdout
        assert "expired" in result.stdout

    def test_expired_and_edited_input_still_fails(self, kit: Path) -> None:
        _write_lock(kit, _sha(PROMPT_TEXT), expires_in=timedelta(days=-1))
        (kit / "docs/specs/sad-spec.md").write_text("edited\n", encoding="utf-8")
        assert _run(kit).returncode == 1


class TestMalformedLock:
    def test_invalid_json_fails(self, kit: Path) -> None:
        (kit / "calibration.lock").write_text("{not json", encoding="utf-8", newline="\n")
        result = _run(kit)
        assert result.returncode == 1
        assert "malformed" in result.stdout

    def test_validators_not_a_map_fails(self, kit: Path) -> None:
        (kit / "calibration.lock").write_text(
            json.dumps({"lock_version": "1.0", "validators": []}),
            encoding="utf-8",
            newline="\n",
        )
        result = _run(kit)
        assert result.returncode == 1
        assert "malformed" in result.stdout
