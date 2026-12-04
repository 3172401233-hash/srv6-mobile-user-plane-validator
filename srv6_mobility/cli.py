"""Command line interface: ``demo`` and ``validate <scenario.json>``."""
from __future__ import annotations

import argparse
import sys
from typing import List, Optional

from .engine import Simulation, run_with_recovery
from .model import load_scenario
from .report import render_recovery_section, render_text_report, report_to_json
from .scenarios import canonical_scenario


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m srv6_mobility",
        description="SRv6 移动用户面状态机与 SID 路径验证器（所有隧道状态均为模拟）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="运行内置 canonical 故障场景并输出报告")
    demo.add_argument("--no-recovery", action="store_true", help="不执行恢复计划复算")
    demo.add_argument("--recovery-start", type=int, default=8, help="恢复事件起始时间片")
    demo.add_argument("--json", action="store_true", help="输出 JSON 而非文本报告")

    validate = sub.add_parser("validate", help="加载 JSON 场景并仿真/校验")
    validate.add_argument("path", help="场景 JSON 文件路径")
    validate.add_argument("--strict", action="store_true", help="存在 critical 发现时返回退出码 2")
    validate.add_argument("--json", action="store_true", help="输出 JSON")
    validate.add_argument("--recovery-start", type=int, default=8)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "demo":
        scenario = canonical_scenario()
    else:
        scenario = load_scenario(args.path)

    report = Simulation(scenario).run()

    if args.json:
        sys.stdout.write(report_to_json(report))
        sys.stdout.write("\n")
        return 0

    sys.stdout.write(render_text_report(report))
    sys.stdout.write("\n")

    if args.command == "demo" and not args.no_recovery:
        recovered = run_with_recovery(scenario, report.recovery_plan, args.recovery_start)
        sys.stdout.write(render_recovery_section(recovered))
        sys.stdout.write("\n")

    if args.command == "validate" and args.strict and report.critical_findings():
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
