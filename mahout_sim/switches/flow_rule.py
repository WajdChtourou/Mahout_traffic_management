"""
FlowRule and match/action primitives.

Implements the OpenFlow-like rule model the Mahout flow table needs:

  - FlowMatch: wildcarded match fields inspired by an OpenFlow 1.0-ish
    match struct (L2 through L4), used both by explicit flow-specific
    elephant rules and by the coarser DSCP/ECMP/default rules.
  - Action / ActionType: OUTPUT(port), CONTROLLER, ECMP, DROP.
  - FlowRule: a (match, priority, action) triple plus per-rule hit
    counters, comparable to a single OpenFlow flow-table entry.
  - FlowPriority: named priority bands matching the paper's table
    layout (still plain ints under the hood, so a controller can install
    rules at arbitrary intermediate priorities if it ever needs to).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Any, List, Optional


class FlowPriority(IntEnum):
    """Named priority bands mirroring the paper's flow table layout.
    Higher value == matched first (OpenFlow convention)."""

    FLOW_SPECIFIC_ELEPHANT = 300   # controller-installed, per-elephant-flow rule
    DSCP_TO_CONTROLLER = 200       # generic "elephant DSCP seen -> punt to controller"
    NORMAL_ECMP = 100              # static ECMP rule for mice / undetected flows
    DEFAULT = 0                    # default / catch-all, lowest priority


class ActionType(Enum):
    OUTPUT = "OUTPUT"
    CONTROLLER = "CONTROLLER"
    ECMP = "ECMP"
    DROP = "DROP"


@dataclass
class Action:
    """A rule's action. `out_port` is used for OUTPUT; `candidate_ports`
    is used for ECMP (the set of equal-cost ports to choose from)."""

    action_type: ActionType
    out_port: Optional[int] = None
    candidate_ports: Optional[List[int]] = None

    @staticmethod
    def output(port: int) -> "Action":
        return Action(ActionType.OUTPUT, out_port=port)

    @staticmethod
    def to_controller() -> "Action":
        return Action(ActionType.CONTROLLER)

    @staticmethod
    def ecmp(candidate_ports: List[int]) -> "Action":
        return Action(ActionType.ECMP, candidate_ports=list(candidate_ports))

    @staticmethod
    def drop() -> "Action":
        return Action(ActionType.DROP)

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        if self.action_type == ActionType.OUTPUT:
            return f"OUTPUT({self.out_port})"
        if self.action_type == ActionType.ECMP:
            return f"ECMP{self.candidate_ports}"
        return self.action_type.value


@dataclass
class FlowMatch:
    """Wildcarded match fields. A field left as None matches any value
    (wildcard), matching OpenFlow semantics."""

    ingress_port: Optional[int] = None
    ethernet_source: Optional[str] = None
    ethernet_destination: Optional[str] = None
    ethernet_type: Optional[int] = None
    vlan_id: Optional[int] = None
    vlan_priority: Optional[int] = None
    ip_source: Optional[str] = None
    ip_destination: Optional[str] = None
    ip_protocol: Optional[str] = None
    ip_tos: Optional[int] = None          # DSCP value; None == wildcarded
    tcp_udp_source: Optional[int] = None
    tcp_udp_destination: Optional[int] = None

    # Maps match-field name -> attribute name on Packet
    _FIELD_TO_PACKET_ATTR = {
        "ingress_port": "ingress_port",
        "ethernet_source": "eth_src",
        "ethernet_destination": "eth_dst",
        "ethernet_type": "eth_type",
        "vlan_id": "vlan_id",
        "vlan_priority": "vlan_priority",
        "ip_source": "ip_src",
        "ip_destination": "ip_dst",
        "ip_protocol": "protocol",
        "ip_tos": "dscp",
        "tcp_udp_source": "tcp_udp_src_port",
        "tcp_udp_destination": "tcp_udp_dst_port",
    }

    def matches(self, packet: Any) -> bool:
        """Return True if every non-wildcarded field of this match
        agrees with the corresponding field on `packet`."""
        for match_field, packet_attr in self._FIELD_TO_PACKET_ATTR.items():
            expected = getattr(self, match_field)
            if expected is None:
                continue  # wildcard
            if getattr(packet, packet_attr, None) != expected:
                return False
        return True

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        set_fields = {
            k: v for k, v in self.__dict__.items()
            if v is not None and not k.startswith("_")
        }
        return f"FlowMatch({set_fields})"


@dataclass
class FlowRule:
    """A single flow table entry."""

    rule_id: str
    priority: int
    match: FlowMatch
    action: Action
    flow_id: Optional[str] = None  # set for flow-specific elephant rules

    packet_count: int = 0
    byte_count: int = 0

    def record_hit(self, packet_bytes: int) -> None:
        self.packet_count += 1
        self.byte_count += packet_bytes

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return (
            f"FlowRule({self.rule_id}, prio={self.priority}, "
            f"match={self.match}, action={self.action}, flow_id={self.flow_id})"
        )
