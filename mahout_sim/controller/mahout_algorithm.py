"""
Mahout Algorithm 2 -- "Offline increasing first fit".

Implements, exactly as formulated in Curtis et al., "Mahout: Low
Overhead Datacenter Traffic Management using End Host-Based Elephant
Detection", the elephant-flow path-selection algorithm:

    1. Sort the set F of elephant flows.
    2. Reverse the sorted order.
    3. For every elephant flow f:
           for every link l in f.path:
               l.load = l.load - f.rate
    4. For every elephant flow f:
           best_path.congest = infinity
           enumerate candidate s-t paths
           for each candidate path:
               congest = (f.rate + path.load) / path.bandwidth
           if congest < best_path.congest:
               select this path
    5. Return the selected path for every elephant flow.

This module is deliberately independent of the controller/telemetry
machinery (controller/mahout_controller.py) and of any single-flow
call convention (controller/path_selection.py): it operates on a plain
list of `ElephantFlowSpec` records and a `Network`, and returns a
`RoutingDecision` per flow. That keeps Algorithm 2 itself testable in
isolation (see tests/test_mahout_algorithm.py) and reusable both by:

  - `MahoutController.reroute_elephant_flows()` -- the true "offline"
    entry point: recompute paths for *every* currently active elephant
    flow at once, exactly as Algorithm 2 assumes.
  - `MahoutController`'s single-flow `path_selector` hook -- applying
    the same congestion formula (steps 3-4) to just the one
    newly-detected flow, for the common case of a PacketIn arriving
    for a flow that hasn't been through a batch pass yet.

WHY NOT DIJKSTRA / SHORTEST PATH / WIDEST PATH
------------------------------------------------
The paper's algorithm is a bin-packing heuristic (first-fit, processing
the largest items first) over a *fixed, enumerated* candidate path set,
not a shortest-path search over the whole graph. It never asks "what is
the least-cost path by some additive/multiplicative edge weight built
into the graph search itself" -- it asks "of these specific candidate
s-t paths (the fat-tree's ECMP-equal paths), which one has the lowest
*projected* congestion once this flow's rate is added to it". This
module preserves that formulation verbatim; it does not silently swap
in nx.shortest_path, nx.dijkstra_path, or a max-min "widest path"
search in its place.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, List, Optional, Sequence

import networkx as nx

from entities.link import Link

logger = logging.getLogger("mahout.algorithm")


# ======================================================================
# Flow representation
# ======================================================================
@dataclass
class ElephantFlowSpec:
    """The minimal, backend-agnostic view of an elephant flow that
    Algorithm 2 needs. Both `ElephantFlowRecord` (controller/state.py)
    and `Flow` (traffic/flow.py) can be adapted into this shape --
    see `from_elephant_flow_record` / `from_flow` below -- so the
    algorithm itself never has to import controller or traffic types.

    flow.rate
    ---------
    `rate_bps`: the flow's *offered* rate in bits/second -- for a
    detected elephant flow this is the controller's current estimate
    (e.g. `ElephantFlowRecord.rate_bps`, itself derived from observed
    bytes/time or polled flow stats), not a nominal/advertised rate.
    This is the quantity Algorithm 2 calls "f.rate".
    """

    flow_id: str
    src: str
    dst: str
    rate_bps: float
    current_path: Optional[List[str]] = None


def from_elephant_flow_record(record) -> ElephantFlowSpec:
    return ElephantFlowSpec(
        flow_id=record.flow_id, src=record.src, dst=record.dst,
        rate_bps=record.rate_bps, current_path=record.current_path,
    )


def from_flow(flow) -> ElephantFlowSpec:
    return ElephantFlowSpec(
        flow_id=flow.flow_id, src=flow.source_host, dst=flow.destination_host,
        rate_bps=flow.rate_bps, current_path=flow.current_path,
    )


# ======================================================================
# link.load / path.load / path.bandwidth -- explicit definitions
# ======================================================================
#
# link.load
# ---------
# `Link.current_load_bps` (entities/link.py): the sum of every flow's
# rate currently placed on that link, tracked per-flow so a single
# flow's contribution can be added/removed independently. This is the
# quantity Algorithm 2's step 3 subtracts `f.rate` from for each link
# on `f`'s (old) path, and it is exactly what a real switch's port
# counters would report as offered load.
#
# path.load / path.bandwidth
# ---------------------------
# The paper states the congestion formula
#     congest = (f.rate + path.load) / path.bandwidth
# but does not spell out how a *path's* load and bandwidth are
# aggregated from its individual links' loads and capacities. Per the
# task's instruction, that aggregation is isolated in the two
# functions below so it can be swapped without touching the algorithm.
#
# The definitions used here treat a path the way "available bandwidth"
# is conventionally defined for a path in networking (the same notion
# used by widest-path / bottleneck-bandwidth routing): a path's
# headroom is limited by its most-constrained (bottleneck) link, and a
# path's effective *load* for congestion-scoring purposes is the load
# on that same bottleneck link, since that is the hop that will
# saturate first. Concretely, the bottleneck link is the one with the
# LEAST residual bandwidth (capacity - load) among the path's links --
# NOT simply the link with the lowest nominal capacity. That
# distinction matters in this simulator specifically because every
# fat-tree link shares the same nominal capacity
# (`FatTreeConfig.link_capacity_bps`, 10 Gbps by default): picking
# "lowest capacity" among a set of equal-capacity links would tie-break
# arbitrarily (e.g. always the first link on the path) and never
# actually reflect which hop is congested. Picking "least residual
# bandwidth" correctly identifies the constraining hop whether link
# capacities are homogeneous (the common case here) or not.
#
#     bottleneck_link = argmin_over_path(link.capacity_bps - link.current_load_bps)
#     path.bandwidth  = bottleneck_link.capacity_bps
#     path.load       = bottleneck_link.current_load_bps
#
# so `congest = (f.rate + path.load) / path.bandwidth` is the
# projected utilization of the path's bottleneck link if `f` were
# placed on it -- the single number that determines whether the path
# can actually carry the flow without oversubscribing some hop.
#
# This is a deliberate modeling choice, not the only one consistent
# with the paper's pseudocode (an alternative would sum load/capacity
# across all hops); it is isolated here specifically so it can be
# swapped for that or any other aggregation without editing
# `increasing_first_fit` itself.
def _bottleneck_link(path_links: Sequence[Link]) -> Optional[Link]:
    if not path_links:
        return None
    return min(path_links, key=lambda link: link.capacity_bps - link.current_load_bps)


def calculate_path_bandwidth(path_links: Sequence[Link]) -> float:
    """path.bandwidth = capacity of the path's bottleneck link (the
    link with the least residual bandwidth). Returns 0.0 for an empty
    path (no bandwidth to speak of)."""
    bottleneck = _bottleneck_link(path_links)
    return bottleneck.capacity_bps if bottleneck is not None else 0.0


def calculate_path_load(path_links: Sequence[Link]) -> float:
    """path.load = current load on the path's bottleneck link (the
    same link identified by `calculate_path_bandwidth`), since that is
    the hop whose headroom actually gates the path. Returns 0.0 for an
    empty path."""
    bottleneck = _bottleneck_link(path_links)
    return bottleneck.current_load_bps if bottleneck is not None else 0.0


def compute_congestion(flow_rate_bps: float, path_links: Sequence[Link]) -> float:
    """congest = (f.rate + path.load) / path.bandwidth -- the paper's
    formula, verbatim, built from the two functions above so the
    aggregation definition stays swappable in one place."""
    bandwidth = calculate_path_bandwidth(path_links)
    load = calculate_path_load(path_links)
    if bandwidth <= 0:
        return float("inf")
    return (flow_rate_bps + load) / bandwidth


# ======================================================================
# Candidate s-t path enumeration
# ======================================================================
class PathEnumerationStrategy(Enum):
    """How `get_candidate_paths` builds the candidate set for a
    (src, dst) pair. Configurable per the task's requirement that the
    candidate-path strategy not be hard-coded to one approach."""

    ECMP_SHORTEST = "ecmp_shortest"   # all equal-cost (min hop-count) paths
    K_SHORTEST = "k_shortest"         # up to `k` shortest simple paths, any cost


def get_candidate_paths(
    network,
    src: str,
    dst: str,
    strategy: PathEnumerationStrategy = PathEnumerationStrategy.ECMP_SHORTEST,
    k: int = 8,
) -> List[List[str]]:
    """Enumerate candidate s-t paths for elephant-flow routing.

    Default strategy: ECMP_SHORTEST -- every equal-cost (minimum
    hop-count) path between `src` and `dst`. For the k=4 Fat-Tree this
    is exactly the topology's inherent multipath structure (the same
    set mice ECMP is spread across): between two hosts in the same pod
    there is exactly one such path (via the shared edge switch, or via
    one of the pod's aggregation switches); between hosts in different
    pods there are (k/2)^2 such paths, one per distinct
    (source-side aggregation switch, core switch) pair.

    Computational complexity: `networkx.all_shortest_paths` first runs
    a single BFS from `src` (O(V+E)) to find the shortest-path length,
    then enumerates paths by walking the resulting BFS predecessor DAG.
    Enumerating *all* shortest paths is, in the worst case over
    arbitrary graphs, exponential in path count (a graph can have
    exponentially many equal-length shortest paths). For a k-ary
    fat-tree specifically this stays entirely tractable: the number of
    equal-cost paths between any two hosts is bounded by (k/2)^2
    (quadratic in k, not in graph size), so for realistic k (4, 8, 16,
    ...) this is a small, fixed fan-out per call -- not a combinatorial
    blow-up. `k` is accepted for the K_SHORTEST strategy specifically
    to bound the (potentially much larger, and not fat-tree-structure-
    limited) search when a future phase wants unequal-cost candidates.

    K_SHORTEST strategy: `networkx.shortest_simple_paths` yields simple
    paths in strictly non-decreasing total length; capped at `k`
    results. This uses a Yen's-algorithm-style repeated shortest-path
    search (O(k * V * (E + V log V)) with Dijkstra as the inner search)
    -- more expensive per call than ECMP_SHORTEST, and only worth using
    if the topology or link weights are ever changed to not have a
    small equal-cost candidate set (not the case for the plain k=4
    Fat-Tree used here, hence it is not the default).
    """
    graph = network.topology.graph
    if strategy == PathEnumerationStrategy.ECMP_SHORTEST:
        return list(nx.all_shortest_paths(graph, src, dst))
    if strategy == PathEnumerationStrategy.K_SHORTEST:
        paths: List[List[str]] = []
        for path in nx.shortest_simple_paths(graph, src, dst):
            paths.append(path)
            if len(paths) >= k:
                break
        return paths
    raise ValueError(f"unknown path enumeration strategy: {strategy}")


# ======================================================================
# Flow ordering (Algorithm 2, steps 1-2)
# ======================================================================
def sort_elephant_flows(
    flows: Sequence[ElephantFlowSpec],
    key: Optional[Callable[[ElephantFlowSpec], float]] = None,
) -> List[ElephantFlowSpec]:
    """Algorithm 2, steps 1-2: "sort the set F of elephant flows" then
    "reverse the sorted order".

    Sorting criterion (configurable via `key`, default the one implied
    by the paper's algorithm name, "increasing first fit"): flows are
    sorted by *increasing* rate (ties broken by flow_id for a
    deterministic, reproducible order), and that ascending order is
    then reversed -- i.e. the algorithm processes flows from *largest*
    rate to smallest. This is the classic first-fit-decreasing
    bin-packing heuristic (the flows are the "items", the candidate
    paths' residual capacity are the "bins"): placing the biggest,
    hardest-to-fit flows first, while the most residual capacity is
    still available, minimizes the chance that a late-processed large
    flow finds every candidate path already saturated by
    already-placed smaller flows.

    Returns the flows in *final processing order* (i.e. already
    reversed) -- the two-step "sort, then reverse" from the paper is
    algebraically just "sort descending", but both steps are kept
    explicit and separately logged here so this function's behavior
    matches the paper's stated procedure exactly, not just its net
    effect.
    """
    key_fn = key or (lambda f: f.rate_bps)

    # Step 1: sort (increasing).
    ascending = sorted(flows, key=lambda f: (key_fn(f), f.flow_id))
    logger.info(
        "Algorithm 2 step 1 (sort, increasing): %s",
        [(f.flow_id, f.rate_bps) for f in ascending],
    )

    # Step 2: reverse.
    processing_order = list(reversed(ascending))
    logger.info(
        "Algorithm 2 step 2 (reverse -> processing order, largest first): %s",
        [(f.flow_id, f.rate_bps) for f in processing_order],
    )

    return processing_order


# ======================================================================
# Routing decision / metrics record
# ======================================================================
@dataclass
class RoutingDecision:
    """Per-flow record of one Algorithm 2 routing decision, carrying
    every field the task's METRICS TO LOG section requires."""

    flow_id: str
    flow_type: str
    rate_bps: float
    old_path: Optional[List[str]]
    new_path: List[str]
    candidate_paths: List[List[str]]
    candidate_congestion: List[float]
    selected_congestion: float
    affected_links: List[str]
    maximum_link_utilization: float


# ======================================================================
# Algorithm 2 driver
# ======================================================================
def increasing_first_fit(
    flows: Sequence[ElephantFlowSpec],
    network,
    candidate_path_fn: Optional[Callable[[str, str], List[List[str]]]] = None,
    sort_key: Optional[Callable[[ElephantFlowSpec], float]] = None,
) -> Dict[str, RoutingDecision]:
    """Run Mahout's Algorithm 2 ("offline increasing first fit") over
    `flows` -- the *entire* set F of currently active elephant flows,
    exactly as the paper assumes -- and return the selected path (plus
    full routing metrics) for every one of them.

    `candidate_path_fn(src, dst) -> List[List[str]]` defaults to
    `get_candidate_paths(network, src, dst)` (ECMP-equal shortest
    paths); callers may inject a different enumeration strategy
    (see `PathEnumerationStrategy`) without touching this function.

    ROUTING STATE (steps 3-4 interleaved, matching the "ROUTING STATE"
    requirement): step 3 removes *every* flow's old contribution from
    *every* link on its old path before any new path is chosen for
    *any* flow -- exactly the "remove 4 + 2 Gbps from S1->S2 before
    recomputing" example. Only then does step 4 begin evaluating
    candidates. Within step 4, each flow's newly-selected path has its
    load placed back onto the network *immediately* after that flow is
    decided (not deferred to the end) -- this is what makes the
    algorithm a genuine first-fit bin-packing pass rather than
    len(F) independent, mutually-oblivious evaluations: a later
    (smaller, since we process largest-first) flow in the same pass
    sees the already-updated load left behind by every flow decided
    before it, so packing decisions actually interact the way
    first-fit requires.
    """
    if candidate_path_fn is None:
        candidate_path_fn = lambda src, dst: get_candidate_paths(network, src, dst)

    flows = list(flows)

    # ------------------------------------------------------------------
    # Step 3: remove every flow's OLD rate from every link on its OLD
    # path, for the entire set F, before any new path is computed.
    # ------------------------------------------------------------------
    for flow in flows:
        if flow.current_path:
            network.remove_flow_from_path(flow.flow_id, flow.current_path)
            logger.info(
                "Algorithm 2 step 3: removed %.3fGbps for %s from old path %s",
                flow.rate_bps / 1e9, flow.flow_id, flow.current_path,
            )

    # ------------------------------------------------------------------
    # Steps 1-2: sort, then reverse -> largest-flow-first processing order.
    # ------------------------------------------------------------------
    processing_order = sort_elephant_flows(flows, key=sort_key)

    decisions: Dict[str, RoutingDecision] = {}

    # ------------------------------------------------------------------
    # Step 4: for every elephant flow (in largest-first order), enumerate
    # candidate paths and select the one with the lowest projected
    # congestion; immediately place its load so later flows in this
    # same pass see the updated state.
    # ------------------------------------------------------------------
    for flow in processing_order:
        candidates = candidate_path_fn(flow.src, flow.dst)
        if not candidates:
            raise ValueError(f"no candidate s-t paths for {flow.src} -> {flow.dst}")

        best_path: Optional[List[str]] = None
        best_congestion = float("inf")  # best_path.congest = infinity
        candidate_congestion: List[float] = []

        for path in candidates:
            path_links = network.path_links(path)
            congest = compute_congestion(flow.rate_bps, path_links)
            candidate_congestion.append(congest)
            if congest < best_congestion:
                best_congestion = congest
                best_path = path

        logger.info(
            "Algorithm 2 step 4: %s (rate=%.3fGbps) candidates=%s congestion=%s -> selected %s (congest=%.4f)",
            flow.flow_id, flow.rate_bps / 1e9, candidates, candidate_congestion, best_path, best_congestion,
        )

        # Place the newly-selected path's load immediately so
        # subsequent flows in this pass see it (true first-fit).
        network.place_flow_on_path(flow.flow_id, best_path, flow.rate_bps)

        affected_links = [
            link.link_id for link in network.path_links(best_path)
        ]
        max_util = max(
            (link.utilization for link in network.path_links(best_path)),
            default=0.0,
        )

        decisions[flow.flow_id] = RoutingDecision(
            flow_id=flow.flow_id,
            flow_type="elephant",
            rate_bps=flow.rate_bps,
            old_path=flow.current_path,
            new_path=best_path,
            candidate_paths=candidates,
            candidate_congestion=candidate_congestion,
            selected_congestion=best_congestion,
            affected_links=affected_links,
            maximum_link_utilization=max_util,
        )

    # Step 5: return the selected path (here: the full decision record,
    # which includes the selected path) for every elephant flow.
    return decisions


# ======================================================================
# Single-flow adapter
# ======================================================================
def select_path_for_flow(candidates: List[List[str]], flow, link_stats, network) -> List[str]:
    """Apply Algorithm 2's step-4 congestion formula to a single flow
    against an already-enumerated candidate set, and return the
    least-congested path.

    This exists as a `PathSelector`-shaped adapter (matching
    `controller/path_selection.py`'s `(candidates, flow, link_stats,
    network) -> path` call signature) for the common case of a single
    newly-detected elephant flow arriving via PacketIn, where running
    the full batch `increasing_first_fit` over the entire flow set on
    every single packet-in would be wasteful. It performs exactly step
    4 of the algorithm (no step 1-3 flow ordering/removal applies to a
    lone flow being evaluated in isolation); removal of that flow's
    *own* old contribution before evaluation -- when it's being
    rerouted rather than routed for the first time -- is the caller's
    responsibility (mirroring `increasing_first_fit`'s step 3, and
    already handled by `MahoutController.remove_flow_path` before this
    is invoked for a reroute).

    `link_stats` (controller-side telemetry) is accepted for interface
    compatibility with the controller's pluggable `PathSelector` type,
    but is intentionally NOT used here: Algorithm 2's link.load is
    defined against the network's authoritative Link state (see
    `calculate_path_load`), not the controller's polled telemetry
    snapshot, so this adapter always scores candidates from
    `network.path_links(path)` directly. Batch reroutes
    (`increasing_first_fit`, used by `reroute_elephant_flows`) do the
    same.
    """
    if not candidates:
        raise ValueError("no candidate paths to select from")

    best_path: Optional[List[str]] = None
    best_congestion = float("inf")
    for path in candidates:
        congest = compute_congestion(flow.rate_bps, network.path_links(path))
        if congest < best_congestion:
            best_congestion = congest
            best_path = path
    return best_path
