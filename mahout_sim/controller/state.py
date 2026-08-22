"""
Controller-side state structures.

LinkStats is the controller's own view of a link, built entirely from
telemetry (PortStatsReply messages) rather than from direct access to
the simulator's ground-truth Link objects -- mirroring how a real
controller only knows what switches report to it. ElephantFlowRecord is
the controller's bookkeeping entry for a single detected elephant flow.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


@dataclass
class LinkStats:
    """Controller's view of one switch port (== one end of a link),
    as last reported via telemetry."""

    switch_id: str
    port_id: int
    neighbor: Optional[str]
    capacity_bps: float
    load_bps: float
    tx_packets: int
    rx_packets: int
    tx_bytes: int
    rx_bytes: int
    tx_dropped: int
    rx_dropped: int
    last_update: float = 0.0

    @property
    def utilization(self) -> float:
        if self.capacity_bps <= 0:
            return 0.0
        return self.load_bps / self.capacity_bps

    @property
    def residual_bandwidth(self) -> float:
        return self.capacity_bps - self.load_bps

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"LinkStats({self.switch_id}:{self.port_id} -> {self.neighbor}, "
            f"util={self.utilization:.2%}, residual={self.residual_bandwidth / 1e9:.3f}Gbps)"
        )


class FlowStatus(Enum):
    DETECTED = "detected"       # PacketIn seen, not yet routed
    INSTALLED = "installed"     # flow-specific rules installed along current_path
    REROUTING = "rerouting"     # a new path is being installed to replace the old one


@dataclass
class ElephantFlowRecord:
    """Controller's bookkeeping entry for one elephant flow."""

    flow_id: str
    src: str
    dst: str
    rate_bps: float
    packets: int
    bytes: int
    current_path: Optional[List[str]]
    start_time: float
    last_update: float
    dscp: int
    status: FlowStatus

    # Extra fields needed to build flow-specific match rules; not in the
    # paper's flow-stat summary but required to actually install rules.
    ip_src: Optional[str] = None
    ip_dst: Optional[str] = None
    protocol: Optional[str] = None
    src_port: Optional[int] = None
    dst_port: Optional[int] = None

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        path_str = "->".join(self.current_path) if self.current_path else "unrouted"
        return (
            f"ElephantFlowRecord({self.flow_id}: {self.src}->{self.dst}, "
            f"rate={self.rate_bps / 1e9:.2f}Gbps, status={self.status.value}, "
            f"path={path_str})"
        )
