"""
ECMP (Equal-Cost Multi-Path) next-hop selection.

Baseline routing mechanism for mice/undetected flows, per the Mahout
paper. Deliberately NOT congestion-aware: given a fixed set of
candidate output ports (all equal-cost next hops toward a destination),
a flow's 5-tuple is hashed to deterministically and statelessly pick
one candidate, exactly as real ECMP hashing does. The same 5-tuple
always picks the same port, which keeps a flow's packets on one path
(avoiding reordering) without the switch needing to remember any
per-flow state.
"""

from __future__ import annotations

import hashlib
from typing import List


class ECMP:
    @staticmethod
    def select(candidate_ports: List[int], packet) -> int:
        """Deterministically select one port from `candidate_ports`
        based on the packet's 5-tuple (src ip, dst ip, protocol, src
        port, dst port)."""
        if not candidate_ports:
            raise ValueError("ECMP requires at least one candidate port")
        if len(candidate_ports) == 1:
            return candidate_ports[0]

        five_tuple = (
            str(packet.ip_src),
            str(packet.ip_dst),
            str(packet.protocol),
            str(packet.tcp_udp_src_port),
            str(packet.tcp_udp_dst_port),
        )
        digest = hashlib.md5("|".join(five_tuple).encode()).hexdigest()
        index = int(digest, 16) % len(candidate_ports)
        return sorted(candidate_ports)[index]
