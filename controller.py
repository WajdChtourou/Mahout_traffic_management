"""
controller.py
The Mahout controller. Only ever sees packets that were DSCP-tagged
(000011) by an end-host shim layer -- i.e. only elephants, never mice.

For each elephant flow it:
  1. enumerates candidate simple paths src-switch -> dst-switch
  2. picks the one with lowest resulting max-link-utilization
     (equivalent in spirit to Algorithm 2's increasing-first-fit,
     but computed online/greedily per arriving elephant, which is
     what a real-time controller actually does)
  3. installs a flow-specific, high-priority entry at every switch
     on the chosen path
  4. updates the topology's load matrix M
"""

import networkx as nx


class MahoutController:
    def __init__(self, topo, flow_tables, max_paths_considered=6):
        self.topo = topo
        self.flow_tables = flow_tables       # dict: switch_name -> FlowTable
        self.max_paths_considered = max_paths_considered
        self.installed_flows = {}            # flow_id -> path

    def _candidate_paths(self, src_sw, dst_sw):
        try:
            gen = nx.shortest_simple_paths(self.topo.G, src_sw, dst_sw)
        except nx.NetworkXNoPath:
            return []
        paths = []
        for i, p in enumerate(gen):
            if i >= self.max_paths_considered:
                break
            paths.append(p)
        return paths

    def handle_elephant(self, flow, src_switch, dst_switch):
        """Called by the simulator when a shim layer emits a DSCP=000011 packet."""
        candidates = self._candidate_paths(src_switch, dst_switch)
        if not candidates:
            return None

        best_path, best_cost = None, float("inf")
        for path in candidates:
            cost = self.topo.path_utilization_if_added(path, flow.rate_gbps)
            if cost < best_cost:
                best_path, best_cost = path, cost

        flow.path = best_path
        self.installed_flows[flow.id] = best_path
        self.topo.add_load_on_path(best_path, flow.rate_gbps)

        for a, b in zip(best_path, best_path[1:]):
            if a in self.flow_tables:
                self.flow_tables[a].install_elephant_entry(flow.id, next_hop=b)

        return best_path

    def teardown_flow(self, flow):
        path = self.installed_flows.pop(flow.id, None)
        if path:
            self.topo.remove_load_on_path(path, flow.rate_gbps)
