# Mahout Datacenter Traffic Management Simulator — Phase 4

**Phase 4 (this delivery) adds the actual Mahout routing algorithm** on top
of Phases 1-3's topology, switch pipeline, and controller/telemetry
scaffolding:

- `controller/mahout_algorithm.py` — Algorithm 2, "offline increasing first
  fit", implemented verbatim (sort flows, reverse, remove old link loads,
  then greedily place largest-first onto the least-congested candidate
  path). `flow.rate`, `link.load`, `path.load`, and `path.bandwidth` are
  each explicitly defined and documented there; `path.load`/`path.bandwidth`
  are isolated in `calculate_path_load`/`calculate_path_bandwidth` so that
  aggregation can be swapped without touching the algorithm itself.
  Candidate s-t paths come from `get_candidate_paths` (configurable
  strategy: `ECMP_SHORTEST` by default, or `K_SHORTEST`), with computational
  complexity documented inline.
- `controller/ecmp_routing.py` — the separate ECMP module mice flows use;
  never touches link load or congestion state.
- `MahoutController.route_flow(flow)` dispatches mice → ECMP, elephant →
  Mahout; `MahoutController.reroute_elephant_flows()` is the true
  "offline" batch entry point, recomputing paths for every currently
  active elephant flow together (so a new large flow can push an existing
  one onto a different path).
- `tests/test_mahout_algorithm.py` — the 7 deterministic Mahout-algorithm
  tests (lowest-congestion selection, old-load removal before recompute,
  new-flow-reroutes-existing-flow, mice-vs-elephant routing, link-load
  consistency, capacity constraints) plus coverage of flow ordering and
  candidate-path enumeration.

No Mininet, no ONOS, no packet-level buffers/queuing, and no invented
packet-loss model — exactly as scoped.

---

# Mahout Datacenter Traffic Management Simulator — Phase 1

A Python + NetworkX simulation foundation for reproducing the behavior described in
Curtis et al., *"Mahout: Low Overhead Datacenter Traffic Management using End
Host-Based Elephant Detection."*

**Phase 1 scope (this delivery):** k=4 Fat-Tree topology, explicit Host/Switch/Link
entities, flow-table data structures that mirror the paper's rule layout, and a
configurable flow generator with mice/elephant classification. **No** Mahout
controller algorithm, Mininet, ONOS, or real network I/O yet — those come in later
phases, on top of these same abstractions.

## Project layout

```
mahout_sim/
├── entities/            # Core domain objects (decoupled from NetworkX)
│   ├── host.py           - Host class
│   ├── switch.py         - Switch class (edge/aggregation/core)
│   └── link.py           - Link class (capacity, load, utilization)
├── switches/             # Switch-local data structures
│   └── flow_table.py     - FlowEntry, FlowTable, PortStats, FlowStats
├── topology/              # Topology construction
│   └── fat_tree.py       - FatTreeConfig, FatTreeTopology (builds + validates)
├── network/               # Backend-agnostic network facade
│   └── network.py        - Network class (paths, load placement, reporting)
├── traffic/                # Traffic model
│   ├── flow.py            - Flow, FlowType, DSCP constants
│   └── generator.py       - FlowGenerator (mice/elephant classification)
├── metrics/                 # Reporting / introspection helpers
│   └── topology_metrics.py
├── simulation/                # Entry point
│   └── main.py
└── tests/
    └── test_topology.py    - 14 validation tests
```

No `controller/` module is included yet — the Mahout controller algorithm
(elephant-flow signaling, least-congested-path selection, flow-specific rule
installation, periodic stats polling) is explicitly out of scope for Phase 1, so an
empty placeholder package was intentionally omitted rather than created for show.
The pieces it will need are already in place: `switches/flow_table.py`'s
`FlowRulePriority` enum, `Network.all_shortest_paths` for ECMP/least-congested-path
candidates, and `Link.residual_bandwidth` for congestion-aware path selection.

## Running it

```bash
cd mahout_sim
python -m simulation.main      # build topology, validate, generate flows, show link load
python -m pytest tests/ -v     # run the 14-test validation suite
```

## Class-by-class explanation

### `entities/host.py` — `Host`
A dataclass representing an end host: `host_id`, `edge_switch_id` (which ToR it's
plugged into), `port_on_edge_switch`, `pod`, plus auto-derived `mac`/`ip` for
readability. Carries a `dscp_shim_enabled` flag as a placeholder for Phase 2's
end-host elephant-detection shim — Phase 1 doesn't run the shim logic itself, but the
attribute exists so hosts are already "shaped" for it.

### `entities/switch.py` — `Switch`, `SwitchType`
A dataclass for a fat-tree switch (`EDGE` / `AGGREGATION` / `CORE`). Holds:
- `ports: Dict[int, str]` — port number → neighbor node ID
- `flow_table: FlowTable` — the Mahout-style rule container (empty until Phase 2)
- `port_stats: Dict[int, PortStats]` — per-port counters
- `flow_stats: Dict[str, FlowStats]` — per-flow counters

`attach_port`/`next_free_port` model how a real switch's port table fills up as
links are wired to it.

### `entities/link.py` — `Link`
A dataclass for one link: `capacity_bps`, `propagation_delay_s`, `current_load_bps`,
and the two derived properties requested:
```python
utilization = load / capacity
residual_bandwidth = capacity - load
```
Load is tracked per-flow internally (`add_flow_load`/`remove_flow_load`) so multiple
flows can share a link and be removed independently when they complete, without the
class needing to know anything about routing or congestion control.

### `switches/flow_table.py` — `FlowRulePriority`, `RuleAction`, `FlowMatch`, `FlowEntry`, `FlowTable`, `PortStats`, `FlowStats`
Implements the paper's flow table layout as data structures only (no matching engine
yet):
1. `FLOW_SPECIFIC_ELEPHANT` (highest priority) — per-flow rule the controller
   installs after choosing a least-congested path; its `FlowMatch.dscp` is `None`
   (wildcarded) once installed, matching the paper's description of avoiding repeat
   controller round-trips for the same flow.
2. `DSCP_TO_CONTROLLER` — matches the elephant DSCP mark, action
   `SEND_TO_CONTROLLER`.
3. `NORMAL_ECMP` — static ECMP rule for everything else.
4. `DEFAULT` — lowest-priority catch-all.

`FlowTable` keeps entries sorted by priority so a future matching engine can walk
them top-down like a real flow table.

### `topology/fat_tree.py` — `FatTreeConfig`, `FatTreeTopology`
`FatTreeConfig` derives all the k-ary fat-tree counts (`total_hosts`,
`total_switches`, `total_links`, etc.) from a single parameter `k`, so the topology
size is never hard-coded elsewhere. `FatTreeTopology` builds the topology:
- Core switches first, grouped into `k/2` "groups" of `k/2` switches each, using the
  canonical fat-tree wiring rule (aggregation switch *i* in each pod connects to
  core group *i*) — this is what guarantees full any-pod-to-any-pod connectivity
  and multiple ECMP paths.
- Then, per pod: edge switches, aggregation switches, edge↔host links, and a full
  edge↔aggregation mesh within the pod.

It wraps a `networkx.Graph` purely as a computational backend (for shortest paths /
connectivity checks), while all semantic state lives in `self.hosts`,
`self.switches`, `self.links` — explicit objects, not bare NetworkX node attributes.

`validate()` runs the exact checks requested: node/link counts, no duplicate links,
every host on an edge switch, every edge switch on the right aggregation switches
(same pod), every aggregation switch on the right core switches, every core switch
reaching every pod exactly once, and overall graph connectivity.

### `network/network.py` — `Network`
The facade the rest of the simulator should use instead of touching
`FatTreeTopology`/NetworkX directly — this is the seam that will let a future phase
swap in a different backend (e.g. a live ONOS topology view) without changing
calling code. Provides `shortest_path`, `all_shortest_paths` (the ECMP/least-
congested-path candidate set), `path_links`, and load placement
(`place_flow_on_path`/`remove_flow_from_path`).

### `traffic/flow.py` — `Flow`, `FlowType`
A dataclass with exactly the fields requested (`flow_id`, `source_host`,
`destination_host`, `protocol`, ports, `size_bytes`, `rate_bps`, `start_time`,
`duration`, `dscp`, `flow_type`, `current_path`). `mark_as_elephant()` sets
`flow_type = ELEPHANT` and stamps the DSCP elephant codepoint, modeling what the
end-host shim would do in a real deployment.

### `traffic/generator.py` — `FlowGenerator`
Generates flows between random (or specified) host pairs. `classify_flow()` applies
a configurable byte-size threshold (`DEFAULT_ELEPHANT_THRESHOLD_BYTES = 10 MB`) as a
stand-in for the shim's runtime detection — Phase 2 can replace this single method
with time-windowed detection without touching anything else. `generate_flows()`
produces a batch of flows with staggered start times.

### `metrics/topology_metrics.py`
Pure reporting functions (`print_topology_report`, `print_sample_paths`,
`print_flow_summary`, degree-distribution/switch-count helpers) — kept separate from
topology construction so "how do I describe this" doesn't get tangled with "how do I
build this."

### `simulation/main.py`
Entry point: builds the k=4 fat-tree, prints the topology report (which includes
validation), prints sample shortest paths (including one that crosses the core, to
show ECMP fan-out), generates test flows, places them on their shortest paths, and
reports resulting link utilization.

## How this maps to a real datacenter / future ONOS deployment

| Simulator concept | Real-world equivalent |
|---|---|
| `Host` | A physical/virtual server, with the Mahout shim as a kernel module or vSwitch hook |
| `Switch` (edge/agg/core) | ToR, aggregation, and spine/core switches — later, OVS bridges under ONOS |
| `Link.capacity_bps` / `current_load_bps` | Negotiated interface speed / bytes read from OpenFlow port-stats or SNMP counters |
| `FlowTable` + `FlowEntry` | OpenFlow flow table entries pushed by an ONOS app |
| DSCP marking on `Flow` | The IP header DS field, set by the host shim, matched by an OpenFlow rule |
| `Network.all_shortest_paths` | The candidate path set a future Mahout controller app would rank by residual bandwidth before installing a flow-specific rule |
| NetworkX graph inside `FatTreeTopology` | Would be replaced/wrapped by ONOS's topology service in a real deployment |

## What's preserved as interfaces for Phase 2

- **`controller/` package (not yet created):** will consume `Network.all_shortest_paths`
  + `Link.residual_bandwidth` to implement least-congested-path selection, and will
  populate `Switch.flow_table` using the existing `FlowEntry`/`FlowRulePriority`
  types — no changes needed to `switches/flow_table.py` itself.
- **`FlowGenerator.classify_flow`:** currently a size threshold; Phase 2 can swap in
  time-windowed/byte-rate detection to mirror the shim's real runtime behavior
  without changing `generate_flow`/`generate_flows` callers.
- **`Network` facade:** deliberately the only thing other modules import from for
  topology/path/load operations, so the NetworkX backend can be swapped (e.g. for a
  live ONOS/Mininet topology) without touching traffic or (future) controller code.
- **`Switch.port_stats` / `Switch.flow_stats`:** already shaped like OpenFlow
  `OFPMP_PORT_STATS`/`OFPMP_FLOW` replies so a later "periodic stats polling" loop
  (item 9 in the Mahout architecture) can populate them uniformly whether the
  backend is this simulator or a real switch.
- **`Flow.current_path`:** already present so the controller can record/update the
  path it installed for an elephant flow.

## Current simulation architecture: flow-level event-based Mahout

The current implementation is intentionally a **numerical, flow-level,
discrete-event simulator**. WebSockets, real sockets, Mininet, ONOS, and
packet-level controller transport are not used in this phase.

The simulation unit is a `Flow`. The event queue contains:

- `FLOW_START`: a new flow becomes active;
- `FLOW_END`: an active flow completes.

At a flow start or completion, the simulator recomputes the achieved rates of
all active flows. Mice are assigned one equal-cost path using ECMP and remain
on that path. Elephant flows are maintained by `MahoutController`; whenever
the elephant set changes, the controller calls `increasing_first_fit` over the
complete active elephant set. Algorithm 2 removes the old elephant loads,
orders elephants from largest to smallest rate, evaluates candidate paths with
`(flow.rate + path.load) / path.bandwidth`, and immediately places each selected
flow before processing the next one.

This is the intended bridge between the existing Algorithm 2 implementation and
the event-driven simulation model described in Section V-A of the Mahout paper.
