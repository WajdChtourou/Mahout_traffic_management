"""Tests for the local OpenFlow-like switch pipeline.

This is a pure in-process component test.  It does not imply that the
numerical simulator uses WebSockets or real network interfaces.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from entities.switch import Switch, SwitchType
from switches.default_rules import (
    install_default_rule,
    install_dscp_controller_rule,
    install_elephant_flow_rule,
    install_normal_ecmp_rule,
)
from switches.flow_rule import Action, ActionType, FlowMatch, FlowPriority, FlowRule
from switches.processing import PacketEvent, process_packet
from traffic.packet import Packet
from traffic.flow import DSCP_ELEPHANT_MARK, DSCP_UNMARKED


def make_switch(with_ports=(1, 2, 3)) -> Switch:
    sw = Switch(switch_id="sw1", switch_type=SwitchType.EDGE, pod=0)
    for p in with_ports:
        sw.attach_port(p, neighbor_id=f"neighbor{p}", capacity_bps=10e9)
    return sw


def make_packet(packet_id="p1", flow_id="f1", dscp=DSCP_UNMARKED,
                ip_src="10.0.0.1", ip_dst="10.0.0.2",
                src_port=5000, dst_port=80, size_bytes=1500) -> Packet:
    return Packet(
        packet_id=packet_id, flow_id=flow_id,
        src_host="h0", dst_host="h1", ip_src=ip_src, ip_dst=ip_dst,
        protocol="TCP", tcp_udp_src_port=src_port,
        tcp_udp_dst_port=dst_port, dscp=dscp, size_bytes=size_bytes,
    )


def build_mahout_switch() -> Switch:
    sw = make_switch()
    install_dscp_controller_rule(sw, dscp=DSCP_ELEPHANT_MARK)
    install_normal_ecmp_rule(sw, candidate_ports=[2, 3])
    install_default_rule(sw)
    return sw


def test_normal_packet_uses_ecmp():
    sw = build_mahout_switch()
    result = process_packet(sw, make_packet(), ingress_port=1, current_time=0.0)
    assert result.event == PacketEvent.FORWARDED
    assert result.matched_rule.priority == FlowPriority.NORMAL_ECMP
    assert result.out_port in (2, 3)


def test_dscp_marked_packet_goes_to_controller_as_local_event():
    sw = build_mahout_switch()
    result = process_packet(
        sw, make_packet(dscp=DSCP_ELEPHANT_MARK), ingress_port=1, current_time=0.0
    )
    assert result.event == PacketEvent.TO_CONTROLLER
    assert result.matched_rule.priority == FlowPriority.DSCP_TO_CONTROLLER
    assert isinstance(result.message, dict)
    assert result.message["type"] == "PACKET_IN"
    assert result.message["switch_id"] == "sw1"
    assert result.message["ingress_port"] == 1
    assert result.message["packet"] is result.packet


def test_flow_specific_elephant_rule_overrides_dscp_controller_rule():
    sw = build_mahout_switch()
    match = FlowMatch(
        ip_source="10.0.0.1", ip_destination="10.0.0.2",
        ip_protocol="TCP", tcp_udp_source=5000,
        tcp_udp_destination=80, ip_tos=None,
    )
    install_elephant_flow_rule(sw, flow_id="f1", match=match, out_port=3)

    result = process_packet(
        sw, make_packet(flow_id="f1", dscp=DSCP_ELEPHANT_MARK),
        ingress_port=1, current_time=0.0,
    )
    assert result.event == PacketEvent.FORWARDED
    assert result.matched_rule.priority == FlowPriority.FLOW_SPECIFIC_ELEPHANT
    assert result.out_port == 3

    other = process_packet(
        sw, make_packet(packet_id="p2", flow_id="f2", dscp=DSCP_ELEPHANT_MARK,
                        ip_src="10.0.0.5", ip_dst="10.0.0.9",
                        src_port=6000, dst_port=443),
        ingress_port=1, current_time=0.0,
    )
    assert other.event == PacketEvent.TO_CONTROLLER


def test_rule_and_port_counters_increase():
    sw = build_mahout_switch()
    result = process_packet(sw, make_packet(size_bytes=1000), ingress_port=1, current_time=0.0)
    rule = result.matched_rule
    assert rule.packet_count == 1
    assert rule.byte_count == 1000

    process_packet(sw, make_packet(packet_id="p2", size_bytes=1000), ingress_port=1, current_time=1.0)
    assert rule.packet_count == 2
    assert rule.byte_count == 2000
    assert sw.get_port_statistics(1).rx_packets == 2
    assert sw.get_port_statistics(1).rx_bytes == 2000


def test_flow_statistics_are_maintained():
    sw = build_mahout_switch()
    for i, t in enumerate([0.0, 1.0, 2.0]):
        process_packet(
            sw, make_packet(packet_id=f"p{i}", flow_id="flowA", size_bytes=1000),
            ingress_port=1, current_time=t,
        )
    stat = sw.flow_stats["flowA"]
    assert stat.packet_count == 3
    assert stat.byte_count == 3000


def test_drop_rule_drops_packet():
    sw = make_switch()
    sw.flow_table.add_rule(
        FlowRule("drop", FlowPriority.DEFAULT, FlowMatch(), Action.drop())
    )
    result = process_packet(sw, make_packet(), ingress_port=1, current_time=0.0)
    assert result.event == PacketEvent.DROPPED
    assert result.matched_rule.rule_id == "drop"


def test_no_matching_rule_is_implicit_drop():
    sw = make_switch()
    result = process_packet(sw, make_packet(), ingress_port=1, current_time=0.0)
    assert result.event == PacketEvent.DROPPED
    assert result.matched_rule is None


def test_ecmp_is_deterministic_per_flow():
    sw = build_mahout_switch()
    packet1 = make_packet(flow_id="flowA")
    packet2 = make_packet(packet_id="p2", flow_id="flowA")
    r1 = process_packet(sw, packet1, ingress_port=1, current_time=0.0)
    r2 = process_packet(sw, packet2, ingress_port=1, current_time=1.0)
    assert r1.out_port == r2.out_port
