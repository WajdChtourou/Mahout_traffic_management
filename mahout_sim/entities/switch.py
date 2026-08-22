from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Any
from collections import deque

from entities.port import Port
from switches.flow_table import FlowTable
from switches.stats import FlowStatEntry, PortStatistics, FlowStatistics


class SwitchType(Enum):
    EDGE = "edge"
    AGGREGATION = "aggregation"
    CORE = "core"


@dataclass
class Switch:
    switch_id: str
    switch_type: SwitchType
    pod: Optional[int] = None   # None for core switches (they span all pods)

    ports: Dict[int, Port] = field(default_factory=dict)
    flow_table: FlowTable = field(default_factory=FlowTable)
    flow_stats: Dict[str, FlowStatEntry] = field(default_factory=dict)

    
    ip: Optional[str] = None
    config: Optional[dict] = None
    sim_engine: Optional[Any] = None

    def __post_init__(self):
        if self.ip is None:
            self.ip = f"10.0.0.{abs(hash(self.switch_id)) % 250 + 1}"
            #print(f"[SWITCH] Switch {self.switch_id} assigned IP {self.ip}")

        cfg = self.config or {}
        self.buffer_capacity = cfg.get("buffer_capacity", 750000)
        #print(f"[SWITCH] Switch {self.switch_id} buffer capacity set to {self.buffer_capacity} bytes")
        self.max_waiting_time = cfg.get("max_waiting_time", 0.249)
        self.processing_time = 1.0 / cfg.get("processing_rate_mpps", 0.3)

        self.buffer = deque()
        self.dropped_packets = 0
        self.processed_packets = 0

        # No network agent is created: the current simulator is
        # entirely flow-level and event-driven.
        self.agent = None

    # ------------------------------------------------------------------
    # Port management (Required by FatTreeTopology)
    # ------------------------------------------------------------------
    def attach_port(self, port_id: int, neighbor_id: str,
                     capacity_bps: float, propagation_delay_s: float = 0.0) -> Port:
        port = Port(
            port_id=port_id,
            neighbor=neighbor_id,
            capacity_bps=capacity_bps,
            propagation_delay_s=propagation_delay_s,
        )
        #print(f"[SWITCH] Switch {self.switch_id} attached Port {port_id} to neighbor {neighbor_id} with capacity {capacity_bps} bps and propagation delay {propagation_delay_s} s")
        self.ports[port_id] = port
        return port

    def next_free_port(self) -> int:
        n = 1
        while n in self.ports:
            n += 1
        #print(f"[SWITCH] Switch {self.switch_id} next free port is {n}")
        return n

    def port_for_neighbor(self, neighbor_id: str) -> Optional[int]:
        for port_id, port in self.ports.items():
            if port.neighbor == neighbor_id:
                print(f"[SWITCH] Switch {self.switch_id} found port {port_id} for neighbor {neighbor_id}")
                #!!!!!!!!!!!!!!!
                return port_id
        return None

    # ------------------------------------------------------------------
    # Packet processing
    # ------------------------------------------------------------------
    def process_packet(self, packet, ingress_port: Optional[int] = None,
                        current_time: float = 0.0):
        self.processed_packets += 1
        from switches.processing import process_packet as _process_packet
        print(f"[SWITCH] Switch {self.switch_id} processing packet {packet.packet_id} on ingress port {ingress_port}, total processed packets: {self.processed_packets}")
        #!!!!!!!!!!!!!!!!
        return _process_packet(self, packet, ingress_port=ingress_port,
                                current_time=current_time)

    # ------------------------------------------------------------------
    # Optional packet-buffer helpers retained for legacy packet models.
    # They are not used by the flow-level simulator.
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # Statistics
    # ------------------------------------------------------------------
    def get_port_statistics(self, port_id: int) -> PortStatistics:
        
        return PortStatistics.from_port(self.switch_id, self.ports[port_id])

    def get_all_port_statistics(self) -> List[PortStatistics]:
        return [self.get_port_statistics(pid) for pid in sorted(self.ports)]

    def get_flow_statistics(self, flow_id: str) -> Optional[FlowStatistics]:
        entry = self.flow_stats.get(flow_id)
        return entry.snapshot(self.switch_id) if entry else None

    def get_all_flow_statistics(self) -> List[FlowStatistics]:
        return [e.snapshot(self.switch_id) for e in self.flow_stats.values()]

    def __repr__(self) -> str:
        return (
            f"Switch({self.switch_id}, type={self.switch_type.value}, "
            f"pod={self.pod}, ports={len(self.ports)}, "
            f"rules={len(self.flow_table)})"
        )