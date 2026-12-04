"""Mutable installed data-plane state and forwarding/binding resolution.

The :class:`DataPlane` starts from the scenario's *installed* state and is
mutated by events (SID updates, TEID updates, flow flushes, handovers).
The control/desired view lives in the state machine.  The resolver
(:meth:`DataPlane.inspect_leg`) is the single place that decides whether a
computed tunnel leg can forward traffic, so the validator and the traffic
accountant always agree.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Dict, List, Optional, Tuple

from .model import (
    EventType,
    FindingCode,
    FlowEntry,
    GtpTeid,
    HandoverEvent,
    PathState,
    Scenario,
    SegmentList,
    Srv6Sid,
    UserPlanePath,
)


@dataclass
class LegInspection:
    """Result of resolving one computed leg against installed state."""

    status: str = "ok"                # ok | stale | drop
    drop_code: Optional[FindingCode] = None
    drop_node: Optional[str] = None
    anchor_node: Optional[str] = None
    anchor_sid: Optional[str] = None
    routed_old: bool = False
    reasons: List[str] = field(default_factory=list)


class DataPlane:
    def __init__(self, scenario: Scenario) -> None:
        self.scenario = scenario
        self.upfs: Dict[str, object] = {upf.upf_id: upf for upf in scenario.upfs}
        self.sids: Dict[str, Srv6Sid] = {}
        self.sid_owners: Dict[str, List[str]] = {}
        for sid in scenario.sids:
            self.sids.setdefault(sid.value, sid)
            self.sid_owners.setdefault(sid.value, []).append(sid.owner_node)

        self.lists: Dict[str, SegmentList] = {
            item.list_id: replace(item, segments=list(item.segments))
            for item in scenario.segment_lists
        }
        self.paths: Dict[str, PathState] = {
            item.path_id: replace(item) for item in scenario.path_states
        }
        self.teids: Dict[int, GtpTeid] = {
            teid.teid: replace(teid) for teid in scenario.teids
        }
        self.flows: Dict[Tuple[str, str], FlowEntry] = {
            (flow.node_id, flow.session_id): replace(flow)
            for flow in scenario.flow_entries
        }
        self.flushed_audit: List[Tuple[int, str, str]] = []

    # -- lookups -----------------------------------------------------------

    def path_for(self, session_id: str, purpose: str) -> Optional[PathState]:
        for path in self.paths.values():
            if path.session_id == session_id and path.purpose == purpose:
                return path
        return None

    def list_for(self, list_id: Optional[str]) -> Optional[SegmentList]:
        if not list_id:
            return None
        return self.lists.get(list_id)

    def flow_for(self, node_id: Optional[str], session_id: str) -> Optional[FlowEntry]:
        if not node_id:
            return None
        return self.flows.get((node_id, session_id))

    def teid_for(self, teid: Optional[int]) -> Optional[GtpTeid]:
        if teid is None:
            return None
        return self.teids.get(teid)

    def node_sid(self, node_id: str, role: Optional[str] = None) -> Optional[str]:
        for sid in self.sids.values():
            if sid.owner_node == node_id and (role is None or sid.role == role):
                return sid.value
        for sid in self.sids.values():
            if sid.owner_node == node_id:
                return sid.value
        return None

    def is_upf(self, node_id: Optional[str]) -> bool:
        return bool(node_id and node_id in self.upfs)

    def upf_status(self, node_id: Optional[str]) -> Optional[str]:
        upf = self.upfs.get(node_id or "")
        return upf.status if upf else None

    # -- event mutations ---------------------------------------------------

    def apply_sid_update(self, event: HandoverEvent) -> None:
        if not event.list_id:
            return
        if event.list_id in self.lists:
            target = self.lists[event.list_id]
            if event.segments is not None:
                target.segments = list(event.segments)
        elif event.segments is not None:
            self.lists[event.list_id] = SegmentList(
                list_id=event.list_id,
                segments=list(event.segments),
                used_by=event.node_id or "unknown",
                purpose="other",
                session_id=event.session_id,
                variant="installed",
                description=event.note,
            )

    def apply_teid_update(self, event: HandoverEvent) -> None:
        if event.new_ul_teid is not None:
            self.set_leg_teid(event.session_id, "n3-uplink", event.new_ul_teid)
            self.upsert_teid(
                event.new_ul_teid,
                event.session_id,
                event.target_upf or event.node_id or "unknown",
                "uplink",
                "active",
            )

    def set_leg_teid(self, session_id: str, purpose: str, teid: int) -> None:
        path = self.path_for(session_id, purpose)
        if path is not None:
            path.teid = teid

    def upsert_teid(
        self,
        teid: int,
        session_id: str,
        owner_node: str,
        direction: str,
        status: str,
    ) -> GtpTeid:
        from .model import Direction

        record = self.teids.get(teid)
        if record is None:
            record = GtpTeid(
                teid=teid,
                session_id=session_id,
                owner_node=owner_node,
                direction=Direction(direction),
                status=status,
            )
            self.teids[teid] = record
        else:
            record.owner_node = owner_node
            record.status = status
            record.session_id = session_id
        return record

    def set_teid_status(self, teid: Optional[int], status: str) -> None:
        record = self.teid_for(teid)
        if record is not None:
            record.status = status

    def upsert_flow(self, flow: FlowEntry) -> FlowEntry:
        key = (flow.node_id, flow.session_id)
        existing = self.flows.get(key)
        if existing is None:
            self.flows[key] = flow
        else:
            existing.incoming_teid = flow.incoming_teid
            existing.outgoing_teid = flow.outgoing_teid
            existing.list_id = flow.list_id
            existing.peer_node = flow.peer_node
            existing.state = flow.state
            existing.since_slice = flow.since_slice
            existing.purpose = flow.purpose
        return self.flows[key]

    def mark_flow_stale(self, node_id: str, session_id: str) -> Optional[FlowEntry]:
        flow = self.flow_for(node_id, session_id)
        if flow is not None and flow.state == "active":
            flow.state = "stale"
        return flow

    def flush_flow(self, session_id: str, node_id: Optional[str]) -> int:
        removed = 0
        if node_id is not None:
            key = (node_id, session_id)
            if key in self.flows:
                del self.flows[key]
                removed += 1
                self.flushed_audit.append((-1, node_id, session_id))
            return removed
        for key in list(self.flows.keys()):
            if key[1] == session_id:
                del self.flows[key]
                removed += 1
        return removed

    # -- forwarding resolution --------------------------------------------

    def inspect_leg(self, path: UserPlanePath, control_anchor: str, gnb_id: str) -> LegInspection:
        """Resolve SID/TEID/flow bindings for one computed leg."""
        insp = LegInspection(anchor_node=path.egress_node, anchor_sid=path.terminator_sid())
        segments = list(path.segments_traversal)
        terminator = segments[-1] if segments else None
        term_rec = self.sids.get(terminator) if terminator else None
        term_owner = term_rec.owner_node if term_rec else path.egress_node
        insp.anchor_node = term_owner
        insp.anchor_sid = terminator

        # SID registry / conflict checks (all legs with an SRH).
        if path.purpose not in ("n6-uplink",) and segments:
            unknown = [sid for sid in segments if sid not in self.sids]
            if unknown:
                insp.status = "drop"
                insp.drop_code = FindingCode.SID_UNKNOWN
                insp.drop_node = path.ingress_node
                insp.reasons.append("unknown_sid:%s" % unknown[0])
                return insp
            for sid_value in segments:
                owners = self.sid_owners.get(sid_value, [])
                if len(set(owners)) > 1:
                    insp.status = "drop"
                    insp.drop_code = FindingCode.SID_CONFLICT
                    insp.drop_node = sid_value
                    insp.reasons.append("conflicting_owners:%s" % ",".join(sorted(set(owners))))
                    return insp
            if len(set(segments)) != len(segments):
                # Duplicate segment is a validation error; forwarding is still
                # attempted but the leg is flagged stale/error by validator.
                insp.reasons.append("duplicate_segment_in_list")

            if self.upf_status(term_owner) == "offline":
                insp.status = "drop"
                insp.drop_code = FindingCode.ANCHOR_UNREACHABLE
                insp.drop_node = term_owner
                return insp

        if path.purpose == "n3-uplink":
            self._inspect_n3_uplink(path, term_owner, control_anchor, insp)
        elif path.purpose == "n6-downlink":
            self._inspect_n6_downlink(path, term_owner, control_anchor, insp)
        elif path.purpose == "n3-downlink":
            self._inspect_n3_downlink(path, term_owner, gnb_id, insp)
        else:
            insp.status = "ok"

        if insp.status != "drop" and insp.routed_old:
            insp.status = "stale"
        return insp

    def _teid_check(self, teid: Optional[int], expected_owner: str, term_node: str,
                    insp: LegInspection, mismatch_code: FindingCode) -> bool:
        """Return True when the TEID binding is valid."""
        if teid is None:
            insp.status = "drop"
            insp.drop_code = FindingCode.LIST_MISSING
            insp.drop_node = term_node
            insp.reasons.append("missing_teid")
            return False
        record = self.teid_for(teid)
        if record is None:
            insp.status = "drop"
            insp.drop_code = FindingCode.TEID_UNKNOWN
            insp.drop_node = term_node
            insp.reasons.append("teid_unknown=0x%08x" % teid)
            return False
        if record.status in ("released", "stale"):
            insp.status = "drop"
            insp.drop_code = FindingCode.TEID_RELEASED
            insp.drop_node = term_node
            insp.reasons.append("teid_%s=0x%08x" % (record.status, teid))
            return False
        if record.owner_node != expected_owner:
            insp.status = "drop"
            insp.drop_code = mismatch_code
            insp.drop_node = term_node
            insp.reasons.append(
                "teid_owner=%s expected=%s" % (record.owner_node, expected_owner)
            )
            return False
        return True

    def _inspect_n3_uplink(self, path: UserPlanePath, term_owner: str,
                           control_anchor: str, insp: LegInspection) -> None:
        if term_owner != control_anchor:
            insp.routed_old = True
            insp.reasons.append("terminator_%s_is_not_control_anchor_%s"
                                % (term_owner, control_anchor))
        if not self._teid_check(
            path.installed_teid, term_owner, term_owner, insp,
            FindingCode.TEID_OWNER_MISMATCH,
        ):
            return
        flow = self.flow_for(term_owner, path.session_id)
        if flow is None or flow.state in ("flushed", "prepared"):
            insp.status = "drop"
            insp.drop_code = FindingCode.FLOW_MISSING
            insp.drop_node = term_owner
            insp.reasons.append("no_active_flow_on_%s" % term_owner)
            return
        if flow.state == "stale":
            insp.routed_old = True
            insp.reasons.append("stale_flow_table_on_%s" % term_owner)

    def _inspect_n6_downlink(self, path: UserPlanePath, term_owner: str,
                             control_anchor: str, insp: LegInspection) -> None:
        if term_owner != control_anchor:
            insp.routed_old = True
            insp.reasons.append("return_terminator_%s_is_not_control_anchor_%s"
                                % (term_owner, control_anchor))
        flow = self.flow_for(term_owner, path.session_id)
        if flow is None or flow.state in ("flushed", "prepared"):
            insp.status = "drop"
            insp.drop_code = FindingCode.FLOW_MISSING
            insp.drop_node = term_owner
            insp.reasons.append("no_return_flow_on_%s" % term_owner)
            return
        if flow.state == "stale":
            insp.routed_old = True
            insp.reasons.append("stale_return_flow_on_%s" % term_owner)

    def _inspect_n3_downlink(self, path: UserPlanePath, term_owner: str,
                             gnb_id: str, insp: LegInspection) -> None:
        if term_owner != gnb_id:
            insp.status = "drop"
            insp.drop_code = FindingCode.TERMINATOR_MISMATCH
            insp.drop_node = term_owner
            insp.reasons.append("dl_list_terminator_%s_not_gnb_%s" % (term_owner, gnb_id))
            return
        if not self._teid_check(
            path.installed_teid, gnb_id, gnb_id, insp,
            FindingCode.TEID_BINDING_MISMATCH,
        ):
            return
        gnb_flow = self.flow_for(gnb_id, path.session_id)
        if gnb_flow is not None and gnb_flow.incoming_teid is not None:
            if gnb_flow.incoming_teid != path.installed_teid:
                insp.status = "drop"
                insp.drop_code = FindingCode.TEID_BINDING_MISMATCH
                insp.drop_node = gnb_id
                insp.reasons.append(
                    "gnb_accepts_teid=0x%08x_packet_teid=0x%08x"
                    % (gnb_flow.incoming_teid, path.installed_teid or 0)
                )
