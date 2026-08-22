"""
Mahout default rule installation helpers.

These build the four-tier rule layout described in the paper on a given
switch:

  1. FLOW_SPECIFIC_ELEPHANT -- installed per elephant flow once the
     (future) controller has chosen a path. DSCP is wildcarded in this
     rule so subsequent tagged packets of the same flow hit this rule
     instead of falling through to rule 2.
  2. DSCP_TO_CONTROLLER -- matches the elephant DSCP mark, action
     CONTROLLER.
  3. NORMAL_ECMP -- static ECMP rule for everything else (mice flows).
  4. DEFAULT -- lowest-priority catch-all (DROP, since an unmatched
     packet with no other applicable rule has nowhere else to go).

This module only installs rules; it makes no decisions about *which*
path an elephant flow should take -- that is the Mahout controller's
job (Phase 3). It exists so Phase 2 can demonstrate/test that switches
are capable of the full table layout the paper describes.
"""

from __future__ import annotations

from typing import List, Optional

from switches.flow_rule import Action, FlowMatch, FlowPriority, FlowRule
from traffic.flow import DSCP_ELEPHANT_MARK


def install_normal_ecmp_rule(switch, candidate_ports: List[int],
                              rule_id: Optional[str] = None) -> FlowRule:
    rule = FlowRule(
        rule_id=rule_id or f"{switch.switch_id}_normal_ecmp",
        priority=FlowPriority.NORMAL_ECMP,
        match=FlowMatch(),  # wildcard: applies to any packet not already matched above
        action=Action.ecmp(candidate_ports),
    )
    switch.flow_table.add_rule(rule)
    return rule


def install_dscp_controller_rule(switch, dscp: int = DSCP_ELEPHANT_MARK,
                                  rule_id: Optional[str] = None) -> FlowRule:
    rule = FlowRule(
        rule_id=rule_id or f"{switch.switch_id}_dscp_to_controller",
        priority=FlowPriority.DSCP_TO_CONTROLLER,
        match=FlowMatch(ip_tos=dscp),
        action=Action.to_controller(),
    )
    switch.flow_table.add_rule(rule)
    return rule


def install_default_rule(switch, rule_id: Optional[str] = None) -> FlowRule:
    rule = FlowRule(
        rule_id=rule_id or f"{switch.switch_id}_default",
        priority=FlowPriority.DEFAULT,
        match=FlowMatch(),
        action=Action.drop(),
    )
    switch.flow_table.add_rule(rule)
    return rule


def install_elephant_flow_rule(switch, flow_id: str, match: FlowMatch, out_port: int,
                                rule_id: Optional[str] = None) -> FlowRule:
    """Install a flow-specific elephant rule. `match` should identify the
    flow's 5-tuple; per the paper, DSCP is wildcarded here (callers
    should leave match.ip_tos as None) so subsequent tagged packets of
    this flow no longer fall through to the DSCP-to-controller rule."""
    rule = FlowRule(
        rule_id=rule_id or f"{switch.switch_id}_elephant_{flow_id}",
        priority=FlowPriority.FLOW_SPECIFIC_ELEPHANT,
        match=match,
        action=Action.output(out_port),
        flow_id=flow_id,
    )
    switch.flow_table.add_rule(rule)
    return rule


def install_mahout_default_table(switch, ecmp_candidate_ports: List[int],
                                  elephant_dscp: int = DSCP_ELEPHANT_MARK) -> None:
    """Convenience: install rules 2-4 (everything except flow-specific
    elephant rules, which only exist once a flow has actually been
    detected and routed by the controller)."""
    install_dscp_controller_rule(switch, dscp=elephant_dscp)
    install_normal_ecmp_rule(switch, ecmp_candidate_ports)
    install_default_rule(switch)
