"""
Statistics structures.

PortStatistics/FlowStatistics are OpenFlow-stats-reply-shaped snapshots
(comparable to OFPMP_PORT_STATS / OFPMP_FLOW replies), separate from the
live counters kept on Port and inside the Switch, so that "get current
stats" (a query) is a distinct operation from "the counters themselves"
(live state being mutated on every packet).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class PortStatistics:
    """Snapshot of a single port's counters, plus enough static/derived
    context (neighbor, capacity, current offered load) for a controller
    to build LinkStats from it without a separate query."""

    switch_id: str
    port_id: int
    tx_packets: int
    rx_packets: int
    tx_bytes: int
    rx_bytes: int
    tx_dropped: int
    rx_dropped: int
    neighbor: Optional[str] = None
    capacity_bps: float = 0.0
    current_load_bps: float = 0.0

    @staticmethod
    def from_port(switch_id: str, port) -> "PortStatistics":
        return PortStatistics(
            switch_id=switch_id,
            port_id=port.port_id,
            tx_packets=port.tx_packets,
            rx_packets=port.rx_packets,
            tx_bytes=port.tx_bytes,
            rx_bytes=port.rx_bytes,
            tx_dropped=port.tx_dropped,
            rx_dropped=port.rx_dropped,
            neighbor=port.neighbor,
            capacity_bps=port.capacity_bps,
            current_load_bps=port.current_load_bps,
        )


@dataclass
class FlowStatEntry:
    """Live, mutable per-flow counters tracked by a switch. Distinct
    from FlowRule's own hit counters: a flow's packets may match
    different rules over its lifetime (e.g. DSCP-to-controller rule for
    the first packet, then a flow-specific OUTPUT rule afterwards), but
    FlowStatEntry tracks the flow itself end to end."""

    flow_id: str
    packet_count: int = 0
    byte_count: int = 0
    first_seen_time: Optional[float] = None
    last_seen_time: Optional[float] = None

    def record_packet(self, num_bytes: int, timestamp: float) -> None:
        self.packet_count += 1
        self.byte_count += num_bytes
        if self.first_seen_time is None:
            self.first_seen_time = timestamp
        self.last_seen_time = timestamp

    def snapshot(self, switch_id: str) -> "FlowStatistics":
        duration = 0.0
        if self.first_seen_time is not None and self.last_seen_time is not None:
            duration = max(0.0, self.last_seen_time - self.first_seen_time)
        current_rate_bps = (self.byte_count * 8 / duration) if duration > 0 else 0.0
        return FlowStatistics(
            switch_id=switch_id,
            flow_id=self.flow_id,
            packet_count=self.packet_count,
            byte_count=self.byte_count,
            duration=duration,
            current_rate_bps=current_rate_bps,
        )


@dataclass
class FlowStatistics:
    """Snapshot of a single flow's counters, as returned in a
    FlowStatsReply."""

    switch_id: str
    flow_id: str
    packet_count: int
    byte_count: int
    duration: float
    current_rate_bps: float
