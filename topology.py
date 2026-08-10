import networkx as nx

class FatTreeTopology:
    def __init__(self, k=4):
        self.k = k
        self.graph = nx.Graph()
        self.ip_of_node = {}
        self.capacity_matrix = {}
        self.load_matrix = {}
        
        # Capacities (in bps)
        self.CAP_EDGE_HOST = 100_000_000      # 100 Mbps
        self.CAP_AGG_EDGE = 100_000_000      # 100 Mbps
        self.CAP_CORE_AGG = 1_000_000_000    # 1 Gbps
        
        self._build_topology()
        self._build_addressing()
        self._initialize_matrices()

    def _build_topology(self):
        """Build the basic nodes and edges of the Fat-Tree."""
        k = self.k
        
        # Add Core Switches
        for j in range(1, (k//2) + 1):
            for i in range(1, (k//2) + 1):
                self.graph.add_node(f"Core{(j-1)*(k//2) + i}", layer="core")
                
        # Add Pods (Agg, Edge, Hosts)
        for pod in range(k):
            for sw in range(k//2):
                agg_node = f"Agg{pod * (k//2) + sw + 1}"
                edge_node = f"Edge{pod * (k//2) + sw + 1}"
                
                self.graph.add_node(agg_node, layer="aggregation", pod=pod)
                self.graph.add_node(edge_node, layer="edge", pod=pod)
                
                # Connect Edge to Aggregation within the same pod
                for agg_sw in range(k//2):
                    target_agg = f"Agg{pod * (k//2) + agg_sw + 1}"
                    self.graph.add_edge(edge_node, target_agg)
                    
                # Connect Aggregation to Core
                for core_idx in range(1, (k//2) + 1):
                    core_node = f"Core{sw * (k//2) + core_idx}"
                    self.graph.add_edge(agg_node, core_node)
                
                # Connect Hosts to Edge
                for h in range(k//2):
                    host_node = f"Host{(pod * (k//2) + sw) * (k//2) + h + 1}"
                    self.graph.add_node(host_node, layer="host", pod=pod)
                    self.graph.add_edge(host_node, edge_node)

    def _build_addressing(self):
        """Assign IPs based on the strict 10.x.x.x scheme."""
        k = self.k
        
        # 1. Core Switches: 10.k.j.i
        for j in range(1, (k//2) + 1):
            for i in range(1, (k//2) + 1):
                core_node = f"Core{(j-1)*(k//2) + i}"
                self.ip_of_node[core_node] = f"10.{k}.{j}.{i}"

        # 2. Pod Switches and Hosts
        for pod in range(k):
            for sw in range(k//2):
                agg_node = f"Agg{pod * (k//2) + sw + 1}"
                self.ip_of_node[agg_node] = f"10.{pod}.{sw + (k//2)}.1"

                edge_node = f"Edge{pod * (k//2) + sw + 1}"
                self.ip_of_node[edge_node] = f"10.{pod}.{sw}.1"

                for h in range(k//2):
                    host_id = h + 2 
                    host_node = f"Host{(pod * (k//2) + sw) * (k//2) + h + 1}"
                    self.ip_of_node[host_node] = f"10.{pod}.{sw}.{host_id}"

    def _initialize_matrices(self):
        """Initialize capacity and load matrices for all edges."""
        for u, v in self.graph.edges():
            u_layer = self.graph.nodes[u]['layer']
            v_layer = self.graph.nodes[v]['layer']
            
            # Determine link capacity based on tiers
            cap = 0
            if {"host", "edge"} == {u_layer, v_layer}:
                cap = self.CAP_EDGE_HOST
            elif {"edge", "aggregation"} == {u_layer, v_layer}:
                cap = self.CAP_AGG_EDGE
            elif {"aggregation", "core"} == {u_layer, v_layer}:
                cap = self.CAP_CORE_AGG

            # Initialize nested dictionaries
            if u not in self.capacity_matrix: self.capacity_matrix[u] = {}
            if v not in self.capacity_matrix: self.capacity_matrix[v] = {}
            if u not in self.load_matrix: self.load_matrix[u] = {}
            if v not in self.load_matrix: self.load_matrix[v] = {}

            # Set bi-directional capacities and zero initial load
            self.capacity_matrix[u][v] = cap
            self.capacity_matrix[v][u] = cap
            self.load_matrix[u][v] = 0.0
            self.load_matrix[v][u] = 0.0

    def add_load_on_path(self, path, demand_bps):
        """Helper to simulate load being added to a path."""
        for u, v in zip(path, path[1:]):
            self.load_matrix[u][v] += demand_bps
            self.load_matrix[v][u] += demand_bps

def build_example_topology():
    return FatTreeTopology(k=4)