"""Manage one owned Compute Engine VM and its local profiles."""
from __future__ import annotations

from dataclasses import dataclass
import io
import ipaddress
import json
from pathlib import Path
import re
import socket
import tarfile
import tempfile
import time
from urllib.parse import urlencode
from uuid import UUID

from ...errors import ProxyError
from ...state import write_private_json
from .gcloud import GcloudError


OWNER_LABEL = "proxy-fast-owner"
IAP_RANGE = "35.235.240.0/20"
STOPPING = {"PENDING_STOP", "STOPPING"}
STOPPED = {"TERMINATED", "SUSPENDING", "SUSPENDED"}
PROFILE_FILES = {"mihomo": "clmi.yaml", "sing_box": "sbox.json"}
PROFILE_COMMAND = (
    "sudo -n tar -cf - -C /run/proxy-fast ready.json "
    "-C /var/lib/proxy-fast/public clmi.yaml sbox.json"
)


@dataclass(frozen=True)
class GcpSettings:
    project: str
    zone: str = "europe-west3-a"
    name: str = "proxy-fast-europe"
    machine: str = "e2-small"
    network: str = "default"
    tier: str = "standard"
    disk_size: int = 10
    max_hours: int = 2
    timeout: int = 600

    def validate(self):
        if not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", self.project):
            raise ProxyError("Set [gcp] project in proxy-fast.ini or pass --gcp-project with a Google Cloud project ID.")
        if not re.fullmatch(r"[a-z]+(?:-[a-z0-9]+)+[0-9]-[a-z]", self.zone):
            raise ProxyError("Set [gcp] zone to a Google Cloud zone such as europe-west3-a.")
        for value, name in ((self.name, "instance_name"), (self.machine, "machine_type"), (self.network, "network")):
            if not re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?", value):
                raise ProxyError(f"Invalid [gcp] {name}: use a Compute Engine resource name.")
        if self.tier not in {"standard", "premium"}:
            raise ProxyError("[gcp] network_tier must be standard or premium.")
        if not 10 <= self.disk_size <= 2048:
            raise ProxyError("[gcp] disk_size_gib must be between 10 and 2048.")
        if not 1 <= self.max_hours <= 2880:
            raise ProxyError("[gcp] max_run_hours must be between 1 and 2880.")


def read_profiles(payload, ip):
    if len(payload) > 1024 * 1024:
        return None
    try:
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:") as archive:
            data = {}
            for name in ("ready.json", *PROFILE_FILES.values()):
                item = archive.getmember(name)
                if not item.isfile() or item.size > 262144:
                    return None
                data[name] = json.load(archive.extractfile(item))
        ready = data["ready.json"]
        if (ready.get("public_ipv4") == ip and ready.get("proxy_egress_verified") is True
                and all(isinstance(data[name], dict) for name in PROFILE_FILES.values())):
            return data
    except (tarfile.TarError, KeyError, ValueError, AttributeError, OSError, EOFError):
        pass
    return None


def vless_share_link(profile, ip):
    """Build the share link from the sing-box outbound used by this deployment."""
    try:
        node = next(item for item in profile["outbounds"]
                    if item.get("tag") == "node" and item.get("type") == "vless")
        user = UUID(node["uuid"])
        port = int(node["server_port"])
        tls = node["tls"]
        reality = tls["reality"]
        if node["server"] != ip or not (tls["enabled"] and reality["enabled"] and 1 <= port <= 65535):
            raise ValueError("VLESS endpoint differs from the active node")
        options = {
            "encryption": "none",
            "security": "reality",
            "type": "tcp",
            "sni": tls["server_name"],
            "fp": tls["utls"]["fingerprint"],
            "pbk": reality["public_key"],
            "sid": reality["short_id"],
            "flow": node["flow"],
        }
    except (AttributeError, KeyError, StopIteration, TypeError, ValueError) as exc:
        raise ProxyError("Cannot generate a VLESS share link from the downloaded sing-box configuration.") from exc
    return f"vless://{user}@{ip}:{port}?{urlencode(options)}#proxy-fast"


def tcp_ready(ip, timeout):
    try:
        with socket.create_connection((ip, 443), timeout=timeout):
            return True
    except OSError:
        return False


class GcpNode:
    def __init__(self, client, store, settings, bootstrap, *, log, clock=time.monotonic,
                 sleep=time.sleep, connect=tcp_ready):
        self.client, self.store, self.settings = client, store, settings
        self.bootstrap, self.log = bootstrap, log
        self.clock, self.sleep, self.connect = clock, sleep, connect
        self.deadline = self.clock() + settings.timeout
        self.zone = f"--zone={settings.zone}"
        self.owner = store.data["owner_id"]
        if not re.fullmatch(r"[a-f0-9]{32}", self.owner):
            raise ProxyError("Invalid Google Cloud owner in the state file.")
        self.tag = f"proxy-fast-{self.owner[:20]}"

    def remaining(self):
        seconds = self.deadline - self.clock()
        if seconds <= 0:
            raise ProxyError("Google Cloud wait limit reached. Use status to check the instance.")
        return seconds

    def instance(self):
        vm = self.client.describe("instances", self.settings.name, self.zone, timeout=self.remaining())
        if vm is not None:
            if vm.get("labels", {}).get(OWNER_LABEL) != self.owner:
                raise ProxyError(f"Instance {self.settings.name} belongs to another deployment.")
            if self.store.data.get("instance_id") not in (None, str(vm["id"])):
                raise ProxyError("The instance ID changed. Review the VM before using this state directory.")
        return vm

    def ensure_firewall(self):
        for suffix, action, priority, port, source in (
            ("proxy", "allow", 900, "443", "0.0.0.0/0"),
            ("iap", "allow", 900, "22", IAP_RANGE),
            ("no-public-ssh", "deny", 950, "22", "0.0.0.0/0"),
        ):
            name = f"{self.tag}-{suffix}"
            description = f"proxy-fast owner {self.owner}"
            rule = self.client.describe("firewall-rules", name, timeout=self.remaining())
            if rule is not None:
                matches = (
                    rule.get("description") == description
                    and rule.get("network", "").endswith(f"/networks/{self.settings.network}")
                    and rule.get("direction") == "INGRESS" and rule.get("priority") == priority
                    and rule.get("targetTags") == [self.tag] and rule.get("sourceRanges") == [source]
                    and rule.get({"allow": "allowed", "deny": "denied"}[action]) == [
                        {"IPProtocol": "tcp", "ports": [port]}]
                    and not rule.get("disabled", False)
                )
                if not matches:
                    raise ProxyError(f"Google Cloud firewall rule {name} does not match this deployment.")
                continue
            self.client.run(
                "compute", "firewall-rules", "create", name, f"--network={self.settings.network}",
                f"--description={description}", "--direction=INGRESS", f"--priority={priority}",
                f"--action={action}", f"--rules=tcp:{port}", f"--source-ranges={source}",
                f"--target-tags={self.tag}", timeout=self.remaining(),
            )

    def create(self):
        s = self.settings
        script = self.bootstrap.read_text(encoding="utf-8-sig")
        with tempfile.TemporaryDirectory(dir=self.store.path) as temporary:
            path = Path(temporary) / "startup.sh"
            path.write_text("#!/bin/bash\nexport PROXY_FAST_PROVIDER=gcp\n" + script,
                            encoding="utf-8", newline="\n")
            self.client.run(
                "compute", "instances", "create", s.name, self.zone, f"--machine-type={s.machine}",
                f"--network={s.network}", f"--network-tier={s.tier.upper()}", f"--tags={self.tag}",
                f"--labels={OWNER_LABEL}={self.owner}", "--no-service-account", "--no-scopes",
                "--image-project=debian-cloud", "--image-family=debian-12",
                f"--boot-disk-size={s.disk_size}GB", "--boot-disk-type=pd-standard", "--boot-disk-auto-delete",
                "--provisioning-model=STANDARD", f"--max-run-duration={s.max_hours}h",
                "--instance-termination-action=DELETE", "--metadata=enable-oslogin=TRUE",
                "--metadata-from-file=startup-script=startup.sh", timeout=self.remaining(), cwd=path.parent,
            )

    @staticmethod
    def boot_disk(vm):
        return next((disk for disk in vm.get("disks", ()) if disk.get("boot")), {})

    def remember_instance(self, vm):
        self.store.data["instance_id"] = str(vm["id"])
        source = self.boot_disk(vm).get("source")
        if source:
            self.store.data["boot_disk"] = source.rsplit("/", 1)[-1]
        self.store.save()

    def remaining_boot_disk(self):
        name = self.store.data.get("boot_disk")
        if name and self.client.describe("disks", name, self.zone, timeout=self.remaining()) is not None:
            return name
        return None

    def wait_for_cleanup(self):
        while self.instance() is not None:
            self.sleep(min(3, self.remaining()))
        while self.remaining_boot_disk():
            self.sleep(min(3, self.remaining()))
        for key in ("instance_id", "boot_disk", "profile_ip", "profile_boot", "last_error"):
            self.store.data.pop(key, None)
        self.store.save()

    def wait_for(self, *statuses, allow_absent=False):
        while True:
            vm = self.instance()
            if vm is None and allow_absent:
                return None
            if vm is not None and vm["status"] in statuses:
                return vm
            self.sleep(min(3, self.remaining()))

    @staticmethod
    def public_ip(vm):
        for nic in vm.get("networkInterfaces", []):
            for config in nic.get("accessConfigs", []):
                ip = config.get("natIP")
                if ip:
                    address = ipaddress.IPv4Address(ip)
                    if address.is_global:
                        return str(address)
        return None

    def summary(self, status, vm=None, ip=None):
        result = {"provider": "gcp", "status": status, "project": self.settings.project,
                  "zone": self.settings.zone, "instance_id": str(vm["id"]) if vm else None,
                  "public_ip": ip, "vm_status": vm["status"] if vm else None}
        if vm is not None and vm.get("terminationTimestamp"):
            expiry = vm.get("scheduling", {}).get("instanceTerminationAction")
            result["scheduled_delete" if expiry == "DELETE" else "scheduled_stop"] = vm["terminationTimestamp"]
        if status == "ready":
            result["profiles"] = {key: str(self.store.path / name) for key, name in PROFILE_FILES.items()}
        return result

    def start_instance(self):
        vm = self.instance()
        if vm is not None and vm["status"] in STOPPING:
            self.remember_instance(vm)
            vm = self.wait_for("RUNNING", "TERMINATED", allow_absent=True)
        if vm is not None:
            scheduling = vm.get("scheduling", {})
            if (vm["status"] in STOPPED or scheduling.get("instanceTerminationAction") != "DELETE"
                    or not scheduling.get("maxRunDuration") or self.boot_disk(vm).get("autoDelete") is not True):
                raise ProxyError("This VM can retain billed storage. Run off to delete it and its boot disk, "
                                 "then run on to create a disposable VM.")
        else:
            self.wait_for_cleanup()
        self.ensure_firewall()
        if vm is None:
            self.log(f"Creating {self.settings.name} in {self.settings.zone}.")
            self.create()
        return self.wait_for("RUNNING")

    def on(self):
        vm = self.start_instance()
        self.remember_instance(vm)
        ip = self.public_ip(vm)
        while ip is None:
            self.sleep(min(3, self.remaining()))
            vm = self.wait_for("RUNNING")
            ip = self.public_ip(vm)
        profiles = self.wait_for_profiles(ip)
        link = vless_share_link(profiles[PROFILE_FILES["sing_box"]], ip)
        for name in PROFILE_FILES.values():
            write_private_json(self.store.path / name, profiles[name])
        self.store.data.update(profile_ip=ip, profile_boot=vm.get("lastStartTimestamp"))
        self.store.data.pop("last_error", None)
        self.store.save()
        return {**self.summary("ready", vm, ip), "vless": link}

    def wait_for_profiles(self, ip):
        self.log("Waiting for the node and retrieving local profiles over IAP SSH.")
        while self.deadline > self.clock():
            if self.connect(ip, min(2, self.remaining())):
                try:
                    raw = self.client.run(
                        "compute", "ssh", self.settings.name, self.zone, "--tunnel-through-iap",
                        f"--command={PROFILE_COMMAND}", timeout=min(30, self.remaining()),
                    )
                except GcloudError as exc:
                    if any(reason in str(exc).lower() for reason in
                           ("permission", "not authorized", "api has not been used", "permission_denied")):
                        raise ProxyError(f"Cannot retrieve profiles over IAP SSH. Check IAP and OS Login access. {exc}") from exc
                else:
                    profiles = read_profiles(raw, ip)
                    if profiles is not None:
                        return profiles
            if self.deadline - self.clock() <= 3:
                break
            self.sleep(3)
        raise ProxyError("Google Cloud node did not become ready. Check the VM startup script and IAP SSH access.")

    def status(self):
        vm = self.instance()
        if vm is None:
            disk = self.remaining_boot_disk()
            if disk:
                return {**self.summary("cleanup-pending"), "last_error": f"Boot disk {disk} still exists."}
            return self.summary("off")
        if vm["status"] in STOPPED:
            return {**self.summary(vm["status"].lower(), vm),
                    "last_error": "VM storage is still allocated. Run off to delete it."}
        ip = self.public_ip(vm)
        if vm["status"] != "RUNNING":
            return self.summary(vm["status"].lower(), vm, ip)
        cached = (ip is not None and ip == self.store.data.get("profile_ip")
                  and vm.get("lastStartTimestamp") == self.store.data.get("profile_boot")
                  and all((self.store.path / name).is_file() for name in PROFILE_FILES.values()))
        ready = cached and self.connect(ip, min(2, self.remaining()))
        return self.summary("ready" if ready else "running", vm, ip)

    def off(self):
        vm = self.instance()
        if vm is not None:
            self.remember_instance(vm)
            self.log(f"Deleting {self.settings.name} and its boot disk.")
            try:
                self.client.run("compute", "instances", "delete", self.settings.name, self.zone,
                                "--delete-disks=boot", timeout=self.remaining())
            except GcloudError as exc:
                if not exc.not_found or self.instance() is not None:
                    raise
        self.wait_for_cleanup()
        return self.summary("off")
