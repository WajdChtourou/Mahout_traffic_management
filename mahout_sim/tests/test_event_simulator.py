"""Integration tests for the flow-level, event-based simulator."""
from __future__ import annotations

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from controller.mahout_controller import MahoutController
from network.network import Network
from simulation.engine import SimulationEngine
from simulation.events import EventType
from simulation.simulator import FlowLevelSimulator
from topology.fat_tree import FatTreeConfig, FatTreeTopology
from traffic.flow import Flow, FlowType


def build_simulator():
    net = Network(FatTreeTopology(FatTreeConfig(k=4)))
    return net, FlowLevelSimulator(net, MahoutController(net))


def make_flow(flow_id, start_time, size_bytes, elephant):
    rate = 1e9 if elephant else 10e6
    return Flow(
        flow_id=flow_id,
        source_host="h0",
        destination_host="h8" if elephant else "h1",
        protocol="TCP",
        source_port=5000 + int(start_time),
        destination_port=80,
        size_bytes=size_bytes,
        rate_bps=rate,
        start_time=start_time,
        duration=size_bytes * 8 / rate,
        flow_type=FlowType.ELEPHANT if elephant else FlowType.MICE,
    )


def test_engine_processes_events_in_timestamp_order():
    engine = SimulationEngine()
    seen = []
    engine.schedule_at(2.0, EventType.FLOW_START, lambda: seen.append(engine.now))
    engine.schedule_at(1.0, EventType.FLOW_START, lambda: seen.append(engine.now))
    engine.run()
    assert seen == [1.0, 2.0]


def test_flow_simulator_schedules_arrivals_and_completions():
    net, sim = build_simulator()
    flows = [
        make_flow("m1", 0.0, 100_000, False),
        make_flow("e1", 0.5, 5_000_000, True),
    ]
    sim.add_flows(flows)
    results = sim.run()

    assert set(results) == {"m1", "e1"}
    assert results["m1"].end_time > results["m1"].start_time
    assert results["e1"].end_time > results["e1"].start_time
    assert sim.engine.now >= results["e1"].end_time
    assert sim.active == {}


def test_event_simulator_routes_mice_and_elephants_differently():
    net, sim = build_simulator()
    mice = make_flow("m1", 0.0, 100_000, False)
    elephant = make_flow("e1", 0.0, 5_000_000, True)
    sim.add_flows([mice, elephant])
    sim.run()

    assert sim.results["m1"].flow_type == "mice"
    assert sim.results["e1"].flow_type == "elephant"
    assert sim.results["m1"].path in net.all_shortest_paths("h0", "h1")
    assert sim.results["e1"].path in net.all_shortest_paths("h0", "h8")


def test_flow_end_releases_all_link_loads():
    net, sim = build_simulator()
    sim.add_flows([make_flow("e1", 0.0, 5_000_000, True)])
    sim.run()
    assert all(not link._flow_loads for link in net.links.values())
