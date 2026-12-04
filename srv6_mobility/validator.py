"""SID path validator.

Checks a computed timeslice path snapshot against the SID registry, the
control/desired session anchor, GTP-U TEID bindings and flow tables.  Every
problem is reported as a :class:`Finding` carrying the erroneous anchor
(node + SID/TEID).
"""
from __future__ import annotations

from collections import OrderedDict, defaultdict
from typing import Dict, List, Optional

from .dataplane import DataPlane
from .model import (
    ErrorAnchor,
    Finding,
    FindingCode,
    Severity,
    UserPlanePath,
)
from .state_machine import SessionState


_CRITICAL_CODES = {
    FindingCode.SID_UNKNOWN,
    FindingCode.SID_CONFLICT,
    FindingCode.STALE_ANCHOR,
    FindingCode.RETURN_PATH_STALE,
    FindingCode.TEID_OWNER_MISMATCH,
    FindingCode.FLOW_MISSING,
}


def severity_for(code: FindingCode) -> Severity:
    if code in _CRITICAL_CODES:
        return Severity.CRITICAL
    if code == FindingCode.SID_DUPLICATE_IN_LIST or code == FindingCode.PATH_DISABLED:
        return Severity.WARNING
    return Severity.ERROR


class SidPathValidator:
    def __init__(self, scenario) -> None:
        self.scenario = scenario

    def validate_session(
        self,
        timeslice: int,
        state: SessionState,
        paths: List[UserPlanePath],
        dp: DataPlane,
    ) -> List[Finding]:
        findings: List[Finding] = []
        for path in paths:
            findings.extend(self._validate_path(timeslice, state, path, dp))
        return findings

    def validate_global(self, timeslice: int, dp: DataPlane) -> List[Finding]:
        findings: List[Finding] = []

        # Registry-level SID conflicts (same SID value owned by two nodes).
        for sid_value, owners in dp.sid_owners.items():
            unique_owners = sorted(set(owners))
            if len(unique_owners) > 1:
                findings.append(
                    self._f(
                        FindingCode.SID_CONFLICT,
                        "SID %s 被多个节点同时注册: %s" % (sid_value, ", ".join(unique_owners)),
                        session_id="-",
                        timeslice=timeslice,
                        anchor_node=unique_owners[0],
                        anchor_sid=sid_value,
                        detail={"owners": unique_owners},
                    )
                )
        for sid in dp.sids.values():
            if sid.status == "conflict":
                findings.append(
                    self._f(
                        FindingCode.SID_CONFLICT,
                        "SID %s 在注册表中被标记为 conflict（属主 %s）"
                        % (sid.value, sid.owner_node),
                        session_id="-",
                        timeslice=timeslice,
                        anchor_node=sid.owner_node,
                        anchor_sid=sid.value,
                    )
                )

        # Lingering old flow tables (旧流表).
        for (node_id, session_id), flow in sorted(dp.flows.items()):
            if flow.state == "stale":
                findings.append(
                    self._f(
                        FindingCode.STALE_FLOW_TABLE,
                        "节点 %s 上仍存在会话 %s 的旧流表（state=stale, list=%s, "
                        "outgoing TEID=0x%08x），会话已迁移但未清除"
                        % (
                            node_id,
                            session_id,
                            flow.list_id,
                            flow.outgoing_teid or 0,
                        ),
                        session_id=session_id,
                        timeslice=timeslice,
                        path_id="flow:%s" % node_id,
                        list_id=flow.list_id,
                        anchor_node=node_id,
                        teid=flow.outgoing_teid,
                        detail={"flow_state": flow.state, "incoming_teid": flow.incoming_teid},
                    )
                )
        return findings

    # -- per-path rules ----------------------------------------------------

    def _validate_path(
        self,
        timeslice: int,
        state: SessionState,
        path: UserPlanePath,
        dp: DataPlane,
    ) -> List[Finding]:
        out: List[Finding] = []
        session_id = state.session_id
        segments = list(path.segments_traversal)
        terminator = segments[-1] if segments else path.terminator_sid()
        term_rec = dp.sids.get(terminator) if terminator else None
        term_owner = term_rec.owner_node if term_rec else path.egress_node

        installed_ps = dp.paths.get(path.path_id)
        if installed_ps is not None and not installed_ps.enabled:
            out.append(
                self._f(
                    FindingCode.PATH_DISABLED,
                    "路径 %s 在路径状态中被禁用" % path.path_id,
                    session_id,
                    timeslice,
                    path.path_id,
                    anchor_node=path.ingress_node,
                )
            )

        if path.purpose not in ("n6-uplink",) and segments:
            unknown = [sid for sid in segments if sid not in dp.sids]
            if unknown:
                out.append(
                    self._f(
                        FindingCode.SID_UNKNOWN,
                        "段列表 %s 包含未注册 SID: %s" % (path.segment_list_id, unknown[0]),
                        session_id,
                        timeslice,
                        path.path_id,
                        path.segment_list_id,
                        anchor_node=path.ingress_node,
                        anchor_sid=unknown[0],
                    )
                )
            for sid_value in segments:
                owners = sorted(set(dp.sid_owners.get(sid_value, [])))
                if len(owners) > 1:
                    out.append(
                        self._f(
                            FindingCode.SID_CONFLICT,
                            "段列表 %s 中 SID %s 存在属主冲突: %s"
                            % (path.segment_list_id, sid_value, ", ".join(owners)),
                            session_id,
                            timeslice,
                            path.path_id,
                            path.segment_list_id,
                            anchor_node=owners[0],
                            anchor_sid=sid_value,
                            detail={"owners": owners},
                        )
                    )
            if len(set(segments)) != len(segments):
                dup = next(s for s in segments if segments.count(s) > 1)
                out.append(
                    self._f(
                        FindingCode.SID_DUPLICATE_IN_LIST,
                        "段列表 %s 中 SID %s 重复出现" % (path.segment_list_id, dup),
                        session_id,
                        timeslice,
                        path.path_id,
                        path.segment_list_id,
                        anchor_sid=dup,
                    )
                )
            if dp.upf_status(term_owner) == "offline":
                out.append(
                    self._f(
                        FindingCode.ANCHOR_UNREACHABLE,
                        "终止锚点 %s（SID %s）状态为 offline" % (term_owner, terminator),
                        session_id,
                        timeslice,
                        path.path_id,
                        path.segment_list_id,
                        anchor_node=term_owner,
                        anchor_sid=terminator,
                    )
                )

        if path.purpose == "n3-uplink":
            self._check_anchor_consistency(
                out, timeslice, state, path, term_owner, terminator, dp,
                expected_anchor=state.control_anchor,
                code=FindingCode.STALE_ANCHOR,
                direction_desc="N3 上行段列表",
            )
            self._check_teid(
                out, timeslice, state, path, dp,
                expected_owner=term_owner,
                mismatch_code=FindingCode.TEID_OWNER_MISMATCH,
                term_node=term_owner,
            )
            flow = dp.flow_for(term_owner, session_id)
            if flow is None or flow.state in ("flushed", "prepared"):
                out.append(
                    self._f(
                        FindingCode.FLOW_MISSING,
                        "旧/当前终止 UPF %s 上没有会话 %s 的有效流表（state=%s）"
                        % (term_owner, session_id, None if flow is None else flow.state),
                        session_id,
                        timeslice,
                        path.path_id,
                        path.segment_list_id,
                        anchor_node=term_owner,
                        anchor_sid=terminator,
                    )
                )

        elif path.purpose == "n6-downlink":
            self._check_anchor_consistency(
                out, timeslice, state, path, term_owner, terminator, dp,
                expected_anchor=state.control_anchor,
                code=FindingCode.RETURN_PATH_STALE,
                direction_desc="回程 N6 段列表",
            )
            flow = dp.flow_for(term_owner, session_id)
            if flow is None or flow.state in ("flushed", "prepared"):
                out.append(
                    self._f(
                        FindingCode.FLOW_MISSING,
                        "回程终止 UPF %s 上没有会话 %s 的转发流表（state=%s）"
                        % (term_owner, session_id, None if flow is None else flow.state),
                        session_id,
                        timeslice,
                        path.path_id,
                        path.segment_list_id,
                        anchor_node=term_owner,
                        anchor_sid=terminator,
                    )
                )

        elif path.purpose == "n3-downlink":
            if terminator and term_owner != state.gnb_id:
                out.append(
                    self._f(
                        FindingCode.TERMINATOR_MISMATCH,
                        "N3 下行段列表终止于 %s（SID %s），但会话 gNB 为 %s"
                        % (term_owner, terminator, state.gnb_id),
                        session_id,
                        timeslice,
                        path.path_id,
                        path.segment_list_id,
                        anchor_node=term_owner,
                        anchor_sid=terminator,
                    )
                )
            self._check_teid(
                out, timeslice, state, path, dp,
                expected_owner=state.gnb_id,
                mismatch_code=FindingCode.TEID_BINDING_MISMATCH,
                term_node=state.gnb_id,
            )
            gnb_flow = dp.flow_for(state.gnb_id, session_id)
            if gnb_flow is not None and gnb_flow.incoming_teid is not None and path.installed_teid is not None:
                if gnb_flow.incoming_teid != path.installed_teid:
                    out.append(
                        self._f(
                            FindingCode.TEID_BINDING_MISMATCH,
                            "gNB %s 当前接受下行 TEID 0x%08x，而旧流表封装使用 0x%08x"
                            % (state.gnb_id, gnb_flow.incoming_teid, path.installed_teid),
                            session_id,
                            timeslice,
                            path.path_id,
                            path.segment_list_id,
                            anchor_node=state.gnb_id,
                            teid=path.installed_teid,
                            detail={"gnb_teid": gnb_flow.incoming_teid},
                        )
                    )
        return out

    def _check_anchor_consistency(
        self,
        out: List[Finding],
        timeslice: int,
        state: SessionState,
        path: UserPlanePath,
        term_owner: str,
        terminator: Optional[str],
        dp: DataPlane,
        expected_anchor: str,
        code: FindingCode,
        direction_desc: str,
    ) -> None:
        if not terminator or term_owner == expected_anchor:
            return
        expected_sid = dp.node_sid(expected_anchor, role="anchor")
        out.append(
            self._f(
                code,
                "%s %s 的末段 SID %s 仍指向旧锚点 %s；会话控制面当前锚点为 %s（期望 SID %s）"
                % (
                    direction_desc,
                    path.segment_list_id,
                    terminator,
                    term_owner,
                    expected_anchor,
                    expected_sid or "-",
                ),
                state.session_id,
                timeslice,
                path.path_id,
                path.segment_list_id,
                anchor_node=term_owner,
                anchor_sid=terminator,
                detail={
                    "expected_anchor": expected_anchor,
                    "expected_sid": expected_sid,
                    "purpose": path.purpose,
                    "replacement_list_id": state.desired_lists.get(path.purpose),
                },
            )
        )

    def _check_teid(
        self,
        out: List[Finding],
        timeslice: int,
        state: SessionState,
        path: UserPlanePath,
        dp: DataPlane,
        expected_owner: str,
        mismatch_code: FindingCode,
        term_node: str,
    ) -> None:
        teid = path.installed_teid
        if teid is None:
            return
        record = dp.teid_for(teid)
        if record is None:
            out.append(
                self._f(
                    FindingCode.TEID_UNKNOWN,
                    "路径 %s 携带的 GTP-U TEID 0x%08x 在注册表中不存在" % (path.path_id, teid),
                    state.session_id,
                    timeslice,
                    path.path_id,
                    path.segment_list_id,
                    anchor_node=term_node,
                    teid=teid,
                )
            )
            return
        if record.status in ("released", "stale"):
            out.append(
                self._f(
                    FindingCode.TEID_RELEASED,
                    "GTP-U TEID 0x%08x（属主 %s）状态为 %s，隧道绑定已失效"
                    % (teid, record.owner_node, record.status),
                    state.session_id,
                    timeslice,
                    path.path_id,
                    path.segment_list_id,
                    anchor_node=term_node,
                    teid=teid,
                )
            )
        if record.owner_node != expected_owner:
            out.append(
                self._f(
                    mismatch_code,
                    "GTP-U TEID 0x%08x 属于 %s，但路径终止于 %s，TEID 与 SID 锚点不一致"
                    % (teid, record.owner_node, term_node),
                    state.session_id,
                    timeslice,
                    path.path_id,
                    path.segment_list_id,
                    anchor_node=term_node,
                    anchor_sid=path.terminator_sid(),
                    teid=teid,
                    detail={"teid_owner": record.owner_node, "expected_owner": expected_owner},
                )
            )

    @staticmethod
    def _f(code, message, session_id, timeslice=None, path_id=None, list_id=None,
           anchor_node=None, anchor_sid=None, teid=None, detail=None) -> Finding:
        return Finding(
            code=code,
            severity=severity_for(code),
            message=message,
            session_id=session_id,
            timeslice=timeslice,
            path_id=path_id,
            list_id=list_id,
            anchor_node=anchor_node,
            anchor_sid=anchor_sid,
            teid=teid,
            detail=detail or {},
        )


def aggregate_error_anchors(findings: List[Finding]) -> List[ErrorAnchor]:
    """Group findings by erroneous anchor (node + SID/TEID)."""
    groups: "OrderedDict[str, ErrorAnchor]" = OrderedDict()
    for finding in findings:
        if finding.code in (FindingCode.OK,):
            continue
        node = finding.anchor_node or "unknown"
        sid = finding.anchor_sid
        key = "%s|%s|%s" % (node, sid or "-", finding.teid if finding.teid is not None else "-")
        if key not in groups:
            groups[key] = ErrorAnchor(
                node_id=node,
                sid=sid,
                first_slice=finding.timeslice if finding.timeslice is not None else 0,
                last_slice=finding.timeslice if finding.timeslice is not None else 0,
                occurrences=0,
                sample_message=finding.message,
            )
        anchor = groups[key]
        anchor.occurrences += 1
        if finding.timeslice is not None:
            anchor.first_slice = min(anchor.first_slice, finding.timeslice)
            anchor.last_slice = max(anchor.last_slice, finding.timeslice)
        if finding.code.value not in anchor.codes:
            anchor.codes.append(finding.code.value)
        if finding.path_id and finding.path_id not in anchor.path_ids:
            anchor.path_ids.append(finding.path_id)
    return sorted(groups.values(), key=lambda a: (-a.occurrences, a.node_id))


def merge_loss_reasons(target: Dict[str, int], source: Dict[str, int]) -> None:
    for code, count in source.items():
        target[code] = target.get(code, 0) + count
