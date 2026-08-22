"""
FlowTable.

An ordered collection of FlowRule entries. Rules are always kept sorted
by descending priority so lookup() can walk top-to-bottom and return
the first match, matching OpenFlow semantics. Within equal priority,
insertion order is preserved (Python's sort is stable).
"""

from __future__ import annotations

from typing import List, Optional

from switches.flow_rule import FlowRule


class FlowTable:
    def __init__(self) -> None:
        self._rules: List[FlowRule] = []

    def add_rule(self, rule: FlowRule) -> None:
        self._rules.append(rule)
        self._rules.sort(key=lambda r: r.priority, reverse=True)

    def remove_rule(self, rule_id: str) -> Optional[FlowRule]:
        for i, r in enumerate(self._rules):
            if r.rule_id == rule_id:
                return self._rules.pop(i)
        return None

    def remove_rules_for_flow(self, flow_id: str) -> int:
        before = len(self._rules)
        self._rules = [r for r in self._rules if r.flow_id != flow_id]
        return before - len(self._rules)

    def clear_rules(self) -> None:
        self._rules.clear()

    def get_rules(self) -> List[FlowRule]:
        """Return rules in match-priority order (highest first)."""
        return list(self._rules)

    def lookup(self, packet) -> Optional[FlowRule]:
        """Return the highest-priority rule whose match agrees with
        `packet`, or None if no rule matches (should not normally happen
        once the Mahout default rule is installed)."""
        for rule in self._rules:
            if rule.match.matches(packet):
                return rule
        return None

    def find_flow_specific_rule(self, flow_id: str) -> Optional[FlowRule]:
        for r in self._rules:
            if r.flow_id == flow_id:
                return r
        return None

    def __len__(self) -> int:
        return len(self._rules)

    def __repr__(self) -> str:  # pragma: no cover - cosmetic
        return f"FlowTable({len(self._rules)} rules)"
