"""Entry point for the flow-level, event-based Mahout simulator.

Run from the project root:
    python -m simulation.main

This phase deliberately has no Mininet, ONOS, OpenFlow sockets, packet
transport, or network transport communication.  Flows are the simulation units.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from controller.mahout_controller import MahoutController
from metrics.topology_metrics import print_topology_report, print_flow_summary
from network.network import Network
from simulation.simulator import FlowLevelSimulator
from topology.fat_tree import FatTreeConfig, FatTreeTopology
from traffic.generator import DEFAULT_ELEPHANT_THRESHOLD_BYTES, FlowGenerator


def build_network(k: int = 4, link_capacity_gbps: float = 1.0) -> Network:
    """Build the 1-Gbps-link Clos/Fat-Tree used by the flow simulator."""
    config = FatTreeConfig(
        k=k,
        link_capacity_bps=link_capacity_gbps * 1e9,
    )
    return Network(FatTreeTopology(config))


def main() -> int:
    network = build_network(k=4, link_capacity_gbps=1.0)
    controller = MahoutController(network)
    simulator = FlowLevelSimulator(
        network,
        controller,
        host_nic_capacity_bps=1e9,
    )

    print("=== Mahout flow-level event-based simulation ===")
    print_topology_report(network)
    print()
    print(
        "Elephant threshold: "
        f"{DEFAULT_ELEPHANT_THRESHOLD_BYTES / (1024 * 1024):.0f} MB"
    )
    print()

    generator = FlowGenerator(network, seed=42)
    flows = generator.generate_flows(count=20, start_time_spread=5.0)

    # Explicit flows make the demo contain both mice and elephants and,
    # importantly, create overlapping elephants so Algorithm 2 operates
    # on a non-trivial set rather than one flow at a time.
    flows.extend([
        generator.generate_flow(
            source_host="h0", destination_host="h8",
            size_bytes=100 * 1024 * 1024, start_time=0.0,
        ),
        generator.generate_flow(
            source_host="h1", destination_host="h9",
            size_bytes=80 * 1024 * 1024, start_time=0.2,
        ),
        generator.generate_flow(
            source_host="h2", destination_host="h10",
            size_bytes=60 * 1024 * 1024, start_time=0.4,
        ),
    ])
    flows.sort(key=lambda f: f.start_time)

    print_flow_summary(flows)
    print()

    simulator.add_flows(flows)
    results = simulator.run()

    print("=== Completed flows ===")
    for result in sorted(results.values(), key=lambda r: r.end_time):
        print(
            f"{result.flow_id:>8}  {result.flow_type:8}  "
            f"start={result.start_time:8.3f}s  "
            f"end={result.end_time:8.3f}s  "
            f"FCT={result.completion_time:8.3f}s  "
            f"path={' -> '.join(result.path)}"
        )

    print()
    print("=== Event-based simulation summary ===")
    print(f"Events remaining:       {simulator.engine.pending_events}")
    print(f"Completed flows:        {len(results)}")
    print(f"Throughput samples:     {len(simulator.throughput_samples)}")
    print(
        "Peak link utilization:  "
        f"{simulator.peak_link_utilization:.2%}"
    )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
