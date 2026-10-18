from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TAG = "v0.21.7-memory-candidates-r1"


def test_formal_metadata_is_present_and_consistent():
    stamp = json.loads((ROOT / "install-stamp.json").read_text(encoding="utf-8"))
    manifest = json.loads((ROOT / "release-manifest.json").read_text(encoding="utf-8"))

    assert stamp["baseVersion"] == "0.21.7"
    assert stamp["displayVersion"] == "0.21.7-memory-candidates-r1"
    assert stamp["updateMechanism"] == "external"
    assert stamp["payload"] == "runtime"
    assert stamp["tag"] == TAG
    assert len(stamp["commit"]) == 40
    assert manifest["tag"] == TAG
    assert manifest["version"] == TAG
    assert manifest["source_commit"] == stamp["commit"]
    assert manifest["entrypoint"] == ".hermes/bin/hermes"
    assert manifest["switch_command"] == "python scripts/hermes_release_switch.py"


def test_portable_launcher_reports_formal_version():
    launcher = ROOT / ".hermes" / "bin" / "hermes"
    assert launcher.is_file() and os.access(launcher, os.X_OK)
    with tempfile.TemporaryDirectory(prefix="hermes-formal-artifact-") as home:
        result = subprocess.run(
            [str(launcher), "--version"],
            cwd=ROOT,
            env={**os.environ, "HERMES_HOME": home},
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
    assert result.returncode == 0, result.stderr
    assert "v0.21.7-memory-candidates-r1" in result.stdout


def test_release_switch_command_is_tracked():
    switch = ROOT / "scripts" / "hermes_release_switch.py"
    stamp_writer = ROOT / "scripts" / "write_install_stamp.py"
    assert switch.is_file()
    assert stamp_writer.is_file()
