import networkx as nx
import matplotlib.pyplot as plt
import random
import hashlib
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
            # Create a different hash variation to simulate 2-Level logic
            flow_key = f"{pkt[IP].src}|{pkt[IP].dst}|{pkt[TCP].sport}|2level"
            h = int(hashlib.md5(flow_key.encode()).hexdigest(), 16)
            return paths[h % len(paths)]
        except nx.NetworkXNoPath:
            return None

class MockMahoutController:
    def __init__(self, topo):
        self.graph = topo.graph
    def handle_elephant(self, flow, src, dst):
        try:
            paths = list(nx.all_shortest_paths(self.graph, src, dst))
            # Mock central deterministic routing
            flow_key = f"{src}|{dst}|mahout"
            h = int(hashlib.md5(flow_key.encode()).hexdigest(), 16)
            return paths[h % len(paths)]
        except nx.NetworkXNoPath:
            return None
# -------------------------------------------------------------------

def get_flow_color(flow_id):
    """Generate a unique hex color based on the flow ID."""
    return "#" + hashlib.md5(str(flow_id).encode()).hexdigest()[:6]

def path_edges(path):
    """Convert a list of nodes into a list of edge tuples."""
    return list(zip(path, path[1:]))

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

def draw_subplot(ax, topo, title, elephant_paths, mice_paths, pos):
    """Helper function to draw a single algorithm's topology state."""
    G = topo.graph
    ax.set_title(title, fontsize=12, fontweight='bold')
    ax.axis('off')

    # Base graph
    nx.draw_networkx_nodes(G, pos, ax=ax, node_size=150, node_color='lightgray')
    nx.draw_networkx_edges(G, pos, ax=ax, edge_color='gray', alpha=0.3)
    nx.draw_networkx_labels(G, pos, ax=ax, font_size=5)

    # Draw Link Occupancy Percentages (Only > 0.1%)
    edge_labels = {}
    for u, v in G.edges():
        cap = topo.capacity_matrix.get(u, {}).get(v, 1)
        load = topo.load_matrix.get(u, {}).get(v, 0)
        util = (load / cap) * 100
        if util > 0.1:
            edge_labels[(u, v)] = f"{util:.1f}%"
    
    nx.draw_networkx_edge_labels(G, pos, edge_labels=edge_labels, ax=ax, font_size=5, font_color="darkred")

    # Overlay active mice paths (Thin dashed line)
    for flow_id, path in mice_paths.items():
        if path:
            c = get_flow_color(flow_id)
            nx.draw_networkx_edges(G, pos, ax=ax, edgelist=path_edges(path), edge_color=c, width=1.5, style="dashed", alpha=0.7)

    # Overlay active elephant paths (Thick line)
    for flow_id, path in elephant_paths.items():
        if path:
            c = get_flow_color(flow_id)
            nx.draw_networkx_edges(G, pos, ax=ax, edgelist=path_edges(path), edge_color=c, width=4.0, style="solid", alpha=0.9)


def run_simulation():
    # 1. Initialize FOUR separate topologies so their load matrices don't mix!
    topo_ecmp = build_example_topology()
    topo_ecmp2 = build_example_topology()
    topo_mahout = build_example_topology()
    topo_hedera = build_example_topology()

    # 2. Initialize Routing Algorithms with their respective topologies
    ecmp = ECMPRouter(topo_ecmp)
    ecmp2 = MockTwoLevelECMPRouter(topo_ecmp2)
    mahout = MockMahoutController(topo_mahout)
    hedera = HederaController(topo_hedera)
    
    # Note: Hedera handles elephants centrally, but routes mice via standard ECMP
    hedera_mice_router = ECMPRouter(topo_hedera) 

    # 3. Generate a workload of 20 random flows (90% mice, 10% elephants)
    NUM_FLOWS = 20
    hosts = [f"Host{i}" for i in range(1, 17)]
    flows = []

    # Ensure repeatability for visual comparison
    random.seed(42) 

    for i in range(NUM_FLOWS):
        src, dst = random.sample(hosts, 2)
        is_elephant = random.random() < 0.10 # 10% chance
        
        if is_elephant:
            demand = random.randint(20_000_000, 50_000_000) # 20 - 50 Mbps
            f_type = "elephant"
        else:
            demand = random.randint(100_000, 1_000_000) # 100 kbps - 1 Mbps
            f_type = "mice"
            
        # Create standard packet for hashing algorithms
        src_ip = topo_ecmp.ip_of_node[src]
        dst_ip = topo_ecmp.ip_of_node[dst]
        pkt = IP(src=src_ip, dst=dst_ip) / TCP(sport=random.randint(1024, 65535), dport=80)
        
        flows.append({'id': f"flow_{i}", 'src': src, 'dst': dst, 'demand': demand, 'type': f_type, 'pkt': pkt})

    # Dictionaries to store assigned paths for visualization
    paths_ecmp, paths_ecmp2, paths_mahout, paths_hedera = {"elephants": {}, "mice": {}}, {"elephants": {}, "mice": {}}, {"elephants": {}, "mice": {}}, {"elephants": {}, "mice": {}}

    class DummyFlowObj:
        def __init__(self, demand, f_id):
            self.rate_gbps = demand / 1e9
            self.id = f_id

    # 4. Route ALL flows concurrently on all algorithms
    for f in flows:
        f_id, src, dst, demand, pkt, f_type = f['id'], f['src'], f['dst'], f['demand'], f['pkt'], f['type']
        
        # --- Algorithm 1: ECMP ---
        p_ecmp = ecmp.route(pkt, src, dst)
        if p_ecmp:
            topo_ecmp.add_load_on_path(p_ecmp, demand)
            paths_ecmp["elephants" if f_type == "elephant" else "mice"][f_id] = p_ecmp

        # --- Algorithm 2: Two-Level ECMP ---
        p_ecmp2 = ecmp2.route(pkt, src, dst)
        if p_ecmp2:
            topo_ecmp2.add_load_on_path(p_ecmp2, demand)
            paths_ecmp2["elephants" if f_type == "elephant" else "mice"][f_id] = p_ecmp2

        # --- Algorithm 3: Mahout ---
        # Mahout acts on elephants, but routes mice via standard mechanisms
        if f_type == "elephant":
            p_mah = mahout.handle_elephant(DummyFlowObj(demand, f_id), src, dst)
        else:
            p_mah = ECMPRouter(topo_mahout).route(pkt, src, dst)
            
        if p_mah:
            topo_mahout.add_load_on_path(p_mah, demand)
            paths_mahout["elephants" if f_type == "elephant" else "mice"][f_id] = p_mah

        # --- Algorithm 4: Hedera ---
        if f_type == "elephant":
            # Hedera's route_elephant applies the load internally upon finding a path
            p_hed = hedera.route_elephant(src, dst, demand)
        else:
            p_hed = hedera_mice_router.route(pkt, src, dst)
            if p_hed:
                topo_hedera.add_load_on_path(p_hed, demand)
                
        if p_hed:
            paths_hedera["elephants" if f_type == "elephant" else "mice"][f_id] = p_hed

    # 5. Plot the Final Results
    pos = get_hierarchical_pos(topo_ecmp.graph)
    fig, axes = plt.subplots(2, 2, figsize=(16, 12))
    fig.suptitle(f"Real-Time Routing Simulation: 20 Concurrent Flows (90% Mice, 10% Elephant)", fontsize=16)

    draw_subplot(axes[0, 0], topo_ecmp, "Algorithm 1: Standard ECMP", paths_ecmp["elephants"], paths_ecmp["mice"], pos)
    draw_subplot(axes[0, 1], topo_ecmp2, "Algorithm 2: Two-Level ECMP", paths_ecmp2["elephants"], paths_ecmp2["mice"], pos)
    draw_subplot(axes[1, 0], topo_mahout, "Algorithm 3: Mahout", paths_mahout["elephants"], paths_mahout["mice"], pos)
    draw_subplot(axes[1, 1], topo_hedera, "Algorithm 4: Hedera (Global First-Fit)", paths_hedera["elephants"], paths_hedera["mice"], pos)

    plt.tight_layout()
    plt.show()

if __name__ == "__main__":
    run_simulation()