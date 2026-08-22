"""
Switch-side FlowMod handling.

Represents what a real OpenFlow switch does when it receives a FlowMod
message from the controller: install or remove a flow table entry.
Kept in `switches/` (not `controller/`) since this is switch-local
behavior -- the controller only ever constructs and sends FlowMod
messages, it never reaches into a switch's flow table directly.
"""

from __future__ import annotations

from typing import Optional

from switches.flow_rule import FlowRule


def apply_flow_mod(switch, flow_mod) -> Optional[FlowRule]:
    """Apply a FlowMod to `switch`. Returns the resulting FlowRule for
    ADD, or the removed FlowRule (if any) for REMOVE."""
    if flow_mod.command == "ADD":
        rule = FlowRule(
            rule_id=flow_mod.rule_id or f"{switch.switch_id}_{flow_mod.flow_id}",
            priority=flow_mod.priority,
            match=flow_mod.match,
            action=flow_mod.action,
            flow_id=flow_mod.flow_id,
        )
        switch.flow_table.add_rule(rule)
        return rule

    if flow_mod.command == "REMOVE":
        if flow_mod.rule_id:
            return switch.flow_table.remove_rule(flow_mod.rule_id)
        if flow_mod.flow_id:
            switch.flow_table.remove_rules_for_flow(flow_mod.flow_id)
            return None
        raise ValueError("REMOVE FlowMod requires rule_id or flow_id")

    raise ValueError(f"Unknown FlowMod command: {flow_mod.command}")
