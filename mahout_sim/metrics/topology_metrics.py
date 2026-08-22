"""
Topology metrics and reporting helpers.

Small utilities for printing human-readable summaries of the topology
and traffic, and for computing simple structural metrics (degree
distribution, path counts, etc). Kept separate from FatTreeTopology
itself so that "how do I describe this topology" stays decoupled from
"how do I build this topology".
"""

from __future__ import annotations

from collections import Counter
from typing import List

from entities.switch import SwitchType
from network.network import Network
from traffic.flow import Flow, FlowType


def degree_distribution(network: Network) -> Counter:
    """Return a Counter of {degree: number_of_nodes_with_that_degree}."""
    graph = network.topology.graph
    return Counter(dict(graph.degree()).values())


def switch_type_counts(network: Network) -> Counter:
    return Counter(sw.switch_type.value for sw in network.switches.values())


def print_topology_report(network: Network) -> None:
    print("=" * 70)
    print("TOPOLOGY REPORT")
    print("=" * 70)
    print(network.summary())
    print()

    print("Switch breakdown:")
    for switch_type, count in sorted(switch_type_counts(network).items()):
        print(f"  {switch_type:>12}: {count}")
    print()

    print("Degree distribution (node degree -> count of nodes):")
    for degree, count in sorted(degree_distribution(network).items()):
        print(f"  degree {degree}: {count} nodes")
    print()

    errors = network.validate()
    if errors:
        print(f"VALIDATION FAILED ({len(errors)} issue(s)):")
        for e in errors:
            print(f"  - {e}")
    else:
        print("VALIDATION PASSED: topology matches expected k-ary fat-tree structure.")
    print("=" * 70)


def print_sample_paths(network: Network, pairs: List[tuple]) -> None:
    print("SAMPLE SHORTEST PATHS")
    print("-" * 70)
    for src, dst in pairs:
        path = network.shortest_path(src, dst)
        all_paths = network.all_shortest_paths(src, dst)
        print(f"  {src} -> {dst}: {' -> '.join(path)}")
        print(f"      ({len(all_paths)} equal-cost ECMP candidate path(s), hop count={len(path) - 1})")
    print("-" * 70)


def print_flow_summary(flows: List[Flow]) -> None:
    print("GENERATED FLOWS")
    print("-" * 70)
    mice = [f for f in flows if f.flow_type == FlowType.MICE]
    elephants = [f for f in flows if f.flow_type == FlowType.ELEPHANT]
    print(f"  Total flows: {len(flows)}  (mice={len(mice)}, elephants={len(elephants)})")
    print()
    for f in flows:
        print(f"  {f}")
    print("-" * 70)
