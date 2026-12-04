"""Human-readable and JSON report rendering."""
from __future__ import annotations

import dataclasses
import json
from enum import Enum
from typing import Any, Dict, List

from .model import SimulationReport


SIMULATION_NOTICE = (
    "【模拟声明】本报告中的 SRv6 SID、段列表、GTP-U TEID、UPF/流表状态与流量计数"
    "全部为内存确定性模拟，不代表任何真实网络设备或隧道状态。"
)


def _hex_teid(value):
    return "0x%08x" % value if isinstance(value, int) else "-"


def render_slice_summary(report: SimulationReport) -> List[str]:
    lines = ["", "== 时间片路径与流量 =="]
    header = " t | phase        | UL 正确/旧锚/丢失 | DL 正确/旧锚/丢失 | 关键问题"
    lines.append(header)
    lines.append("-" * len(header))
    for result in report.slice_results:
        session_id = list(result.phases.keys())[0] if result.phases else "-"
        phase = result.phases.get(session_id, "-")
        ul = result.traffic.get("%s:uplink" % session_id)
        dl = result.traffic.get("%s:downlink" % session_id)
        if ul is None or dl is None:
            continue
        critical = [f.code.value for f in result.findings if f.severity.value == "critical"]
        codes: List[str] = []
        for code in critical:
            if code not in codes:
                codes.append(code)
        lines.append(
            " %2d | %-12s | %4d/%3d/%4d      | %4d/%3d/%4d      | %s"
            % (
                result.timeslice,
                phase[:12],
                ul.delivered_correct,
                ul.delivered_old_anchor,
                ul.lost,
                dl.delivered_correct,
                dl.delivered_old_anchor,
                dl.lost,
                ",".join(codes) if codes else "-",
            )
        )
    return lines


def render_paths(report: SimulationReport, timeslice: int) -> List[str]:
    result = next((r for r in report.slice_results if r.timeslice == timeslice), None)
    if result is None:
        return []
    lines = ["", "== t=%d 用户面路径与封装 ==" % timeslice]
    for session_id, paths in result.paths.items():
        lines.append("会话 %s:" % session_id)
        for path in paths:
            lines.append(
                "  [%s/%s] %s -> %s  list=%s teid=%s"
                % (
                    path.direction.value,
                    path.purpose,
                    path.ingress_node,
                    path.egress_node,
                    path.segment_list_id or "-",
                    _hex_teid(path.installed_teid) if path.installed_teid is not None else "-",
                )
            )
            lines.append("    段遍历: %s" % (" -> ".join(path.segments_traversal) if path.segments_traversal else "(无 SRv6 段)"))
            lines.append("    封装:   %s" % path.encapsulation.render())
    return lines


def render_error_anchors(report: SimulationReport) -> List[str]:
    lines = ["", "== 错误锚点（Error Anchors） =="]
    if not report.error_anchors:
        lines.append("  未发现错误锚点。")
        return lines
    lines.append("  %-12s %-26s %-10s %6s %s" % ("节点", "SID/TEID", "时间片", "次数", "问题码"))
    for anchor in report.error_anchors:
        sid = anchor.sid or "-"
        lines.append(
            "  %-12s %-26s t%02d-t%02d %6d %s"
            % (
                anchor.node_id,
                sid,
                anchor.first_slice,
                anchor.last_slice,
                anchor.occurrences,
                ",".join(anchor.codes),
            )
        )
        lines.append("      示例: %s" % anchor.sample_message)
    return lines


def render_findings(report: SimulationReport, only_final: bool = True) -> List[str]:
    lines = ["", "== 校验发现（%s） ==" % ("最后时间片" if only_final else "全部时间片")]
    findings = report.slice_results[-1].findings if only_final and report.slice_results else report.findings
    if not findings:
        lines.append("  无发现：所有 SID、锚点、TEID 与流表一致。")
        return lines
    order = {"critical": 0, "error": 1, "warning": 2, "info": 3}
    for finding in sorted(findings, key=lambda f: (order.get(f.severity.value, 9), f.code.value)):
        lines.append(
            "  [%s][%s] t=%s sess=%s anchor=%s"
            % (
                finding.severity.value.upper(),
                finding.code.value,
                finding.timeslice if finding.timeslice is not None else "-",
                finding.session_id,
                finding.anchor_label(),
            )
        )
        lines.append("      %s" % finding.message)
    return lines


def render_totals(report: SimulationReport) -> List[str]:
    lines = ["", "== 丢失流量汇总（全部时间片） =="]
    ul = _direction_totals(report, "uplink")
    dl = _direction_totals(report, "downlink")
    lines.append(
        "  上行: 提供 %d，正确送达 %d，经旧锚点送达 %d，丢失 %d，走旧路径包数 %d"
        % (
            ul["offered"], ul["correct"], ul["old"], ul["lost"], ul["stale"],
        )
    )
    lines.append(
        "  下行(回程): 提供 %d，正确送达 %d，经旧锚点送达 %d，丢失 %d，走旧路径包数 %d"
        % (
            dl["offered"], dl["correct"], dl["old"], dl["lost"], dl["stale"],
        )
    )
    lines.append("  丢失原因分布:")
    totals = report.totals
    if totals.loss_reasons:
        for reason, count in sorted(totals.loss_reasons.items(), key=lambda kv: -kv[1]):
            lines.append("    - %-28s %d 包" % (reason, count))
    else:
        lines.append("    - 无")
    return lines


def _direction_totals(report: SimulationReport, suffix: str) -> Dict[str, int]:
    agg = {
        "offered": 0,
        "correct": 0,
        "old": 0,
        "lost": 0,
        "stale": 0,
    }
    for result in report.slice_results:
        for key, dt in result.traffic.items():
            if key.endswith(":%s" % suffix):
                agg["offered"] += dt.offered
                agg["correct"] += dt.delivered_correct
                agg["old"] += dt.delivered_old_anchor
                agg["lost"] += dt.lost
                agg["stale"] += dt.stale_path_packets
    return agg


def _split_lost(report, direction: str) -> int:
    return _direction_totals(report, direction)["lost"]


def _split_correct(report, direction: str) -> int:
    return _direction_totals(report, direction)["correct"]


def _split_old(report, direction: str) -> int:
    return _direction_totals(report, direction)["old"]


def _split_stale(report, direction: str) -> int:
    return _direction_totals(report, direction)["stale"]


def render_recovery_plan(report: SimulationReport) -> List[str]:
    lines = ["", "== 恢复顺序（Recovery Order） =="]
    if not report.recovery_plan.actions:
        lines.append("  无需恢复动作。")
        return lines
    for action in report.recovery_plan.actions:
        flags = "事件" if action.mutating else "校验门"
        lines.append(
            "  %2d. [%s|%s] %s" % (action.order, action.action_type, flags, action.title)
        )
        lines.append("       依据: %s" % action.rationale)
        if action.list_id:
            lines.append("       list=%s -> %s" % (action.list_id, ",".join(action.segments or [])))
        if action.target_node:
            lines.append("       target=%s %s" % (action.target_node, action.target_sid or ""))
    return lines


def render_recovery_outcome(recovered: SimulationReport) -> List[str]:
    lines = ["", "== 注入恢复计划后的复算结果 =="]
    final = recovered.slice_results[-1]
    session_id = list(final.phases.keys())[0] if final.phases else "-"
    ul = final.traffic.get("%s:uplink" % session_id)
    dl = final.traffic.get("%s:downlink" % session_id)
    lines.append(
        "  最后时间片 t=%d 相位=%s；UL 正确=%d 丢失=%d；DL 正确=%d 丢失=%d；残留发现=%d"
        % (
            final.timeslice,
            final.phases.get(session_id, "-"),
            ul.delivered_correct if ul else -1,
            ul.lost if ul else -1,
            dl.delivered_correct if dl else -1,
            dl.lost if dl else -1,
            len(final.findings),
        )
    )
    lines.append(
        "  恢复过程累计丢失: UL %d / DL %d；最终错误锚点: %d 个"
        % (
            _split_lost(recovered, "uplink"),
            _split_lost(recovered, "downlink"),
            len(recovered.error_anchors),
        )
    )
    lines.append(
        "  注: 错误锚点按恢复复算的全部时间片聚合；最后时间片残留发现为 %d。"
        % len(final.findings)
    )
    return lines


def render_text_report(report: SimulationReport, detail_slice: Optional[int] = None) -> str:
    lines: List[str] = []
    lines.append("SRv6 移动用户面状态机与 SID 路径验证报告")
    lines.append("=" * 64)
    lines.append("场景: %s | 时间片数: %d | 模式: 纯模拟" % (report.scenario_name, report.slices))
    lines.append(SIMULATION_NOTICE)
    lines.extend(render_slice_summary(report))
    detail_t = report.slices - 2 if detail_slice is None else detail_slice
    if report.slice_results:
        detail_t = min(detail_t, report.slices - 1)
        lines.extend(render_paths(report, detail_t))
    lines.extend(render_error_anchors(report))
    lines.extend(render_totals(report))
    lines.extend(render_findings(report, only_final=True))
    lines.extend(render_recovery_plan(report))
    return "\n".join(lines)


def render_recovery_section(recovered: SimulationReport) -> str:
    return "\n".join(render_recovery_outcome(recovered))


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Enum):
        return obj.value
    if dataclasses.is_dataclass(obj):
        return dataclasses.asdict(obj)
    raise TypeError("not JSON serializable: %r" % type(obj))


def report_to_json(report: SimulationReport, indent: int = 2) -> str:
    return json.dumps(dataclasses.asdict(report), default=_json_default,
                      ensure_ascii=False, indent=indent, sort_keys=False)
