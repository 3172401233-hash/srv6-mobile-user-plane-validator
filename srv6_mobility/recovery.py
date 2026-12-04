"""Recovery order planner.

Turns the final-slice findings into an ordered, dependency-aware recovery
plan.  The ordering follows a make-before-break style sequence:

1. verify the target anchor (UPF/SID/flow) is ready;
2. repoint stale SRv6 segment lists at the current anchor;
3. repair TEID bindings that cannot be resolved by the list change;
4. flush lingering old flow tables / invalidate old bindings;
5. rebuild the session only when bindings are unrecoverable;
6. re-validate end to end.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from .dataplane import DataPlane
from .model import (
    Finding,
    FindingCode,
    RecoveryAction,
    RecoveryPlan,
    Scenario,
    SimulationReport,
)
from .state_machine import UserPlaneStateMachine


_LIST_STALE_CODES = {
    FindingCode.STALE_ANCHOR,
    FindingCode.RETURN_PATH_STALE,
}
_PURPOSE_ORDER = {"n3-uplink": 0, "n6-downlink": 1, "n3-downlink": 2, "other": 9}


class RecoveryPlanner:
    def plan(self, report: SimulationReport, scenario: Scenario,
             machine: UserPlaneStateMachine, dp: DataPlane) -> RecoveryPlan:
        findings = report.slice_results[-1].findings if report.slice_results else report.findings
        actions: List[RecoveryAction] = []
        seen_lists = set()
        seen_flows = set()
        rebuild_sessions = set()

        # Phase 0: verify target anchors for every affected session.
        affected_sessions = sorted({f.session_id for f in findings if f.session_id != "-"})
        for session_id in affected_sessions:
            state = machine.sessions.get(session_id)
            if state is None:
                continue
            anchor = state.control_anchor
            upf = dp.upfs.get(anchor)
            anchor_sid = dp.node_sid(anchor, role="anchor")
            flow = dp.flow_for(anchor, session_id)
            ready = (
                upf is not None
                and upf.status == "active"
                and anchor_sid in dp.sids
                and flow is not None
                and flow.state == "active"
            )
            actions.append(
                RecoveryAction(
                    order=0,
                    action_type="verify_anchor",
                    title="校验新锚点 %s（SID %s）与活动流表就绪" % (anchor, anchor_sid or "-"),
                    session_id=session_id,
                    rationale=(
                        "目标锚点 UPF/SID/流表均就绪，可切换流量"
                        if ready
                        else "目标锚点资源不完整，切换前必须先补齐 UPF/SID/流表"
                    ),
                    target_node=anchor,
                    target_sid=anchor_sid,
                    addresses=[f.key() for f in findings if f.session_id == session_id],
                    mutating=False,
                )
            )
            if not ready:
                rebuild_sessions.add(session_id)

        # Phase 1: repoint every stale segment list.
        list_findings = [f for f in findings if f.code in _LIST_STALE_CODES and f.list_id]
        list_findings.sort(
            key=lambda f: (_PURPOSE_ORDER.get(f.detail.get("purpose", "other"), 9), f.list_id or "")
        )
        for finding in list_findings:
            list_id = finding.list_id
            if list_id in seen_lists:
                continue
            seen_lists.add(list_id)
            state = machine.sessions.get(finding.session_id)
            purpose = finding.detail.get("purpose") or dp.lists[list_id].purpose
            replacement = self._replacement_segments(finding, state, dp)
            used_by = dp.lists[list_id].used_by if list_id in dp.lists else finding.anchor_node
            actions.append(
                RecoveryAction(
                    order=0,
                    action_type="update_segment_list",
                    title="更新段列表 %s，末段改指当前锚点 %s"
                           % (list_id, (state.control_anchor if state else finding.anchor_node)),
                    session_id=finding.session_id,
                    rationale=finding.message,
                    target_node=used_by,
                    target_sid=replacement[-1] if replacement else finding.anchor_sid,
                    list_id=list_id,
                    segments=replacement,
                    addresses=[finding.key()],
                )
            )

        # Phase 2: TEID / flow bindings.  Most TEID findings in a stale-list
        # incident are downstream consequences of the anchor drift and are
        # resolved by the list repoint + old-flow flush above; only genuine
        # target-side binding failures generate extra actions.
        for finding in findings:
            if finding.code == FindingCode.FLOW_MISSING:
                state = machine.sessions.get(finding.session_id)
                if state is not None and finding.anchor_node == state.control_anchor:
                    rebuild_sessions.add(finding.session_id)
                continue
        for finding in findings:
            if finding.code not in (
                FindingCode.TEID_UNKNOWN,
                FindingCode.TEID_RELEASED,
                FindingCode.TEID_BINDING_MISMATCH,
                FindingCode.TEID_OWNER_MISMATCH,
            ):
                continue
            state = machine.sessions.get(finding.session_id)
            teid = finding.teid
            record = dp.teid_for(teid) if teid is not None else None
            # Owner mismatch where the TEID already belongs to the control
            # anchor is resolved by repointing the stale segment list.
            if (
                finding.code == FindingCode.TEID_OWNER_MISMATCH
                and state is not None
                and record is not None
                and record.owner_node == state.control_anchor
            ):
                continue
            if (
                state is not None
                and finding.code == FindingCode.TEID_RELEASED
                and finding.anchor_node == state.gnb_id
            ):
                # Old gNB DL TEID referenced by a stale source UPF flow; the
                # return-list repoint plus old-flow flush fixes this.
                continue
            if (
                state is not None
                and finding.code == FindingCode.TEID_BINDING_MISMATCH
                and finding.anchor_node == state.gnb_id
            ):
                # gNB expects the new DL TEID but the stale old UPF flow
                # encapsulates the legacy one.
                continue
            if finding.code == FindingCode.TEID_UNKNOWN and state is not None:
                rebuild_sessions.add(finding.session_id)
                continue
            key = ("teid", finding.session_id, teid)
            if key in seen_flows:
                continue
            seen_flows.add(key)
            actions.append(
                RecoveryAction(
                    order=0,
                    action_type="update_teid",
                    title="修复 TEID 绑定 0x%08x（%s）" % (teid or 0, finding.anchor_label()),
                    session_id=finding.session_id,
                    rationale=finding.message,
                    target_node=finding.anchor_node,
                    teid=teid,
                    addresses=[finding.key()],
                )
            )

        # Phase 3: flush stale old flow tables.
        for finding in findings:
            if finding.code != FindingCode.STALE_FLOW_TABLE:
                continue
            node_id = finding.anchor_node
            key = (node_id, finding.session_id)
            if key in seen_flows:
                continue
            seen_flows.add(key)
            actions.append(
                RecoveryAction(
                    order=0,
                    action_type="flush_flow",
                    title="清除旧锚点 %s 上会话 %s 的残留流表" % (node_id, finding.session_id),
                    session_id=finding.session_id,
                    rationale=finding.message,
                    target_node=node_id,
                    addresses=[finding.key()],
                )
            )
        for (node_id, session_id), flow in dp.flows.items():
            if flow.state == "stale" and (node_id, session_id) not in seen_flows:
                seen_flows.add((node_id, session_id))
                actions.append(
                    RecoveryAction(
                        order=0,
                        action_type="flush_flow",
                        title="清除旧锚点 %s 上会话 %s 的残留流表" % (node_id, session_id),
                        session_id=session_id,
                        rationale="数据面仍存在 state=stale 的流表条目",
                        target_node=node_id,
                    )
                )

        # Phase 4: rebuild when the target side is not usable.
        for session_id in sorted(rebuild_sessions):
            actions.append(
                RecoveryAction(
                    order=0,
                    action_type="rebuild_session",
                    title="重建会话 %s 并重新分配 TEID/段列表" % session_id,
                    session_id=session_id,
                    rationale="目标锚点缺少活动流表或 SID 绑定，无法通过局部更新恢复",
                    target_node=machine.sessions[session_id].control_anchor,
                    addresses=[f.key() for f in findings if f.session_id == session_id],
                )
            )

        # Phase 5: final revalidation (non-mutating gate).
        actions.append(
            RecoveryAction(
                order=0,
                action_type="revalidate",
                title="重新运行 SID 路径验证器并核对流量",
                session_id="*",
                rationale="确认所有错误锚点消失、TEID 绑定一致、丢失流量归零",
                mutating=False,
                addresses=[f.key() for f in findings],
            )
        )

        # Assign stable ordering by phase rank then creation order.
        rank = {
            "verify_anchor": 0,
            "update_segment_list": 1,
            "update_teid": 2,
            "flush_flow": 3,
            "rebuild_session": 4,
            "revalidate": 9,
        }
        actions.sort(key=lambda a: (rank.get(a.action_type, 5), a.session_id))
        for index, action in enumerate(actions, start=1):
            action.order = index
        return RecoveryPlan(actions=actions)

    @staticmethod
    def _replacement_segments(finding: Finding, state, dp: DataPlane) -> Optional[List[str]]:
        list_id = finding.list_id
        current = dp.lists.get(list_id) if list_id else None
        purpose = finding.detail.get("purpose") or (current.purpose if current else "other")

        desired_list_id = None
        if state is not None:
            desired_list_id = state.desired_lists.get(purpose)
        if desired_list_id and desired_list_id in dp.lists:
            return list(dp.lists[desired_list_id].segments)

        # Fallback: keep the existing list and only replace the terminator
        # with the current control anchor's SID (or the gNB SID for DL).
        if current is None:
            return None
        segments = list(current.segments)
        if purpose == "n3-downlink" and state is not None:
            replacement_sid = dp.node_sid(state.gnb_id, role="gnb") or dp.node_sid(state.gnb_id)
        elif state is not None:
            replacement_sid = dp.node_sid(state.control_anchor, role="anchor") or dp.node_sid(state.control_anchor)
        else:
            replacement_sid = finding.detail.get("expected_sid") or finding.anchor_sid
        if not replacement_sid:
            return segments
        if segments:
            segments[-1] = replacement_sid
        else:
            segments = [replacement_sid]
        return segments
