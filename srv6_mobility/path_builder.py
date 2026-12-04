"""Build the per-timeslice user-plane paths and encapsulation stacks.

Paths are derived from the *installed* data plane (segment lists, path state
and flow entries), not from the control/desired state machine.  This is what
makes a stale segment list visible after a UPF switch.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from .dataplane import DataPlane
from .model import (
    Direction,
    Encapsulation,
    PathHop,
    Scenario,
    SegmentList,
    UserPlanePath,
)
from .state_machine import SessionState


GTPU_PORT = 2152


def _srh_layer(list_obj: SegmentList) -> str:
    encoded = list_obj.srh_encoded()
    last_entry = max(0, len(list_obj.segments) - 1)
    return (
        "SRH[traversal=%s; wire_SegmentList=%s; LastEntry=%d]"
        % (",".join(list_obj.segments), ",".join(encoded), last_entry)
    )


def _build_hops(segments: List[str], dp: DataPlane, teid_last: Optional[int]) -> List[PathHop]:
    hops: List[PathHop] = []
    for index, sid_value in enumerate(segments):
        sid_rec = dp.sids.get(sid_value)
        is_last = index == len(segments) - 1
        hops.append(
            PathHop(
                order=index,
                node_id=sid_rec.owner_node if sid_rec else "unknown",
                role=sid_rec.role if sid_rec else "unknown",
                sid=sid_value,
                srv6_function=sid_rec.function if sid_rec else None,
                teid=teid_last if is_last else None,
                note="segment %d" % index,
            )
        )
    return hops


def _srh_encap(path_id: str, list_obj: SegmentList, gtpu_teid: Optional[int],
               inner_layers: List[str]) -> Encapsulation:
    layers = ["Ethernet", "IPv6", _srh_layer(list_obj)]
    if gtpu_teid is not None:
        layers.append("UDP(dst_port=%d)" % GTPU_PORT)
        layers.append("GTP-U[TEID=0x%08x]" % gtpu_teid)
    layers.extend(inner_layers)
    return Encapsulation(
        path_id=path_id,
        layers=layers,
        outer_protocol="IPv6",
        srh_traversal=list(list_obj.segments),
        srh_encoded=list_obj.srh_encoded(),
        srh_last_entry=max(0, len(list_obj.segments) - 1),
        gtpu_teid=gtpu_teid,
        gtpu_port=GTPU_PORT,
    )


def _plain_encap(path_id: str, inner_layers: List[str], gtpu_teid: Optional[int] = None) -> Encapsulation:
    layers = ["Ethernet", "IPv6"]
    if gtpu_teid is not None:
        layers.append("UDP(dst_port=%d)" % GTPU_PORT)
        layers.append("GTP-U[TEID=0x%08x]" % gtpu_teid)
    layers.extend(inner_layers)
    return Encapsulation(path_id=path_id, layers=layers, outer_protocol="IPv6", gtpu_teid=gtpu_teid)


def build_session_paths(
    scenario: Scenario,
    dp: DataPlane,
    state: SessionState,
    timeslice: int,
) -> List[UserPlanePath]:
    """Return the four simulated legs for one session at one timeslice."""
    session_id = state.session_id
    paths: List[UserPlanePath] = []

    # -- N3 uplink: gNB -> (SRv6 list) -> terminating UPF ---------------
    ul_ps = dp.path_for(session_id, "n3-uplink")
    if ul_ps is not None:
        ul_list = dp.list_for(ul_ps.list_id)
        segments = list(ul_list.segments) if ul_list else []
        teid = ul_ps.teid
        hops = _build_hops(segments, dp, teid) if segments else [
            PathHop(0, ul_ps.ingress_node, "gnb", note="no segment list installed")
        ]
        if ul_list is not None:
            encap = _srh_encap(ul_ps.path_id, ul_list, teid, ["IPv4", "UDP/TCP", "UE payload"])
        else:
            encap = _plain_encap(ul_ps.path_id, ["IPv4", "UDP/TCP", "UE payload"], teid)
        terminator_owner = hops[-1].node_id if hops else ul_ps.egress_node
        paths.append(
            UserPlanePath(
                path_id=ul_ps.path_id,
                session_id=session_id,
                direction=Direction.UPLINK,
                purpose="n3-uplink",
                ingress_node=ul_ps.ingress_node,
                egress_node=ul_ps.egress_node,
                segment_list_id=ul_ps.list_id,
                segments_traversal=segments,
                hops=hops,
                encapsulation=encap,
                anchor_upf=terminator_owner if dp.is_upf(terminator_owner) else None,
                installed_teid=teid,
                note="gNB N3 uplink configuration as installed",
            )
        )
        ul_term_node = terminator_owner
    else:
        ul_term_node = state.control_anchor

    # -- N6 uplink: terminating UPF -> data network (plain simulated N6) --
    n6_ps = dp.path_for(session_id, "n6-downlink")
    dn_node = n6_ps.ingress_node if n6_ps is not None else "dn-01"
    n6_ul_id = "%s:n6-uplink" % session_id
    upf_sid = dp.node_sid(ul_term_node, role="anchor")
    n6_ul_hops = [
        PathHop(0, ul_term_node, "upf", sid=upf_sid, srv6_function="End.M",
                note="GTP-U decapsulated; N6 routing"),
        PathHop(1, dn_node, "dn", note="data network"),
    ]
    paths.append(
        UserPlanePath(
            path_id=n6_ul_id,
            session_id=session_id,
            direction=Direction.UPLINK,
            purpose="n6-uplink",
            ingress_node=ul_term_node,
            egress_node=dn_node,
            segment_list_id=None,
            segments_traversal=[],
            hops=n6_ul_hops,
            encapsulation=_plain_encap(n6_ul_id, ["IPv4", "UDP/TCP", "DN payload"]),
            anchor_upf=ul_term_node if dp.is_upf(ul_term_node) else None,
            installed_teid=None,
            note="N6 uplink after UPF decapsulation",
        )
    )

    # -- N6 downlink (return): DN/edge -> (SRv6 list) -> UPF ------------
    dl_ps = n6_ps
    if dl_ps is not None:
        dl_list = dp.list_for(dl_ps.list_id)
        segments = list(dl_list.segments) if dl_list else []
        hops = _build_hops(segments, dp, None) if segments else [
            PathHop(0, dl_ps.ingress_node, "dn", note="no return segment list installed")
        ]
        if dl_list is not None:
            encap = _srh_encap(dl_ps.path_id, dl_list, None, ["IPv4", "UE payload"])
        else:
            encap = _plain_encap(dl_ps.path_id, ["IPv4", "UE payload"])
        return_anchor = hops[-1].node_id if hops else dl_ps.egress_node
        paths.append(
            UserPlanePath(
                path_id=dl_ps.path_id,
                session_id=session_id,
                direction=Direction.DOWNLINK,
                purpose="n6-downlink",
                ingress_node=dl_ps.ingress_node,
                egress_node=dl_ps.egress_node,
                segment_list_id=dl_ps.list_id,
                segments_traversal=segments,
                hops=hops,
                encapsulation=encap,
                anchor_upf=return_anchor if dp.is_upf(return_anchor) else None,
                installed_teid=None,
                note="DN/edge return steering (the return path under test)",
            )
        )
        return_term_node = return_anchor
    else:
        return_term_node = state.control_anchor

    # -- N3 downlink: selected by the return anchor's flow table ----------
    # The UPF that actually receives return traffic is the terminator of the
    # installed N6 return list; its flow entry decides the N3 list/TEID.
    selected_flow = dp.flow_for(return_term_node, session_id)
    n3_dl_id = "%s:n3-downlink-via-%s" % (session_id, return_term_node)
    if selected_flow is not None and selected_flow.list_id:
        n3_list = dp.list_for(selected_flow.list_id)
        teid = selected_flow.outgoing_teid
        if n3_list is not None:
            segments = list(n3_list.segments)
            hops = _build_hops(segments, dp, teid)
            encap = _srh_encap(n3_dl_id, n3_list, teid, ["IPv4", "UE payload"])
            egress_node = hops[-1].node_id if hops else state.gnb_id
            paths.append(
                UserPlanePath(
                    path_id=n3_dl_id,
                    session_id=session_id,
                    direction=Direction.DOWNLINK,
                    purpose="n3-downlink",
                    ingress_node=return_term_node,
                    egress_node=egress_node,
                    segment_list_id=n3_list.list_id,
                    segments_traversal=segments,
                    hops=hops,
                    encapsulation=encap,
                    anchor_upf=return_term_node if dp.is_upf(return_term_node) else None,
                    installed_teid=teid,
                    note="N3 downlink driven by flow table on %s (%s)"
                         % (return_term_node, selected_flow.state),
                )
            )
        else:
            paths.append(_missing_n3_dl(n3_dl_id, session_id, return_term_node,
                                        state.gnb_id, teid, "flow references missing list"))
    else:
        reason = "no flow entry on return anchor %s" % return_term_node
        paths.append(_missing_n3_dl(n3_dl_id, session_id, return_term_node,
                                    state.gnb_id, None, reason))

    return paths


def _missing_n3_dl(path_id: str, session_id: str, ingress: str, egress: str,
                   teid: Optional[int], note: str) -> UserPlanePath:
    hops = [
        PathHop(0, ingress, "upf", teid=teid, note=note),
        PathHop(1, egress, "gnb", note="expected gNB endpoint"),
    ]
    return UserPlanePath(
        path_id=path_id,
        session_id=session_id,
        direction=Direction.DOWNLINK,
        purpose="n3-downlink",
        ingress_node=ingress,
        egress_node=egress,
        segment_list_id=None,
        segments_traversal=[],
        hops=hops,
        encapsulation=_plain_encap(path_id, ["IPv4", "UE payload"], teid),
        anchor_upf=ingress,
        installed_teid=teid,
        note=note,
    )


def paths_by_purpose(paths: List[UserPlanePath]) -> Dict[str, UserPlanePath]:
    return {path.purpose: path for path in paths}
