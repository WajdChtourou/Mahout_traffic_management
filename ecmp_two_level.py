"""
ecmp_two_level.py
==================
ECMP à deux niveaux (table de préfixes + table de suffixes) pour la
diffusion statique du trafic "mice" dans une topologie Fat-Tree/Clos,
tel que décrit dans ECMP.docx (schéma d'Al-Fares et al.) :

  1. Adressage IP structuré (10.pod.switch.host / 10.k.j.i pour le cœur),
     fourni par topology.fattree_addressing() / MatrixTopology.

  2. Table primaire (préfixes, LPM) : une entrée "terminante" par sous-réseau
     directement connecté. Si le préfixe correspond, le paquet part
     directement vers la destination -- pas de hachage.

  3. Table secondaire (suffixes) : si la recherche primaire n'est PAS
     terminante (trafic à faire remonter), on consulte une table indexée
     par le suffixe de l'IP destination (l'ID de l'hôte = dernier octet).
     Ce suffixe choisit un port de sortie parmi les liens montants à coût
     égal -- avec un décalage ("pos") propre à chaque switch pour éviter
     que deux switches ne saturent systématiquement le même lien montant
     pour le même ID d'hôte (Algorithm 1 du papier Fat-Tree).

  4. Cœur (Algorithm 2) : uniquement des préfixes terminants /16
     (10.pod.0.0/16) -> chaque switch cœur a exactement un lien par pod,
     donc pas besoin de table de suffixes au niveau du cœur.

Important, et volontairement différent de l'ancien ECMPRouter (hash du
5-tuple applicatif) : ici la répartition se fait sur l'ID de l'HÔTE de
destination (comme dans le papier / le document), donc TOUS les flux vers
un même hôte suivent le même chemin (bonne répartition agrégée, pas de
réordonnancement), alors que des flux vers des hôtes différents peuvent
diverger dès le premier saut montant.
"""

import ipaddress
import networkx as nx
from scapy.all import IP


class TwoLevelECMPRouter:
    """Drop-in replacement for the old hash-based ECMPRouter: same
    `route(pkt, src_node=None, dst_node=None)` -> path (list of node
    labels) interface, so Switch.forward() / mahout_sim.py / interface.py
    don't need to change, only the routing *policy* underneath changes.
    """

    def __init__(self, topology, state=None):
        required = ("ip_of_node", "node_of_ip", "tier_of_node",
                    "pod_of_node", "switch_idx_of_node", "k")
        if not all(hasattr(topology, attr) for attr in required):
            raise ValueError(
                "TwoLevelECMPRouter requires a topology built with "
                "topology.build_fattree_topology(), which attaches the "
                "structured IP addressing (ip_of_node, pod_of_node, ...) "
                "that the two-level prefix/suffix algorithm needs."
            )
        self.topology = topology
        self.graph = topology.graph
        self.state = state

        self._down_neighbors = {}  # node -> [neighbors closer to hosts]
        self._up_neighbors = {}    # node -> [neighbors closer to the core]
        self._pod_of_core_link = {}  # (core_node, pod) -> the one agg neighbor
        self._build_adjacency_views()

    # ------------------------------------------------------------------
    # One-time setup: classify every switch's neighbors as "up" (towards
    # the core) or "down" (towards the hosts), from the tier metadata.
    # ------------------------------------------------------------------
    def _build_adjacency_views(self):
        tier = self.topology.tier_of_node
        tier_rank = {"host": 0, "edge": 1, "agg": 2, "core": 3}

        for node in self.graph.nodes():
            if tier[node] == "host":
                continue
            down, up = [], []
            for nb in self.graph.neighbors(node):
                if tier_rank[tier[nb]] < tier_rank[tier[node]]:
                    down.append(nb)
                else:
                    up.append(nb)
            # deterministic order -> deterministic, reproducible port numbers
            self._down_neighbors[node] = sorted(down)
            self._up_neighbors[node] = sorted(up)

            if tier[node] == "core":
                for nb in down:
                    self._pod_of_core_link[(node, self.topology.pod_of_node[nb])] = nb

    # ------------------------------------------------------------------
    # Table primaire (préfixes / LPM)
    # ------------------------------------------------------------------
    def _terminating_next_hop(self, switch, dst_ip):
        """Return the directly-connected next hop for `dst_ip` if `switch`
        owns a terminating prefix for it, else None (=> fall through to
        the secondary/suffix table, or -- for core switches -- no route)."""
        tier = self.topology.tier_of_node[switch]
        dst = ipaddress.ip_address(dst_ip)

        if tier == "edge":
            # Terminating iff dst is one of this edge switch's own hosts
            # (10.pod.switch_idx.0/24, matched here host-by-host).
            for host in self._down_neighbors[switch]:
                if self.topology.ip_of_node[host] == dst_ip:
                    return host
            return None

        if tier == "agg":
            # Terminating iff dst lives under one of the edge switches
            # this aggregation switch is directly connected to.
            pod = self.topology.pod_of_node[switch]
            for edge_sw in self._down_neighbors[switch]:
                edge_idx = self.topology.switch_idx_of_node[edge_sw]
                subnet = ipaddress.ip_network(f"10.{pod}.{edge_idx}.0/24")
                if dst in subnet:
                    return edge_sw
            return None

        if tier == "core":
            # Algorithm 2: only terminating /16 prefixes, one per pod.
            octets = dst_ip.split(".")
            pod = int(octets[1])
            return self._pod_of_core_link.get((switch, pod))

        return None

    # ------------------------------------------------------------------
    # Table secondaire (suffixes) -- Algorithm 1
    # ------------------------------------------------------------------
    def _suffix_next_hop(self, switch, dst_ip):
        """Non-terminating (inter-pod-bound) traffic: pick one of the
        equal-cost uplinks deterministically from the destination host's
        ID (last IP octet), offset per-switch so that different pod
        switches don't all pick the same uplink for the same host ID."""
        uplinks = self._up_neighbors.get(switch, [])
        if not uplinks:
            return None
        host_id = int(dst_ip.split(".")[-1])
        # "décalage modulo" -- each switch's own local index in the pod
        # rotates which uplink a given host id lands on, spreading load
        # across aggregation/core switches instead of always picking the
        # same one for a given destination.
        offset = self.topology.switch_idx_of_node.get(switch, 0) or 0
        port = (host_id + offset) % len(uplinks)
        return uplinks[port]

    # ------------------------------------------------------------------
    # Public API -- same shape as the old ECMPRouter.route()
    # ------------------------------------------------------------------
    def route(self, pkt, src_node=None, dst_node=None):
        """Hop-by-hop simulate the two-level table lookup at every switch
        from `src_node` to `dst_node`, exactly like a real Fat-Tree switch
        would: LPM against the primary/prefix table first, and only if
        that's not terminating, fall back to the suffix table. Returns the
        full path (list of node labels), or None if unreachable."""
        dst_ip = pkt[IP].dst if pkt is not None else None
        if dst_ip is None:
            dst_ip = self.topology.ip_of_node.get(dst_node)
        if dst_ip is None or src_node is None or dst_node is None:
            return None

        path = [src_node]
        current = src_node
        visited = set()

        while current != dst_node:
            if current in visited:
                return None  # safety net against any routing loop
            visited.add(current)

            next_hop = self._terminating_next_hop(current, dst_ip)
            if next_hop is None:
                next_hop = self._suffix_next_hop(current, dst_ip)
            if next_hop is None:
                return None

            path.append(next_hop)
            current = next_hop

            # The route is physically complete as soon as we reach the
            # host the packet is actually addressed to -- even if the
            # caller's `dst_node` is (as usual) the egress *switch* rather
            # than the host itself, so don't loop past the real delivery.
            if self.topology.tier_of_node.get(current) == "host":
                break

            if len(path) > len(self.graph.nodes()):
                return None  # defensive bound, should never trigger

        if self.state is not None:
            flow_key = _flow_key_of(pkt)
            self.state.record_mice_path(flow_key, path)
            self.state.log(f"Mice flow {flow_key[:2]} -> two-level ECMP path {path}")

        return path


def _flow_key_of(pkt):
    """Same 5-tuple extraction as mahout_sim.Switch.flow_key_of, duplicated
    here (rather than imported) to avoid a circular import between this
    module and mahout_sim.py."""
    ip = pkt[IP]
    l4 = ip.payload
    sport = getattr(l4, "sport", 0)
    dport = getattr(l4, "dport", 0)
    proto = "TCP" if l4.name == "TCP" else "UDP"
    return (ip.src, ip.dst, sport, dport, proto)
