"""
topology.py
============
Matrix-driven topology for the Mahout simulation.

Instead of hand-building a networkx.Graph with add_edges_from(...), the
whole topology is now described by plain numerical matrices, exactly as
specified:

  A  Adjacency         (|V|x|V|)  A[i][j] = 1 if link (i,j) exists
  C  Capacity          (|V|x|V|)  link capacity in bits/sec
  B  Residual bw       (|V|x|V|)  C - sum(flow rates on i,j); recomputed
                                   every time a flow is placed/removed
  D  Delay             (|V|x|V|)  fixed propagation + load-dependent queuing
  L  Loss              (|V|x|V|)  per-link loss ratio, grows with utilization
  T  Traffic matrix    (|hosts|x|hosts|) demand per src/dst pair for a slot,
                                   bimodal: ~10% elephant flows / ~90% bytes,
                                   ~90% mice flows / ~10% bytes

You only ever hand this module A and C (plus optional propagation delays);
B, D and L are derived quantities kept live as the simulation runs.

The rest of the codebase (Switch, ECMPRouter, MahoutController,
SimulationState, interface.py) keeps working unmodified: MatrixTopology
exposes `.graph` (a networkx.Graph), `.capacity_matrix` and `.load_matrix`
as label-keyed dicts in the exact shape those classes already expect.
"""

import random
import networkx as nx


class MatrixTopology:
    def __init__(self, adjacency_matrix, capacity_matrix, node_labels=None,
                 propagation_delay_matrix=None,
                 queuing_delay_coeff=5e-9,
                 loss_max=0.05, loss_exponent=4):
        n = len(adjacency_matrix)
        self.n = n
        self.nodes = node_labels or [f"s{i + 1}" for i in range(n)]
        self.A = adjacency_matrix

        # fixed propagation delay per link (seconds); default = 1ms wherever
        # a link exists, 0 otherwise -- pass your own matrix for real numbers
        self.P = propagation_delay_matrix or [
            [0.001 if adjacency_matrix[i][j] else 0.0 for j in range(n)]
            for i in range(n)
        ]
        self.queuing_delay_coeff = queuing_delay_coeff
        self.loss_max = loss_max
        self.loss_exponent = loss_exponent

        # C and the running load, as label-keyed dicts -- this is the shape
        # Switch / ECMPRouter / MahoutController / SimulationState already
        # consume, so nothing downstream needs to change.
        self.capacity_matrix = {
            self.nodes[i]: {self.nodes[j]: capacity_matrix[i][j] for j in range(n)}
            for i in range(n)
        }
        self.load_matrix = {u: {v: 0 for v in self.nodes} for u in self.nodes}

        self.graph = nx.Graph()
        self.graph.add_nodes_from(self.nodes)
        for i in range(n):
            for j in range(i + 1, n):
                if adjacency_matrix[i][j]:
                    self.graph.add_edge(self.nodes[i], self.nodes[j])

    # ---- B: residual bandwidth = C - load ----
    def residual_bandwidth(self, u, v):
        return max(self.capacity_matrix[u][v] - self.load_matrix[u][v], 0)

    @property
    def B(self):
        return {u: {v: self.residual_bandwidth(u, v) for v in self.nodes} for u in self.nodes}

    # ---- D: fixed propagation delay + load-dependent queuing term ----
    def delay(self, u, v):
        i, j = self.nodes.index(u), self.nodes.index(v)
        prop = self.P[i][j]
        cap = self.capacity_matrix[u][v]
        if not cap:
            return float("inf")
        util = min(self.load_matrix[u][v] / cap, 0.999)
        queuing = self.queuing_delay_coeff / (1 - util)  # blows up near saturation
        return prop + queuing

    @property
    def D(self):
        return {u: {v: self.delay(u, v) for v in self.nodes} for u in self.nodes}

    # ---- L: per-link loss ratio, grows with utilization ----
    def loss(self, u, v):
        cap = self.capacity_matrix[u][v]
        if not cap:
            return 0.0
        util = min(self.load_matrix[u][v] / cap, 1.0)
        return self.loss_max * (util ** self.loss_exponent)

    @property
    def L(self):
        return {u: {v: self.loss(u, v) for v in self.nodes} for u in self.nodes}

    # ---- update on every flow placement (called by MahoutController) ----
    def place_flow(self, path, bits):
        """Add load along `path` (list of node labels), symmetric both ways."""
        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            self.load_matrix[u][v] += bits
            self.load_matrix[v][u] += bits

    def remove_flow(self, path, bits):
        for i in range(len(path) - 1):
            u, v = path[i], path[i + 1]
            self.load_matrix[u][v] = max(0, self.load_matrix[u][v] - bits)
            self.load_matrix[v][u] = max(0, self.load_matrix[v][u] - bits)


def build_fattree_matrices(k=4, link_capacity_gbps=10):
    """Build the adjacency matrix A and capacity matrix C for a K-ary
    Fat-Tree (Clos) topology, plus the matching node labels, all following
    this exact component-index mapping (i, j = 0 .. n-1):

        i in {0            .. hosts-1}                -> Host   (i+1)
        i in {hosts         .. hosts+edge-1}           -> Edge   (i-hosts+1)
        i in {hosts+edge     .. hosts+edge+agg-1}      -> Aggregation (i-hosts-edge+1)
        i in {hosts+edge+agg .. hosts+edge+agg+core-1} -> Core   (i-hosts-edge-agg+1)

    For K=4 this gives 16 hosts, 8 edge, 8 aggregation, 4 core switches
    (36 nodes total) and 48 links, matching the standard Fat-Tree(K) sizing:
        hosts = K^3 / 4
        edge switches = aggregation switches = K^2 / 2
        core switches = (K/2)^2
    """
    pods = k
    edge_per_pod = k // 2
    agg_per_pod = k // 2
    hosts_per_edge = k // 2
    core_per_group = k // 2

    n_hosts = pods * edge_per_pod * hosts_per_edge   # K^3/4
    n_edge = pods * edge_per_pod                     # K^2/2
    n_agg = pods * agg_per_pod                       # K^2/2
    n_core = core_per_group * core_per_group          # (K/2)^2
    n = n_hosts + n_edge + n_agg + n_core

    # Component-index offsets, matching the mapping described above
    host_off = 0
    edge_off = n_hosts
    agg_off = n_hosts + n_edge
    core_off = n_hosts + n_edge + n_agg

    nodes = (
        [f"Host{i + 1}" for i in range(n_hosts)] +
        [f"Edge{i + 1}" for i in range(n_edge)] +
        [f"Agg{i + 1}" for i in range(n_agg)] +
        [f"Core{i + 1}" for i in range(n_core)]
    )

    A = [[0] * n for _ in range(n)]

    def link(a, b):
        A[a][b] = 1
        A[b][a] = 1

    # --- Host <-> Edge links ---
    host_idx = 0
    for p in range(pods):
        for e_local in range(edge_per_pod):
            edge_i = edge_off + (p * edge_per_pod + e_local)
            for _ in range(hosts_per_edge):
                host_i = host_off + host_idx
                link(host_i, edge_i)
                host_idx += 1

    # --- Edge <-> Aggregation links (within the same pod, full bipartite) ---
    for p in range(pods):
        pod_edges = [edge_off + p * edge_per_pod + e for e in range(edge_per_pod)]
        pod_aggs = [agg_off + p * agg_per_pod + a for a in range(agg_per_pod)]
        for e_i in pod_edges:
            for a_i in pod_aggs:
                link(e_i, a_i)

    # --- Aggregation <-> Core links ---
    # local index 0 of each pod's agg switches -> core group 0
    # local index 1 of each pod's agg switches -> core group 1, etc.
    for p in range(pods):
        for a_local in range(agg_per_pod):
            agg_i = agg_off + p * agg_per_pod + a_local
            group = a_local
            for c_local in range(core_per_group):
                core_i = core_off + group * core_per_group + c_local
                link(agg_i, core_i)

    bps = link_capacity_gbps * 1_000_000_000  # Gbps -> bits/sec
    C = [[bps if A[i][j] else 0 for j in range(n)] for i in range(n)]

    return A, C, nodes


def fattree_addressing(k=4):
    """
    Build the structured IP addressing scheme for a K-ary Fat-Tree, exactly
    as described in ECMP.docx (itself the classic Al-Fares et al. scheme),
    using the *same* component-index mapping / loop order as
    build_fattree_matrices() so node labels line up 1:1:

        Pod switches   : 10.pod.switch.1        (switch = local index 0..k-1
                                                   in the pod; edge switches
                                                   use 0..k/2-1, aggregation
                                                   switches use k/2..k-1)
        Core switches   : 10.k.j.i               (j, i in 1..k/2, grid position)
        Hosts           : 10.pod.switch.ID       (switch = its edge switch's
                                                   local index, ID in 2..k/2+1)

    Returns a dict of metadata, keyed by node label, plus reverse lookups:
        ip_of_node[node]      -> "10.p.s.h" string
        node_of_ip[ip]        -> node label
        tier_of_node[node]    -> "host" | "edge" | "agg" | "core"
        pod_of_node[node]     -> pod index (int), or None for core switches
        switch_idx_of_node[node] -> local switch index within the pod
                                     (0..k-1) for edge/agg, or None
    """
    pods = k
    edge_per_pod = k // 2
    agg_per_pod = k // 2
    hosts_per_edge = k // 2
    core_per_group = k // 2

    n_hosts = pods * edge_per_pod * hosts_per_edge
    n_edge = pods * edge_per_pod
    n_agg = pods * agg_per_pod
    n_core = core_per_group * core_per_group

    ip_of_node, node_of_ip = {}, {}
    tier_of_node, pod_of_node, switch_idx_of_node = {}, {}, {}

    # --- hosts: 10.pod.edgeSwitchLocalIndex.(hostLocal+2) ---
    for host_idx in range(n_hosts):
        p = host_idx // (edge_per_pod * hosts_per_edge)
        rem = host_idx % (edge_per_pod * hosts_per_edge)
        e_local = rem // hosts_per_edge
        host_local = rem % hosts_per_edge
        label = f"Host{host_idx + 1}"
        ip = f"10.{p}.{e_local}.{host_local + 2}"
        ip_of_node[label] = ip
        node_of_ip[ip] = label
        tier_of_node[label] = "host"
        pod_of_node[label] = p
        switch_idx_of_node[label] = e_local

    # --- edge switches: switch local index = e_local (0..k/2-1) ---
    for edge_idx in range(n_edge):
        p = edge_idx // edge_per_pod
        e_local = edge_idx % edge_per_pod
        label = f"Edge{edge_idx + 1}"
        ip = f"10.{p}.{e_local}.1"
        ip_of_node[label] = ip
        node_of_ip[ip] = label
        tier_of_node[label] = "edge"
        pod_of_node[label] = p
        switch_idx_of_node[label] = e_local

    # --- aggregation switches: switch local index = edge_per_pod + a_local ---
    for agg_idx in range(n_agg):
        p = agg_idx // agg_per_pod
        a_local = agg_idx % agg_per_pod
        s_idx = edge_per_pod + a_local
        label = f"Agg{agg_idx + 1}"
        ip = f"10.{p}.{s_idx}.1"
        ip_of_node[label] = ip
        node_of_ip[ip] = label
        tier_of_node[label] = "agg"
        pod_of_node[label] = p
        switch_idx_of_node[label] = s_idx

    # --- core switches: grid position (group=row, c_local=col), 1-based ---
    for core_idx in range(n_core):
        group = core_idx // core_per_group
        c_local = core_idx % core_per_group
        label = f"Core{core_idx + 1}"
        ip = f"10.{k}.{group + 1}.{c_local + 1}"
        ip_of_node[label] = ip
        node_of_ip[ip] = label
        tier_of_node[label] = "core"
        pod_of_node[label] = None
        switch_idx_of_node[label] = None

    return {
        "k": k,
        "ip_of_node": ip_of_node,
        "node_of_ip": node_of_ip,
        "tier_of_node": tier_of_node,
        "pod_of_node": pod_of_node,
        "switch_idx_of_node": switch_idx_of_node,
    }


def build_fattree_topology(k=4, link_capacity_gbps=10):
    """Fat-Tree (Clos) topology, K=4 by default: 16 hosts, 20 switches
    (8 edge, 8 aggregation, 4 core), 48 links -- expressed purely as
    adjacency/capacity matrices and handed to MatrixTopology.

    Also attaches the structured IP addressing scheme from
    fattree_addressing() onto the returned MatrixTopology (as
    .ip_of_node / .node_of_ip / .tier_of_node / .pod_of_node /
    .switch_idx_of_node / .k) so routing code (ecmp_two_level.py) can do
    real prefix/suffix (LPM) lookups against it, per ECMP.docx.
    """
    A, C, nodes = build_fattree_matrices(k=k, link_capacity_gbps=link_capacity_gbps)
    topo = MatrixTopology(A, C, node_labels=nodes)

    addr = fattree_addressing(k=k)
    topo.k = addr["k"]
    topo.ip_of_node = addr["ip_of_node"]
    topo.node_of_ip = addr["node_of_ip"]
    topo.tier_of_node = addr["tier_of_node"]
    topo.pod_of_node = addr["pod_of_node"]
    topo.switch_idx_of_node = addr["switch_idx_of_node"]
    return topo


# Kept for backward compatibility with the rest of the codebase, which
# calls build_example_topology(); now builds the Fat-Tree(K=4) instead of
# the old 3-switch triangle demo.
def build_example_topology():
    return build_fattree_topology(k=4, link_capacity_gbps=10)


class TrafficMatrixGenerator:
    """Generates a |hosts| x |hosts| demand matrix T for one time slot,
    following the classic bimodal datacenter mix: ~10% of source/destination
    pairs are elephants carrying ~90% of the bytes, the remaining ~90% of
    pairs are mice carrying ~10% of the bytes.

    This is a modeling/demand-generation utility (e.g. to decide how big to
    make the flows you then submit) -- it does not itself inject traffic;
    actual flows sent through the simulation are the explicit FlowSpecs you
    create yourself (see flows.py) or submit from interface.py.
    """

    def __init__(self, hosts, elephant_fraction=0.1, elephant_byte_share=0.9,
                 total_bytes_per_slot=1_000_000):  #1000000000
        self.hosts = hosts
        self.elephant_fraction = elephant_fraction
        self.elephant_byte_share = elephant_byte_share
        self.total_bytes_per_slot = total_bytes_per_slot

    def generate(self):
        pairs = [(s, d) for s in self.hosts for d in self.hosts if s != d]
        random.shuffle(pairs)

        n_elephant = max(1, round(len(pairs) * self.elephant_fraction))
        elephant_pairs = pairs[:n_elephant]
        mice_pairs = pairs[n_elephant:]

        elephant_bytes_total = self.total_bytes_per_slot * self.elephant_byte_share
        mice_bytes_total = self.total_bytes_per_slot - elephant_bytes_total

        T = {s: {d: 0 for d in self.hosts} for s in self.hosts}
        for s, d in elephant_pairs:
            T[s][d] = elephant_bytes_total / max(1, len(elephant_pairs))
        for s, d in mice_pairs:
            T[s][d] = mice_bytes_total / max(1, len(mice_pairs))
        return T