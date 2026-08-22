"""
Flow abstraction.

Represents a single network flow (in the 5-tuple sense) between two
hosts. This is deliberately backend-agnostic: it doesn't know about
NetworkX, switches, or the controller. `flow_type` is derived from a
configurable elephant-detection threshold, mirroring the decision the
Mahout end-host shim would make in a real deployment (Phase 2 will
model that shim explicitly; for now we simply classify flows as they
are generated).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional


class FlowType(Enum):
    MICE = "mice"
    ELEPHANT = "elephant"


# Default DSCP codepoints. 0 is best-effort/unmarked; the paper uses a
# distinct DSCP value to signal "this is an elephant flow" so switches
# can match on it without inspecting L4 headers.
DSCP_UNMARKED = 0
DSCP_ELEPHANT_MARK = 0x2E  # arbitrary distinct codepoint, e.g. reminiscent of EF (46)


@dataclass
class Flow:
    """A single network flow."""

    flow_id: str
    source_host: str
    destination_host: str
    protocol: str  # "TCP" or "UDP"
    source_port: int
    destination_port: int
    size_bytes: int
    rate_bps: float
    start_time: float
    duration: float
    dscp: int = DSCP_UNMARKED
    flow_type: FlowType = FlowType.MICE
    current_path: Optional[List[str]] = None

    @property
    def end_time(self) -> float:
        return self.start_time + self.duration

    def mark_as_elephant(self) -> None:
        """Simulate the end-host shim marking this flow's packets with
        the elephant DSCP codepoint once it has been detected as an
        elephant (per the paper, detection happens after observing
        enough bytes/duration on the flow -- see
        traffic/generator.py:classify_flow)."""
        self.flow_type = FlowType.ELEPHANT
        self.dscp = DSCP_ELEPHANT_MARK

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"Flow({self.flow_id}: {self.source_host}->{self.destination_host} "
            f"{self.protocol} {self.source_port}->{self.destination_port}, "
            f"{self.size_bytes}B @ {self.rate_bps / 1e6:.1f}Mbps, "
            f"type={self.flow_type.value}, dscp={self.dscp})"
        )
