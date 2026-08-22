"""
Packet abstraction.

The unit that flows through switch.process_packet(). Represents one
packet belonging to a Flow (traffic/flow.py), carrying the fields a
FlowRule can match against (switches/flow_rule.py). Ethernet/VLAN
fields are optional since Phase 1's Flow model is L3/L4-only; they are
included so FlowMatch's full field set is meaningfully testable and so
a later phase can populate them without changing this class.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class Packet:
    packet_id: str
    flow_id: str
    src_host: str
    dst_host: str

    ip_src: str
    ip_dst: str
    protocol: str  # "TCP" or "UDP"
    tcp_udp_src_port: int
    tcp_udp_dst_port: int
    dscp: int
    size_bytes: int

    # Optional L2/VLAN fields (not populated by default in Phase 1/2)
    eth_src: Optional[str] = None
    eth_dst: Optional[str] = None
    eth_type: Optional[int] = 0x0800  # IPv4
    vlan_id: Optional[int] = None
    vlan_priority: Optional[int] = None

    # Set by the switch pipeline as the packet enters each hop; not part
    # of the packet's "identity", just transient pipeline state.
    ingress_port: Optional[int] = None

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"Packet({self.packet_id}, flow={self.flow_id}, "
            f"{self.ip_src}:{self.tcp_udp_src_port}->"
            f"{self.ip_dst}:{self.tcp_udp_dst_port} "
            f"{self.protocol}, dscp={self.dscp}, {self.size_bytes}B)"
        )


def packet_from_flow(flow, packet_id: str, network=None,
                      size_bytes: Optional[int] = None) -> Packet:
    """Build a representative Packet for a given Flow. Used by tests and
    the demo entry point rather than a full per-packet simulation loop
    (which is out of scope until the simulation engine phase).

    If `network` is given, real host IPs are resolved from it; otherwise
    the host IDs themselves are used as placeholder IPs.
    """
    if network is not None:
        ip_src = network.get_host(flow.source_host).ip
        ip_dst = network.get_host(flow.destination_host).ip
    else:
        ip_src = flow.source_host
        ip_dst = flow.destination_host

    return Packet(
        packet_id=packet_id,
        flow_id=flow.flow_id,
        src_host=flow.source_host,
        dst_host=flow.destination_host,
        ip_src=ip_src,
        ip_dst=ip_dst,
        protocol=flow.protocol,
        tcp_udp_src_port=flow.source_port,
        tcp_udp_dst_port=flow.destination_port,
        dscp=flow.dscp,
        size_bytes=size_bytes if size_bytes is not None else min(flow.size_bytes, 1500),
    )
