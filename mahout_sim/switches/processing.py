"""
Switch packet-processing pipeline.

Implements the actual `switch.process_packet(packet)` behavior:
lookup the flow table, execute the matched rule's action, update
port/flow counters, and return a ProcessResult describing what
happened. Kept as a free function (rather than baked into the Switch
dataclass) so the switch entity stays a plain data container while the
"OpenFlow-like" behavior lives alongside the other switches/ modules
it depends on (FlowTable, ECMP, messages).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from switches.flow_rule import ActionType, FlowRule
from switches.ecmp import ECMP
from switches.stats import FlowStatEntry


class PacketEvent(Enum):
    FORWARDED = "forwarded"
    TO_CONTROLLER = "controller"
    DROPPED = "dropped"


@dataclass
class ProcessResult:
    event: PacketEvent
    packet: "object"
    matched_rule: Optional[FlowRule] = None
    out_port: Optional[int] = None
    message: Optional[object] = None  # populated when event == TO_CONTROLLER


def process_packet(switch, packet, ingress_port: Optional[int] = None,
                    current_time: float = 0.0) -> ProcessResult:
    """Run one packet through `switch`'s flow table pipeline.

    Steps (mirrors a real OpenFlow switch's packet path):
      1. Bind the packet to its ingress port and record the rx counter.
      2. Look up the flow table for the highest-priority matching rule.
      3. Execute that rule's action (OUTPUT / CONTROLLER / ECMP / DROP).
      4. Update the matched rule's hit counters and the switch's
         per-flow statistics.
      5. Return a ProcessResult describing the outcome.
    """
    if ingress_port is None:
        ingress_port = packet.ingress_port
    packet.ingress_port = ingress_port

    if ingress_port in switch.ports:
        switch.ports[ingress_port].record_rx(packet.size_bytes)

    rule = switch.flow_table.lookup(packet)

    if rule is None:
        # No default rule installed -- treat as an implicit drop rather
        # than raising, since a real switch's table-miss behavior with
        # no default entry is to drop.
        if ingress_port in switch.ports:
            switch.ports[ingress_port].record_rx_drop()
        _record_flow_stat(switch, packet, current_time)
        return ProcessResult(event=PacketEvent.DROPPED, packet=packet)

    rule.record_hit(packet.size_bytes)
    _record_flow_stat(switch, packet, current_time)

    action = rule.action

    if action.action_type == ActionType.OUTPUT:
        out_port = action.out_port
        if out_port in switch.ports:
            switch.ports[out_port].record_tx(packet.size_bytes)
        return ProcessResult(
            event=PacketEvent.FORWARDED, packet=packet,
            matched_rule=rule, out_port=out_port,
        )

    if action.action_type == ActionType.ECMP:
        out_port = ECMP.select(action.candidate_ports, packet)
        if out_port in switch.ports:
            switch.ports[out_port].record_tx(packet.size_bytes)
        return ProcessResult(
            event=PacketEvent.FORWARDED, packet=packet,
            matched_rule=rule, out_port=out_port,
        )

    if action.action_type == ActionType.CONTROLLER:
        message = {
            "type": "PACKET_IN",
            "switch_id": switch.switch_id,
            "timestamp": switch.sim_engine.now if switch.sim_engine else 0.0,
            "ingress_port": ingress_port,
            "packet": packet,
        }
        return ProcessResult(
            event=PacketEvent.TO_CONTROLLER, packet=packet,
            matched_rule=rule, message=message,
        )

    # ActionType.DROP
    if ingress_port in switch.ports:
        switch.ports[ingress_port].record_rx_drop()
    return ProcessResult(event=PacketEvent.DROPPED, packet=packet, matched_rule=rule)


def _record_flow_stat(switch, packet, current_time: float) -> None:
    entry = switch.flow_stats.get(packet.flow_id)
    if entry is None:
        entry = FlowStatEntry(flow_id=packet.flow_id)
        switch.flow_stats[packet.flow_id] = entry
    entry.record_packet(packet.size_bytes, current_time)
