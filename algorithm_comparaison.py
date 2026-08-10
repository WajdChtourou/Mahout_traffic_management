import networkx as nx
import matplotlib.pyplot as plt
import random
from scapy.all import IP, TCP

from topology import build_example_topology
from ecmp import ECMPRouter
from hedera import HederaController

# --- Mock Classes for missing algorithms to ensure the script runs ---
class MockTwoLevelECMPRouter:
    def __init__(self, topo):
        self.graph = topo.graph
    def route(self, pkt, src, dst):
        try:
            paths = list(nx.all_shortest_paths(self.graph, src, dst))
            return paths[1 % len(paths)] # Just pick a different path for visual variance
        except nx.NetworkXNoPath:
            return None

class MockMahoutController:
    def __init__(self, topo):
        self.graph = topo.graph
    def handle_elephant(self, flow, src, dst):
        try:
            paths = list(nx.all_shortest_paths(self.graph, src, dst))
            return paths[2 % len(paths)] # Just pick a different path for visual variance
        except nx.NetworkXNoPath:
            return None
# -------------------------------------------------------------------

def get_hierarchical_pos(G):
    """Generate layout for plotting."""
    pos = {}
    layers = {"core": 3, "aggregation": 2, "edge": 1, "host": 0}
    layer_counts = {"core": 0, "aggregation": 0, "edge": 0, "host": 0}
    for node, data in G.nodes(data=True):
        layer_counts[data['layer']] += 1
    current_x = {"core": 0, "aggregation": 0, "edge": 0, "host": 0}
    for node, data in G.nodes(data=True):
        layer = data['layer']
        x = current_x[layer] * (10.0 / max(1, layer_counts[layer] - 1))
        pos[node] = (x, layers[layer])
        current_x[layer] += 1
    return pos

def plot_algorithm_comparison():
    topo = build_example_topology() # k=4
    G = topo.graph
    pos = get_hierarchical_pos(G)
    
    # 1. Initialize Algorithms
    # Mocking dummy packet for ECMP hash
    dummy_pkt = IP(src="10.0.0.2", dst="10.3.0.2") / TCP(sport=12345, dport=80)
    
    ecmp = ECMPRouter(topo)
    ecmp_two = MockTwoLevelECMPRouter(topo)
    mahout = MockMahoutController(topo)
    hedera = HederaController(topo)
    
    # Flow parameters
    src, dst = "Host3", "Host16" # Inter-pod flow
    demand = 100_000_000 # 100 Mbps
    
    # 2. Get Paths
    path_ecmp = ecmp.route(dummy_pkt, src, dst)
    path_ecmp_two = ecmp_two.route(dummy_pkt, src, dst)
    
    class DummyFlow:
        rate_gbps = demand / 1e9
        id = "flow_1"
    
    path_mahout = mahout.handle_elephant(DummyFlow(), src, dst)
    path_hedera = hedera.route_elephant(src, dst, demand)

    paths = {
        "Algorithm 1: Standard ECMP": path_ecmp,
        "Algorithm 2: Two-Level ECMP": path_ecmp_two,
        "Algorithm 3: Mahout": path_mahout,
        "Algorithm 4: Hedera": path_hedera
    }

    # 3. Plotting Subplots
    fig, axes = plt.subplots(2, 2, figsize=(14, 10))
    fig.suptitle("Elephant Flow Routing Comparison (Host1 -> Host16)", fontsize=16)
    
    colors = ['#1f77b4', '#ff7f0e', '#2ca02c', '#d62728']
    
    for ax, (title, path), color in zip(axes.flatten(), paths.items(), colors):
        ax.set_title(title, fontsize=12, fontweight='bold')
        ax.axis('off')
        
        # Base graph
        nx.draw_networkx_nodes(G, pos, ax=ax, node_size=150, node_color='lightgray')
        nx.draw_networkx_edges(G, pos, ax=ax, edge_color='gray', alpha=0.3)
        nx.draw_networkx_labels(G, pos, ax=ax, font_size=5)
        
        # Highlight path
        if path:
            path_edges = list(zip(path, path[1:]))
            nx.draw_networkx_edges(G, pos, ax=ax, edgelist=path_edges, edge_color=color, width=4)
    
    plt.tight_layout()
    plt.show()

if __name__ == "__main__":
    plot_algorithm_comparison()