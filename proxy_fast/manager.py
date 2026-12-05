"""Compatibility exports for the original Alibaba node module."""
from .providers.alibaba.node import (
    OWNER_TAG, ROLE_TAG, ApiError, Manager, OwnershipTagsPending, ProxyError, Settings,
    absent, capacity_rejected, make_user_data, probe_ready, tags,
)

__all__ = [
    "OWNER_TAG", "ROLE_TAG", "ApiError", "Manager", "OwnershipTagsPending", "ProxyError",
    "Settings", "absent", "capacity_rejected", "make_user_data", "probe_ready", "tags",
]
