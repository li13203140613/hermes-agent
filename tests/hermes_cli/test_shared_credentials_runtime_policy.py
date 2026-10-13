"""Compatibility policy around the v0.21 global auth-store fallback."""

from __future__ import annotations

import json
from pathlib import Path


def _write_policy(root: Path, excluded: list[str] | None = None) -> None:
    (root / "config.yaml").write_text(
        "shared_credentials:\n"
        "  providers:\n"
        "    - openai-codex\n"
        "  exclude_profiles:\n"
        + ("".join(f"    - {name}\n" for name in (excluded or [])) or "    []\n"),
        encoding="utf-8",
    )


def _write_store(root: Path) -> None:
    (root / "auth.json").write_text(
        json.dumps({
            "version": 1,
            "providers": {
                "openai-codex": {"tokens": {"access_token": "codex-token"}},
                "anthropic": {"tokens": {"access_token": "anthropic-token"}},
            },
            "credential_pool": {
                "openai-codex": [{"id": "codex-row", "access_token": "codex-token"}],
                "anthropic": [{"id": "anthropic-row", "access_token": "anthropic-token"}],
            },
        }),
        encoding="utf-8",
    )


def _use_profile(monkeypatch, root: Path, name: str) -> Path:
    home = root / "profiles" / name
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERMES_HOME", str(home))
    import hermes_constants
    from hermes_cli import auth

    hermes_constants._default_hermes_root_memo = None  # type: ignore[attr-defined]
    auth._global_auth_store_cache = None
    return home


def test_explicit_policy_limits_global_fallback_to_codex(tmp_path, monkeypatch):
    root = tmp_path / "hermes"
    root.mkdir()
    _write_policy(root)
    _write_store(root)
    _use_profile(monkeypatch, root, "work")

    from hermes_cli import auth

    assert auth._global_auth_file_path("openai-codex") == root / "auth.json"
    assert auth._global_auth_file_path("anthropic") is None
    assert [row["id"] for row in auth.read_credential_pool("openai-codex")] == ["codex-row"]
    assert auth.read_credential_pool("anthropic") == []


def test_explicit_policy_excludes_flowtest_from_codex_fallback(tmp_path, monkeypatch):
    root = tmp_path / "hermes"
    root.mkdir()
    _write_policy(root, excluded=["flowtest202606182145"])
    _write_store(root)
    _use_profile(monkeypatch, root, "flowtest202606182145")

    from hermes_cli import auth

    assert auth._global_auth_file_path("openai-codex") is None
    assert auth.read_credential_pool("openai-codex") == []

