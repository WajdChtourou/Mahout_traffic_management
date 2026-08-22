"""Mahout controller for the flow-level, event-driven simulator.

There is deliberately no network transport in this controller.  The
simulator calls the controller directly when a flow arrives or leaves.
Mice are assigned an ECMP path and remain on it.  Elephant flows are
managed as a batch with Mahout Algorithm 2 (increasing first fit).
"""

from __future__ import annotations

from typing import Dict, List, Optional

from controller.ecmp_routing import route_mice_flow
from controller.mahout_algorithm import (
    ElephantFlowSpec,
    RoutingDecision,
    from_flow,
    increasing_first_fit,
)
from traffic.flow import Flow, FlowType


class MahoutController:
    """In-process controller used by the discrete-event simulator."""

    def __init__(self, network):
        self.network = network
        self.active_flows: Dict[str, Flow] = {}
        self.elephant_flows: Dict[str, Flow] = {}
        self.mice_flows: Dict[str, Flow] = {}
        self.last_decisions: Dict[str, RoutingDecision] = {}

    # ------------------------------------------------------------------
    # Event-driven controller API
    # ------------------------------------------------------------------
    def handle_flow_arrival(self, flow: Flow) -> Optional[RoutingDecision]:
        """Process a FLOW_START event.

        Mice use static ECMP.  A newly-arrived elephant is added to the
        active elephant set and Algorithm 2 is run over the complete set,
        exactly as the paper's offline increasing-first-fit procedure
        expects.
        """
        self.active_flows[flow.flow_id] = flow

        if flow.flow_type == FlowType.MICE:
            path = route_mice_flow(self.network, flow)
            flow.current_path = path
            self.network.place_flow_on_path(flow.flow_id, path, flow.rate_bps)
            self.mice_flows[flow.flow_id] = flow
            # A new mouse changes the authoritative link load.  Existing
            # elephants are therefore re-evaluated against the new state.
            if self.elephant_flows:
                self.reroute_elephants()
            return None

        self.elephant_flows[flow.flow_id] = flow
        self.reroute_elephants()
        return self.last_decisions.get(flow.flow_id)

    def handle_flow_departure(self, flow_id: str) -> None:
        """Process a FLOW_END event and release the flow's path load."""
        flow = self.active_flows.pop(flow_id, None)
        if flow is None:
            return

        if flow.current_path:
            self.network.remove_flow_from_path(flow.flow_id, flow.current_path)

        self.mice_flows.pop(flow_id, None)
        was_elephant = self.elephant_flows.pop(flow_id, None) is not None
        flow.current_path = None

        # Removing an elephant can make a different path preferable for
        # the remaining elephants, so rerun Algorithm 2 for the complete
        # remaining elephant set.
        if self.elephant_flows:
            self.reroute_elephants()

    def reroute_elephants(self) -> Dict[str, RoutingDecision]:
        """Run Algorithm 2 over all currently active elephants."""
        if not self.elephant_flows:
            self.last_decisions = {}
            return {}

        specs: List[ElephantFlowSpec] = [
            from_flow(flow) for flow in self.elephant_flows.values()
        ]
        decisions = increasing_first_fit(specs, self.network)

        # Copy the selected paths back to the simulator's Flow objects.
        for flow_id, decision in decisions.items():
            flow = self.elephant_flows[flow_id]
            flow.current_path = list(decision.new_path)

        self.last_decisions = decisions
        return decisions

    # ------------------------------------------------------------------
    # Compatibility helpers for the event simulator
    # ------------------------------------------------------------------
    def route_flow(self, flow: Flow) -> List[str]:
        """Return the flow's current path after it has been admitted."""
        if flow.current_path is None:
            self.handle_flow_arrival(flow)
        return list(flow.current_path or [])
