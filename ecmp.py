import hashlib
import networkx as nx

class ECMPRouter:
    def __init__(self, topology):
        self.topology = topology
        self.graph = topology.graph

    def equal_cost_paths(self, src_node, dst_node):
        """Find all shortest paths between source and destination."""
        try:
            return list(nx.all_shortest_paths(self.graph, src_node, dst_node))
        except nx.NetworkXNoPath:
            return []

    def route(self, pkt, src_node, dst_node):
        """
        Route a packet based on a 5-tuple hash. 
        Requires a Scapy IP packet as input.
        """
        paths = self.equal_cost_paths(src_node, dst_node)
        if not paths:
            return None
        
        # If no packet is provided, just pick the first path (fallback)
        if pkt is None:
            return paths[0]
            
        try:
            # Extract 5-tuple for stable ECMP flow routing
            from scapy.all import IP
            ip = pkt[IP]
            l4 = ip.payload
            sport = getattr(l4, 'sport', 0)
            dport = getattr(l4, 'dport', 0)
            protocol = l4.name
            
            flow_key = f"{ip.src}|{ip.dst}|{sport}|{dport}|{protocol}"
            hash_val = int(hashlib.md5(flow_key.encode()).hexdigest(), 16)
            
            return paths[hash_val % len(paths)]
        except Exception:
            # Fallback if packet structure isn't as expected
            return paths[0]