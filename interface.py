import hashlib
import networkx as nx
import matplotlib.pyplot as plt
from topology import build_example_topology

def get_flow_color(flow_id):
    """Generate a unique hex color based on the flow ID."""
    return "#" + hashlib.md5(str(flow_id).encode()).hexdigest()[:6]

def path_edges(path):
    """Convert a list of nodes into a list of edge tuples."""
    return list(zip(path, path[1:]))

def get_hierarchical_pos(G):
    """Generate a clean hierarchical layout for the Fat-Tree."""
    pos = {}
    layers = {"core": 3, "aggregation": 2, "edge": 1, "host": 0}
    
    # Count nodes in each layer to space them evenly
    layer_counts = {"core": 0, "aggregation": 0, "edge": 0, "host": 0}
    for node, data in G.nodes(data=True):
        layer_counts[data['layer']] += 1
        
    current_x = {"core": 0, "aggregation": 0, "edge": 0, "host": 0}
    
    for node, data in G.nodes(data=True):
        layer = data['layer']
        y = layers[layer]
        x = current_x[layer] * (10.0 / max(1, layer_counts[layer] - 1))
        pos[node] = (x, y)
        current_x[layer] += 1
        
    return pos

def draw_network(topology, elephant_paths, mice_paths):
    """Render the network with utilization and flow overlays."""
    G = topology.graph
    pos = get_hierarchical_pos(G)
    
    fig, ax = plt.subplots(figsize=(14, 8))
    ax.set_title("Fat-Tree (k=4) SDN Visualization", fontsize=16)
    ax.axis('off')

    # Draw base nodes and edges
    nx.draw_networkx_nodes(G, pos, ax=ax, node_color='lightgray', node_size=400)
    nx.draw_networkx_labels(G, pos, ax=ax, font_size=7)
    nx.draw_networkx_edges(G, pos, ax=ax, edge_color='black', alpha=0.3)

    # Calculate and draw Link Occupancy Percentages
    edge_labels = {}
    for u, v in G.edges():
        cap = topology.capacity_matrix.get(u, {}).get(v, 1) # avoid div zero
        load = topology.load_matrix.get(u, {}).get(v, 0)
        util = (load / cap) * 100
        if util > 0.1:  # Only show label if occupancy > 0.1%
            edge_labels[(u, v)] = f"{util:.1f}%"
    
    nx.draw_networkx_edge_labels(G, pos, edge_labels=edge_labels, 
                                 ax=ax, font_size=7, font_color="darkred")

    # Overlay currently-active elephant paths (Thick line)
    for flow_id, path in elephant_paths.items():
        c = get_flow_color(flow_id)
        nx.draw_networkx_edges(G, pos, ax=ax, edgelist=path_edges(path),
                                edge_color=c, width=5.0, style="solid", alpha=0.7)

    # Overlay currently-active mice ECMP paths (Thin dashed line)
    for flow_id, path in mice_paths.items():
        c = get_flow_color(flow_id)
        nx.draw_networkx_edges(G, pos, ax=ax, edgelist=path_edges(path),
                                edge_color=c, width=1.5, style="dashed", alpha=0.7)

    plt.tight_layout()
    plt.show()

if __name__ == "__main__":
    # Test the interface with dummy data
    topo = build_example_topology()
    
    # Corrected Elephant Path
    dummy_elephant = ["Host1", "Edge1", "Agg1", "Core1", "Agg3", "Edge3", "Host5"]
    topo.add_load_on_path(dummy_elephant, 20_000_000) # 20 Mbps

    # Corrected Mice Path: Agg2 connects to Core3 (not Core2)
    dummy_mice = ["Host2", "Edge1", "Agg2", "Core3", "Agg4", "Edge4", "Host7"]
    topo.add_load_on_path(dummy_mice, 500_000) # 500 kbps

    draw_network(
        topo, 
        elephant_paths={"flow_1_elephant": dummy_elephant},
        mice_paths={"flow_2_mice": dummy_mice}
    )