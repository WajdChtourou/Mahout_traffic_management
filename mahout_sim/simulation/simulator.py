"""Flow-level, event-based Mahout simulator.

The simulator follows the model used in the Mahout paper: the input is a
set of flows with start time, endpoints and size; there is no discrete
packet clock.  A flow arrival or completion is an event, and active-flow
rates are recomputed after each event.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

from simulation.engine import SimulationEngine
from simulation.events import EventType
from traffic.flow import Flow


@dataclass
class FlowResult:
    flow_id: str
    start_time: float
    end_time: float
    bytes_transferred: int
    flow_type: str
    path: List[str]

    @property
    def completion_time(self) -> float:
        return self.end_time - self.start_time


class FlowLevelSimulator:
    """Discrete-event simulator for the numerical Mahout evaluation."""

    def __init__(self, network, controller, host_nic_capacity_bps: float = 1e9):
        self.network = network
        self.controller = controller
        self.engine = SimulationEngine()
        self.host_nic_capacity_bps = host_nic_capacity_bps

        self.active: Dict[str, Flow] = {}
        self.remaining_bytes: Dict[str, float] = {}
        self.results: Dict[str, FlowResult] = {}
        self._completion_generation: Dict[str, int] = {}
        self.throughput_samples: List[tuple[float, float]] = []
        self.peak_link_utilization: float = 0.0
        self._last_accounted_time: float = 0.0

    # ------------------------------------------------------------------
    # Workload scheduling
    # ------------------------------------------------------------------
    def add_flows(self, flows: Iterable[Flow]) -> None:
        for flow in flows:
            self.engine.schedule_at(
                flow.start_time,
                EventType.FLOW_START,
                self._flow_start,
                flow,
            )

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------
    def _flow_start(self, flow: Flow) -> None:
        # Advance all active flows to the current event time using their
        # rates before changing the routing state.
        self._advance_active_flows(self.engine.now)
        self._last_accounted_time = self.engine.now

        self.active[flow.flow_id] = flow
        self.remaining_bytes[flow.flow_id] = float(flow.size_bytes)

        self.controller.handle_flow_arrival(flow)
        self._recompute_rates()
        self._schedule_completions()
        self._record_throughput()

    def _flow_end(self, flow_id: str, generation: int) -> None:
        # A completion event can become stale after a later routing/rate
        # recomputation.  Generation numbers make cancellation implicit.
        if self._completion_generation.get(flow_id) != generation:
            return

        self._advance_active_flows(self.engine.now)
        self._last_accounted_time = self.engine.now
        flow = self.active.pop(flow_id, None)
        if flow is None:
            return

        self.remaining_bytes.pop(flow_id, None)
        completed_path = list(flow.current_path or [])
        self.controller.handle_flow_departure(flow_id)

        flow.current_path = None
        self.results[flow_id] = FlowResult(
            flow_id=flow.flow_id,
            start_time=flow.start_time,
            end_time=self.engine.now,
            bytes_transferred=flow.size_bytes,
            flow_type=flow.flow_type.value,
            path=completed_path,
        )

        self._recompute_rates()
        self._schedule_completions()
        self._record_throughput()

    # ------------------------------------------------------------------
    # Flow-rate model
    # ------------------------------------------------------------------
    def _advance_active_flows(self, new_time: float) -> None:
        dt = new_time - self._last_accounted_time
        if dt <= 0:
            return

        for flow_id, flow in self.active.items():
            self.remaining_bytes[flow_id] = max(
                0.0,
                self.remaining_bytes[flow_id] - flow.rate_bps * dt / 8.0,
            )

    def _recompute_rates(self) -> None:
        """Recompute active-flow rates from current paths and capacities.

        We use an equal-share bottleneck model: a link's capacity is shared
        equally by all active flows traversing it, and a flow receives the
        minimum share over its path and its 1-Gbps host NICs.  This gives the
        event simulator a congestion-aware flow rate without introducing a
        packet-level clock.
        """
        if not self.active:
            return

        path_links = {
            flow_id: self.network.path_links(flow.current_path)
            for flow_id, flow in self.active.items()
            if flow.current_path
        }

        link_users: Dict[str, List[str]] = {}
        for flow_id, links in path_links.items():
            for link in links:
                link_users.setdefault(link.link_id, []).append(flow_id)

        # Remove the previous load contribution before assigning new rates.
        for flow in self.active.values():
            if flow.current_path:
                self.network.remove_flow_from_path(flow.flow_id, flow.current_path)

        for flow_id, flow in self.active.items():
            links = path_links.get(flow_id, [])
            if not links:
                flow.rate_bps = 0.0
                continue

            rate = self.host_nic_capacity_bps
            for link in links:
                users = link_users[link.link_id]
                rate = min(rate, link.capacity_bps / len(users))
            flow.rate_bps = max(0.0, rate)

        for flow in self.active.values():
            if flow.current_path:
                self.network.place_flow_on_path(
                    flow.flow_id, flow.current_path, flow.rate_bps
                )

        self.peak_link_utilization = max(
            self.peak_link_utilization,
            max((link.utilization for link in self.network.links.values()), default=0.0),
        )

    def _schedule_completions(self) -> None:
        for flow_id, flow in self.active.items():
            rate = flow.rate_bps
            if rate <= 0:
                continue
            remaining = self.remaining_bytes[flow_id]
            delay = remaining * 8.0 / rate
            generation = self._completion_generation.get(flow_id, 0) + 1
            self._completion_generation[flow_id] = generation
            self.engine.schedule(
                delay,
                EventType.FLOW_END,
                self._flow_end,
                flow_id,
                generation,
            )

    # ------------------------------------------------------------------
    # Metrics
    # ------------------------------------------------------------------
    def _record_throughput(self) -> None:
        aggregate = sum(flow.rate_bps for flow in self.active.values())
        self.throughput_samples.append((self.engine.now, aggregate))

    def run(self, until: Optional[float] = None) -> Dict[str, FlowResult]:
        self.engine.run(until=until)
        return self.results

    @property
    def aggregate_throughput_bps(self) -> float:
        return sum(flow.rate_bps for flow in self.active.values())
