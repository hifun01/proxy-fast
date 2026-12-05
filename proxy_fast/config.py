"""Load the user-editable INI configuration without third-party dependencies."""
from __future__ import annotations

import configparser
import os
from pathlib import Path

from .errors import ProxyError
from .providers import DEFAULT_PROVIDER, PROVIDERS


# INI names -> CLI/Settings names and accepted value types.
FIELDS = {
    "cloud": {
        "provider": ("provider", str),
        "timeout_seconds": ("timeout", int),
        "state_dir": ("state_dir", Path),
    },
    **{name: provider.config_fields for name, provider in PROVIDERS.items()},
}
COMMON_OPTIONS = {"timeout", "state_dir"}
PROVIDER_OPTIONS = {
    name: {attribute for attribute, _ in provider.config_fields.values()}
    for name, provider in PROVIDERS.items()
}

# Accept the original section layout. Explicit options in the current section take precedence.
LEGACY_OPTIONS = {
    "cloud": {"region": ("alibaba", "region"), "profile": ("alibaba", "profile")},
    "instance": {
        key: ("alibaba", key)
        for key in ("price_limit", "protection_hours", "zone", "instance_type", "image_id")
    },
    "disk": {"size_gib": ("alibaba", "disk_size_gib"), "category": ("alibaba", "disk_category")},
    "network": {"bandwidth_mbps": ("alibaba", "bandwidth_mbps")},
    "controller": {
        "timeout_seconds": ("cloud", "timeout_seconds"),
        "state_dir": ("cloud", "state_dir"),
    },
}


def load_config(path=None, *, env=None, cwd=None, repository=None):
    env = os.environ if env is None else env
    cwd = Path.cwd() if cwd is None else Path(cwd)
    explicit = path if path is not None else env.get("PROXY_FAST_CONFIG")
    if explicit is not None:
        selected = Path(explicit).expanduser()
        if not selected.is_absolute(): selected = cwd / selected
        if not selected.is_file():
            raise ProxyError(f"Configuration file not found: {selected}")
    else:
        repository = Path(repository) if repository else Path(__file__).resolve().parent.parent
        candidates = [cwd / "proxy-fast.ini"]
        # Editable/source installs can find the repository's config from any working directory.
        if (repository / "pyproject.toml").is_file():
            candidates.append(repository / "proxy-fast.ini")
        selected = next((p for p in candidates if p.is_file()), None)
    if selected is None:
        return {}, None
    selected = selected.resolve()
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=("#", ";"))
    try:
        parser.read_string(selected.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, configparser.Error) as exc:
        raise ProxyError(f"Cannot read INI configuration: {selected} ({type(exc).__name__}).") from exc
    if parser.defaults():
        raise ProxyError("Configuration [DEFAULT] is unsupported; use the named sections in proxy-fast.ini.")
    values = {}
    for section in parser.sections():
        if section not in FIELDS and section not in LEGACY_OPTIONS:
            raise ProxyError(f"Unknown configuration section [{section}] in {selected}.")
        fields = FIELDS.get(section, {})
        aliases = LEGACY_OPTIONS.get(section, {})
        for key, text in parser.items(section):
            field = fields.get(key)
            if field is None:
                target = aliases.get(key)
                if target is None:
                    raise ProxyError(f"Unknown configuration option [{section}] {key} in {selected}.")
                if parser.has_option(*target):
                    continue
                target_section, target_key = target
                field = FIELDS[target_section][target_key]
            name, convert = field
            text = text.strip()
            if not text:  # Empty optional values use automatic selection/defaults.
                continue
            try:
                value = convert(text)
            except ValueError as exc:
                raise ProxyError(f"Configuration [{section}] {key} must be an integer.") from exc
            if name == "state_dir":
                value = value.expanduser()
                if not value.is_absolute(): value = selected.parent / value
                value = value.resolve()
            values[name] = value
    return values, selected


def apply_config(arguments):
    """Priority: explicit CLI > legacy environment overrides > INI > built-in defaults."""
    values, path = load_config(getattr(arguments, "config", None))
    name = arguments.provider or values.get("provider", DEFAULT_PROVIDER)
    if name not in PROVIDERS:
        raise ProxyError(f"Unknown provider {name!r}. Choose from {', '.join(PROVIDERS)}.")
    arguments.provider = name
    provider = PROVIDERS[name]
    options = PROVIDER_OPTIONS[name]
    for other_name, other_options in PROVIDER_OPTIONS.items():
        if other_name == name:
            continue
        for key in sorted(other_options - options):
            if getattr(arguments, key, None) is not None:
                raise ProxyError(f"Option --{key.replace('_', '-')} belongs to the {other_name} provider.")
    for key, variable in provider.env_overrides.items():
        if os.environ.get(variable):
            values[key] = os.environ[variable]
    for key, value in values.items():
        if key in options | COMMON_OPTIONS and getattr(arguments, key, None) is None:
            setattr(arguments, key, value)
    if arguments.timeout is None:
        arguments.timeout = 600
    if not 30 <= arguments.timeout <= 3600:
        raise ProxyError("Wait limit must be between 30 and 3600 seconds.")
    if arguments.action == "on":
        for key, default in provider.defaults.items():
            if getattr(arguments, key, None) is None:
                setattr(arguments, key, default)
    return path
