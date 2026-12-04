"""Core data structures for the SRv6 mobile user-plane simulator.

The model mirrors the inputs requested by the task:

* UE session (:class:`UeSession`)
* GTP-U TEID bindings (:class:`GtpTeid`)
* UPF nodes (:class:`UpfNode`)
* SRv6 SID registry (:class:`Srv6Sid`)
* SRv6 segment lists (:class:`SegmentList`)
* installed path state (:class:`PathState`, :class:`FlowEntry`)
* handover / repair events (:class:`HandoverEvent`)

Every structure here represents *simulated* tunnel state.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class Direction(str, Enum):
    """Traffic direction relative to the UE."""

    UPLINK = "uplink"        # UE -> Data Network
    DOWNLINK = "downlink"    # Data Network -> UE (the return path)


class SessionPhase(str, Enum):
    """Lifecycle phases of a mobile user-plane session."""

    ABSENT = "absent"
    ESTABLISHED = "established"
    PREPARING = "preparing"        # handover prepare, target resources allocated
    SWITCHING = "switching"       # commit window (reserved for timed switches)
    MIGRATED = "migrated"          # control plane anchored on the new UPF
    REBUILDING = "rebuilding"      # session / tunnel rebuilt from scratch
    RECOVERED = "recovered"        # rebuild or repair completed and validated
    RELEASED = "released"


class EventType(str, Enum):
    SESSION_CREATE = "session_create"
    HANDOVER_PREPARE = "handover_prepare"
    HANDOVER_COMMIT = "handover_commit"
    SESSION_REBUILD = "session_rebuild"
    SID_UPDATE = "sid_update"
    TEID_UPDATE = "teid_update"
    FLOW_TABLE_FLUSH = "flow_table_flush"
    PATH_REPAIR = "path_repair"
    SESSION_RELEASE = "session_release"


class Severity(str, Enum):
    CRITICAL = "critical"
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class FindingCode(str, Enum):
    """Machine-readable validation / forwarding codes."""

    SID_UNKNOWN = "sid_unknown"
    SID_CONFLICT = "sid_conflict"
    SID_DUPLICATE_IN_LIST = "sid_duplicate_in_list"
    STALE_ANCHOR = "stale_anchor"
    RETURN_PATH_STALE = "return_path_stale"
    ANCHOR_UNREACHABLE = "anchor_unreachable"
    TERMINATOR_MISMATCH = "terminator_mismatch"
    LIST_MISSING = "list_missing"
    TEID_OWNER_MISMATCH = "teid_owner_mismatch"
    TEID_UNKNOWN = "teid_unknown"
    TEID_RELEASED = "teid_released"
    TEID_BINDING_MISMATCH = "teid_binding_mismatch"
    FLOW_MISSING = "flow_missing"
    STALE_FLOW_TABLE = "stale_flow_table"
    PATH_DISABLED = "path_disabled"
    OK = "ok"


# ---------------------------------------------------------------------------
# Input entities
# ---------------------------------------------------------------------------


@dataclass
class Srv6Sid:
    """An SRv6 SID (IPv6 address) and the simulated node/function owning it."""

    value: str
    owner_node: str
    function: str = "End"          # End / End.X / End.DT4 / End.M (simulated)
    role: str = "transit"          # anchor | gnb | dn | transit
    locator: str = ""
    status: str = "active"         # active | deprecated | conflict


@dataclass
class UpfNode:
    """A simulated UPF (anchor candidate)."""

    upf_id: str
    name: str
    anchor_sid: str
    locator: str = ""
    status: str = "active"         # active | draining | offline


@dataclass
class GtpTeid:
    """A GTP-U TEID binding.

    ``direction`` is the direction of the packets that carry this TEID
    *towards* ``owner_node``.  For an uplink TEID the owner is the UPF that
    terminates the N3 tunnel; for a downlink TEID the owner is the gNB.
    """

    teid: int
    session_id: str
    owner_node: str
    direction: Direction = Direction.UPLINK
    status: str = "active"         # active | allocated | stale | released
    note: str = ""


@dataclass
class SegmentList:
    """An ordered SRv6 segment list.

    ``segments`` is stored in *traversal order*: index 0 is the first SID
    visited by a packet and the last element is the tunnel terminator.  The
    on-wire SRH encodes the list in reverse (Segment List[0] is the final
    segment); see :meth:`srh_encoded`.
    """

    list_id: str
    segments: List[str]
    used_by: str
    purpose: str                   # n3-uplink | n3-downlink | n6-downlink | n6-uplink | other
    session_id: Optional[str] = None
    variant: str = "installed"     # installed | target
    description: str = ""

    def terminator(self) -> Optional[str]:
        return self.segments[-1] if self.segments else None

    def srh_encoded(self) -> List[str]:
        """Return the Segment List ordering used inside an SRH."""
        return list(reversed(self.segments))


@dataclass
class FlowEntry:
    """A simulated flow-table / bearer entry on a forwarding node."""

    node_id: str
    session_id: str
    incoming_teid: Optional[int] = None
    outgoing_teid: Optional[int] = None
    list_id: Optional[str] = None
    peer_node: Optional[str] = None
    state: str = "active"          # active | prepared | stale | flushed
    since_slice: int = 0
    purpose: str = "n3"            # n3 | n6


@dataclass
class PathState:
    """Installed data-plane configuration of one tunnel leg at scenario start."""

    path_id: str
    purpose: str                   # n3-uplink | n6-downlink | ...
    session_id: str
    ingress_node: str
    egress_node: str
    list_id: Optional[str] = None
    teid: Optional[int] = None      # GTP-U TEID written by the ingress
    enabled: bool = True
    note: str = ""


@dataclass
class UeSession:
    """A UE PDU session and its initial user-plane anchors."""

    session_id: str
    ue_id: str
    gnb_id: str
    initial_upf: str
    ul_teid: int                   # UPF-owned uplink TEID at creation
    dl_teid: int                   # gNB-owned downlink TEID at creation
    ue_ip: str = "10.0.0.1"
    dnn: str = "internet"


@dataclass
class HandoverEvent:
    """A timed control / data-plane event.

    ``at`` is the timeslice index at which the event is applied (before the
    slice is computed).  Optional fields carry the payload of the event.
    """

    at: int
    type: EventType
    session_id: str
    target_upf: Optional[str] = None
    target_sid: Optional[str] = None
    new_ul_teid: Optional[int] = None
    new_dl_teid: Optional[int] = None
    list_id: Optional[str] = None
    segments: Optional[List[str]] = None
    node_id: Optional[str] = None
    target_lists: Optional[Dict[str, str]] = None
    order: int = 0
    note: str = ""


@dataclass
class TrafficProfile:
    """Offered packet counts per timeslice (deterministic simulation)."""

    offered_uplink: int = 100
    offered_downlink: int = 100


@dataclass
class Scenario:
    """Complete input to the simulator."""

    name: str
    slices: int
    upfs: List[UpfNode]
    sids: List[Srv6Sid]
    sessions: List[UeSession]
    teids: List[GtpTeid] = field(default_factory=list)
    segment_lists: List[SegmentList] = field(default_factory=list)
    path_states: List[PathState] = field(default_factory=list)
    flow_entries: List[FlowEntry] = field(default_factory=list)
    events: List[HandoverEvent] = field(default_factory=list)
    traffic: TrafficProfile = field(default_factory=TrafficProfile)

    def session(self, session_id: str) -> UeSession:
        for sess in self.sessions:
            if sess.session_id == session_id:
                return sess
        raise KeyError("unknown session: %s" % session_id)


# ---------------------------------------------------------------------------
# Output structures
# ---------------------------------------------------------------------------


@dataclass
class PathHop:
    order: int
    node_id: str
    role: str
    sid: Optional[str] = None
    srv6_function: Optional[str] = None
    teid: Optional[int] = None
    note: str = ""


@dataclass
class Encapsulation:
    """Human-readable encapsulation stack for one tunnel leg."""

    path_id: str
    layers: List[str]
    outer_protocol: str = "IPv6"
    srh_traversal: List[str] = field(default_factory=list)
    srh_encoded: List[str] = field(default_factory=list)
    srh_last_entry: Optional[int] = None
    gtpu_teid: Optional[int] = None
    gtpu_port: int = 2152

    def render(self) -> str:
        return " > ".join(self.layers)


@dataclass
class UserPlanePath:
    """The computed path and encapsulation of one tunnel leg at one slice."""

    path_id: str
    session_id: str
    direction: Direction
    purpose: str
    ingress_node: str
    egress_node: str
    segment_list_id: Optional[str]
    segments_traversal: List[str]
    hops: List[PathHop]
    encapsulation: Encapsulation
    anchor_upf: Optional[str]
    installed_teid: Optional[int]
    note: str = ""

    def terminator_sid(self) -> Optional[str]:
        return self.segments_traversal[-1] if self.segments_traversal else None


@dataclass
class Finding:
    """A validator result; ``anchor_node``/``anchor_sid`` identify the
    erroneous anchor (错误锚点)."""

    code: FindingCode
    severity: Severity
    message: str
    session_id: str
    timeslice: Optional[int] = None
    path_id: Optional[str] = None
    list_id: Optional[str] = None
    anchor_node: Optional[str] = None
    anchor_sid: Optional[str] = None
    teid: Optional[int] = None
    detail: Dict[str, Any] = field(default_factory=dict)

    def key(self) -> str:
        return "%s|%s|%s|%s" % (
            self.code.value,
            self.session_id,
            self.list_id or self.path_id or "-",
            self.anchor_sid or self.teid or self.anchor_node or "-",
        )

    def anchor_label(self) -> str:
        parts = []
        if self.anchor_node:
            parts.append(self.anchor_node)
        if self.anchor_sid:
            parts.append(self.anchor_sid)
        if self.teid is not None:
            parts.append("TEID=0x%08x" % self.teid)
        return " / ".join(parts) if parts else "-"


@dataclass
class LegTraffic:
    path_id: str
    purpose: str
    direction: str
    offered: int
    delivered: int
    lost: int
    misrouted: int
    status: str = "forwarded"          # forwarded | misrouted | dropped
    drop_node: Optional[str] = None
    loss_reasons: Dict[str, int] = field(default_factory=dict)


@dataclass
class DirectionTraffic:
    direction: str
    offered: int = 0
    delivered_correct: int = 0
    delivered_old_anchor: int = 0
    lost: int = 0
    stale_path_packets: int = 0
    loss_reasons: Dict[str, int] = field(default_factory=dict)
    legs: List[LegTraffic] = field(default_factory=list)

    @property
    def delivered(self) -> int:
        return self.delivered_correct + self.delivered_old_anchor


@dataclass
class TransitionRecord:
    timeslice: int
    session_id: str
    event_type: str
    from_phase: str
    to_phase: str
    note: str = ""


@dataclass
class SliceResult:
    timeslice: int
    phases: Dict[str, str]
    transitions: List[TransitionRecord]
    paths: Dict[str, List[UserPlanePath]]
    findings: List[Finding]
    traffic: Dict[str, DirectionTraffic]


@dataclass
class ErrorAnchor:
    node_id: str
    sid: Optional[str]
    first_slice: int
    last_slice: int
    occurrences: int
    codes: List[str] = field(default_factory=list)
    path_ids: List[str] = field(default_factory=list)
    sample_message: str = ""


@dataclass
class RecoveryAction:
    order: int
    action_type: str                 # verify_anchor | update_segment_list | ...
    title: str
    session_id: str
    rationale: str
    target_node: Optional[str] = None
    target_sid: Optional[str] = None
    list_id: Optional[str] = None
    segments: Optional[List[str]] = None
    teid: Optional[int] = None
    addresses: List[str] = field(default_factory=list)
    mutating: bool = True

    def to_event(self, at: int, event_order: int) -> HandoverEvent:
        if self.action_type == "update_segment_list":
            return HandoverEvent(
                at=at,
                type=EventType.SID_UPDATE,
                session_id=self.session_id,
                list_id=self.list_id,
                segments=list(self.segments or []),
                node_id=self.target_node,
                order=event_order,
                note=self.title,
            )
        if self.action_type == "update_teid":
            return HandoverEvent(
                at=at,
                type=EventType.TEID_UPDATE,
                session_id=self.session_id,
                new_ul_teid=self.teid,
                node_id=self.target_node,
                order=event_order,
                note=self.title,
            )
        if self.action_type == "flush_flow":
            return HandoverEvent(
                at=at,
                type=EventType.FLOW_TABLE_FLUSH,
                session_id=self.session_id,
                node_id=self.target_node,
                order=event_order,
                note=self.title,
            )
        if self.action_type == "rebuild_session":
            return HandoverEvent(
                at=at,
                type=EventType.SESSION_REBUILD,
                session_id=self.session_id,
                target_upf=self.target_node,
                order=event_order,
                note=self.title,
            )
        raise ValueError("action is not event-convertible: %s" % self.action_type)


@dataclass
class RecoveryPlan:
    actions: List[RecoveryAction] = field(default_factory=list)

    def ordered_events(self, start_slice: int) -> List[HandoverEvent]:
        """Convert mutating actions to events placed on consecutive slices."""
        events: List[HandoverEvent] = []
        mutating = [a for a in self.actions if a.mutating]
        for index, action in enumerate(mutating):
            events.append(action.to_event(start_slice + index, index))
        return events


@dataclass
class TrafficTotals:
    offered_uplink: int = 0
    offered_downlink: int = 0
    delivered_correct: int = 0
    delivered_old_anchor: int = 0
    lost: int = 0
    stale_path_packets: int = 0
    loss_reasons: Dict[str, int] = field(default_factory=dict)


@dataclass
class SimulationReport:
    scenario_name: str
    slices: int
    slice_results: List[SliceResult]
    findings: List[Finding]
    error_anchors: List[ErrorAnchor]
    totals: TrafficTotals
    recovery_plan: RecoveryPlan
    recovered: bool = False

    def findings_at(self, timeslice: int) -> List[Finding]:
        for result in self.slice_results:
            if result.timeslice == timeslice:
                return result.findings
        return []

    def critical_findings(self) -> List[Finding]:
        return [f for f in self.findings if f.severity == Severity.CRITICAL]


# ---------------------------------------------------------------------------
# JSON loading
# ---------------------------------------------------------------------------


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip()
    if text.lower().startswith("0x"):
        return int(text, 16)
    return int(text)


def _enum(enum_cls, value: Any, default: Any = None) -> Any:
    if value is None:
        return default
    if isinstance(value, enum_cls):
        return value
    return enum_cls(value)


def scenario_from_dict(data: Dict[str, Any]) -> Scenario:
    """Build a :class:`Scenario` from a plain JSON-compatible dictionary."""

    upfs = [UpfNode(**item) for item in data.get("upfs", [])]
    sids = [Srv6Sid(**item) for item in data.get("sids", [])]
    sessions = [
        UeSession(
            session_id=item["session_id"],
            ue_id=item["ue_id"],
            gnb_id=item["gnb_id"],
            initial_upf=item["initial_upf"],
            ul_teid=_as_int(item.get("ul_teid", 0)) or 0,
            dl_teid=_as_int(item.get("dl_teid", 0)) or 0,
            ue_ip=item.get("ue_ip", "10.0.0.1"),
            dnn=item.get("dnn", "internet"),
        )
        for item in data.get("sessions", [])
    ]
    teids = [
        GtpTeid(
            teid=_as_int(item["teid"]) or 0,
            session_id=item["session_id"],
            owner_node=item["owner_node"],
            direction=_enum(Direction, item.get("direction"), Direction.UPLINK),
            status=item.get("status", "active"),
            note=item.get("note", ""),
        )
        for item in data.get("teids", [])
    ]
    segment_lists = [SegmentList(**item) for item in data.get("segment_lists", [])]
    path_states = [
        PathState(
            path_id=item["path_id"],
            purpose=item["purpose"],
            session_id=item["session_id"],
            ingress_node=item["ingress_node"],
            egress_node=item["egress_node"],
            list_id=item.get("list_id"),
            teid=_as_int(item.get("teid")),
            enabled=bool(item.get("enabled", True)),
            note=item.get("note", ""),
        )
        for item in data.get("path_states", [])
    ]
    flow_entries = [
        FlowEntry(
            node_id=item["node_id"],
            session_id=item["session_id"],
            incoming_teid=_as_int(item.get("incoming_teid")),
            outgoing_teid=_as_int(item.get("outgoing_teid")),
            list_id=item.get("list_id"),
            peer_node=item.get("peer_node"),
            state=item.get("state", "active"),
            since_slice=int(item.get("since_slice", 0)),
            purpose=item.get("purpose", "n3"),
        )
        for item in data.get("flow_entries", [])
    ]
    events: List[HandoverEvent] = []
    for item in data.get("events", []):
        events.append(
            HandoverEvent(
                at=int(item["at"]),
                type=_enum(EventType, item["type"]),
                session_id=item["session_id"],
                target_upf=item.get("target_upf"),
                target_sid=item.get("target_sid"),
                new_ul_teid=_as_int(item.get("new_ul_teid")),
                new_dl_teid=_as_int(item.get("new_dl_teid")),
                list_id=item.get("list_id"),
                segments=list(item["segments"]) if item.get("segments") else None,
                node_id=item.get("node_id"),
                target_lists=dict(item["target_lists"]) if item.get("target_lists") else None,
                order=int(item.get("order", 0)),
                note=item.get("note", ""),
            )
        )
    traffic_data = data.get("traffic", {}) or {}
    traffic = TrafficProfile(
        offered_uplink=int(traffic_data.get("offered_uplink", 100)),
        offered_downlink=int(traffic_data.get("offered_downlink", 100)),
    )
    return Scenario(
        name=data.get("name", "srv6-mobile-scenario"),
        slices=int(data.get("slices", 1)),
        upfs=upfs,
        sids=sids,
        sessions=sessions,
        teids=teids,
        segment_lists=segment_lists,
        path_states=path_states,
        flow_entries=flow_entries,
        events=events,
        traffic=traffic,
    )


def load_scenario(path: str) -> Scenario:
    """Load a scenario from a JSON file."""
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    return scenario_from_dict(data)
