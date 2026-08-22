"""
Tests for the Phase 1 fat-tree topology and traffic model.

Run with:
    python -m pytest tests/ -v
from the project root (or `python tests/test_topology.py` for a
dependency-free run using plain asserts).
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from topology.fat_tree import FatTreeTopology, FatTreeConfig
from network.network import Network
from entities.switch import SwitchType
from traffic.generator import FlowGenerator
from traffic.flow import FlowType


def make_network(k: int = 4) -> Network:
    return Network(FatTreeTopology(FatTreeConfig(k=k)))


def test_host_count():
    net = make_network()
    assert len(net.hosts) == 16


def test_switch_count():
    net = make_network()
    assert len(net.switches) == 20
    edge = sum(1 for s in net.switches.values() if s.switch_type == SwitchType.EDGE)
    agg = sum(1 for s in net.switches.values() if s.switch_type == SwitchType.AGGREGATION)
    core = sum(1 for s in net.switches.values() if s.switch_type == SwitchType.CORE)
    assert edge == 8
    assert agg == 8
    assert core == 4


def test_link_count():
    net = make_network()
    assert len(net.links) == 48
    assert net.topology.graph.number_of_edges() == 48


def test_no_duplicate_links():
    net = make_network()
    pairs = set()
    for link in net.links.values():
        pair = frozenset((link.src_id, link.dst_id))
        assert pair not in pairs, f"duplicate link {pair}"
        pairs.add(pair)


def test_every_host_attached_to_edge_switch():
    net = make_network()
    for hid, host in net.hosts.items():
        edge_sw = net.switches[host.edge_switch_id]
        assert edge_sw.switch_type == SwitchType.EDGE
        assert edge_sw.ports[host.port_on_edge_switch].neighbor == hid


def test_edge_switch_connects_to_correct_aggregation_switches():
    net = make_network()
    for sw in net.switches.values():
        if sw.switch_type != SwitchType.EDGE:
            continue
        agg_neighbors = [
            p.neighbor for p in sw.ports.values()
            if p.neighbor in net.switches and net.switches[p.neighbor].switch_type == SwitchType.AGGREGATION
        ]
        assert len(agg_neighbors) == 2
        for aid in agg_neighbors:
            assert net.switches[aid].pod == sw.pod


def test_aggregation_switch_connects_to_appropriate_core_switches():
    net = make_network()
    for sw in net.switches.values():
        if sw.switch_type != SwitchType.AGGREGATION:
            continue
        core_neighbors = [
            p.neighbor for p in sw.ports.values()
            if p.neighbor in net.switches and net.switches[p.neighbor].switch_type == SwitchType.CORE
        ]
        assert len(core_neighbors) == 2


def test_core_switch_reaches_every_pod_exactly_once():
    net = make_network()
    for sw in net.switches.values():
        if sw.switch_type != SwitchType.CORE:
            continue
        pods = [net.switches[p.neighbor].pod for p in sw.ports.values()]
        assert len(pods) == 4
        assert len(set(pods)) == 4  # one connection per pod, no repeats


def test_topology_fully_connected():
    net = make_network()
    assert net.is_valid()
    assert net.validate() == []


def test_ecmp_path_count_across_pods():
    net = make_network()
    # h0 (pod 0) -> h8 (pod 2): should have k/2 = 2 equal-cost paths
    # via each of the aggregation-switch "groups" -- overall 2 * 2 = 4
    # equal length shortest paths exist between hosts in different pods
    # for a k=4 fat tree (2 choices of agg switch on each side).
    paths = net.all_shortest_paths("h0", "h8")
    assert len(paths) >= 2
    for p in paths:
        assert p[0] == "h0"
        assert p[-1] == "h8"


def test_link_capacity_configurable():
    cfg = FatTreeConfig(k=4, link_capacity_bps=40e9)
    net = Network(FatTreeTopology(cfg))
    for link in net.links.values():
        assert link.capacity_bps == 40e9


def test_link_utilization_and_residual_bandwidth():
    net = make_network()
    link = next(iter(net.links.values()))
    link.add_flow_load("test_flow", 2e9)
    assert link.current_load_bps == 2e9
    assert abs(link.utilization - (2e9 / link.capacity_bps)) < 1e-9
    assert abs(link.residual_bandwidth - (link.capacity_bps - 2e9)) < 1e-9
    link.remove_flow_load("test_flow")
    assert link.current_load_bps == 0


def test_flow_generator_classification_threshold():
    net = make_network()
    gen = FlowGenerator(net, elephant_threshold_bytes=1_000_000, seed=1)
    mice_flow = gen.generate_flow(size_bytes=999_999)
    elephant_flow = gen.generate_flow(size_bytes=1_000_000)
    assert mice_flow.flow_type == FlowType.MICE
    assert elephant_flow.flow_type == FlowType.ELEPHANT
    assert elephant_flow.dscp != 0  # elephant flows get DSCP-marked


def test_generate_multiple_flows_between_hosts():
    net = make_network()
    gen = FlowGenerator(net, seed=7)
    flows = gen.generate_flows(count=20)
    assert len(flows) == 20
    ids = {f.flow_id for f in flows}
    assert len(ids) == 20  # all unique
    for f in flows:
        assert f.source_host in net.hosts
        assert f.destination_host in net.hosts
        assert f.source_host != f.destination_host


if __name__ == "__main__":
    # Minimal dependency-free runner in case pytest isn't installed.
    import inspect
    this_module = sys.modules[__name__]
    test_fns = [
        obj for name, obj in inspect.getmembers(this_module)
        if name.startswith("test_") and inspect.isfunction(obj)
    ]
    passed, failed = 0, 0
    for fn in test_fns:
        try:
            fn()
            print(f"PASS: {fn.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"FAIL: {fn.__name__}: {e}")
            failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
