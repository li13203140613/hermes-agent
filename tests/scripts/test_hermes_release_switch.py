from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

from scripts.hermes_release_switch import main


def _fake_release(root: Path, label: str, *, code: int = 0) -> Path:
    release = root / label
    launcher = release / ".hermes" / "bin" / "hermes"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(f"#!/bin/sh\necho {label}\nexit {code}\n", encoding="utf-8")
    launcher.chmod(0o755)
    return release


def test_switch_is_atomic_and_failed_verification_keeps_previous_release(tmp_path, capsys):
    release_root = tmp_path / "releases"
    first = _fake_release(release_root, "first")
    broken = _fake_release(release_root, "broken", code=7)
    current = tmp_path / "current"
    wrapper = tmp_path / "bin" / "hermes"
    history = tmp_path / "switches.jsonl"

    assert main([
        "switch", "--release", str(first), "--current", str(current),
        "--wrapper", str(wrapper), "--history", str(history),
    ]) == 0
    assert current.resolve() == first.resolve()
    assert subprocess.run([str(wrapper)], capture_output=True, text=True).stdout.strip() == "first"

    assert main([
        "switch", "--release", str(broken), "--current", str(current),
        "--wrapper", str(wrapper), "--history", str(history),
    ]) == 1
    assert current.resolve() == first.resolve()
    assert subprocess.run([str(wrapper)], capture_output=True, text=True).stdout.strip() == "first"
    events = [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()]
    assert events[-1]["result"] == "rolled_back"
    assert "verification failed" in capsys.readouterr().err.lower()


def test_rollback_restores_last_successful_pointer(tmp_path):
    release_root = tmp_path / "releases"
    first = _fake_release(release_root, "first")
    second = _fake_release(release_root, "second")
    current = tmp_path / "current"
    wrapper = tmp_path / "bin" / "hermes"
    history = tmp_path / "switches.jsonl"

    for release in (first, second):
        assert main([
            "switch", "--release", str(release), "--current", str(current),
            "--wrapper", str(wrapper), "--history", str(history),
        ]) == 0
    assert current.resolve() == second.resolve()

    assert main([
        "rollback", "--current", str(current), "--wrapper", str(wrapper),
        "--history", str(history),
    ]) == 0
    assert current.resolve() == first.resolve()
    assert subprocess.run([str(wrapper)], capture_output=True, text=True).stdout.strip() == "first"


def test_snapshot_is_physical_and_repairs_launcher_root(tmp_path):
    source = tmp_path / "source"
    destination = tmp_path / "snapshot"
    launcher = source / ".hermes" / "bin" / "hermes"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(
        f"#!/bin/sh\n# root={source}\nexec /bin/echo {source}\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)
    (source / ".git").write_text("gitdir: shared\n", encoding="utf-8")
    (source / "payload.txt").write_text("before\n", encoding="utf-8")

    assert main([
        "snapshot", "--source", str(source), "--destination", str(destination),
        "--version", "test-release",
    ]) == 0
    assert not (destination / ".git").exists()
    assert str(source) not in (destination / ".hermes" / "bin" / "hermes").read_text(encoding="utf-8")
    assert (destination / ".hermes" / "bin" / "hermes").stat().st_mode & stat.S_IXUSR

    (source / "payload.txt").write_text("after\n", encoding="utf-8")
    assert (destination / "payload.txt").read_text(encoding="utf-8") == "before\n"
    manifest = json.loads((destination / "release-manifest.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "test-release"
    assert manifest["independent_snapshot"] is True
