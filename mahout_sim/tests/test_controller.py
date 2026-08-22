"""Tests for the event-driven Mahout controller.

The controller is intentionally tested through FLOW_START/FLOW_END style
calls.  There is no PacketIn/WebSocket dependency in the numerical simulator.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from controller.mahout_controller import MahoutController
from network.network import Network
from topology.fat_tree import FatTreeConfig, FatTreeTopology
from traffic.flow import Flow, FlowType, DSCP_ELEPHANT_MARK, DSCP_UNMARKED


def build_controller() -> MahoutController:
    return MahoutController(Network(FatTreeTopology(FatTreeConfig(k=4))))


def make_flow(flow_id, src="h0", dst="h8", *, elephant=True, rate_bps=1e9,
              size_bytes=20_000_000, start_time=0.0):
    return Flow(
        flow_id=flow_id,
        source_host=src,
        destination_host=dst,
        protocol="TCP",
        source_port=5000,
        destination_port=80,
        size_bytes=size_bytes,
        rate_bps=rate_bps,
        start_time=start_time,
        duration=size_bytes * 8 / rate_bps,
        dscp=DSCP_ELEPHANT_MARK if elephant else DSCP_UNMARKED,
        flow_type=FlowType.ELEPHANT if elephant else FlowType.MICE,
    )


def test_controller_starts_with_empty_event_state():
    ctrl = build_controller()
    assert ctrl.active_flows == {}
    assert ctrl.elephant_flows == {}
    assert ctrl.mice_flows == {}


def test_mice_arrival_uses_ecmp_and_not_mahout():
    ctrl = build_controller()
    flow = make_flow("m1", src="h0", dst="h1", elephant=False, rate_bps=10e6)

    decision = ctrl.handle_flow_arrival(flow)

    assert decision is None
    assert flow.current_path in ctrl.network.all_shortest_paths("h0", "h1")
    assert "m1" in ctrl.active_flows
    assert "m1" in ctrl.mice_flows
    assert "m1" not in ctrl.elephant_flows


def test_elephant_arrival_invokes_algorithm_2_and_selects_candidate_path():
    ctrl = build_controller()
    candidates = ctrl.network.all_shortest_paths("h0", "h8")

    # Make every candidate except the first one unattractive.
    for i, path in enumerate(candidates[1:]):
        ctrl.network.path_links(path)[2].add_flow_load(f"bg{i}", 8e9)

    flow = make_flow("e1")
    decision = ctrl.handle_flow_arrival(flow)

    assert decision is not None
    assert flow.current_path == candidates[0]
    assert decision.new_path == candidates[0]
    assert "e1" in ctrl.elephant_flows
    assert "e1" in ctrl.active_flows


def test_multiple_elephants_are_routed_as_a_batch():
    ctrl = build_controller()
    first = make_flow("e1", src="h0", dst="h8", rate_bps=2e9)
    second = make_flow("e2", src="h1", dst="h9", rate_bps=1e9)

    ctrl.handle_flow_arrival(first)
    ctrl.handle_flow_arrival(second)

    assert set(ctrl.elephant_flows) == {"e1", "e2"}
    assert set(ctrl.last_decisions) == {"e1", "e2"}
    assert first.current_path in ctrl.network.all_shortest_paths("h0", "h8")
    assert second.current_path in ctrl.network.all_shortest_paths("h1", "h9")


def test_elephant_departure_releases_load_and_updates_state():
    ctrl = build_controller()
    flow = make_flow("e1")
    ctrl.handle_flow_arrival(flow)
    path = list(flow.current_path)

    assert any(link._flow_loads.get("e1") for link in ctrl.network.path_links(path))

    ctrl.handle_flow_departure("e1")

    assert "e1" not in ctrl.active_flows
    assert "e1" not in ctrl.elephant_flows
    assert flow.current_path is None
    assert all("e1" not in link._flow_loads for link in ctrl.network.path_links(path))


def test_departing_elephant_causes_remaining_elephants_to_be_recomputed():
    ctrl = build_controller()
    first = make_flow("e1", src="h0", dst="h8", rate_bps=2e9)
    second = make_flow("e2", src="h1", dst="h9", rate_bps=1e9)
    ctrl.handle_flow_arrival(first)
    ctrl.handle_flow_arrival(second)

    ctrl.handle_flow_departure("e1")

    assert set(ctrl.elephant_flows) == {"e2"}
    assert set(ctrl.last_decisions) == {"e2"}
    assert second.current_path in ctrl.network.all_shortest_paths("h1", "h9")


def test_route_flow_is_idempotent_for_already_routed_flow():
    ctrl = build_controller()
    flow = make_flow("e1")
    first = ctrl.route_flow(flow)
    second = ctrl.route_flow(flow)
    assert first == second
    assert len(ctrl.active_flows) == 1


def test_mice_and_elephant_can_coexist_and_both_contribute_to_link_load():
    ctrl = build_controller()
    mouse = make_flow("m1", src="h0", dst="h8", elephant=False, rate_bps=100e6)
    elephant = make_flow("e1", src="h1", dst="h9", elephant=True, rate_bps=1e9)

    ctrl.handle_flow_arrival(mouse)
    ctrl.handle_flow_arrival(elephant)

    assert mouse.current_path is not None
    assert elephant.current_path is not None
    loaded_ids = {
        flow_id
        for link in ctrl.network.links.values()
        for flow_id in link._flow_loads
    }
    assert {"m1", "e1"}.issubset(loaded_ids)
