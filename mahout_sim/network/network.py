"""
Network abstraction.

This is the facade the rest of the simulator (traffic generator, and
later the controller / simulation engine) should talk to instead of
touching the FatTreeTopology or NetworkX graph directly. The intent is
that Phase 2+ could swap the backend (e.g. wrap a live ONOS topology
API instead of NetworkX) by reimplementing this class's methods without
changing any calling code.

It owns:
  - the topology (hosts, switches, links)
  - path-finding helpers (shortest path, k-shortest / ECMP candidate
    paths) built on top of NetworkX, but exposed only as plain lists of
    node IDs so callers never need to import networkx themselves
  - link load bookkeeping (placing/removing a flow's load onto the
    links along a path)
"""

from __future__ import annotations

from typing import Dict, List, Optional

import networkx as nx

from entities.host import Host
from entities.switch import Switch
from entities.link import Link
from topology.fat_tree import FatTreeTopology, FatTreeConfig


class Network:
    """High-level network model wrapping a topology backend."""

    def __init__(self, topology: Optional[FatTreeTopology] = None,
                 config: Optional[FatTreeConfig] = None):
        self.topology = topology or FatTreeTopology(config)

    # ------------------------------------------------------------------
    # Passthrough accessors
    # ------------------------------------------------------------------
    @property
    def hosts(self) -> Dict[str, Host]:
        return self.topology.hosts

    @property
    def switches(self) -> Dict[str, Switch]:
        return self.topology.switches

    @property
    def links(self) -> Dict[str, Link]:
        return self.topology.links

    def get_host(self, host_id: str) -> Host:
        return self.topology.hosts[host_id]

    def get_switch(self, switch_id: str) -> Switch:
        return self.topology.switches[switch_id]

    def get_link(self, link_id: str) -> Link:
        return self.topology.links[link_id]

    def get_link_between(self, node_a: str, node_b: str) -> Optional[Link]:
        return self.topology.get_link_between(node_a, node_b)

    # ------------------------------------------------------------------
    # Path finding
    # ------------------------------------------------------------------
    def shortest_path(self, src_id: str, dst_id: str) -> List[str]:
        """Return a shortest path (list of node IDs, inclusive of both
        endpoints) between two nodes using hop count."""
        return nx.shortest_path(self.topology.graph, src_id, dst_id)

    def all_shortest_paths(self, src_id: str, dst_id: str) -> List[List[str]]:
        """Return *all* shortest (equal-hop-count) paths between two
        nodes. In a fat-tree this is exactly the set of ECMP candidate
        paths mice flows would be spread across, and is also the
        candidate set the Phase 2 controller will pick from when
        placing an elephant flow on the least-congested path."""
        return list(nx.all_shortest_paths(self.topology.graph, src_id, dst_id))

    def path_links(self, path: List[str]) -> List[Link]:
        """Convert a list of node IDs into the ordered list of Link
        objects traversed."""
        links = []
        for a, b in zip(path[:-1], path[1:]):
            link = self.get_link_between(a, b)
            if link is None:
                raise ValueError(f"No link between {a} and {b}")
            links.append(link)
        return links

    # ------------------------------------------------------------------
    # Load bookkeeping
    # ------------------------------------------------------------------
    def place_flow_on_path(self, flow_id: str, path: List[str], rate_bps: float) -> None:
        """Add a flow's rate as load onto every link along `path`."""
        for link in self.path_links(path):
            link.add_flow_load(flow_id, rate_bps)

    def remove_flow_from_path(self, flow_id: str, path: List[str]) -> None:
        """Remove a flow's load from every link along `path` (e.g. once
        the flow completes)."""
        for link in self.path_links(path):
            link.remove_flow_load(flow_id)

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    def validate(self) -> List[str]:
        return self.topology.validate()

    def is_valid(self) -> bool:
        return self.topology.is_valid()

    def summary(self) -> str:
        return self.topology.summary()

    def link_utilization_report(self) -> List[str]:
        lines = []
        for link in sorted(self.links.values(), key=lambda l: l.link_id):
            lines.append(
                f"  {link.src_id:>8} <-> {link.dst_id:<8} "
                f"util={link.utilization:6.2%}  "
                f"load={link.current_load_bps / 1e9:6.3f}Gbps  "
                f"residual={link.residual_bandwidth / 1e9:6.3f}Gbps"
            )
        return lines
