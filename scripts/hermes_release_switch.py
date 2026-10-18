"""Create independent Hermes snapshots and switch the active release safely.

The installed wrapper is deliberately stable.  It executes the release behind
an atomically replaced ``current`` symlink, so a failed canary can restore the
previous release without editing the wrapper in place.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _atomic_write(path: Path, content: str, *, mode: Optional[int] = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temp.write_text(content, encoding="utf-8")
        if mode is not None:
            temp.chmod(mode)
        else:
            try:
                temp.chmod(path.stat().st_mode & 0o777)
            except FileNotFoundError:
                pass
        with temp.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _atomic_symlink(target: Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    temp = link.with_name(f".{link.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temp.symlink_to(target.resolve(), target_is_directory=True)
        os.replace(temp, link)
    finally:
        temp.unlink(missing_ok=True)


def _current_target(current: Path) -> Optional[Path]:
    if not current.exists() and not current.is_symlink():
        return None
    if not current.is_symlink():
        raise RuntimeError(f"Refusing to replace non-symlink current pointer: {current}")
    return current.resolve(strict=False)


def _append_history(path: Path, event: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def _wrapper_text(current: Path) -> str:
    return "#!/bin/sh\nset -eu\nexec %s/.hermes/bin/hermes \"$@\"\n" % current.resolve()


def _backup_wrapper(wrapper: Path, backup_dir: Path) -> Optional[Path]:
    if not wrapper.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / f"{wrapper.name}-pre-switch-{datetime.now().strftime('%Y%m%dT%H%M%S')}-{os.getpid()}"
    shutil.copy2(wrapper, backup)
    return backup


def _ensure_wrapper(wrapper: Path, current: Path, backup_dir: Path) -> tuple[bool, Optional[bytes], Optional[Path]]:
    expected = _wrapper_text(current)
    if wrapper.exists() and wrapper.read_text(encoding="utf-8") == expected:
        return False, None, None
    previous = wrapper.read_bytes() if wrapper.exists() else None
    backup = _backup_wrapper(wrapper, backup_dir)
    _atomic_write(wrapper, expected, mode=0o755)
    return True, previous, backup


def _restore_wrapper(wrapper: Path, previous: Optional[bytes]) -> None:
    if previous is None:
        wrapper.unlink(missing_ok=True)
        return
    wrapper.parent.mkdir(parents=True, exist_ok=True)
    temp = wrapper.with_name(f".{wrapper.name}.{os.getpid()}.{uuid.uuid4().hex}.rollback")
    try:
        temp.write_bytes(previous)
        temp.chmod(0o755)
        os.replace(temp, wrapper)
    finally:
        temp.unlink(missing_ok=True)


def _verify(wrapper: Path) -> tuple[bool, str]:
    try:
        result = subprocess.run(
            [str(wrapper), "--version"],
            capture_output=True,
            text=True,
            timeout=45,
            env=os.environ.copy(),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    output = (result.stdout or result.stderr or "").strip()
    return result.returncode == 0, output


def _switch(*, release: Path, current: Path, wrapper: Path, history: Path, action: str = "switch") -> int:
    release = release.resolve()
    entrypoint = release / ".hermes" / "bin" / "hermes"
    if not release.is_dir() or not entrypoint.is_file() or not os.access(entrypoint, os.X_OK):
        print(f"invalid release entrypoint: {entrypoint}", file=sys.stderr)
        return 2

    old_target = _current_target(current)
    previous_wrapper = wrapper.read_bytes() if wrapper.exists() else None
    wrapper_changed = False
    backup: Optional[Path] = None
    try:
        _atomic_symlink(release, current)
        wrapper_changed, previous_wrapper, backup = _ensure_wrapper(
            wrapper, current, history.parent / "wrapper-backups"
        )
        verified, output = _verify(wrapper)
        if not verified:
            if old_target is None:
                current.unlink(missing_ok=True)
            else:
                _atomic_symlink(old_target, current)
            if wrapper_changed:
                _restore_wrapper(wrapper, previous_wrapper)
            _append_history(history, {
                "at": _now(), "action": action, "old": str(old_target) if old_target else None,
                "new": str(release), "result": "rolled_back", "verification": output,
            })
            print(f"verification failed; rolled back: {output}", file=sys.stderr)
            return 1
        _append_history(history, {
            "at": _now(), "action": action, "old": str(old_target) if old_target else None,
            "new": str(release), "result": "success", "verification": output,
            "wrapper_backup": str(backup) if backup else None,
        })
        print(f"active release: {release}")
        print(output)
        return 0
    except Exception as exc:
        try:
            if old_target is None:
                current.unlink(missing_ok=True)
            else:
                _atomic_symlink(old_target, current)
            if wrapper_changed:
                _restore_wrapper(wrapper, previous_wrapper)
        except Exception as rollback_exc:
            print(f"rollback failed: {rollback_exc}", file=sys.stderr)
        print(f"switch failed: {exc}", file=sys.stderr)
        return 2


def _rollback(*, current: Path, wrapper: Path, history: Path) -> int:
    current_target = _current_target(current)
    if current_target is None:
        print("no active release to roll back", file=sys.stderr)
        return 2
    if not history.exists():
        print("no switch history", file=sys.stderr)
        return 2
    events = []
    for line in history.read_text(encoding="utf-8").splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("result") == "success" and event.get("new") == str(current_target):
            old = event.get("old")
            if old and Path(old).is_dir():
                events.append(Path(old))
    if not events:
        print("no previous valid release in switch history", file=sys.stderr)
        return 2
    return _switch(
        release=events[-1], current=current, wrapper=wrapper,
        history=history, action="rollback",
    )


def _git_commit(source: Path) -> Optional[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(source), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True, timeout=15,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _snapshot(source: Path, destination: Path, version: str, *, exclude_venv: bool = False) -> int:
    source = source.resolve()
    destination = destination.resolve()
    if not source.is_dir():
        print(f"source is not a directory: {source}", file=sys.stderr)
        return 2
    if destination.exists():
        print(f"destination already exists: {destination}", file=sys.stderr)
        return 2
    destination.parent.mkdir(parents=True, exist_ok=True)

    rsync = shutil.which("rsync")
    excludes = ["--exclude=.git"] + (["--exclude=.venv"] if exclude_venv else [])
    if rsync:
        subprocess.run([rsync, "-a", *excludes, f"{source}/", f"{destination}/"], check=True)
    else:
        shutil.copytree(source, destination, symlinks=True,
                        ignore=shutil.ignore_patterns(".git", ".venv") if exclude_venv else shutil.ignore_patterns(".git"))

    old_root = str(source)
    new_root = str(destination)
    for rel in (".hermes/bin/hermes", ".hermes/bin/hermes-acp", ".venv/bin/hermes", ".venv/bin/hermes-acp"):
        path = destination / rel
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if old_root in text:
                _atomic_write(path, text.replace(old_root, new_root), mode=path.stat().st_mode & 0o777)

    # A checkout launcher delegates to PM's external store and therefore needs
    # install-state metadata that a copied tree does not own.  A snapshot that
    # carries its dependency environment can use its local editable launcher
    # directly; rewrite the editable paths first, then pin the public launcher
    # to that local venv.
    local_venv_launcher = destination / ".venv" / "bin" / "hermes"
    if local_venv_launcher.is_file():
        rewrite_roots = [destination / ".venv" / "bin"]
        site_packages = destination / ".venv" / "lib"
        if site_packages.is_dir():
            rewrite_roots.append(site_packages)
        for root in rewrite_roots:
            for path in root.rglob("*"):
                if not path.is_file():
                    continue
                if root.name != "bin" and not (
                    path.name.startswith("__editable__")
                    or path.name == "direct_url.json"
                    or path.suffix in {".pth", ".py"}
                ):
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                if old_root in text:
                    _atomic_write(path, text.replace(old_root, new_root), mode=path.stat().st_mode & 0o777)
        for name in ("hermes", "hermes-acp"):
            local = destination / ".venv" / "bin" / name
            public = destination / ".hermes" / "bin" / name
            if local.is_file() and public.parent.is_dir():
                _atomic_write(
                    public,
                    f"#!/bin/sh\nexec {destination / '.venv' / 'bin' / name} \"$@\"\n",
                    mode=0o755,
                )

    # A copied tree has no .git checkout.  Give it a build identity so the
    # runtime reports the intended release instead of ``unknown`` and treats
    # the directory as externally managed.  The source's stamp writer remains
    # the authority for the schema and required fields.
    stamp_tool = source / "scripts" / "write_install_stamp.py"
    stamp_python = source / ".venv" / "bin" / "python"
    stamp_written = False
    match = re.search(r"(\d+\.\d+\.\d+)", version)
    if stamp_tool.is_file() and stamp_python.is_file() and match:
        stamp_env = os.environ.copy()
        stamp_env.update({"HERMES_DESKTOP_VARIANT": "runtime", "HERMES_PAYLOAD_TAG": f"v{match.group(1)}"})
        display_version = version.removeprefix("v")
        subprocess.run([
            str(stamp_python), str(stamp_tool), "--output", str(destination / "install-stamp.json"),
            "--commit", _git_commit(source) or ("0" * 40),
            "--base-version", match.group(1), "--display-version", display_version,
            "--source", "local", "--distribution", "apt-termux", "--update-mechanism", "external",
        ], check=True, cwd=str(source), env=stamp_env)
        stamp_written = True

    manifest = {
        "schema_version": 1,
        "created_at": _now(),
        "version": version,
        "source": str(source),
        "source_commit": _git_commit(source),
        "independent_snapshot": True,
        "excluded": [".git"] + ([".venv"] if exclude_venv else []),
        "shared_runtime": os.environ.get("HERMES_SHARED_RUNTIME") or "local-venv",
        "launcher_mode": "local-venv" if local_venv_launcher.is_file() else "pm-checkout",
        "install_stamp": stamp_written,
        "entrypoint": str(destination / ".hermes/bin/hermes"),
    }
    _atomic_write(destination / "release-manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(destination)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("--source", required=True, type=Path)
    snapshot.add_argument("--destination", required=True, type=Path)
    snapshot.add_argument("--version", required=True)
    snapshot.add_argument("--exclude-venv", action="store_true",
                          help="omit the dependency environment (runtime may then fail)")
    switch = sub.add_parser("switch")
    switch.add_argument("--release", required=True, type=Path)
    switch.add_argument("--current", required=True, type=Path)
    switch.add_argument("--wrapper", required=True, type=Path)
    switch.add_argument("--history", required=True, type=Path)
    rollback = sub.add_parser("rollback")
    rollback.add_argument("--current", required=True, type=Path)
    rollback.add_argument("--wrapper", required=True, type=Path)
    rollback.add_argument("--history", required=True, type=Path)
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "snapshot":
        return _snapshot(args.source, args.destination, args.version, exclude_venv=args.exclude_venv)
    if args.command == "switch":
        return _switch(
            release=args.release, current=args.current, wrapper=args.wrapper, history=args.history,
        )
    if args.command == "rollback":
        return _rollback(current=args.current, wrapper=args.wrapper, history=args.history)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
