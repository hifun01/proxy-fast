"""Adapter for the Google Compute Engine provider."""
from contextlib import contextmanager

from ...state import Store, default_state_root
from .gcloud import Gcloud
from .node import GcpNode, GcpSettings


class GcpProvider:
    config_fields = {
        "project": ("gcp_project", str),
        "zone": ("gcp_zone", str),
        "instance_name": ("gcp_instance", str),
        "machine_type": ("gcp_machine", str),
        "network": ("gcp_network", str),
        "network_tier": ("gcp_tier", str),
        "disk_size_gib": ("gcp_disk_size", int),
        "max_run_hours": ("gcp_max_hours", int),
    }
    defaults = {}
    env_overrides = {}
    recovery_hint = "use proxy-fast --provider gcp status or off to check or delete the VM"

    def add_arguments(self, parser, action):
        parser.add_argument("--gcp-project", help="Google Cloud project ID")
        parser.add_argument("--gcp-zone", help="Google Cloud zone (default: europe-west3-a)")
        parser.add_argument("--gcp-instance", help="Google Cloud VM name (default: proxy-fast-europe)")

    @contextmanager
    def open(self, args, bootstrap, log):
        options = {
            "zone": args.gcp_zone or None,
            "name": args.gcp_instance or None,
            "machine": getattr(args, "gcp_machine", None),
            "network": getattr(args, "gcp_network", None),
            "tier": getattr(args, "gcp_tier", None),
            "disk_size": getattr(args, "gcp_disk_size", None),
            "max_hours": getattr(args, "gcp_max_hours", None),
        }
        settings = GcpSettings(project=args.gcp_project or "", timeout=args.timeout,
                               **{key: value for key, value in options.items() if value is not None})
        settings.validate()
        client = Gcloud(settings.project)
        root = (args.state_dir or default_state_root()) / "gcp" / settings.project / settings.zone / settings.name
        with Store.open(root, settings.project) as store:
            yield GcpNode(client, store, settings, bootstrap, log=log)
