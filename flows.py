"""
flows.py
========
User-defined elephant/mice flow modeling.

FlowSpec is *what the user asked for*: "send 100MB from A to B". It is
expanded into exactly the number of IPv4 packets needed to carry that many
bytes -- every packet shares the same 5-tuple header, only the payload is
chunked across packets, mirroring how a real OS packetizes a socket write.

FlowTransmission is the *runtime* object: how many of those packets have
gone out so far, whether the shim has classified it elephant/mice yet, and
which route it ended up on (ECMP pick for mice, controller-installed path
for elephants).

FlowManager owns the pending / active / completed queues that
mahout_simulation.py drives every tick. It also polls a small JSON mailbox
file that interface.py writes to -- this is how you submit new flows to
test directly from the GUI, without the two processes ever importing each
other (same file-bridge pattern already used for mahout_state.json).
"""

import json
import math
import os
import time
import uuid
from collections import deque

DEFAULT_PACKET_SIZE = 1500
HEADER_OVERHEAD = 40  # rough IPv4+TCP/UDP header bytes, matches make_packet()


class Flow:
    """5-tuple flow identity + running byte/packet counters, used by the
    shim layer to decide elephant vs. mice."""

    def __init__(self, src_ip, dst_ip, src_port, dst_port, proto="TCP"):
        self.src_ip = src_ip
        self.dst_ip = dst_ip
        self.src_port = src_port
        self.dst_port = dst_port
        self.proto = proto
        self.bytes_sent = 0
        self.packet_count = 0
        self.start_time = time.time()
        self.last_seen = self.start_time
        self.is_elephant = False

    def key(self):
        return (self.src_ip, self.dst_ip, self.src_port, self.dst_port, self.proto)

    def update(self, packet_size):
        self.bytes_sent += packet_size
        self.packet_count += 1
        self.last_seen = time.time()

    def __repr__(self):
        return (f"<Flow {self.src_ip}:{self.src_port} -> {self.dst_ip}:{self.dst_port} "
                f"bytes={self.bytes_sent} elephant={self.is_elephant}>")


class FlowSpec:
    """What the user asked to send: a flow of `total_bytes`, split into as
    many `packet_size`-byte packets as needed. `ingress_switch` /
    `egress_switch` are the topology nodes the flow enters/exits at (so the
    controller/ECMP router know which two nodes to route between, without
    needing a pre-registered host->switch mapping)."""

    def __init__(self, src_ip, dst_ip, sport, dport, proto,
                 total_bytes, ingress_switch, egress_switch,
                 packet_size=DEFAULT_PACKET_SIZE, flow_id=None):
        self.flow_id = flow_id or uuid.uuid4().hex[:8]
        self.src_ip = src_ip
        self.dst_ip = dst_ip
        self.sport = sport
        self.dport = dport
        self.proto = proto
        self.total_bytes = int(total_bytes)
        self.packet_size = packet_size
        self.ingress_switch = ingress_switch
        self.egress_switch = egress_switch

        payload_per_packet = max(1, packet_size - HEADER_OVERHEAD)
        self.total_packets = max(1, math.ceil(self.total_bytes / payload_per_packet))

    def key(self):
        return (self.src_ip, self.dst_ip, self.sport, self.dport, self.proto)

    def __repr__(self):
        return (f"<FlowSpec {self.src_ip}:{self.sport}->{self.dst_ip}:{self.dport} "
                f"{self.total_bytes}B in {self.total_packets} pkts>")


class FlowTransmission:
    """Runtime progress of one FlowSpec through the simulated network."""

    def __init__(self, spec: FlowSpec, shim_flow: Flow):
        self.spec = spec
        self.shim_flow = shim_flow
        self.packets_sent = 0
        self.status = "pending"       # pending -> active -> completed
        self.classification = "mice"  # mice | elephant
        self.route = None             # path list, once known

    @property
    def total_packets(self):
        return self.spec.total_packets

    def progress_str(self):
        return f"{self.packets_sent}/{self.total_packets}"

    def is_complete(self):
        return self.packets_sent >= self.total_packets

    def to_log_dict(self):
        return {
            "flow_id": self.spec.flow_id,
            "src": f"{self.spec.src_ip}:{self.spec.sport}",
            "dst": f"{self.spec.dst_ip}:{self.spec.dport}",
            "class": self.classification,
            "progress": self.progress_str(),
            "total_bytes": self.spec.total_bytes,
            "status": self.status,
            "route": self.route,
        }


class FlowManager:
    """Owns pending/active/completed flow queues and the JSON mailbox that
    lets interface.py submit new flow requests without importing this
    process directly."""

    def __init__(self, requests_file="mahout_flow_requests.json", max_concurrent=4):
        self.pending = deque()
        self.active = []
        self.completed = deque(maxlen=20)
        self.requests_file = requests_file
        self.max_concurrent = max_concurrent
        self._seen_request_ids = set()

    def submit(self, spec: FlowSpec, state=None):
        """Directly enqueue a FlowSpec (e.g. your own hard-coded test flows
        at startup), same code path as flows arriving via the GUI mailbox."""
        shim_flow = Flow(spec.src_ip, spec.dst_ip, spec.sport, spec.dport, spec.proto)
        self.pending.append(FlowTransmission(spec, shim_flow))
        self._seen_request_ids.add(spec.flow_id)
        if state is not None:
            state.log(f"Flow queued: {spec.src_ip}->{spec.dst_ip} "
                      f"({spec.total_bytes / 1e6:.1f} MB, {spec.total_packets} pkts)")

    def poll_requests(self, state=None):
        """Pick up new flow requests written by interface.py's submission
        form. Safe to call every tick -- already-seen ids are skipped."""
        if not os.path.exists(self.requests_file):
            return
        try:
            with open(self.requests_file, "r") as f:
                requests = json.load(f)
        except (json.JSONDecodeError, PermissionError):
            return

        for req in requests:
            rid = req.get("id")
            if rid is None or rid in self._seen_request_ids:
                continue
            try:
                spec = FlowSpec(
                    src_ip=req["src_ip"], dst_ip=req["dst_ip"],
                    sport=int(req["sport"]), dport=int(req["dport"]),
                    proto=req.get("proto", "TCP"),
                    total_bytes=float(req["size_mb"]) * 1_000_000,
                    ingress_switch=req["ingress_switch"],
                    egress_switch=req["egress_switch"],
                    packet_size=int(req.get("packet_size", DEFAULT_PACKET_SIZE)),
                    flow_id=rid,
                )
            except (KeyError, ValueError):
                self._seen_request_ids.add(rid)
                continue
            self.submit(spec, state=state)

    def activate_pending(self):
        while self.pending and len(self.active) < self.max_concurrent:
            tx = self.pending.popleft()
            tx.status = "active"
            self.active.append(tx)

    def complete(self, tx, state=None):
        tx.status = "completed"
        self.active.remove(tx)
        self.completed.appendleft(tx)
        if state is not None:
            state.log(f"Flow completed: {tx.spec.src_ip}->{tx.spec.dst_ip} "
                      f"({tx.classification}, {tx.total_packets} pkts via {tx.route})")

    def to_log_snapshot(self):
        return {
            "active": [tx.to_log_dict() for tx in self.active],
            "pending": [tx.to_log_dict() for tx in self.pending],
            "completed": [tx.to_log_dict() for tx in self.completed],
        }