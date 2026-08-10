# Mahout Simulation (NetworkX-based prototype)

Maps directly onto the Mahout paper's mechanism and your topology document's matrices.

## Files
- `topology.py` — builds the network as a NetworkX graph; exposes A/C/M/U matrices.
  `build_simple_topology()` = your 5-switch/2-host doc example.
  `build_fattree_like(...)` = parametrized bigger topology (default: 16 hosts, 20 switches: 8 edge/8 agg/4 core).
- `flow.py` — bimodal mice/elephant traffic generator (90%/10% flow-count split).
- `shim.py` — end-host shim layer: Algorithm 1 from the paper (threshold + tag period, DSCP 000011).
- `switch_flowtable.py` — per-switch flow table: 2 default entries (send-to-controller on DSCP match, ECMP fallback) + higher-priority elephant-specific entries installed by the controller.
- `controller.py` — Mahout controller: only sees tagged (elephant) flows, computes least-congested path among candidate paths, installs flow-specific entries, updates the load matrix M.
- `simulator.py` — the real-time-ish tick loop wiring everything together. Run directly for a text trace.
- `visualize_live.py` — live matplotlib dashboard: network graph colored by link utilization + rolling utilization/mice/elephant time series. Best for supervisor demos.

## Running
```bash
pip install networkx matplotlib numpy
python simulator.py          # text trace
python visualize_live.py     # live graphical dashboard
```

## Switching topology size
In `simulator.py` or `visualize_live.py`, swap:
```python
topo = build_simple_topology()
```
for:
```python
topo = build_fattree_like(n_edge=8, n_agg=8, n_core=4, hosts_per_edge=2)
```
Every downstream module (shim, controller, switch tables) is topology-agnostic — nothing else needs to change.

## What's simplified vs. the paper (call these out to your supervisor as "next steps")
- ECMP is a hash-based stand-in, not a real switch ECMP implementation.
- Path enumeration uses `networkx.shortest_simple_paths` (fine for small/medium graphs; for a full production-size fat-tree you'd cap this more aggressively or restrict to k-shortest).
- No explicit ingress port / 12-tuple matching — flow identity is a synthetic `flow_id`. Fine for algorithmic validation, not for a wire-format-accurate simulation.
- Controller placement is greedy-online (decide as elephants arrive) rather than the paper's periodic offline increasing-first-fit (Algorithm 2) — both are valid; add a periodic global re-optimization pass if you want to reproduce Algorithm 2 exactly.

## Path to "real datacenter traffic" later
See the tool suggestions in the chat response — Mininet + Ryu/POX/ONOS is the natural next stage once this NetworkX model is validated, since it gets you real OpenFlow flow tables and real packets instead of the abstractions here.
