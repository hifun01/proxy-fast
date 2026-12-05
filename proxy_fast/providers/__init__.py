"""Register cloud providers and define the interface used by the CLI."""
from __future__ import annotations

from argparse import ArgumentParser, Namespace
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Callable, Protocol

from ..state import Store
from .alibaba import AlibabaProvider
from .gcp import GcpProvider


class Node(Protocol):
    store: Store

    def on(self) -> dict: ...
    def status(self) -> dict: ...
    def off(self) -> dict: ...


class Provider(Protocol):
    config_fields: dict[str, tuple[str, type]]
    defaults: dict
    env_overrides: dict[str, str]
    recovery_hint: str

    def add_arguments(self, parser: ArgumentParser, action: str) -> None: ...
    def open(self, args: Namespace, bootstrap: Path,
             log: Callable[[str], None]) -> AbstractContextManager[Node]: ...


DEFAULT_PROVIDER = "alibaba"
PROVIDERS: dict[str, Provider] = {
    "alibaba": AlibabaProvider(),
    "gcp": GcpProvider(),
}
