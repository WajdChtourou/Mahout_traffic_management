"""
Mahout SDN Elephant/Mice Flow Simulation
==========================================
Simulates:
  - IPv4 packet construction using scapy
  - Shim layer flow classifier (elephant/mice detection) on end hosts
  - DSCP marking (000011 binary = 3 decimal) in the ToS byte
  - Switch data-plane behavior: fast-path forward vs. send-to-controller
  - ECMP routing for the default/mice path (no controller involvement)
  - Mahout controller flow-table installation logic
  - A topology built purely from numerical matrices (topology.py)
  - User-defined flows (flows.py): you say "send 100MB from A to B" and it
    is packetized and transmitted packet-by-packet, tracked end to end
  - Live JSON state export (mahout_state.json) so a companion script,
    interface.py, can plot what's happening -- and can also submit new
    flows to test, via a small JSON "mailbox" file this script polls

Run directly: `python3 mahout_simulation.py`. It runs continuously
(Ctrl+C to stop), writing mahout_state.json after every step. Run
`python3 interface.py` in another terminal at the same time to visualize
and to submit flows from the GUI.
"""

from scapy.all import IP, TCP, UDP
import time
import json
import os
from collections import deque
import networkx as nx

from topology import MatrixTopology, build_example_topology, TrafficMatrixGenerator
from flows import Flow, FlowSpec, FlowTransmission, FlowManager
from ecmp_two_level import TwoLevelECMPRouter


# ---------------------------------------------------------------------------
# 1. DSCP / ToS helpers
# ---------------------------------------------------------------------------
# The IPv4 "Type of Service" byte (pkt[IP].tos in scapy) is split into:
#   bits 0-5 : DSCP (Differentiated Services Code Point)
#   bits 6-7 : ECN  (Explicit Congestion Notification)
# Your elephant marking "000011" is a 6-bit DSCP value = 3 decimal.

ELEPHANT_DSCP = 0b000011   # = 3, your custom elephant-flow marking
MICE_DSCP = 0b000000       # default / unmarked


def dscp_to_tos(dscp, ecn=0):
    """Pack a 6-bit DSCP value (+2-bit ECN) into the 8-bit ToS byte."""
    return (dscp << 2) | ecn


def tos_to_dscp(tos):
    """Extract the 6-bit DSCP value back out of the ToS byte."""
    return (tos >> 2) & 0x3F


# ---------------------------------------------------------------------------
# 2. Shim layer -- installed on end hosts (datacenters)
# ---------------------------------------------------------------------------

class ShimLayer:
    """
    Watches outgoing flows from a host and classifies them as elephant
    once accumulated bytes cross a threshold (the classic Mahout heuristic
    is much cheaper than switch-side polling because it's done at the
    end host, which already knows the socket/flow's byte count).
    """

    def __init__(self, elephant_byte_threshold=100_000, state=None):
        self.flows = {}
        self.threshold = elephant_byte_threshold
        self.state = state  # optional SimulationState, for interface.py

    def observe_packet(self, flow: Flow, packet_size: int):
        key = flow.key()
        if key not in self.flows:
            self.flows[key] = flow
        f = self.flows[key]
        f.update(packet_size)

        if not f.is_elephant and f.bytes_sent >= self.threshold:
            f.is_elephant = True
            print(f"[Shim] Elephant flow detected: {f}")
            if self.state is not None:
                self.state.log(f"Elephant flow detected: {f.src_ip}->{f.dst_ip}:{f.dst_port}")
        return f.is_elephant

    def mark_packet(self, pkt, flow: Flow):
        """Set the DSCP field on the packet's IP header per the flow's class."""
        dscp = ELEPHANT_DSCP if flow.is_elephant else MICE_DSCP
        pkt[IP].tos = dscp_to_tos(dscp)
        return pkt


# ---------------------------------------------------------------------------
# 3. Packet generator (simulates end-host traffic)
# ---------------------------------------------------------------------------

def make_packet(src_ip, dst_ip, sport, dport, size=1500, proto="TCP"):
    """Build one IPv4 packet with a TCP or UDP payload padded to `size` bytes.
    Every packet belonging to the same flow shares this exact header; only
    the payload changes -- this is how a `total_bytes` flow gets chunked
    into `total_packets` packets in flows.FlowSpec."""
    l4 = TCP(sport=sport, dport=dport) if proto == "TCP" else UDP(sport=sport, dport=dport)
    payload_len = max(0, size - 40)  # rough header overhead
    pkt = IP(src=src_ip, dst=dst_ip) / l4 / ("X" * payload_len)
    return pkt


# ---------------------------------------------------------------------------
# 4. Switch -- simulates an OpenFlow-style switch flow table
# ---------------------------------------------------------------------------

class Switch:
    def __init__(self, switch_id, ecmp_router=None):
        self.id = switch_id
        self.flow_table = {}  # 5-tuple -> action dict
        self.ecmp_router = ecmp_router  # used for DEFAULT_PATH (mice) forwarding

    @staticmethod
    def flow_key_of(pkt):
        ip = pkt[IP]
        l4 = ip.payload
        sport = getattr(l4, "sport", 0)
        dport = getattr(l4, "dport", 0)
        proto = "TCP" if l4.name == "TCP" else "UDP"
        return (ip.src, ip.dst, sport, dport, proto)

    def match(self, pkt):
        return self.flow_table.get(self.flow_key_of(pkt))

    def install_rule(self, flow_key, action):
        """action e.g. {"out_port": next_hop, "path": [...], "priority": 100}"""
        self.flow_table[flow_key] = action
        print(f"[Switch {self.id}] Installed rule {flow_key} -> {action}")

    def forward(self, pkt, src_node=None, dst_node=None):
        """
        Data-plane decision:
          - existing rule            -> FAST_PATH (bypasses controller entirely)
          - elephant DSCP, no rule   -> TO_CONTROLLER (PacketIn)
          - otherwise (mice)         -> DEFAULT_PATH, routed locally via ECMP
                                        (no controller round trip needed)

        `src_node`/`dst_node` let the caller pin the exact topology nodes to
        route between (used for user-submitted flows, which carry their own
        ingress/egress switch); if omitted, falls back to the ECMP router's
        host->switch mapping.
        """
        rule = self.match(pkt)
        if rule is not None:
            return "FAST_PATH", rule

        if tos_to_dscp(pkt[IP].tos) == ELEPHANT_DSCP:
            return "TO_CONTROLLER", None

        if self.ecmp_router is not None:
            ecmp_path = self.ecmp_router.route(pkt, src_node=src_node, dst_node=dst_node)
            return "DEFAULT_PATH", ecmp_path

        return "DEFAULT_PATH", None


# ---------------------------------------------------------------------------
# 5. Simulation state -- bridge to interface.py
# ---------------------------------------------------------------------------
# interface.py runs as a SEPARATE process and cannot import live Python
# objects from this script. Instead, this class writes a JSON snapshot of
# the topology, link loads, delay/loss, installed elephant paths, ECMP mice
# paths, the flow log (active/pending/completed), and a rolling event log
# to disk after every meaningful event. interface.py polls that file on a
# timer and redraws -- giving a near-real-time view while this script runs.
# The reverse direction (interface.py -> this script) uses the same
# file-bridge pattern: FlowManager polls mahout_flow_requests.json, which
# interface.py's submission form writes to.

STATE_FILE = "mahout_state.json"


class SimulationState:
    def __init__(self, topology: MatrixTopology, state_file=STATE_FILE):
        self.topology = topology
        self.state_file = state_file
        self.events = deque(maxlen=15)
        self.elephant_paths = {}   # str(flow_key) -> path, for CURRENTLY ACTIVE elephant flows
        self.mice_paths = {}       # str(flow_key) -> path, for CURRENTLY ACTIVE mice flows
        self.flow_log = {"active": [], "pending": [], "completed": []}

    def log(self, message):
        ts = time.strftime("%H:%M:%S")
        self.events.appendleft(f"[{ts}] {message}")

    def record_elephant_path(self, flow_key, path):
        self.elephant_paths[str(flow_key)] = path

    def record_mice_path(self, flow_key, path):
        self.mice_paths[str(flow_key)] = path

    def set_flow_log(self, flow_log):
        self.flow_log = flow_log

    def sync_active_paths(self, flow_manager: FlowManager):
        """Rebuild the elephant/mice path overlays from the flows that are
        CURRENTLY active, so the graph only shows live routes rather than
        accumulating every route ever assigned."""
        self.elephant_paths = {}
        self.mice_paths = {}
        for tx in flow_manager.active:
            if not tx.route:
                continue
            if tx.classification == "elephant":
                self.elephant_paths[tx.spec.flow_id] = tx.route
            else:
                self.mice_paths[tx.spec.flow_id] = tx.route

    def snapshot(self):
        return {
            "timestamp": time.time(),
            "nodes": list(self.topology.graph.nodes()),
            "edges": [list(e) for e in self.topology.graph.edges()],
            "capacity_matrix": self.topology.capacity_matrix,
            "link_load_matrix": self.topology.load_matrix,
            "delay_matrix": self.topology.D,
            "loss_matrix": self.topology.L,
            "elephant_paths": self.elephant_paths,
            "mice_paths": self.mice_paths,
            "flow_log": self.flow_log,
            "events": list(self.events),
        }

    def write(self):
        """Atomic write (write to temp file, then rename) so interface.py
        never reads a half-written / corrupt JSON file mid-update.

        On Windows, os.replace() can occasionally raise PermissionError if
        another process (interface.py reading the file, antivirus, OneDrive
        sync, etc.) has it open at that exact instant. Retry a few times
        with a short backoff instead of crashing the whole simulation.
        """
        tmp = self.state_file + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.snapshot(), f)

        last_err = None
        for attempt in range(10):
            try:
                os.replace(tmp, self.state_file)
                return
            except PermissionError as e:
                last_err = e
                time.sleep(0.05)
        print(f"[SimulationState] Warning: could not update {self.state_file} "
              f"after several retries ({last_err}); will try again next step.")


# ---------------------------------------------------------------------------
# 6. ECMP router -- default path for mice flows (no controller involved)
# ---------------------------------------------------------------------------
# NOTE: this hash-of-5-tuple ECMPRouter is kept for reference/comparison but
# is no longer used by the __main__ run loop below. The router now
# instantiated is ecmp_two_level.TwoLevelECMPRouter, which implements the
# two-level prefix/suffix (LPM + destination-host-suffix) table algorithm
# described in ECMP.docx instead of hashing the full 5-tuple like an
# OpenFlow SELECT group would.

class ECMPRouter:
    """
    Equal-Cost Multi-Path routing for mice traffic.

    Real switches implement this locally via a pre-provisioned "group table"
    (OpenFlow SELECT/FAST_FAILOVER groups): among all shortest paths between
    src and dst, pick one deterministically per-flow using a hash of the
    5-tuple. This:
      - keeps all packets of the SAME flow on the SAME path (no reordering)
      - spreads DIFFERENT flows across the available equal-cost paths
        (load balancing), without ever bothering the controller
    """

    def __init__(self, topology: nx.Graph, host_to_switch=None, weight=None, state=None):
        self.topology = topology
        self.host_to_switch = host_to_switch or {}
        self.weight = weight  # e.g. "hop count" (None) or a link-metric key
        self.state = state    # optional SimulationState, for interface.py

    def equal_cost_paths(self, src_node, dst_node):
        """All shortest (equal-cost) paths between two nodes."""
        try:
            return list(nx.all_shortest_paths(self.topology, src_node, dst_node,
                                                weight=self.weight))
        except nx.NetworkXNoPath:
            return []

    @staticmethod
    def _flow_hash(flow_key):
        """Deterministic hash of the 5-tuple (stable across runs, unlike
        Python's built-in hash() which is randomized per-process for strings)."""
        import hashlib
        raw = "|".join(str(x) for x in flow_key).encode()
        return int(hashlib.md5(raw).hexdigest(), 16)

    def route(self, pkt, src_node=None, dst_node=None):
        """Return the ECMP-selected path for this packet's flow, or None.
        `src_node`/`dst_node` override the host->switch lookup when the
        caller already knows the exact ingress/egress switches (as
        user-submitted FlowSpecs do)."""
        ip = pkt[IP]
        flow_key = Switch.flow_key_of(pkt)
        src_node = src_node or self.host_to_switch.get(ip.src, ip.src)
        dst_node = dst_node or self.host_to_switch.get(ip.dst, ip.dst)

        paths = self.equal_cost_paths(src_node, dst_node)
        if not paths:
            return None 

        idx = self._flow_hash(flow_key) % len(paths)
        path = paths[idx]

        if self.state is not None:
            self.state.record_mice_path(flow_key, path)
            self.state.log(f"Mice flow {flow_key[:2]} -> ECMP path {path}")

        return path


# ---------------------------------------------------------------------------
# 7. Mahout Controller -- computes paths & installs entries for elephants
# ---------------------------------------------------------------------------

class MahoutController:
    def __init__(self, topology: MatrixTopology, host_to_switch=None, state=None):
        self.topology = topology
        self.graph = topology.graph
        # kept as direct references into the topology so B/D/L stay in sync
        # whenever a flow is placed
        self.capacity_matrix = topology.capacity_matrix
        self.link_load_matrix = topology.load_matrix
        self.host_to_switch = host_to_switch or {}
        self.switches = {}
        self.state = state  # optional SimulationState, for interface.py

    def register_switch(self, switch: Switch):
        self.switches[switch.id] = switch

    def compute_least_congested_path(self, src_node, dst_node):
        """
        Shortest path where edge weight is 1/residual_bandwidth, so the
        controller naturally prefers links with more spare capacity
        (derived straight from the topology's capacity/load matrices).
        """
        def weight(u, v, d):
            cap = self.capacity_matrix[u][v]
            load = self.link_load_matrix[u][v]
            residual = max(cap - load, 1e-6)
            return 1.0 / residual

        return nx.shortest_path(self.graph, src_node, dst_node, weight=weight)

    def handle_packet_in(self, pkt, src_node=None, dst_node=None):
        """
        Called when a switch has no rule yet for an elephant-marked packet
        and forwards it up to the controller (PacketIn equivalent).
        `src_node`/`dst_node` override the host->switch lookup when the
        caller already knows the exact ingress/egress switches.
        """
        ip = pkt[IP]
        flow_key = Switch.flow_key_of(pkt)

        src_node = src_node or self.host_to_switch.get(ip.src, ip.src)
        dst_node = dst_node or self.host_to_switch.get(ip.dst, ip.dst)

        path = self.compute_least_congested_path(src_node, dst_node)
        print(f"[Controller] Elephant flow {flow_key} routed via path: {path}")
        if self.state is not None:
            self.state.record_elephant_path(flow_key, path)
            self.state.log(f"Controller installed elephant path {path} for {flow_key[:2]}")

        for i, node in enumerate(path):
            if node in self.switches:
                out_port = path[i + 1] if i + 1 < len(path) else None
                self.switches[node].install_rule(
                    flow_key, {"out_port": out_port, "path": path, "priority": 100}
                )

        self._update_link_loads(path, flow_bytes=len(bytes(pkt)))
        return path

    def _update_link_loads(self, path, flow_bytes):
        # goes through the topology so B (residual bw), D (delay) and L
        # (loss) recompute consistently rather than mutating a bare dict
        self.topology.place_flow(path, flow_bytes)


# ---------------------------------------------------------------------------
# 8. Continuous run -- writes live state for interface.py to visualize,
#    and drives user-submitted flows to completion
# ---------------------------------------------------------------------------
# Each tick:
#   1. Poll mahout_flow_requests.json for new flows submitted from the GUI
#      (or from your own code via flow_manager.submit(...))
#   2. Promote pending flows into the active set (up to max_concurrent)
#   3. Send one packet for each active flow: the shim classifies it
#      elephant/mice, the packet is marked and forwarded through the
#      ingress switch -- mice get ECMP-routed locally, elephants get
#      sent to the controller which installs the least-congested path
#   4. Once a flow's packet count reaches its total, mark it completed
#   5. Write mahout_state.json (topology + flow log) for interface.py

if __name__ == "__main__":
    # --- topology, now built purely from adjacency/capacity matrices ---
    # build_example_topology() == build_fattree_topology(k=4, ...), which
    # also attaches the structured IP addressing (topology.ip_of_node, etc.)
    # that TwoLevelECMPRouter needs for its prefix/suffix table lookups.
    topology = build_example_topology()

    # host -> attached edge switch, derived straight from the Fat-Tree
    # addressing metadata (used as a fallback by MahoutController /
    # ECMPRouter.route() whenever a caller doesn't pin src_node/dst_node
    # explicitly).
    host_to_switch = {
        topology.ip_of_node[node]: None
        for node in topology.nodes if topology.tier_of_node[node] == "host"
    }
    for edge in [n for n in topology.nodes if topology.tier_of_node[n] == "edge"]:
        for host in topology.graph.neighbors(edge):
            if topology.tier_of_node[host] == "host":
                host_to_switch[topology.ip_of_node[host]] = edge

    state = SimulationState(topology)
    shim = ShimLayer(elephant_byte_threshold=10_000, state=state)
    ecmp = TwoLevelECMPRouter(topology, state=state)
    controller = MahoutController(topology, host_to_switch, state=state)

    switches = {node: Switch(node, ecmp) for node in topology.nodes}
    for sw in switches.values():
        controller.register_switch(sw)

    flow_manager = FlowManager(requests_file="mahout_flow_requests.json", max_concurrent=4)

    # --- seed a couple of example flows so the demo is alive immediately;
    #     submit your own any time via flow_manager.submit(...) in code, or
    #     live from interface.py's submission form. Ingress/egress switches
    #     and IPs are pulled straight from the Fat-Tree addressing so they
    #     actually exist in the topology (Edge1 = pod0/edge0, Edge3 =
    #     pod1/edge0 -- an inter-pod mice/elephant pair) ---
    flow_manager.submit(FlowSpec(
        src_ip=topology.ip_of_node["Host1"], dst_ip=topology.ip_of_node["Host5"],
        sport=5000, dport=80, proto="TCP",
        total_bytes=50_000_000, ingress_switch="Edge1", egress_switch="Edge3",
    ), state=state)
    flow_manager.submit(FlowSpec(
        src_ip=topology.ip_of_node["Host2"], dst_ip=topology.ip_of_node["Host6"],
        sport=6000, dport=443, proto="TCP",
        total_bytes=20_000, ingress_switch="Edge1", egress_switch="Edge3",
    ), state=state)

    state.log("Simulation started")
    state.write()
    print(f"Writing live state to {STATE_FILE} -- run `python3 interface.py` "
          f"in another terminal to visualize and submit flows. Ctrl+C to stop.")

    try:
        while True:
            flow_manager.poll_requests(state=state)
            flow_manager.activate_pending()

            for tx in list(flow_manager.active):
                spec = tx.spec
                pkt = make_packet(spec.src_ip, spec.dst_ip, spec.sport, spec.dport,
                                   size=spec.packet_size, proto=spec.proto)

                is_elephant = shim.observe_packet(tx.shim_flow, packet_size=len(bytes(pkt)))
                pkt = shim.mark_packet(pkt, tx.shim_flow)
                tx.classification = "elephant" if is_elephant else "mice"

                ingress_sw = switches[spec.ingress_switch]
                decision, info = ingress_sw.forward(
                    pkt, src_node=spec.ingress_switch, dst_node=spec.egress_switch
                )

                if decision == "TO_CONTROLLER":
                    tx.route = controller.handle_packet_in(
                        pkt, src_node=spec.ingress_switch, dst_node=spec.egress_switch
                    )
                elif decision == "DEFAULT_PATH":
                    tx.route = info
                elif decision == "FAST_PATH" and info:
                    tx.route = info.get("path")

                tx.packets_sent += 1
                if tx.is_complete():
                    flow_manager.complete(tx, state=state)

            state.sync_active_paths(flow_manager)
            state.set_flow_log(flow_manager.to_log_snapshot())
            state.write()
            time.sleep(0.3)

    except KeyboardInterrupt:
        state.log("Simulation stopped by user")
        state.write()
        print("\nStopped.")