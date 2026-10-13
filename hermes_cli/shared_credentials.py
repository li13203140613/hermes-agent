"""Resolve whether a provider's credentials are profile-local or root-owned."""

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import FrozenSet, Literal, Tuple

from ruamel.yaml import YAML

from hermes_constants import get_default_hermes_root, get_hermes_home


logger = logging.getLogger(__name__)
_YAML = YAML(typ="safe")


CredentialScope = Literal["local", "global"]


_CODEX_PROVIDER_ALIASES = frozenset({"openai-codex", "codex", "openai_codex"})


class UntrustedProfileLayoutError(RuntimeError):
    """Raised before credentials can follow an untrusted profile path."""


def normalize_credential_provider(provider: str) -> str:
    """Normalize provider IDs used by credential storage and sharing."""
    normalized = provider.strip().lower()
    if normalized in _CODEX_PROVIDER_ALIASES:
        return "openai-codex"
    return normalized


def _normalize_shared_provider(provider: str) -> str:
    """Normalize provider IDs used by the shared credential policy."""
    return normalize_credential_provider(provider)


@dataclass(frozen=True)
class SharedCredentialResolution:
    provider: str
    profile: str
    scope: CredentialScope
    root: Path
    auth_file: Path
    configured: bool
    excluded: bool


def current_profile_name(home: Path, root: Path) -> str:
    """Return the normalized named profile, or ``default`` otherwise."""
    profile, _layout_verified = _resolve_profile_layout(home, root)
    return profile


def _raw_profile_identity(home: Path, root: Path) -> tuple[str, bool] | None:
    """Return a lexical profile name and whether its spelling is direct."""
    absolute_home = home.absolute()
    parts = absolute_home.parts
    try:
        canonical_root = root.resolve()
    except (OSError, RuntimeError):
        return None

    for index, component in enumerate(parts[:-1]):
        if component != "profiles":
            continue
        candidate_root = Path(*parts[:index])
        try:
            if candidate_root.resolve() != canonical_root:
                continue
        except (OSError, RuntimeError):
            continue
        profile = parts[index + 1].strip().lower()
        if profile:
            return profile, len(parts) == index + 2
    return None


def _resolve_profile_layout(home: Path, root: Path) -> tuple[str, bool]:
    """Return the profile name and whether its root-relative layout is trusted."""
    raw_identity = _raw_profile_identity(home, root)
    try:
        canonical_home = home.resolve()
        canonical_root = root.resolve()
    except (OSError, RuntimeError):
        return (raw_identity[0], False) if raw_identity else ("default", False)

    # A raw profile path is only trusted when it is a real directory inside
    # the canonical profiles layout.  In particular, a profile symlink can
    # point at the root (or elsewhere) and must never inherit root credentials.
    if raw_identity:
        raw_profile_name, direct_spelling = raw_identity
        if not direct_spelling:
            return raw_profile_name, False
        if home.is_symlink():
            return raw_profile_name, False
        if (
            canonical_home.name.strip().lower() == raw_profile_name
            and canonical_home.parent == canonical_root / "profiles"
        ):
            return raw_profile_name, True
        return raw_profile_name, False

    if canonical_home == canonical_root:
        return "default", True

    canonical_name = canonical_home.name.strip()
    if (
        canonical_name
        and canonical_home.parent == canonical_root / "profiles"
    ):
        return canonical_name.lower(), True

    return "default", False


def require_trusted_profile_layout(home: Path, root: Path) -> None:
    """Fail closed when a lexical profile path is not a real profile directory."""
    raw_identity = _raw_profile_identity(home, root)
    _profile, layout_verified = _resolve_profile_layout(home, root)
    if raw_identity and not layout_verified:
        raise UntrustedProfileLayoutError(
            "Untrusted profile layout; refusing credential access."
        )


def is_trusted_named_profile_layout(home: Path, root: Path) -> bool:
    """Return whether ``home`` is a trusted, explicitly named profile."""
    return _raw_profile_identity(home, root) is not None and _resolve_profile_layout(
        home, root
    )[1]


def has_named_profile_lexical_path(home: Path, root: Path) -> bool:
    """Return whether the raw path spells a root-owned named profile."""
    return _raw_profile_identity(home, root) is not None


def load_root_shared_credentials(root: Path) -> tuple[frozenset[str], frozenset[str]]:
    """Load normalized provider and profile names from the root policy."""
    try:
        config_text = (root / "config.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        logger.warning(
            "Shared credential policy is missing or unreadable; using local credentials."
        )
        return frozenset(), frozenset()

    try:
        raw = _YAML.load(config_text)
    except Exception:
        logger.warning(
            "Malformed shared credential policy; using local credentials."
        )
        return frozenset(), frozenset()

    if raw is None:
        raw = {}

    if not isinstance(raw, dict):
        logger.warning(
            "Malformed shared credential policy; using local credentials."
        )
        return frozenset(), frozenset()

    shared = raw.get("shared_credentials", {})
    if not isinstance(shared, dict):
        logger.warning(
            "Malformed shared credential policy; using local credentials."
        )
        return frozenset(), frozenset()

    provider_values = shared.get("providers", [])
    excluded_values = shared.get("exclude_profiles", [])
    valid_providers = isinstance(provider_values, list) and all(
        isinstance(value, str) and bool(value.strip()) for value in provider_values
    )
    valid_excluded = isinstance(excluded_values, list) and all(
        isinstance(value, str) and bool(value.strip()) for value in excluded_values
    )
    if not valid_providers or not valid_excluded:
        logger.warning(
            "Malformed shared credential policy; using local credentials."
        )
        return frozenset(), frozenset()

    normalized_providers = frozenset(
        _normalize_shared_provider(value) for value in provider_values
    )
    providers = frozenset(
        provider for provider in normalized_providers if provider == "openai-codex"
    )
    if providers != normalized_providers:
        logger.warning(
            "Unsupported shared credential provider policy; only OpenAI Codex may be shared globally."
        )
    excluded = frozenset(value.strip().lower() for value in excluded_values)
    return providers, excluded


def has_shared_credentials_policy(root: Path) -> bool:
    """Return whether the root config explicitly opts into shared credentials.

    Newer Hermes releases have a generic global auth fallback.  A root config
    with this section is the compatibility boundary for older installs: once
    present, only providers explicitly listed there may borrow root auth.
    Missing config keeps the upstream default for fresh installs.
    """
    try:
        raw = _YAML.load((root / "config.yaml").read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(raw, dict) and "shared_credentials" in raw


def resolve_shared_credential(provider: str) -> SharedCredentialResolution:
    """Resolve the credential owner and auth file for ``provider``."""
    normalized_provider = _normalize_shared_provider(provider)
    home = get_hermes_home()
    root = get_default_hermes_root()
    require_trusted_profile_layout(home, root)
    profile, layout_verified = _resolve_profile_layout(home, root)
    providers, excluded_profiles = load_root_shared_credentials(root)
    configured = normalized_provider in providers
    excluded = profile in excluded_profiles
    scope: CredentialScope = (
        "global" if layout_verified and configured and not excluded else "local"
    )
    auth_file = root / "auth.json" if scope == "global" else home / "auth.json"
    return SharedCredentialResolution(
        provider=normalized_provider,
        profile=profile,
        scope=scope,
        root=root,
        auth_file=auth_file,
        configured=configured,
        excluded=excluded,
    )


def is_globally_shared_provider(provider: str) -> bool:
    """Return whether ``provider`` currently resolves to root ownership."""
    return resolve_shared_credential(provider).scope == "global"


def is_globally_shared_codex_provider(provider: str) -> bool:
    """Return whether ``provider`` currently resolves to the root Codex account."""
    normalized = (
        _normalize_shared_provider(provider) if isinstance(provider, str) else ""
    )
    return normalized == "openai-codex" and is_globally_shared_provider(normalized)


def is_globally_shared_codex_primary(provider: str) -> bool:
    """Return whether a primary provider is the root-owned Codex account."""
    return is_globally_shared_codex_provider(provider)
