"""
Host entity.

Represents an end host (server) attached to an edge (ToR) switch. In the
Mahout architecture, the host is where the "shim layer" lives: a piece of
software (e.g. a kernel module or vSwitch hook) that watches the local
socket buffers / send queues and decides whether a flow has grown large
enough to be an "elephant".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Host:
    """An end host in the datacenter fabric.

    Attributes
    ----------
    host_id:
        Unique string identifier, e.g. "h0".
    name:
        Human-readable name, defaults to host_id.
    mac:
        Simulated MAC address.
    ip:
        Simulated IP address.
    edge_switch_id:
        The ID of the edge (ToR) switch this host is directly attached to.
    port_on_edge_switch:
        Which port of the edge switch this host is plugged into.
    pod:
        Which fat-tree pod this host belongs to (0-indexed).
    dscp_shim_enabled:
        Whether the Mahout end-host shim (elephant detection + DSCP
        marking) is active on this host.
    """

    host_id: str
    edge_switch_id: str
    port_on_edge_switch: int
    pod: int
    name: Optional[str] = None
    mac: Optional[str] = None
    ip: Optional[str] = None
    dscp_shim_enabled: bool = True

    # flow_ids currently originating or terminating at this host
    active_flow_ids: list = field(default_factory=list)

    def __post_init__(self):
        if self.name is None:
            self.name = self.host_id
        if self.mac is None:
            # Deterministic fake MAC derived from host_id for readability
            suffix = abs(hash(self.host_id)) % 0xFFFFFF
            self.mac = f"02:00:00:{(suffix >> 16) & 0xFF:02x}:" \
                       f"{(suffix >> 8) & 0xFF:02x}:{suffix & 0xFF:02x}"
        if self.ip is None:
            # Simple deterministic IP scheme: 10.<pod>.<edge>.<host>
            idx = int(self.host_id.lstrip("h")) if self.host_id.lstrip("h").isdigit() else 0
            self.ip = f"10.{self.pod}.{idx // 256}.{idx % 256}"

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"Host({self.host_id}, pod={self.pod}, edge={self.edge_switch_id}, ip={self.ip})"
