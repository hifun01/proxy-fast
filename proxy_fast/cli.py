"""proxy-fast on/off/status."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

from . import __version__
from .config import apply_config
from .errors import ProxyError
from .providers import PROVIDERS


def parser():
    result = argparse.ArgumentParser(description="Start, inspect, or turn off a managed proxy node.")
    result.add_argument("--version", action="version", version=__version__)
    result.add_argument("--config", type=Path, help="INI configuration file (default: proxy-fast.ini)")
    result.add_argument("--provider", choices=PROVIDERS, help="Cloud provider (default: alibaba)")
    actions = result.add_subparsers(dest="action", required=True)
    for action in ("on", "off", "status"):
        sub = actions.add_parser(action)
        sub.add_argument("--config", type=Path, default=argparse.SUPPRESS, help="INI configuration file")
        sub.add_argument("--provider", choices=PROVIDERS, default=argparse.SUPPRESS, help="Cloud provider")
        sub.add_argument("--state-dir", type=Path, help="Local state root (default: per-user application state)")
        sub.add_argument("--json", action="store_true", help="Machine-readable JSON output")
        sub.add_argument("--timeout", type=int, default=None, help="Wait limit in seconds (30..3600; default 600)")
        for provider in PROVIDERS.values():
            provider.add_arguments(sub, action)
    return result


def emit(result, as_json=False):
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result["status"] == "ready":
        endpoint = result.get("profiles") or result["subscriptions"]
        print("Mihomo:   " + endpoint["mihomo"])
        print("sing-box: " + endpoint["sing_box"])
        if result.get("vless"):
            print("VLESS:    " + result["vless"])
    else:
        print("Status: " + result["status"])
        if result.get("instance_id"):
            print("Instance: " + result["instance_id"])
        if result.get("public_ip"):
            print("Public IPv4: " + result["public_ip"])
        if result.get("last_error"):
            print("Last error: " + result["last_error"])


def main(argv=None, *, bootstrap=None):
    arguments = parser().parse_args(argv)
    started = time.monotonic()
    def log(message):
        print(f"[{time.monotonic()-started:.0f}s] {message}", file=sys.stderr, flush=True)
    store = None
    try:
        config_path = apply_config(arguments)
        if config_path:
            log(f"Configuration: {config_path}")
        provider = PROVIDERS[arguments.provider]
        path = Path(bootstrap) if bootstrap else Path(__file__).with_name("bootstrap.sh")
        with provider.open(arguments, path, log) as node:
            store = node.store
            try:
                result = getattr(node, arguments.action)()
            except (ProxyError, KeyboardInterrupt) as exc:
                # Keep all resource IDs and pending create requests so off/retry remains possible.
                store.data["last_error"] = "Interrupted" if isinstance(exc, KeyboardInterrupt) else str(exc)
                store.save()
                raise
            emit(result, arguments.json)
            log(f"{arguments.provider} {arguments.action}: {result['status']}; state={store.file}")
            return 0
    except ProxyError as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        if store:
            print(f"Recovery state: {store.file}; {provider.recovery_hint}.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Resource state is retained; run status or off.", file=sys.stderr)
        return 130
    except (OSError, ValueError, KeyError) as exc:
        print(f"ERROR: local configuration or API response could not be processed ({type(exc).__name__}).", file=sys.stderr)
        if store:
            print(f"Keep {store.file}; run status/off before deleting local state.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
