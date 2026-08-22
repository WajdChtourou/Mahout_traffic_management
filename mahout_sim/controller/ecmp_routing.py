"""
ECMP path selection for mice flows.

Kept in its own module, deliberately separate from
controller/mahout_algorithm.py, so the distinction the task requires
is explicit in the code, not just in comments: mice flows are NEVER
routed by Mahout's increasing-first-fit congestion algorithm. They are
spread across the fat-tree's equal-cost paths by a stateless hash of
the flow's 5-tuple, exactly like `switches/ecmp.py`'s per-hop port
selection -- this module does the same thing at whole-path granularity
so the controller (and tests) can ask "which end-to-end path would this
mice flow's packets take" without having to walk hop-by-hop.

Because the hash is a pure function of the flow's 5-tuple (not of any
link load or congestion state), this module never reads or writes
`link.load`: unlike the elephant path, deciding a mice flow's path
does not require -- and must not perform -- the load-removal/placement
bookkeeping Algorithm 2 does for elephants.
"""

from __future__ import annotations

import hashlib
from typing import List, Sequence


def select_ecmp_path(candidate_paths: Sequence[List[str]], flow) -> List[str]:
    """Deterministically select one path from `candidate_paths` based
    on `flow`'s 5-tuple (source/destination host, protocol, source and
    destination port) -- the same information a real switch's ECMP
    hash uses, applied once at path granularity instead of once per
    hop. The same 5-tuple always maps to the same path, so a flow's
    packets never reorder, and no per-flow controller state is needed.
    """
    if not candidate_paths:
        raise ValueError("ECMP requires at least one candidate path")

    # Sort first so the candidate order (which comes from a
    # possibly-nondeterministic dict/set backend upstream) can't change
    # which path a given 5-tuple resolves to between calls.
    ordered = sorted(candidate_paths)
    if len(ordered) == 1:
        return ordered[0]

    five_tuple = (
        str(getattr(flow, "source_host", None) or getattr(flow, "src", None)),
        str(getattr(flow, "destination_host", None) or getattr(flow, "dst", None)),
        str(getattr(flow, "protocol", None)),
        str(getattr(flow, "source_port", None)),
        str(getattr(flow, "destination_port", None)),
    )
    digest = hashlib.md5("|".join(five_tuple).encode()).hexdigest()
    index = int(digest, 16) % len(ordered)
    return ordered[index]


def route_mice_flow(network, flow) -> List[str]:
    """Route a mice flow using ECMP -- NOT the Mahout least-congested-
    path algorithm. Enumerates the fat-tree's equal-cost candidate
    paths (the same candidate set elephants are drawn from) and picks
    one via `select_ecmp_path`."""
    candidates = network.all_shortest_paths(flow.source_host, flow.destination_host) \
        if hasattr(flow, "source_host") else network.all_shortest_paths(flow.src, flow.dst)
    return select_ecmp_path(candidates, flow)
