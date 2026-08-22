"""
Port entity.

A switch-local interface. Distinct from Link (network/entities/link.py):
a Link represents the wire between two endpoints and aggregates load
placed on it by the routing layer, while a Port represents one switch's
*local* view of that wire, including OpenFlow-style per-port counters
(tx/rx packets/bytes, tx/rx drops) that a real switch would expose via
OFPMP_PORT_STATS.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Port:
    port_id: int
    neighbor: str                 # node ID (host_id or switch_id) this port connects to
    capacity_bps: float
    propagation_delay_s: float = 0.0

    current_load_bps: float = 0.0

    tx_packets: int = 0
    rx_packets: int = 0
    tx_bytes: int = 0
    rx_bytes: int = 0
    tx_dropped: int = 0
    rx_dropped: int = 0

    @property
    def utilization(self) -> float:
        if self.capacity_bps <= 0:
            return 0.0
        print(f"[PORT] Port {self.port_id} utilization: load={self.current_load_bps}, capacity={self.capacity_bps}, utilization={self.current_load_bps / self.capacity_bps:.2%}")
        #!!!!!!!!!!!!!!!
        return self.current_load_bps / self.capacity_bps

    def record_tx(self, num_bytes: int) -> None:
        self.tx_packets += 1
        self.tx_bytes += num_bytes

    def record_rx(self, num_bytes: int) -> None:
        self.rx_packets += 1
        self.rx_bytes += num_bytes

    def record_tx_drop(self) -> None:
        self.tx_dropped += 1

    def record_rx_drop(self) -> None:
        self.rx_dropped += 1

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"Port({self.port_id} -> {self.neighbor}, "
            f"tx={self.tx_packets}pkt/{self.tx_bytes}B, "
            f"rx={self.rx_packets}pkt/{self.rx_bytes}B, "
            f"drops(tx={self.tx_dropped},rx={self.rx_dropped}))"
        )
