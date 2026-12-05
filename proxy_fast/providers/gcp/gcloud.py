"""Invoke the Google Cloud CLI with the active local identity."""
from __future__ import annotations

import json
import shutil
import subprocess

from ...errors import ProxyError


class GcloudError(ProxyError):
    def __init__(self, command, detail):
        self.not_found = "was not found" in detail.lower()
        super().__init__(f"gcloud {' '.join(command[:3])}: {detail or 'command failed'}")


class Gcloud:
    def __init__(self, project):
        self.project = project
        self.executable = shutil.which("gcloud")
        if not self.executable:
            raise ProxyError("Google Cloud CLI (gcloud) was not found. Install it and run gcloud auth login.")

    def run(self, *command, timeout, as_json=False, cwd=None):
        args = [self.executable, *command, f"--project={self.project}", "--quiet"]
        if as_json:
            args.append("--format=json")
        try:
            result = subprocess.run(
                args, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout, cwd=cwd,
            )
        except subprocess.TimeoutExpired as exc:
            raise GcloudError(command, "request timed out; use status before retrying") from exc
        if result.returncode:
            detail = result.stderr.decode("utf-8", errors="replace").strip()[:900]
            raise GcloudError(command, detail)
        return json.loads(result.stdout) if as_json else result.stdout

    def describe(self, collection, name, *flags, timeout):
        try:
            return self.run("compute", collection, "describe", name, *flags, as_json=True, timeout=timeout)
        except GcloudError as exc:
            if not exc.not_found:
                raise
            return None
