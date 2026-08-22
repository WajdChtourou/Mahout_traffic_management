"""
Link entity.

Represents a single physical (or simulated) link between two network
elements (host<->switch or switch<->switch). Links are undirected in the
topology sense but we track load independently in each logical direction
by giving every NetworkX edge a single Link object that both endpoints
share for phase 1 (aggregate load on the wire).

Real datacenter mapping
------------------------
In a real deployment this maps to a physical or virtual cable/interface
pair (e.g. a 10G SFP+ link between a ToR switch and an aggregation
switch). capacity_bps mirrors the negotiated link speed, propagation
delay mirrors physical distance / transceiver latency, and current_load
mirrors what would be read from interface counters (e.g. via OpenFlow
port stats or SNMP) in a real controller.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Link:
    """A single link between two endpoints in the topology.

    Endpoints are identified by their string node IDs (host or switch
    IDs) rather than by object reference, to keep this class decoupled
    from the entity classes and safe to use as a lightweight, mostly
    plain-data object that NetworkX edge attributes can wrap.
    """

    link_id: str
    src_id: str
    dst_id: str

    # Static properties
    capacity_bps: float               # link capacity in bits/second
    propagation_delay_s: float = 0.0  # one-way propagation delay in seconds

    # Optional port bindings (populated once switches are attached)
    src_port: Optional[int] = None
    dst_port: Optional[int] = None

    # Dynamic state
    current_load_bps: float = 0.0     # aggregate offered load on this link

    # bookkeeping for flows currently routed over this link (flow_id -> rate)
    _flow_loads: dict = field(default_factory=dict, repr=False)

    # ------------------------------------------------------------------
    # Derived properties
    # ------------------------------------------------------------------
    @property
    def utilization(self) -> float:
        """utilization = load / capacity, clamped to [0, +inf).

        Phase 1 does not model queuing/buffers, so utilization can in
        principle exceed 1.0 if offered load exceeds capacity; we do not
        clamp it because seeing utilization > 1.0 is itself a useful
        signal (oversubscription) that Phase 2 (queuing/drops) will
        need to act on. We simply avoid dividing by zero.
        """
        if self.capacity_bps <= 0:
            return 0.0
        return self.current_load_bps / self.capacity_bps

    @property
    def residual_bandwidth(self) -> float:
        """residual_bandwidth = capacity - load (can go negative under
        oversubscription; see note on utilization above)."""
        return self.capacity_bps - self.current_load_bps

    # ------------------------------------------------------------------
    # Mutators
    # ------------------------------------------------------------------
    def add_flow_load(self, flow_id: str, rate_bps: float) -> None:
        """Register (or update) a flow's contribution to this link's load."""
        self._flow_loads[flow_id] = rate_bps
        self._recompute_load()
        #print(f"[LINK] Flow {flow_id} added/updated on Link {self.link_id}: rate={rate_bps}, new load={self.current_load_bps}, utilization={self.utilization:.2%}")

    def remove_flow_load(self, flow_id: str) -> None:
        """Remove a flow's contribution to this link's load (e.g. flow ended)."""
        if flow_id in self._flow_loads:
            del self._flow_loads[flow_id]
            self._recompute_load()
    def _recompute_load(self) -> None:
        self.current_load_bps = sum(self._flow_loads.values())

    def other_endpoint(self, node_id: str) -> str:
        """Given one endpoint's ID, return the other endpoint's ID."""
        if node_id == self.src_id:
            return self.dst_id
        if node_id == self.dst_id:
            return self.src_id
        raise ValueError(f"{node_id} is not an endpoint of link {self.link_id}")

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"Link({self.link_id}: {self.src_id}<->{self.dst_id}, "
            f"cap={self.capacity_bps / 1e9:.1f}Gbps, "
            f"load={self.current_load_bps / 1e9:.3f}Gbps, "
            f"util={self.utilization:.2%})"
        )
