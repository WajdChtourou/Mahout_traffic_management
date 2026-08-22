"""
k-ary Fat-Tree topology builder.

Builds a standard k-ary fat-tree (Al-Fares et al., 2008) using NetworkX
as the underlying graph engine, while wrapping every node/edge in the
explicit Host / Switch / Link abstractions from `entities/` so that the
simulator is not just a bag of NetworkX attribute dicts.

For k=4 this produces the topology this project targets:
    - 4 pods
    - k/2 = 2 edge switches per pod  -> 8 edge switches total
    - k/2 = 2 aggregation switches per pod -> 8 aggregation switches total
    - (k/2)^2 = 4 core switches
    - k/2 = 2 hosts per edge switch -> 16 hosts total
    - edge<->host links:  8 edges * 2 hosts        = 16
    - edge<->agg links:   8 edges * 2 agg/pod       = 16
    - agg<->core links:   8 aggs  * 2 core/agg      = 16
    - total links = 48

Core connectivity follows the canonical fat-tree wiring: aggregation
switch `i` (0-indexed within its pod) connects to the core switches in
"group" i, i.e. core switches with indices
    [i * (k/2), i * (k/2) + (k/2 - 1)]
This guarantees every pod reaches every core switch and that there are
k/2 equal-cost paths between any two hosts in different pods (the
property ECMP / Mahout relies on).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional

import networkx as nx

from entities.host import Host
from entities.switch import Switch, SwitchType
from entities.link import Link


DEFAULT_LINK_CAPACITY_BPS = 10e9       # 10 Gbps
DEFAULT_PROPAGATION_DELAY_S = 1e-6     # 1 microsecond, a typical intra-DC figure


@dataclass
class FatTreeConfig:
    k: int = 4
    link_capacity_bps: float = DEFAULT_LINK_CAPACITY_BPS
    propagation_delay_s: float = DEFAULT_PROPAGATION_DELAY_S

    def __post_init__(self):
        if self.k % 2 != 0 or self.k < 2:
            raise ValueError("k must be a positive even integer")

    @property
    def pods(self) -> int:
        return self.k

    @property
    def edge_per_pod(self) -> int:
        return self.k // 2

    @property
    def agg_per_pod(self) -> int:
        return self.k // 2

    @property
    def hosts_per_edge(self) -> int:
        return self.k // 2

    @property
    def core_count(self) -> int:
        return (self.k // 2) ** 2

    @property
    def total_edge_switches(self) -> int:
        return self.pods * self.edge_per_pod

    @property
    def total_agg_switches(self) -> int:
        return self.pods * self.agg_per_pod

    @property
    def total_switches(self) -> int:
        return self.total_edge_switches + self.total_agg_switches + self.core_count

    @property
    def total_hosts(self) -> int:
        return self.total_edge_switches * self.hosts_per_edge

    @property
    def total_links(self) -> int:
        edge_host = self.total_edge_switches * self.hosts_per_edge
        edge_agg = self.total_edge_switches * self.agg_per_pod
        agg_core = self.total_agg_switches * (self.k // 2)
        return edge_host + edge_agg + agg_core


class FatTreeTopology:
    """Builds and holds a k-ary fat-tree topology.

    The NetworkX graph (`self.graph`) is kept purely as an operational
    backend for graph algorithms (shortest paths, connectivity checks,
    etc). All semantic data lives in the Host/Switch/Link objects held
    in `self.hosts`, `self.switches`, `self.links`, which is what the
    rest of the simulator should interact with. This indirection is
    what will let a future phase swap NetworkX for another backend
    (e.g. a real ONOS topology view) without touching callers.
    """

    def __init__(self, config: Optional[FatTreeConfig] = None):
        self.config = config or FatTreeConfig()
        self.graph = nx.Graph()

        self.hosts: Dict[str, Host] = {}
        self.switches: Dict[str, Switch] = {}
        self.links: Dict[str, Link] = {}

        self._core_grid: List[List[str]] = []  # core_grid[pod_local_agg_group] -> [core_ids]

        self._build()

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _build(self) -> None:
        cfg = self.config
        self._create_core_switches()
        for pod in range(cfg.pods):
            self._create_pod(pod)

    def _create_core_switches(self) -> None:
        cfg = self.config
        core_ids = [f"core{i}" for i in range(cfg.core_count)]
        for cid in core_ids:
            sw = Switch(switch_id=cid, switch_type=SwitchType.CORE, pod=None)
            self.switches[cid] = sw
            self.graph.add_node(cid, kind="switch", switch_type="core")

        # Group core switches for canonical agg<->core wiring:
        # group g contains core switches [g*(k/2) .. g*(k/2) + (k/2 - 1)]
        half_k = cfg.k // 2
        self._core_grid = [
            core_ids[g * half_k:(g + 1) * half_k] for g in range(half_k)
        ]

    def _create_pod(self, pod: int) -> None:
        cfg = self.config

        edge_ids = [f"edge{pod}_{i}" for i in range(cfg.edge_per_pod)]
        agg_ids = [f"agg{pod}_{i}" for i in range(cfg.agg_per_pod)]

        for eid in edge_ids:
            sw = Switch(switch_id=eid, switch_type=SwitchType.EDGE, pod=pod)
            self.switches[eid] = sw
            self.graph.add_node(eid, kind="switch", switch_type="edge", pod=pod)

        for aid in agg_ids:
            sw = Switch(switch_id=aid, switch_type=SwitchType.AGGREGATION, pod=pod)
            self.switches[aid] = sw
            self.graph.add_node(aid, kind="switch", switch_type="aggregation", pod=pod)

        # edge <-> host links
        host_counter = pod * cfg.edge_per_pod * cfg.hosts_per_edge
        for eid in edge_ids:
            for _ in range(cfg.hosts_per_edge):
                hid = f"h{host_counter}"
                host_counter += 1
                edge_sw = self.switches[eid]
                host_port_on_edge = edge_sw.next_free_port()
                host = Host(
                    host_id=hid,
                    edge_switch_id=eid,
                    port_on_edge_switch=host_port_on_edge,
                    pod=pod,
                )
                self.hosts[hid] = host
                self.graph.add_node(hid, kind="host", pod=pod)
                self._add_link(hid, eid)

        # edge <-> aggregation links (full mesh within the pod)
        for eid in edge_ids:
            for aid in agg_ids:
                self._add_link(eid, aid)

        # aggregation <-> core links (canonical fat-tree wiring)
        for local_i, aid in enumerate(agg_ids):
            for cid in self._core_grid[local_i]:
                self._add_link(aid, cid)

    def _add_link(self, node_a: str, node_b: str) -> Link:
        cfg = self.config
        link_id = f"link_{node_a}_{node_b}"

        # Bind ports on whichever side(s) are switches (hosts track their
        # own single port in the Host object itself).
        src_port = None
        dst_port = None
        if node_a in self.switches:
            sw = self.switches[node_a]
            src_port = sw.next_free_port()
            sw.attach_port(src_port, node_b, capacity_bps=cfg.link_capacity_bps,
                            propagation_delay_s=cfg.propagation_delay_s)
        if node_b in self.switches:
            sw = self.switches[node_b]
            dst_port = sw.next_free_port()
            sw.attach_port(dst_port, node_a, capacity_bps=cfg.link_capacity_bps,
                            propagation_delay_s=cfg.propagation_delay_s)

        link = Link(
            link_id=link_id,
            src_id=node_a,
            dst_id=node_b,
            capacity_bps=cfg.link_capacity_bps,
            propagation_delay_s=cfg.propagation_delay_s,
            src_port=src_port,
            dst_port=dst_port,
        )
        self.links[link_id] = link
        self.graph.add_edge(node_a, node_b, link_id=link_id)
        return link

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------
    def validate(self) -> List[str]:
        """Run structural validation checks against the expected k-ary
        fat-tree properties. Returns a list of human-readable error
        strings; an empty list means the topology is valid."""
        cfg = self.config
        errors: List[str] = []

        # 1. Node counts
        if len(self.hosts) != cfg.total_hosts:
            errors.append(
                f"Expected {cfg.total_hosts} hosts, found {len(self.hosts)}"
            )
        if len(self.switches) != cfg.total_switches:
            errors.append(
                f"Expected {cfg.total_switches} switches, found {len(self.switches)}"
            )
        edge_count = sum(1 for s in self.switches.values() if s.switch_type == SwitchType.EDGE)
        agg_count = sum(1 for s in self.switches.values() if s.switch_type == SwitchType.AGGREGATION)
        core_count = sum(1 for s in self.switches.values() if s.switch_type == SwitchType.CORE)
        if edge_count != cfg.total_edge_switches:
            errors.append(f"Expected {cfg.total_edge_switches} edge switches, found {edge_count}")
        if agg_count != cfg.total_agg_switches:
            errors.append(f"Expected {cfg.total_agg_switches} aggregation switches, found {agg_count}")
        if core_count != cfg.core_count:
            errors.append(f"Expected {cfg.core_count} core switches, found {core_count}")

        # 2. Link count + no duplicate links
        if len(self.links) != cfg.total_links:
            errors.append(f"Expected {cfg.total_links} links, found {len(self.links)}")
        seen_pairs = set()
        for link in self.links.values():
            pair = frozenset((link.src_id, link.dst_id))
            if pair in seen_pairs:
                errors.append(f"Duplicate link detected between {link.src_id} and {link.dst_id}")
            seen_pairs.add(pair)
        # cross-check against the graph's own edge count (catches any
        # accidental multi-edges NetworkX would silently collapse)
        if self.graph.number_of_edges() != len(self.links):
            errors.append(
                f"Graph has {self.graph.number_of_edges()} edges but "
                f"{len(self.links)} Link objects were recorded (mismatch "
                f"suggests a duplicate or dropped edge)"
            )

        # 3. Every host attaches to exactly one edge switch, and that
        #    switch really is of type EDGE and really lists the host as
        #    a neighbor.
        for hid, host in self.hosts.items():
            edge_sw = self.switches.get(host.edge_switch_id)
            if edge_sw is None:
                errors.append(f"Host {hid} references missing edge switch {host.edge_switch_id}")
                continue
            if edge_sw.switch_type != SwitchType.EDGE:
                errors.append(f"Host {hid} attached to non-edge switch {edge_sw.switch_id}")
            port = edge_sw.ports.get(host.port_on_edge_switch)
            if port is None or port.neighbor != hid:
                errors.append(f"Host {hid} port binding on {edge_sw.switch_id} is inconsistent")
            if not self.graph.has_edge(hid, host.edge_switch_id):
                errors.append(f"Graph missing edge between host {hid} and {host.edge_switch_id}")

        # 4. Every edge switch connects to exactly agg_per_pod aggregation
        #    switches, all within the same pod, and to hosts_per_edge hosts.
        for sw in self.switches.values():
            if sw.switch_type != SwitchType.EDGE:
                continue
            neighbor_ids = [p.neighbor for p in sw.ports.values()]
            neighbor_hosts = [n for n in neighbor_ids if n in self.hosts]
            neighbor_aggs = [n for n in neighbor_ids if n in self.switches
                              and self.switches[n].switch_type == SwitchType.AGGREGATION]
            if len(neighbor_hosts) != cfg.hosts_per_edge:
                errors.append(
                    f"Edge switch {sw.switch_id} connects to {len(neighbor_hosts)} hosts, "
                    f"expected {cfg.hosts_per_edge}"
                )
            if len(neighbor_aggs) != cfg.agg_per_pod:
                errors.append(
                    f"Edge switch {sw.switch_id} connects to {len(neighbor_aggs)} aggregation "
                    f"switches, expected {cfg.agg_per_pod}"
                )
            for aid in neighbor_aggs:
                if self.switches[aid].pod != sw.pod:
                    errors.append(
                        f"Edge switch {sw.switch_id} (pod {sw.pod}) connects to "
                        f"out-of-pod aggregation switch {aid} (pod {self.switches[aid].pod})"
                    )

        # 5. Every aggregation switch connects to the appropriate core
        #    switches (exactly k/2 core switches, and to all edge
        #    switches in its own pod).
        half_k = cfg.k // 2
        for sw in self.switches.values():
            if sw.switch_type != SwitchType.AGGREGATION:
                continue
            neighbor_ids = [p.neighbor for p in sw.ports.values()]
            neighbor_cores = [n for n in neighbor_ids if n in self.switches
                               and self.switches[n].switch_type == SwitchType.CORE]
            neighbor_edges = [n for n in neighbor_ids if n in self.switches
                               and self.switches[n].switch_type == SwitchType.EDGE]
            if len(neighbor_cores) != half_k:
                errors.append(
                    f"Aggregation switch {sw.switch_id} connects to {len(neighbor_cores)} "
                    f"core switches, expected {half_k}"
                )
            if len(neighbor_edges) != cfg.edge_per_pod:
                errors.append(
                    f"Aggregation switch {sw.switch_id} connects to {len(neighbor_edges)} "
                    f"edge switches, expected {cfg.edge_per_pod}"
                )
            for eid in neighbor_edges:
                if self.switches[eid].pod != sw.pod:
                    errors.append(
                        f"Aggregation switch {sw.switch_id} (pod {sw.pod}) connects to "
                        f"out-of-pod edge switch {eid} (pod {self.switches[eid].pod})"
                    )

        # 6. Every core switch connects to exactly one aggregation switch
        #    per pod (i.e. `pods` total neighbors, one from each pod).
        for sw in self.switches.values():
            if sw.switch_type != SwitchType.CORE:
                continue
            neighbor_ids = [p.neighbor for p in sw.ports.values()]
            pods_seen = [self.switches[n].pod for n in neighbor_ids if n in self.switches]
            if len(neighbor_ids) != cfg.pods:
                errors.append(
                    f"Core switch {sw.switch_id} connects to {len(neighbor_ids)} switches, "
                    f"expected {cfg.pods} (one per pod)"
                )
            if len(set(pods_seen)) != len(pods_seen):
                errors.append(f"Core switch {sw.switch_id} has duplicate connections to the same pod")

        # 7. Overall connectivity: the graph should be connected.
        if self.graph.number_of_nodes() > 0 and not nx.is_connected(self.graph):
            errors.append("Topology graph is not fully connected")

        return errors

    def is_valid(self) -> bool:
        return len(self.validate()) == 0

    # ------------------------------------------------------------------
    # Convenience accessors
    # ------------------------------------------------------------------
    def get_link_between(self, node_a: str, node_b: str) -> Optional[Link]:
        link_id = self.graph.get_edge_data(node_a, node_b, {}).get("link_id")
        return self.links.get(link_id) if link_id else None

    def summary(self) -> str:
        cfg = self.config
        edge_count = sum(1 for s in self.switches.values() if s.switch_type == SwitchType.EDGE)
        agg_count = sum(1 for s in self.switches.values() if s.switch_type == SwitchType.AGGREGATION)
        core_count = sum(1 for s in self.switches.values() if s.switch_type == SwitchType.CORE)
        lines = [
            f"Fat-Tree (k={cfg.k})",
            f"  Pods:                {cfg.pods}",
            f"  Hosts:               {len(self.hosts)} (expected {cfg.total_hosts})",
            f"  Edge switches:       {edge_count} (expected {cfg.total_edge_switches})",
            f"  Aggregation switches:{agg_count} (expected {cfg.total_agg_switches})",
            f"  Core switches:       {core_count} (expected {cfg.core_count})",
            f"  Links:               {len(self.links)} (expected {cfg.total_links})",
            f"  Link capacity:       {cfg.link_capacity_bps / 1e9:.1f} Gbps",
        ]
        return "\n".join(lines)
