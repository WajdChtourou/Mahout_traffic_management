import networkx as nx

class HederaController:
    """Hedera: Global First Fit allocator for Elephant Flows"""
    def __init__(self, topology):
        self.topology = topology
        self.graph = topology.graph
        self.capacity_matrix = topology.capacity_matrix
        self.link_load_matrix = topology.load_matrix

    def _get_path_bottleneck(self, path):
        """Calculate the bottleneck residual bandwidth of a given path."""
        min_residual = float('inf')
        for u, v in zip(path, path[1:]):
            cap = self.capacity_matrix.get(u, {}).get(v, 0)
            load = self.link_load_matrix.get(u, {}).get(v, 0)
            min_residual = min(min_residual, cap - load)
        return min_residual

    def route_elephant(self, src_node, dst_node, demand_bps):
        """
        Allocate a path for an elephant flow using Global First Fit.
        Updates the internal topology load matrix upon successful allocation.
        """
        try:
            paths = list(nx.all_shortest_paths(self.graph, src_node, dst_node))
        except nx.NetworkXNoPath:
            return None

        best_path = None
        
        # Global First Fit: pick the first path that can accommodate the demand
        for path in paths:
            residual = self._get_path_bottleneck(path)
            if residual >= demand_bps:
                best_path = path
                break
        
        # Fallback to least congested if no path strictly fits
        if not best_path and paths:
            best_path = max(paths, key=self._get_path_bottleneck)

        # Update simulated load matrix immediately to affect subsequent flows
        if best_path:
            self.topology.add_load_on_path(best_path, demand_bps)
            
        return best_path