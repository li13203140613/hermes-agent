"""Tests for root-owned shared credential scope resolution."""

import logging
import os
from dataclasses import FrozenInstanceError
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest
from ruamel.yaml import YAML

_YAML = YAML(typ="safe")


def _safe_dump(value) -> str:
    stream = StringIO()
    _YAML.dump(value, stream)
    return stream.getvalue()


def _write_policy(root: Path, *, providers=None, exclude_profiles=None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.yaml").write_text(
        _safe_dump(
            {
                "shared_credentials": {
                    "providers": providers if providers is not None else [],
                    "exclude_profiles": (
                        exclude_profiles if exclude_profiles is not None else []
                    ),
                }
            }
        ),
        encoding="utf-8",
    )


def test_default_profile_resolves_configured_provider_to_root(tmp_path):
    root = tmp_path / "hermes"
    _write_policy(root, providers=["openai-codex"])

    try:
        from hermes_cli.shared_credentials import (
            is_globally_shared_provider,
            resolve_shared_credential,
        )
    except ImportError as exc:
        pytest.fail(f"shared credential resolver is missing: {exc}")

    with patch.dict(os.environ, {"HERMES_HOME": str(root)}):
        resolution = resolve_shared_credential(" OpenAI-Codex ")
        globally_shared = is_globally_shared_provider(" OPENAI-CODEX ")

    assert resolution.provider == "openai-codex"
    assert resolution.profile == "default"
    assert resolution.scope == "global"
    assert resolution.root == root
    assert resolution.auth_file == root / "auth.json"
    assert resolution.configured is True
    assert resolution.excluded is False
    assert globally_shared is True


@pytest.mark.parametrize(
    "configured_provider", ["openai-codex", "codex", "openai_codex"]
)
@pytest.mark.parametrize(
    "requested_provider", ["openai-codex", "codex", "openai_codex"]
)
def test_codex_aliases_resolve_as_the_same_shared_credential(
    tmp_path, configured_provider, requested_provider
):
    """Codex aliases share one canonical root-owned credential policy."""
    root = tmp_path / "hermes"
    _write_policy(root, providers=[configured_provider])

    from hermes_cli.shared_credentials import (
        is_globally_shared_codex_primary,
        resolve_shared_credential,
    )

    with patch.dict(os.environ, {"HERMES_HOME": str(root)}):
        resolution = resolve_shared_credential(requested_provider)
        globally_shared = is_globally_shared_codex_primary(requested_provider)

    assert resolution.provider == "openai-codex"
    assert resolution.scope == "global"
    assert resolution.configured is True
    assert globally_shared is True


def test_shared_credential_resolution_is_immutable(tmp_path):
    root = tmp_path / "hermes"
    _write_policy(root, providers=["openai-codex"])

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(root)}):
        resolution = resolve_shared_credential("openai-codex")

    with pytest.raises(FrozenInstanceError):
        resolution.scope = "local"


def test_named_profile_resolves_configured_provider_to_root(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / " WorkProfile "
    home.mkdir(parents=True)
    _write_policy(root, providers=[" OPENAI-CODEX "])

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.profile == "workprofile"
    assert resolution.scope == "global"
    assert resolution.auth_file == root / "auth.json"


def test_excluded_flowtest_profile_keeps_configured_provider_local(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / "flowtest202606182145"
    home.mkdir(parents=True)
    _write_policy(
        root,
        providers=["openai-codex"],
        exclude_profiles=[" FLOWTEST202606182145 "],
    )

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.scope == "local"
    assert resolution.auth_file == home / "auth.json"
    assert resolution.configured is True
    assert resolution.excluded is True


def test_symlinked_root_recognizes_real_excluded_profile_path(tmp_path):
    user_home = tmp_path / "user-home"
    user_home.mkdir()
    real_root = tmp_path / "real-hermes"
    real_root.mkdir()
    linked_root = user_home / ".hermes"
    linked_root.symlink_to(real_root, target_is_directory=True)
    profile = "flowtest202606182145"
    profile_home = real_root / "profiles" / profile
    profile_home.mkdir(parents=True)
    _write_policy(
        linked_root,
        providers=["openai-codex"],
        exclude_profiles=[profile],
    )

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(
        os.environ,
        {"HOME": str(user_home), "HERMES_HOME": str(profile_home)},
    ):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.profile == profile
    assert resolution.excluded is True
    assert resolution.scope == "local"
    assert resolution.auth_file == profile_home / "auth.json"


@pytest.mark.parametrize("profile_name", ["flowtest", "default"])
def test_profile_symlink_to_root_fails_closed_before_credential_resolution(
    tmp_path, profile_name
):
    root = tmp_path / "hermes"
    home = root / "profiles" / profile_name
    _write_policy(root, providers=["openai-codex"])
    home.parent.mkdir(parents=True, exist_ok=True)
    home.symlink_to(root, target_is_directory=True)

    from hermes_cli.shared_credentials import resolve_shared_credential

    with (
        patch.dict(os.environ, {"HERMES_HOME": str(home)}),
        pytest.raises(RuntimeError, match="Untrusted profile layout"),
    ):
        resolve_shared_credential("openai-codex")


def test_profile_symlink_outside_profiles_fails_closed_before_credential_resolution(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / "work"
    external_home = tmp_path / "external-profile"
    _write_policy(root, providers=["openai-codex"])
    external_home.mkdir()
    home.parent.mkdir(parents=True, exist_ok=True)
    home.symlink_to(external_home, target_is_directory=True)

    from hermes_cli.shared_credentials import resolve_shared_credential

    with (
        patch.dict(os.environ, {"HERMES_HOME": str(home)}),
        pytest.raises(RuntimeError, match="Untrusted profile layout"),
    ):
        resolve_shared_credential("openai-codex")


@pytest.mark.parametrize(
    "tail", ["../..", "../../profiles/evil"], ids=["escape-root", "escape-reenter"]
)
def test_dotdot_profile_path_fails_closed_before_credential_resolution(tmp_path, tail):
    root = tmp_path / "hermes"
    home = root / "profiles" / "evil" / tail
    _write_policy(root, providers=["openai-codex"])

    from hermes_cli.shared_credentials import resolve_shared_credential

    with (
        patch.dict(os.environ, {"HERMES_HOME": str(home)}),
        pytest.raises(RuntimeError, match="Untrusted profile layout"),
    ):
        resolve_shared_credential("openai-codex")


def test_root_symlink_remains_default_and_globally_shared(tmp_path):
    real_root = tmp_path / "real-hermes"
    linked_root = tmp_path / "hermes"
    _write_policy(real_root, providers=["openai-codex"])
    linked_root.symlink_to(real_root, target_is_directory=True)

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(linked_root)}):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.profile == "default"
    assert resolution.scope == "global"
    assert resolution.auth_file == linked_root / "auth.json"


def test_unlisted_future_profile_inherits_global_sharing(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / "future-profile"
    home.mkdir(parents=True)
    _write_policy(
        root,
        providers=["openai-codex"],
        exclude_profiles=["flowtest202606182145"],
    )

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.profile == "future-profile"
    assert resolution.scope == "global"
    assert resolution.auth_file == root / "auth.json"


def test_unconfigured_openrouter_remains_profile_local(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)
    _write_policy(root, providers=["openai-codex"])

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        resolution = resolve_shared_credential(" OpenRouter ")

    assert resolution.provider == "openrouter"
    assert resolution.scope == "local"
    assert resolution.auth_file == home / "auth.json"
    assert resolution.configured is False


def test_non_codex_provider_in_shared_policy_remains_profile_local(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)
    _write_policy(root, providers=["anthropic"])

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        resolution = resolve_shared_credential("anthropic")

    assert resolution.scope == "local"
    assert resolution.auth_file == home / "auth.json"
    assert resolution.configured is False


def test_named_profile_config_cannot_override_root_policy(tmp_path):
    root = tmp_path / "hermes"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)
    _write_policy(root, providers=["openai-codex"])
    (home / "config.yaml").write_text(
        _safe_dump(
            {
                "shared_credentials": {
                    "providers": [],
                    "exclude_profiles": ["work"],
                }
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli.shared_credentials import resolve_shared_credential

    with patch.dict(os.environ, {"HERMES_HOME": str(home)}):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.scope == "global"
    assert resolution.auth_file == root / "auth.json"


def test_missing_root_config_fails_closed_without_secret_logging(tmp_path, caplog):
    root = tmp_path / "hermes"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)

    from hermes_cli.shared_credentials import resolve_shared_credential

    with (
        patch.dict(os.environ, {"HERMES_HOME": str(home)}),
        caplog.at_level(logging.WARNING, logger="hermes_cli.shared_credentials"),
    ):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.scope == "local"
    assert resolution.auth_file == home / "auth.json"
    assert "credential" in caplog.text.lower()
    assert "openai-codex" not in caplog.text


def test_malformed_root_yaml_fails_closed_without_secret_logging(tmp_path, caplog):
    root = tmp_path / "hermes"
    home = root / "profiles" / "work"
    home.mkdir(parents=True)
    secret = "TOP_SECRET_MUST_NOT_BE_LOGGED"
    (root / "config.yaml").write_text(
        f"shared_credentials:\n  providers: [openai-codex\nsecret: {secret}\n",
        encoding="utf-8",
    )

    from hermes_cli.shared_credentials import resolve_shared_credential

    with (
        patch.dict(os.environ, {"HERMES_HOME": str(home)}),
        caplog.at_level(logging.WARNING, logger="hermes_cli.shared_credentials"),
    ):
        resolution = resolve_shared_credential("openai-codex")

    assert resolution.scope == "local"
    assert resolution.auth_file == home / "auth.json"
    assert "malformed" in caplog.text.lower()
    assert secret not in caplog.text
    assert "openai-codex" not in caplog.text


@pytest.mark.parametrize(
    "shared_policy",
    [
        [],
        {"providers": "openai-codex", "exclude_profiles": []},
        {"providers": ["openai-codex", "   "], "exclude_profiles": []},
        {"providers": ["openai-codex"], "exclude_profiles": [7]},
        {"providers": ["openai-codex"], "exclude_profiles": {}},
    ],
)
def test_malformed_policy_values_return_only_empty_sets(
    tmp_path, caplog, shared_policy
):
    root = tmp_path / "hermes"
    root.mkdir()
    secret = "TOP_SECRET_CONFIG_CONTENT"
    (root / "config.yaml").write_text(
        _safe_dump(
            {
                "shared_credentials": shared_policy,
                "unrelated_secret": secret,
            }
        ),
        encoding="utf-8",
    )

    from hermes_cli.shared_credentials import load_root_shared_credentials

    with caplog.at_level(logging.WARNING, logger="hermes_cli.shared_credentials"):
        result = load_root_shared_credentials(root)

    assert result == (frozenset(), frozenset())
    assert "malformed" in caplog.text.lower()
    assert secret not in caplog.text


@pytest.mark.parametrize("raw_config", [[], False, "not-a-mapping"])
def test_malformed_root_document_logs_warning(tmp_path, caplog, raw_config):
    root = tmp_path / "hermes"
    root.mkdir()
    (root / "config.yaml").write_text(
        _safe_dump(raw_config),
        encoding="utf-8",
    )

    from hermes_cli.shared_credentials import load_root_shared_credentials

    with caplog.at_level(logging.WARNING, logger="hermes_cli.shared_credentials"):
        result = load_root_shared_credentials(root)

    assert result == (frozenset(), frozenset())
    assert "malformed" in caplog.text.lower()
