"""Adapter for the existing Alibaba ECS spot lifecycle."""
from contextlib import contextmanager

from ...errors import ProxyError
from ...state import Store, default_state_root
from .node import Manager, Settings
from .rpc import Cloud, load_credentials


class AlibabaProvider:
    config_fields = {
        "region": ("region", str),
        "profile": ("profile", str),
        "price_limit": ("price_limit", str),
        "protection_hours": ("protection", int),
        "zone": ("zone", str),
        "instance_type": ("instance_type", str),
        "image_id": ("image_id", str),
        "disk_size_gib": ("disk_size", int),
        "disk_category": ("disk_category", str),
        "bandwidth_mbps": ("bandwidth", int),
    }
    defaults = {"price_limit": "0.10", "bandwidth": 100, "protection": 1,
                "disk_size": 20, "disk_category": "auto"}
    env_overrides = {"region": "PROXY_FAST_REGION", "price_limit": "PROXY_FAST_PRICE_LIMIT"}
    recovery_hint = "use proxy-fast off to release owned resources"

    def add_arguments(self, parser, action):
        parser.add_argument("--profile", help="Existing Alibaba CLI AK/STS profile")
        if action != "on":
            return
        parser.add_argument("--region", help="Alibaba region (default: eu-west-2, Paris)")
        parser.add_argument("--zone", help="Alibaba availability zone")
        parser.add_argument("--instance-type", help="Alibaba ECS instance type")
        parser.add_argument("--image-id", help="Alibaba official Ubuntu image")
        parser.add_argument("--price-limit", help="Alibaba maximum hourly compute bid (default: 0.10)")
        parser.add_argument("--bandwidth", type=int, help="Alibaba outbound cap in Mbit/s (1..100)")
        parser.add_argument("--protection", type=int, choices=(0, 1), help="Alibaba Spot protection hours")
        parser.add_argument("--disk-size", type=int, help="Alibaba system disk in GiB (20..2048)")
        parser.add_argument("--disk-category", choices=("auto", "cloud_essd", "cloud_ssd", "cloud_efficiency"),
                            help="Alibaba system disk category")

    @contextmanager
    def open(self, args, bootstrap, log):
        requested = getattr(args, "region", None)
        region = requested or "eu-west-2"
        if args.action == "on":
            settings = Settings(
                region=region, timeout=args.timeout, price_limit=args.price_limit,
                bandwidth=args.bandwidth, protection_hours=args.protection, zone=args.zone,
                instance_type=args.instance_type, image_id=args.image_id,
                disk_size=args.disk_size, disk_category=args.disk_category,
            )
        else:
            settings = Settings(region=region, timeout=args.timeout)
        settings.validate()
        credentials = load_credentials(args.profile)
        cloud = Cloud(credentials, region)
        account = cloud.account_id()
        # Keep the existing account-based path and schema for Alibaba installations.
        root = (args.state_dir or default_state_root()) / account
        with Store.open(root, account) as store:
            existing_region = store.data.get("region")
            if args.action == "on" and requested and existing_region and requested != existing_region:
                raise ProxyError(f"Existing resources are in {existing_region}. Run off before changing region.")
            if existing_region and existing_region != region:
                settings.region = existing_region
                cloud = Cloud(credentials, existing_region)
            if args.action == "on":
                store.data["region"] = settings.region
                store.save()
            yield Manager(cloud, store, settings, bootstrap, log=log)
