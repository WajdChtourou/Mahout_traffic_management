"""
Path candidate enumeration and congestion scoring.

Provides the two building blocks the Mahout controller needs before any
routing *decision* is made:

  - get_candidate_paths: enumerate the equal-cost (ECMP) candidate
    paths between two hosts -- this is the fat-tree's inherent
    multipath structure, not a choice the controller makes.
  - compute_path_congestion: score how congested a given candidate path
    would be if a given flow were placed on it.

Phase 4 note: the paper's actual selection logic (the "offline
increasing first fit" Algorithm 2) now lives in
`controller/mahout_algorithm.py`, kept separate from this module
because it operates on the *entire* set of elephant flows at once
(steps 1-3 sort/reverse/remove-old-load), not on one candidate list in
isolation. `default_path_selector` below remains only as a simple,
non-Mahout placeholder useful for tests that don't care which specific
path gets chosen; `MahoutController`'s real default is
`mahout_algorithm.select_path_for_flow` (see mahout_controller.py).
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Tuple

from controller.state import ElephantFlowRecord, LinkStats


def get_candidate_paths(
    network, src: str, dst: str,
    strategy=None, k: int = 8,
) -> List[List[str]]:
    """Return the candidate s-t path set between two hosts.

    Thin wrapper around `mahout_algorithm.get_candidate_paths` (kept
    here too since it's the historical import path used by the
    controller and existing tests); see that module for the strategy
    options and their computational complexity. Defaults to every
    equal-cost (shortest-hop-count) path -- the ECMP candidate set a
    fat-tree naturally provides.
    """
    from controller.mahout_algorithm import (
        PathEnumerationStrategy, get_candidate_paths as _get_candidate_paths,
    )
    print(f"[PATH_SELECTION] Enumerating candidate paths from {src} to {dst} using strategy {strategy or PathEnumerationStrategy.ECMP_SHORTEST}.")
    return _get_candidate_paths(
        network, src, dst,
        strategy=strategy or PathEnumerationStrategy.ECMP_SHORTEST, k=k,
    )


def _link_stats_for_hop(link_stats: Dict[Tuple[str, int], LinkStats],
                         switch_id: str, neighbor_id: str) -> Optional[LinkStats]:
    for entry in link_stats.values():
        if entry.switch_id == switch_id and entry.neighbor == neighbor_id:
            return entry
    return None


def compute_path_congestion(path: List[str], flow: ElephantFlowRecord,
                             link_stats: Dict[Tuple[str, int], LinkStats],
                             network=None) -> float:
    """Score a candidate path by the worst-case resulting utilization
    across its hops if `flow` were placed on it: for each hop, project
    (current load + flow rate) / capacity, and return the maximum
    across the path (the path's bottleneck). Lower is better.

    Uses the controller's own telemetry-derived `link_stats` when
    available for a hop; falls back to the simulator's ground-truth
    `network` Link objects only when no telemetry has been received yet
    for that hop (e.g. before the first poll), so congestion scoring
    degrades gracefully rather than failing outright.
    """
    worst = 0.0
    for a, b in zip(path[:-1], path[1:]):
        capacity_bps = None
        load_bps = None

        stats = _link_stats_for_hop(link_stats, a, b)
        if stats is not None:
            capacity_bps = stats.capacity_bps
            load_bps = stats.load_bps
        elif network is not None:
            link = network.get_link_between(a, b)
            if link is not None:
                capacity_bps = link.capacity_bps
                load_bps = link.current_load_bps

        if capacity_bps is None or capacity_bps <= 0:
            continue

        projected_util = (load_bps + flow.rate_bps) / capacity_bps
        print(f"[PATH_SELECTION] Hop {a} -> {b}: capacity={capacity_bps}, load={load_bps}, flow_rate={flow.rate_bps}, projected_util={projected_util:.2f}")
        worst = max(worst, projected_util)
        print(f"[PATH_SELECTION] Current worst-case projected utilization for path {path}: {worst:.2f}")

    return worst


def default_path_selector(candidates: List[List[str]], flow: ElephantFlowRecord,
                           link_stats: Dict[Tuple[str, int], LinkStats],
                           network=None) -> List[str]:
    """Placeholder selection strategy: pick the candidate with the
    lowest projected worst-case utilization, breaking ties by candidate
    order. This is NOT the paper's increasing-first-fit algorithm --
    it exists only so the controller has a working default while
    Phase 4 implements and swaps in the real algorithm via
    `MahoutController.path_selector`.
    """
    if not candidates:
        raise ValueError("no candidate paths to select from")
    scored = [
        (compute_path_congestion(path, flow, link_stats, network=network), i, path)
        for i, path in enumerate(candidates)
    ]
    scored.sort(key=lambda t: (t[0], t[1]))
    print(f"[PATH_SELECTION] Default selector chose path {scored[0][2]} with projected worst-case utilization {scored[0][0]:.2f}")
    return scored[0][2]


PathSelector = Callable[[List[List[str]], ElephantFlowRecord,
                          Dict[Tuple[str, int], LinkStats]], List[str]]
