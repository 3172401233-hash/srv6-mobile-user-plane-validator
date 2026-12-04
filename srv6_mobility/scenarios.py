"""Built-in simulated scenarios used by the demo CLI and the test-suite."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import List, Optional

from .model import (
    FlowEntry,
    GtpTeid,
    HandoverEvent,
    PathState,
    Scenario,
    SegmentList,
    Srv6Sid,
    TrafficProfile,
    UeSession,
    UpfNode,
    EventType,
    Direction,
    load_scenario,
)


REPO_ROOT = Path(__file__).resolve().parent.parent
CANONICAL_JSON = REPO_ROOT / "examples" / "canonical_handover.json"


TRANSIT_SID = "2001:db8:0:1::2"
OLD_SID = "2001:db8:100::1"
NEW_SID = "2001:db8:200::1"
GNB_SID = "2001:db8:aa::1"
DN_SID = "2001:db8:ee::1"

OLD_UL_TEID = 0x10000001
NEW_UL_TEID = 0x20000001
OLD_DL_TEID = 0x30000001
NEW_DL_TEID = 0x30000002
REBUILD_UL_TEID = 0x40000001
REBUILD_DL_TEID = 0x40000002


def canonical_scenario() -> Scenario:
    """The narrative scenario from ``examples/canonical_handover.json``."""
    return load_scenario(str(CANONICAL_JSON))


def _topology_sids() -> List[Srv6Sid]:
    return [
        Srv6Sid(TRANSIT_SID, "core-rtr-1", "End.X", "transit"),
        Srv6Sid(OLD_SID, "upf-old", "End.M", "anchor", "2001:db8:100::/64"),
        Srv6Sid(NEW_SID, "upf-new", "End.M", "anchor", "2001:db8:200::/64"),
        Srv6Sid(GNB_SID, "gnb-01", "End", "gnb", "2001:db8:aa::/64"),
        Srv6Sid(DN_SID, "dn-01", "End", "dn", "2001:db8:ee::/64"),
    ]


def base_scenario(slices: int = 6, offered: int = 50, with_new_flow: bool = False) -> Scenario:
    """A consistent session anchored on ``upf-old`` with all lists/TEIDs aligned."""
    upfs = [
        UpfNode("upf-old", "UPF-A 旧锚点", OLD_SID, "2001:db8:100::/64", "active"),
        UpfNode("upf-new", "UPF-B 新锚点", NEW_SID, "2001:db8:200::/64", "active"),
    ]
    session = UeSession(
        session_id="sess-1",
        ue_id="ue-1",
        gnb_id="gnb-01",
        initial_upf="upf-old",
        ul_teid=OLD_UL_TEID,
        dl_teid=OLD_DL_TEID,
        ue_ip="10.0.0.7",
    )
    teids = [
        GtpTeid(OLD_UL_TEID, "sess-1", "upf-old", Direction.UPLINK, "active"),
        GtpTeid(NEW_UL_TEID, "sess-1", "upf-new", Direction.UPLINK, "allocated"),
        GtpTeid(OLD_DL_TEID, "sess-1", "gnb-01", Direction.DOWNLINK, "active"),
        GtpTeid(NEW_DL_TEID, "sess-1", "gnb-01", Direction.DOWNLINK, "allocated"),
    ]
    lists = [
        SegmentList("list-ul", [TRANSIT_SID, OLD_SID], "gnb-01", "n3-uplink", "sess-1",
                    "installed", "gNB N3 上行段列表"),
        SegmentList("list-dl-old", [GNB_SID], "upf-old", "n3-downlink", "sess-1",
                    "installed", "旧 UPF 下行段列表"),
        SegmentList("list-ret", [TRANSIT_SID, OLD_SID], "dn-01", "n6-downlink", "sess-1",
                    "installed", "DN 回程段列表"),
        SegmentList("list-ul-new", [TRANSIT_SID, NEW_SID], "gnb-01", "n3-uplink", "sess-1",
                    "target", "新锚点上行目标段列表"),
        SegmentList("list-ret-new", [TRANSIT_SID, NEW_SID], "dn-01", "n6-downlink", "sess-1",
                    "target", "新锚点回程目标段列表"),
        SegmentList("list-dl-new", [GNB_SID], "upf-new", "n3-downlink", "sess-1",
                    "target", "新 UPF 下行段列表"),
    ]
    path_states = [
        PathState("ps-ul", "n3-uplink", "sess-1", "gnb-01", "upf-old",
                  "list-ul", OLD_UL_TEID, True),
        PathState("ps-ret", "n6-downlink", "sess-1", "dn-01", "upf-old",
                  "list-ret", None, True),
    ]
    flows = [
        FlowEntry("upf-old", "sess-1", OLD_UL_TEID, OLD_DL_TEID, "list-dl-old",
                  "gnb-01", "active", 0),
        FlowEntry("gnb-01", "sess-1", OLD_DL_TEID, None, None, None, "active", 0),
    ]
    if with_new_flow:
        flows.append(
            FlowEntry("upf-new", "sess-1", NEW_UL_TEID, NEW_DL_TEID, "list-dl-new",
                      "gnb-01", "active", 0)
        )
    return Scenario(
        name="base-consistent",
        slices=slices,
        upfs=upfs,
        sids=_topology_sids(),
        sessions=[session],
        teids=teids,
        segment_lists=lists,
        path_states=path_states,
        flow_entries=flows,
        events=[],
        traffic=TrafficProfile(offered_uplink=offered, offered_downlink=offered),
    )


def sid_change_scenario() -> Scenario:
    """A SID update repoints the gNB uplink list at the new anchor at t=2."""
    scenario = base_scenario(slices=6, offered=50, with_new_flow=True)
    scenario.name = "sid-change"
    scenario.events = [
        HandoverEvent(
            at=2, order=0, type=EventType.SID_UPDATE, session_id="sess-1",
            list_id="list-ul", segments=[TRANSIT_SID, NEW_SID], node_id="gnb-01",
            note="运维下发 SID 变化：N3 上行段列表改指新锚点",
        )
    ]
    return scenario


def conflict_scenario() -> Scenario:
    """A SID value is registered by two owners and used in a segment list."""
    scenario = base_scenario(slices=4, offered=40)
    scenario.name = "sid-conflict"
    scenario.sids.append(
        Srv6Sid(OLD_SID, "upf-old-clone", "End.M", "anchor", status="conflict")
    )
    scenario.events = [
        HandoverEvent(
            at=1, order=0, type=EventType.SID_UPDATE, session_id="sess-1",
            list_id="list-ul", segments=[OLD_SID], node_id="gnb-01",
            note="误配置：冲突 SID 进入段列表",
        )
    ]
    return scenario


def rebuild_scenario() -> Scenario:
    """Canonical fault followed by a same-slice session rebuild + repairs."""
    scenario = canonical_scenario()
    scenario.name = "canonical-fault-then-rebuild"
    scenario.slices = 8
    scenario.events = list(scenario.events) + [
        HandoverEvent(
            at=5, order=0, type=EventType.SESSION_REBUILD, session_id="sess-42",
            target_upf="upf-new",
            new_ul_teid=REBUILD_UL_TEID,
            new_dl_teid=REBUILD_DL_TEID,
            target_lists={"n3-uplink": "list-n3-ul-new", "n3-downlink": "list-n3-dl-new"},
            list_id="list-n3-ul-old",
            segments=[TRANSIT_SID, NEW_SID],
            note="会话重建：重新分配 TEID 并重装上行段列表",
        ),
        HandoverEvent(
            at=5, order=1, type=EventType.SID_UPDATE, session_id="sess-42",
            list_id="list-n6-dl-old", segments=[TRANSIT_SID, NEW_SID], node_id="dn-01",
            note="重建同时修复回程段列表",
        ),
        HandoverEvent(
            at=5, order=2, type=EventType.FLOW_TABLE_FLUSH, session_id="sess-42",
            node_id="upf-old", note="清除旧锚点残留流表",
        ),
    ]
    return scenario


def canonical_with_sid_fix(at: int = 6, slices: int = 10) -> Scenario:
    """Canonical fault with a single SID update repairing the UL list."""
    scenario = copy.deepcopy(canonical_scenario())
    scenario.slices = slices
    scenario.events.append(
        HandoverEvent(
            at=at, order=0, type=EventType.SID_UPDATE, session_id="sess-42",
            list_id="list-n3-ul-old", segments=[TRANSIT_SID, NEW_SID],
            node_id="gnb-01", note="仅修复 gNB N3 上行段列表",
        )
    )
    return scenario
