import networkx as nx
from itertools import islice

class UCMPRouter:
    """
    Uniform-Cost Multi-Path (UCMP) Router.
    Designed to balance Flow Completion Time (latency) and bandwidth efficiency (hops).
    """
    def __init__(self, topology, alpha=1.0):
        self.topology = topology
        self.graph = topology.graph
        self.alpha = alpha

    def _get_path_latency(self, path):
        """
        Simulate path latency. In an RDCN, this would include circuit waiting time.
        Here, we mock it using a base hop delay plus queuing delay derived from link utilization.
        """
        latency = 0
        for u, v in zip(path, path[1:]):
            cap = self.topology.capacity_matrix.get(u, {}).get(v, 1)
            load = self.topology.load_matrix.get(u, {}).get(v, 0)
            
            # Prevent division by zero; max utilization effectively capped near 1.0 for delay spike
            util = min(load / cap, 0.99)
            
            # Mock delay: base delay (1) + exponential queuing delay
            latency += 1.0 + (util / (1.0 - util)) 
        return latency

    def _get_path_bottleneck_bandwidth(self, path):
        """Find the bottleneck bandwidth (B) of a given path."""
        min_cap = float('inf')
        for u, v in zip(path, path[1:]):
            cap = self.topology.capacity_matrix.get(u, {}).get(v, 1)
            if cap < min_cap:
                min_cap = cap
        return min_cap

    def route(self, src_node, dst_node, demand_bps):
        """
        Calculates the optimal path using the UCMP uniform cost metric.
        Formula: C(p, f) = latency(p) + alpha * hop(p) * (size(f) / B)
        """
        try:
            # We generate the top 10 simple paths (some may have more hops than the shortest path).
            # This is crucial for UCMP so it can actually trade-off latency vs. hop count.
            paths_gen = nx.shortest_simple_paths(self.graph, src_node, dst_node)
            candidate_paths = list(islice(paths_gen, 10))
        except nx.NetworkXNoPath:
            return None

        best_path = None
        min_cost = float('inf')

        for path in candidate_paths:
            hops = len(path) - 1
            latency = self._get_path_latency(path)
            B = self._get_path_bottleneck_bandwidth(path)
            
            # Applying the UCMP Uniform Cost calculation
            # Short flows (low demand) will be dominated by the 'latency' term.
            # Long flows (high demand) will be dominated by the 'hop' and 'size' terms.
            cost = latency + self.alpha * hops * (demand_bps / B)
            
            if cost < min_cost:
                min_cost = cost
                best_path = path

        return best_path