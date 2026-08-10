"""
interface.py
============
Live visualization + flow submission companion for mahout_simulation.py.

HOW TO RUN (two terminals, at the same time):

    Terminal 1:   python3 mahout_simulation.py
    Terminal 2:   python3 interface.py

mahout_simulation.py continuously writes a JSON snapshot of its state
(topology, per-link load/capacity/delay/loss, currently-installed elephant
paths, the most recent ECMP path picked per mice flow, the flow log, and a
rolling event log) to mahout_state.json after every simulated packet.

interface.py polls that file on a timer and redraws:
  - the network graph, laid out HIERARCHICALLY by tier (hosts at the
    bottom, then edge / aggregation / core switches), colored by tier,
    with edges colored/thickened by utilization and elephant/mice paths
    overlaid
  - a horizontal bar chart of the most-utilized links (capped to the
    busiest N, instead of dumping every single link label -- with 48
    links in a Fat-Tree(K=4) that used to be unreadable)
  - a flow log panel: transmitting flows, pending flows and recently
    completed flows, each showing elephant/mice class, packets sent/total
    and the route the controller/ECMP chose (long routes are abbreviated)
  - a scrolling text panel of recent events, word-wrapped to fit inside
    its own bordered box instead of spilling over the chart next to it
  - a small form (bottom of the window) where you type up a new flow
    (source/dest IP, size in MB, ingress/egress switch) and click "Send
    flow" to submit it -- mahout_simulation.py picks it up on its next
    poll and starts transmitting it

No direct coupling between the two processes -- everything crosses via two
JSON files: mahout_state.json (sim -> interface) and
mahout_flow_requests.json (interface -> sim), so you can also point this at
files produced by your own NetworkX-based architecture as long as they
match the same schema (see mahout_simulation.py's SimulationState.snapshot()
and flows.py's FlowManager.poll_requests()).
"""

import json
import os
import re
import textwrap
import uuid
import networkx as nx
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import matplotlib.animation as animation
from matplotlib.widgets import TextBox, Button

STATE_FILE = "mahout_state.json"
REQUESTS_FILE = "mahout_flow_requests.json"
POLL_INTERVAL_MS = 500

# How many of the busiest links to show on the utilization bar chart --
# a Fat-Tree(K=4) already has 48 links, so plotting all of them turns into
# an unreadable wall of overlapping x-tick labels.
TOP_N_LINKS = 12

# Word-wrap widths (characters) for the two text panels, tuned to the
# panel widths/fonts set up below so lines never spill past their box.
FLOW_LOG_WRAP = 74
EVENT_LOG_WRAP = 42
FLOW_LOG_MAX_LINES = 24
EVENT_LOG_MAX_LINES = 18

# Tier colors, keyed by the node-name prefix used throughout the project
# (Host / Edge / Agg / Core). Falls back to a neutral gray for anything
# else (e.g. a custom, non-Fat-Tree topology using plain "s1", "s2"...).
TIER_ORDER = ["Host", "Edge", "Agg", "Core"]
TIER_COLOR = {
    "Host": "#9aa5b1",
    "Edge": "#1f77b4",
    "Agg": "#2ca02c",
    "Core": "#d62728",
    "Other": "#6c757d",
}

_layout_cache = {"nodes_key": None, "pos": None}


def load_state():
    """Read the JSON state file. Returns None if it doesn't exist yet, is
    mid-write, or (on Windows) is momentarily locked by the writer process
    replacing it -- interface.py just skips that frame and retries on the
    next poll rather than crashing."""
    try:
        with open(STATE_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, PermissionError):
        return None


def tier_of(node_name):
    """Infer a node's Fat-Tree tier from its name prefix (Host/Edge/Agg/
    Core...NN). Works directly off the node labels already used throughout
    the project, no extra metadata needed from the state file."""
    m = re.match(r"[A-Za-z]+", node_name)
    prefix = m.group(0) if m else node_name
    return prefix if prefix in TIER_ORDER else "Other"


def hierarchical_layout(G):
    """Lay nodes out in horizontal tiers (Host at the bottom, Core at the
    top), positioning each node above/below the average x of the nodes
    it's connected to in the tier below (a small barycentric/Sugiyama-style
    pass). This makes the Fat-Tree's actual Clos structure legible instead
    of the tangled spring_layout blob you get from treating it as a
    generic graph.
    """
    tiers = {t: [] for t in TIER_ORDER}
    others = []
    for n in G.nodes():
        t = tier_of(n)
        if t == "Other":
            others.append(n)
        else:
            tiers[t].append(n)

    def natural_key(name):
        m = re.search(r"(\d+)$", name)
        return int(m.group(1)) if m else 0

    pos = {}

    if others:
        # Not a recognizable Fat-Tree topology -- fall back to spring_layout
        # for those nodes rather than guessing at a tier structure.
        pos.update(nx.spring_layout(G, seed=42))
        return pos

    present_tiers = [t for t in TIER_ORDER if tiers[t]]
    n_levels = len(present_tiers)

    # Bottom tier (hosts, or whichever is lowest present): evenly spaced.
    bottom = present_tiers[0]
    bottom_nodes = sorted(tiers[bottom], key=natural_key)
    for i, n in enumerate(bottom_nodes):
        x = (i + 0.5) / max(1, len(bottom_nodes))
        pos[n] = (x, 0.0)

    # Each subsequent tier: x = average x of its neighbors in the tier
    # below (barycenter), then de-collided by nudging ties apart.
    for level, t in enumerate(present_tiers[1:], start=1):
        nodes_here = sorted(tiers[t], key=natural_key)
        raw_x = {}
        for n in nodes_here:
            below_neighbors = [nb for nb in G.neighbors(n)
                                if nb in pos and tier_of(nb) == present_tiers[level - 1]]
            if below_neighbors:
                raw_x[n] = sum(pos[nb][0] for nb in below_neighbors) / len(below_neighbors)
            else:
                raw_x[n] = 0.5

        # spread out any nodes that landed on (near) the same x
        nodes_by_x = sorted(nodes_here, key=lambda n: raw_x[n])
        min_gap = 1.0 / max(1, len(nodes_by_x)) * 0.6
        for i in range(1, len(nodes_by_x)):
            prev_n, cur_n = nodes_by_x[i - 1], nodes_by_x[i]
            if raw_x[cur_n] - raw_x[prev_n] < min_gap:
                raw_x[cur_n] = raw_x[prev_n] + min_gap

        y = level / max(1, n_levels - 1)
        for n in nodes_here:
            pos[n] = (raw_x[n], y)

    return pos


def get_layout(G):
    nodes_key = tuple(sorted(G.nodes()))
    if _layout_cache["nodes_key"] != nodes_key:
        _layout_cache["pos"] = hierarchical_layout(G)
        _layout_cache["nodes_key"] = nodes_key
    return _layout_cache["pos"]


def utilization(u, v, capacity_matrix, link_load_matrix):
    cap = capacity_matrix.get(u, {}).get(v, 0)
    load = link_load_matrix.get(u, {}).get(v, 0)
    if not cap:
        return 0.0
    return min(load / cap, 1.0)


def path_edges(path):
    return list(zip(path, path[1:])) if path and len(path) > 1 else []


def short_path(path, max_hops=4):
    """Abbreviate a long route for one-line display: keep the first two
    and last two hops and collapse the middle, e.g.
    'Edge1 -> Agg1 -> Core1 -> Agg3 -> Edge3'
    stays as-is (5 hops fits), but longer paths become
    'Edge1 -> Agg1 -> ... -> Agg9 -> Edge9'."""
    if not path:
        return "-"
    if len(path) <= max_hops + 1:
        return " -> ".join(path)
    return " -> ".join(path[:2]) + " -> ... -> " + " -> ".join(path[-2:])


def submit_flow_request(src_ip, dst_ip, size_mb, ingress_switch, egress_switch,
                         sport, dport, proto="TCP"):
    """Append one flow request to the mailbox file mahout_simulation.py
    polls. interface.py is the only writer of this file, so a plain
    read-modify-write is safe (no concurrent writers)."""
    requests = []
    if os.path.exists(REQUESTS_FILE):
        try:
            with open(REQUESTS_FILE, "r") as f:
                requests = json.load(f)
        except (json.JSONDecodeError, PermissionError):
            requests = []

    requests.append({
        "id": uuid.uuid4().hex[:8],
        "src_ip": src_ip,
        "dst_ip": dst_ip,
        "sport": sport,
        "dport": dport,
        "proto": proto,
        "size_mb": size_mb,
        "ingress_switch": ingress_switch,
        "egress_switch": egress_switch,
    })

    with open(REQUESTS_FILE, "w") as f:
        json.dump(requests, f)


fig = plt.figure(figsize=(16, 10))
fig.patch.set_facecolor("#f5f6f8")
fig.suptitle("Mahout SDN — live view (elephant marking, controller placement, ECMP mice)",
             fontsize=13, fontweight="bold", y=0.985)

# top row: topology graph + utilization bar chart
ax_graph = fig.add_axes([0.04, 0.58, 0.44, 0.36])
ax_bar = fig.add_axes([0.55, 0.60, 0.42, 0.34])

# flow log panel (active / pending / completed) -- a real bordered Axes
# instead of bare fig.text, so long content is clipped instead of spilling
# over neighboring panels.
ax_flow = fig.add_axes([0.04, 0.20, 0.44, 0.30])
ax_flow.set_xlim(0, 1)
ax_flow.set_ylim(0, 1)
ax_flow.axis("off")
ax_flow.add_patch(mpatches.FancyBboxPatch(
    (0.0, 0.0), 1.0, 1.0, boxstyle="round,pad=0.01",
    linewidth=1, edgecolor="#c7cbd1", facecolor="white",
    transform=ax_flow.transAxes, zorder=0))
flow_log_text = ax_flow.text(0.02, 0.97, "", fontsize=8, family="monospace",
                              va="top", ha="left", transform=ax_flow.transAxes)

# scrolling event log, bordered panel to the right of the flow log
ax_event = fig.add_axes([0.55, 0.20, 0.42, 0.30])
ax_event.set_xlim(0, 1)
ax_event.set_ylim(0, 1)
ax_event.axis("off")
ax_event.add_patch(mpatches.FancyBboxPatch(
    (0.0, 0.0), 1.0, 1.0, boxstyle="round,pad=0.01",
    linewidth=1, edgecolor="#c7cbd1", facecolor="white",
    transform=ax_event.transAxes, zorder=0))
event_text = ax_event.text(0.02, 0.97, "", fontsize=7.6, family="monospace",
                            va="top", ha="left", transform=ax_event.transAxes)

# --- flow submission form (bottom of the window) ---
form_y = 0.035
fig.text(0.02, form_y + 0.05, "Submit a flow to test:", fontsize=10, fontweight="bold")

ax_src = fig.add_axes([0.03, form_y, 0.13, 0.035])
ax_dst = fig.add_axes([0.18, form_y, 0.13, 0.035])
ax_size = fig.add_axes([0.33, form_y, 0.09, 0.035])
ax_ingress = fig.add_axes([0.44, form_y, 0.07, 0.035])
ax_egress = fig.add_axes([0.53, form_y, 0.07, 0.035])
ax_dport = fig.add_axes([0.62, form_y, 0.07, 0.035])
ax_button = fig.add_axes([0.72, form_y, 0.13, 0.035])

tb_src = TextBox(ax_src, "Src IP  ", initial="10.0.0.5")
tb_dst = TextBox(ax_dst, "Dst IP  ", initial="10.0.0.6")
tb_size = TextBox(ax_size, "Size MB  ", initial="50")
tb_ingress = TextBox(ax_ingress, "In sw  ", initial="Edge1")
tb_egress = TextBox(ax_egress, "Out sw  ", initial="Edge3")
tb_dport = TextBox(ax_dport, "Port  ", initial="443")
btn_send = Button(ax_button, "Send flow")

_submit_status = {"msg": ""}


def on_send_clicked(_event):
    import random
    try:
        size_mb = float(tb_size.text.strip())
        sport = random.randint(20000, 60000)
        dport = int(tb_dport.text.strip())
        submit_flow_request(
            src_ip=tb_src.text.strip(), dst_ip=tb_dst.text.strip(),
            size_mb=size_mb, ingress_switch=tb_ingress.text.strip(),
            egress_switch=tb_egress.text.strip(), sport=sport, dport=dport,
        )
        _submit_status["msg"] = f"Submitted {size_mb:.1f}MB flow -- picked up on next sim poll."
    except (ValueError, TypeError) as e:
        _submit_status["msg"] = f"Could not submit flow: {e}"


btn_send.on_clicked(on_send_clicked)


def format_flow_line(entry):
    return (f"[{entry['class'][:4].upper():4}] {entry['src']:>18} -> {entry['dst']:<18} "
            f"{entry['progress']:>12}  via {short_path(entry['route'])}")


def draw(_frame):
    state = load_state()
    ax_graph.clear()
    ax_bar.clear()

    if state is None:
        ax_graph.set_title("Waiting for mahout_simulation.py to start writing state...")
        ax_graph.axis("off")
        ax_bar.axis("off")
        event_text.set_text("(no data yet -- start `python3 mahout_simulation.py`\nin another terminal)")
        flow_log_text.set_text("")
        return

    nodes = state["nodes"]
    edges = [tuple(e) for e in state["edges"]]
    capacity_matrix = state["capacity_matrix"]
    link_load_matrix = state["link_load_matrix"]
    elephant_paths = state["elephant_paths"]
    mice_paths = state["mice_paths"]
    events = state["events"]
    flow_log = state.get("flow_log", {"active": [], "pending": [], "completed": []})

    G = nx.Graph()
    G.add_nodes_from(nodes)
    G.add_edges_from(edges)
    pos = get_layout(G)

    # ---- network graph ----
    utils = {e: utilization(e[0], e[1], capacity_matrix, link_load_matrix) for e in edges}
    edge_colors = [plt.cm.RdYlGn_r(utils[e]) for e in edges]
    edge_widths = [1.2 + 4 * utils[e] for e in edges]

    node_colors = [TIER_COLOR[tier_of(n)] for n in G.nodes()]
    is_switch = {n: tier_of(n) != "Host" for n in G.nodes()}
    node_sizes = [420 if not is_switch[n] else 620 for n in G.nodes()]
    label_font = 6.5 if len(nodes) > 24 else 8

    nx.draw_networkx_edges(G, pos, ax=ax_graph, edgelist=edges,
                            edge_color=edge_colors, width=edge_widths)
    nx.draw_networkx_nodes(G, pos, ax=ax_graph, node_color=node_colors,
                            node_size=node_sizes, edgecolors="black", linewidths=0.6)
    nx.draw_networkx_labels(G, pos, ax=ax_graph, font_color="white",
                             font_weight="bold", font_size=label_font)

    # Overlay currently-active elephant paths (red, thick, solid)
    for path in elephant_paths.values():
        nx.draw_networkx_edges(G, pos, ax=ax_graph, edgelist=path_edges(path),
                                edge_color="red", width=3.2, style="solid")

    # Overlay currently-active mice ECMP paths (blue, dashed, thin)
    for path in mice_paths.values():
        nx.draw_networkx_edges(G, pos, ax=ax_graph, edgelist=path_edges(path),
                                edge_color="dodgerblue", width=1.8, style="dashed")

    ax_graph.set_title("Topology  (red = elephant path, blue dashed = mice ECMP path)",
                        fontsize=9.5)
    ax_graph.axis("off")
    # Fit the view to wherever the layout actually placed the nodes (the
    # hierarchical Fat-Tree layout uses [0,1]x[0,1], but the spring_layout
    # fallback for non-Fat-Tree topologies uses a different range -- so
    # size the view from the real coordinates instead of assuming [0,1]).
    xs = [p[0] for p in pos.values()]
    ys = [p[1] for p in pos.values()]
    x_pad = 0.08 * (max(xs) - min(xs) or 1)
    y_pad = 0.10 * (max(ys) - min(ys) or 1)
    ax_graph.set_xlim(min(xs) - x_pad, max(xs) + x_pad)
    ax_graph.set_ylim(min(ys) - y_pad, max(ys) + y_pad)

    legend_handles = [mpatches.Patch(color=TIER_COLOR[t], label=t) for t in TIER_ORDER
                      if any(tier_of(n) == t for n in nodes)]
    if legend_handles:
        ax_graph.legend(handles=legend_handles, loc="upper center",
                         bbox_to_anchor=(0.5, -0.02), ncol=len(legend_handles),
                         fontsize=7, frameon=False)

    # ---- per-link utilization bar chart: busiest N links only, horizontal ----
    ranked = sorted(edges, key=lambda e: utils[e], reverse=True)[:TOP_N_LINKS]
    labels = [f"{u}-{v}" for u, v in ranked]
    values = [utils[e] * 100 for e in ranked]
    colors = [plt.cm.RdYlGn_r(v / 100) for v in values]

    if ranked:
        y_pos = range(len(ranked))
        ax_bar.barh(y_pos, values, color=colors)
        ax_bar.set_yticks(list(y_pos))
        ax_bar.set_yticklabels(labels, fontsize=7.5)
        ax_bar.invert_yaxis()  # busiest link at the top
    ax_bar.set_xlim(0, 100)
    ax_bar.set_xlabel("Link utilization (%)", fontsize=8.5)
    n_shown = len(ranked)
    n_total = len(edges)
    title = "Busiest links" if n_shown == n_total else f"Busiest {n_shown} of {n_total} links"
    ax_bar.set_title(title, fontsize=9.5)
    ax_bar.tick_params(axis="x", labelsize=7.5)

    # ---- flow log panel: transmitting / pending / completed ----
    lines = ["FLOWS -- transmitting / pending / completed", ""]
    lines.append(f"Active ({len(flow_log['active'])}):")
    if flow_log["active"]:
        lines += ["  " + format_flow_line(e) for e in flow_log["active"]]
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append(f"Pending ({len(flow_log['pending'])}):")
    if flow_log["pending"]:
        lines += ["  " + format_flow_line(e) for e in flow_log["pending"][:5]]
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append(f"Recently completed ({len(flow_log['completed'])}):")
    if flow_log["completed"]:
        lines += ["  " + format_flow_line(e) for e in flow_log["completed"][:5]]
    else:
        lines.append("  (none)")

    wrapped = []
    for line in lines:
        if line == "":
            wrapped.append("")
        else:
            wrapped += textwrap.wrap(line, FLOW_LOG_WRAP,
                                      subsequent_indent="      ") or [""]
    wrapped = wrapped[:FLOW_LOG_MAX_LINES]
    flow_log_text.set_text("\n".join(wrapped))

    # ---- event log + submission status ----
    event_lines = ["Recent events:", ""]
    for e in events[:10]:
        event_lines += textwrap.wrap(e, EVENT_LOG_WRAP) or [""]
    if _submit_status["msg"]:
        event_lines += [""] + textwrap.wrap(_submit_status["msg"], EVENT_LOG_WRAP)
    event_lines = event_lines[:EVENT_LOG_MAX_LINES]
    event_text.set_text("\n".join(event_lines))


ani = animation.FuncAnimation(fig, draw, interval=POLL_INTERVAL_MS, cache_frame_data=False)

if __name__ == "__main__":
    print(f"Polling {STATE_FILE} every {POLL_INTERVAL_MS}ms -- "
          f"make sure mahout_simulation.py is running in another terminal.")
    print(f"Use the form at the bottom of the window to submit flows; they are "
          f"written to {REQUESTS_FILE} for mahout_simulation.py to pick up.")
    plt.show()