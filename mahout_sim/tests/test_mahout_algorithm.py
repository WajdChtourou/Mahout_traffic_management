"""Tests for Mahout Algorithm 2 and its event-driven controller integration."""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from controller.mahout_algorithm import (
    ElephantFlowSpec, PathEnumerationStrategy,
    calculate_path_bandwidth, calculate_path_load, compute_congestion,
    get_candidate_paths, increasing_first_fit, sort_elephant_flows,
)
from controller.mahout_controller import MahoutController
from network.network import Network
from topology.fat_tree import FatTreeConfig, FatTreeTopology
from traffic.flow import Flow, FlowType, DSCP_ELEPHANT_MARK, DSCP_UNMARKED


def build_network():
    return Network(FatTreeTopology(FatTreeConfig(k=4)))


def build_controller():
    return MahoutController(build_network())


def make_flow(flow_id, src, dst, rate_bps, elephant=True):
    return Flow(
        flow_id=flow_id, source_host=src, destination_host=dst,
        protocol="TCP", source_port=5000, destination_port=80,
        size_bytes=20_000_000, rate_bps=rate_bps, start_time=0.0,
        duration=10.0,
        dscp=DSCP_ELEPHANT_MARK if elephant else DSCP_UNMARKED,
        flow_type=FlowType.ELEPHANT if elephant else FlowType.MICE,
    )


def test_path_bandwidth_and_load_use_bottleneck_link():
    net = build_network()
    path = net.all_shortest_paths("h0", "h8")[0]
    links = net.path_links(path)
    links[0].add_flow_load("background", 3e9)
    assert calculate_path_bandwidth(links) == min(l.capacity_bps for l in links)
    assert calculate_path_load(links) == links[0].current_load_bps
    assert compute_congestion(1e9, links) == (1e9 + links[0].current_load_bps) / min(l.capacity_bps for l in links)


def test_sort_elephant_flows_is_largest_first():
    flows = [
        ElephantFlowSpec("f1", "h0", "h8", 1e9),
        ElephantFlowSpec("f2", "h0", "h9", 4e9),
        ElephantFlowSpec("f3", "h0", "h10", 2e9),
    ]
    assert [f.flow_id for f in sort_elephant_flows(flows)] == ["f2", "f3", "f1"]


def test_sort_elephant_flows_criterion_is_configurable():
    flows = [ElephantFlowSpec("f1", "h0", "h8", 1e9), ElephantFlowSpec("f2", "h0", "h9", 4e9)]
    assert [f.flow_id for f in sort_elephant_flows(flows, key=lambda f: -f.rate_bps)] == ["f1", "f2"]


def test_lowest_congestion_candidate_is_selected():
    net = build_network()
    candidates = get_candidate_paths(net, "h0", "h8")
    assert len(candidates) == 4
    for i, path in enumerate(candidates[1:]):
        net.path_links(path)[2].add_flow_load(f"bg{i}", 8e9)
    decisions = increasing_first_fit([ElephantFlowSpec("f1", "h0", "h8", 1e9)], net)
    assert decisions["f1"].new_path == candidates[0]
    assert decisions["f1"].selected_congestion == min(decisions["f1"].candidate_congestion)


def test_old_elephant_loads_are_removed_before_recompute():
    net = build_network()
    path = net.all_shortest_paths("h0", "h8")[0]
    f1, f2 = 4e9, 2e9
    net.place_flow_on_path("f1", path, f1)
    net.place_flow_on_path("f2", path, f2)
    flows = [
        ElephantFlowSpec("f1", "h0", "h8", f1, current_path=path),
        ElephantFlowSpec("f2", "h0", "h8", f2, current_path=path),
    ]
    decisions = increasing_first_fit(flows, net)
    idx = decisions["f1"].candidate_paths.index(path)
    expected = f1 / net.path_links(path)[0].capacity_bps
    assert abs(decisions["f1"].candidate_congestion[idx] - expected) < 1e-9


def test_batch_algorithm_can_reroute_existing_elephant():
    net = build_network()
    existing_candidates = get_candidate_paths(net, "h0", "h8")
    best_path = existing_candidates[0]
    net.place_flow_on_path("f_existing", best_path, 2e9)
    increasing_first_fit([
        ElephantFlowSpec("f_existing", "h0", "h8", 2e9, current_path=best_path)
    ], net)

    decisions = increasing_first_fit([
        ElephantFlowSpec("f_existing", "h0", "h8", 2e9, current_path=best_path),
        ElephantFlowSpec("f_new", "h1", "h9", 9e9),
    ], net)
    assert decisions["f_new"].new_path in get_candidate_paths(net, "h1", "h9")
    assert decisions["f_existing"].new_path in existing_candidates


def test_selected_paths_have_consistent_per_flow_loads():
    net = build_network()
    flows = [
        ElephantFlowSpec("f1", "h0", "h8", 3e9),
        ElephantFlowSpec("f2", "h1", "h9", 2e9),
        ElephantFlowSpec("f3", "h2", "h10", 1e9),
    ]
    decisions = increasing_first_fit(flows, net)
    selected_links = set()
    for flow in flows:
        path = decisions[flow.flow_id].new_path
        for link in net.path_links(path):
            selected_links.add(link.link_id)
            assert link._flow_loads[flow.flow_id] == flow.rate_bps
    for link in net.links.values():
        if link.link_id not in selected_links:
            assert all(flow.flow_id not in link._flow_loads for flow in flows)


def test_candidate_strategy_is_configurable():
    net = build_network()
    default = get_candidate_paths(net, "h0", "h8")
    explicit = get_candidate_paths(net, "h0", "h8", strategy=PathEnumerationStrategy.ECMP_SHORTEST)
    assert sorted(default) == sorted(explicit)
    bounded = get_candidate_paths(net, "h0", "h8", strategy=PathEnumerationStrategy.K_SHORTEST, k=3)
    assert len(bounded) <= 3


def test_controller_routes_mice_with_ecmp_and_elephants_with_algorithm_2():
    ctrl = build_controller()
    mice = make_flow("mice", "h0", "h1", 10e6, elephant=False)
    elephant = make_flow("elephant", "h0", "h8", 1e9, elephant=True)

    ctrl.handle_flow_arrival(mice)
    decision = ctrl.handle_flow_arrival(elephant)

    assert mice.current_path in ctrl.network.all_shortest_paths("h0", "h1")
    assert elephant.current_path in ctrl.network.all_shortest_paths("h0", "h8")
    assert decision is not None
    assert set(ctrl.elephant_flows) == {"elephant"}
    assert set(ctrl.mice_flows) == {"mice"}
