"""
Flow generator.

Generates synthetic flows between hosts in a Network, classifying each
as "mice" or "elephant" against a configurable size threshold -- a
simplified stand-in for the real Mahout end-host shim's elephant
detection (which in the paper is based on watching the host's socket
send buffer / total bytes sent over a short window rather than knowing
the flow size up front). We use total flow size as the classification
signal here because Phase 1 has no packet-level simulation loop yet;
Phase 2 can replace `classify_flow` with time-windowed detection
without changing this class's public interface.
"""

from __future__ import annotations

import random
from typing import List, Optional

from network.network import Network
from traffic.flow import Flow, FlowType, DSCP_UNMARKED


DEFAULT_ELEPHANT_THRESHOLD_BYTES = 10 * 1024 * 1024  # 10 MB, configurable


class FlowGenerator:
    """Generates Flow objects between hosts of a given Network."""

    def __init__(
        self,
        network: Network,
        elephant_threshold_bytes: int = DEFAULT_ELEPHANT_THRESHOLD_BYTES,
        seed: Optional[int] = None,
    ):
        self.network = network
        self.elephant_threshold_bytes = elephant_threshold_bytes
        self._rng = random.Random(seed)
        self._flow_counter = 0

    # ------------------------------------------------------------------
    # Classification
    # ------------------------------------------------------------------
    def classify_flow(self, size_bytes: int) -> FlowType:
        """Classify a flow as mice or elephant based on the configured
        size threshold. This stands in for the end-host shim's runtime
        elephant detection described in the Mahout paper."""
        return FlowType.ELEPHANT if size_bytes >= self.elephant_threshold_bytes else FlowType.MICE

    # ------------------------------------------------------------------
    # Single flow generation
    # ------------------------------------------------------------------
    def generate_flow(
        self,
        source_host: Optional[str] = None,
        destination_host: Optional[str] = None,
        size_bytes: Optional[int] = None,
        start_time: float = 0.0,
        protocol: str = "TCP",
    ) -> Flow:
        host_ids = list(self.network.hosts.keys())
        if source_host is None:
            source_host = self._rng.choice(host_ids)
        if destination_host is None:
            candidates = [h for h in host_ids if h != source_host]
            destination_host = self._rng.choice(candidates)
        if size_bytes is None:
            # Mostly mice, occasionally an elephant -- a rough Pareto-ish mix.
            if self._rng.random() < 0.85:
                size_bytes = self._rng.randint(1 * 1024, self.elephant_threshold_bytes - 1)
            else:
                size_bytes = self._rng.randint(
                    self.elephant_threshold_bytes, self.elephant_threshold_bytes * 20
                )

        flow_type = self.classify_flow(size_bytes)

        # Rough, illustrative rate model: mice flows burst near line
        # rate for a short time, elephants sustain a steadier, still
        # significant, rate over a longer duration. This is a
        # simplification meant only to produce plausible link load
        # numbers for Phase 1 -- Phase 2's simulation loop can replace
        # it with a real congestion-aware rate model.
        # Offered/application rates.  The event simulator subsequently
        # recomputes the achieved rate from shared link/NIC capacity.
        if flow_type == FlowType.ELEPHANT:
            rate_bps = self._rng.uniform(0.5e9, 1.0e9)   # up to 1 Gbps NIC rate
        else:
            rate_bps = self._rng.uniform(1e6, 100e6)     # 1-100 Mbps
        duration = size_bytes * 8 / rate_bps

        self._flow_counter += 1
        flow_id = f"flow{self._flow_counter}"

        flow = Flow(
            flow_id=flow_id,
            source_host=source_host,
            destination_host=destination_host,
            protocol=protocol,
            source_port=self._rng.randint(1024, 65535),
            destination_port=self._rng.choice([80, 443, 5001, 8080]),
            size_bytes=size_bytes,
            rate_bps=rate_bps,
            start_time=start_time,
            duration=duration,
            dscp=DSCP_UNMARKED,
            flow_type=flow_type,
        )
        if flow_type == FlowType.ELEPHANT:
            flow.mark_as_elephant()

        return flow

    # ------------------------------------------------------------------
    # Batch generation
    # ------------------------------------------------------------------
    def generate_flows(self, count: int, start_time_spread: float = 10.0) -> List[Flow]:
        """Generate `count` random flows between random distinct host
        pairs, with start times spread uniformly over
        [0, start_time_spread)."""
        flows = []
        for _ in range(count):
            start_time = self._rng.uniform(0, start_time_spread)
            flows.append(self.generate_flow(start_time=start_time))
        flows.sort(key=lambda f: f.start_time)
        return flows

    #!!!!!!!!!!!!!!!!!
