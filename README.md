# SRv6 移动用户面状态机与 SID 路径验证器

面向“移动用户面在 SRv6 隧道中切换 UPF 后，SID 段列表仍指向旧锚点”的故障场景：
输入 UE 会话、GTP-U TEID、UPF、SRv6 SID、段列表、路径状态与切换事件，按时间片计算
用户面路径与封装，校验 SID/锚点/TEID/流表一致性，输出**错误锚点**、**丢失流量**与
**恢复顺序**，并附带覆盖 UPF 切换、会话重建、SID 变化的 `unittest` 测试。

> **⚠️ 模拟声明：本仓库中的所有 SRv6 SID、段列表、SRH 编码、GTP-U TEID、UPF 状态、
> 流表条目、路径与流量计数均为 Python 内存中的确定性模拟，不连接、不配置、不探测任何
> 真实网络设备或隧道。** 工具用于教学、算法验证与测试，不能直接用于现网控制。

## 故障模型

内置场景 `examples/canonical_handover.json` 完整复现题述问题（12 个时间片，每片每方向
提供 100 包）：

- `t=0..1` 会话 `sess-42`（UE `ue-0001`，gNB `gnb-01`）锚定旧 UPF `upf-old`
  （SID `2001:db8:100::1`），N3 上行段列表 `list-n3-ul-old` 末段指向旧锚点，
  TEID `0x10000001` 与旧流表一致，双向流量全部正确送达。
- `t=2` `handover_prepare`：在新 UPF `upf-new`（SID `2001:db8:200::1`）上预安装
  prepared 流表，分配新 TEID `0x20000001`（上行）/`0x30000002`（gNB 下行）与目标段列表。
- `t=4` `handover_commit`：控制面状态机迁移到 `upf-new`；N2/GTP-U TEID 信令完成
  （gNB 上行改用新 TEID、gNB 仅接受新下行 TEID），但**SRv6 段列表没有更新**，
  旧 UPF 流表也**没有清除**：
  - 上行：gNB 仍用旧段列表把 SRv6 包送到 `upf-old`，但 GTP-U TEID 已是新 UPF 的
    `0x20000001` → 旧锚点 TEID 属主不匹配，GTP-U 解复用失败，`teid_owner_mismatch` 丢包。
  - 回程（下行）：DN 的 `list-n6-dl-old` 仍把回程流量引导到 `upf-old`；旧流表
    （state=`stale`）仍用旧 gNB TEID `0x30000001` 经 `list-n3-dl-old` 封装到 gNB，
    而 gNB 已切换到 `0x30000002` 并释放旧 TEID → `teid_released` 丢包。

基线结果：`t=4..11` 每片双向各丢 100 包，累计丢失 **1600 包**
（`teid_owner_mismatch` 800 + `teid_released` 800），回程有 **800 包**沿旧路径转发；
聚合错误锚点为 `upf-old / 2001:db8:100::1`（`stale_anchor` + `return_path_stale`）等。

## 快速开始

仅依赖 Python 标准库，目标兼容 **Python 3.8.2**（开发验证环境为 Python 3.8.20 与 3.14）。

```bash
# 运行全部测试（裸命令即可自动发现 tests/ 包下的 41 个用例）
python -m unittest

# 或显式发现
python -m unittest discover -s tests -v

# 运行内置故障场景，输出逐时间片路径/封装、错误锚点、丢失流量、恢复顺序，
# 并注入恢复计划复算恢复效果
python -m srv6_mobility demo
python run_demo.py

# 只看基线报告
python -m srv6_mobility demo --no-recovery

# 校验任意 JSON 场景；--strict 在存在 critical 发现时返回退出码 2；--json 输出结构化报告
python -m srv6_mobility validate examples/canonical_handover.json
python -m srv6_mobility validate examples/canonical_handover.json --strict
python -m srv6_mobility validate examples/canonical_handover.json --json
```

## 代码库结构

```
srv6_mobility/
  model.py          # 输入/输出数据结构、枚举、Scenario JSON 解析
  state_machine.py  # 移动用户面状态机（相位 + 合法迁移 + 审计记录）
  dataplane.py      # 可变数据面：SID/TEID/段列表/流表 + 转发绑定解析（唯一判定点）
  path_builder.py   # 按时间片构建四条腿的实际路径与封装栈（含 SRH 线序）
  validator.py      # SID 路径验证器：SID 冲突/未知、锚点漂移、TEID/流表一致性、错误锚点聚合
  traffic.py        # 链式流量核算：正确送达 / 旧锚点绕行 / 丢失及原因
  recovery.py       # 恢复顺序规划器（依赖分阶段排序）
  engine.py         # 仿真引擎：时间片循环、事件应用、报告组装、恢复复算
  report.py         # 中文文本报告与 JSON 序列化
  cli.py            # `demo` / `validate` 命令行
  scenarios.py     # canonical 场景加载与 sid-change/rebuild/conflict 测试场景工厂
examples/
  canonical_handover.json  # 题述故障的完整输入样例
tests/              # 41 个 unittest 用例（含 CLI 子进程冒烟）
run_demo.py        # 便捷入口
requirements.txt   # 无第三方依赖
```

## 输入模型

`Scenario`（见 `srv6_mobility/model.py`，JSON 键名与字段一致，TEID 支持 `0x..` 字符串）：

- `upfs`：UPF 节点（`upf_id`、`name`、`anchor_sid`、`locator`、`status=active|draining|offline`）。
- `sids`：SRv6 SID 注册表（`value` 为 IPv6 形式 SID、`owner_node`、`function=End|End.X|End.DT4|End.M`、
  `role=anchor|gnb|dn|transit`）。同一 SID 被多个属主注册即构成 `sid_conflict`。
- `sessions`：UE 会话（`session_id`、`ue_id`、`gnb_id`、`initial_upf`、初始 `ul_teid/dl_teid`、`ue_ip`）。
- `teids`：GTP-U TEID 绑定（`teid`、`session_id`、`owner_node`、`direction=uplink|downlink`、
  `status=active|allocated|stale|released`）。
- `segment_lists`：有序段列表。`segments` 按**报文遍历顺序**存储（首段在前、末段为终止锚点）；
  渲染 SRH 时按 RFC 风格反转编码（`Segment List[0]` 为末段），并给出 `LastEntry`。
- `path_states`：每条隧道腿安装的实际配置（`path_id`、`purpose=n3-uplink|n6-downlink`、
  `ingress_node/egress_node`、`list_id`、`teid`、`enabled`）。
- `flow_entries`：UPF/gNB 流表条目（`node_id`、`session_id`、`incoming_teid/outgoing_teid`、
  `list_id`、`state=active|prepared|stale|flushed`）。
- `events`：时间片事件（`at` 为时间片序号，事件在该片路径计算前应用；同片按 `order` 排序）：
  `session_create`、`handover_prepare`、`handover_commit`、`session_rebuild`、`sid_update`、
  `teid_update`、`flow_table_flush`、`path_repair`、`session_release`。
- `traffic`：每片每方向提供包数（默认各 100）。

## 输出模型

每个时间片产出一个 `SliceResult`：

- `phases`：各会话状态机相位；`transitions`：本片状态迁移审计。
- `paths[session]`：四条 `UserPlanePath` 腿——`n3-uplink`（gNB→锚点 UPF）、
  `n6-uplink`（锚点→DN）、`n6-downlink`（DN/边缘→回程锚点）、
  `n3-downlink`（由回程锚点上的流表动态选出的 UPF→gNB 腿）。每条路径含有序 `hops` 与
  `Encapsulation.layers`（如
  `Ethernet > IPv6 > SRH[...] > UDP(2152) > GTP-U[TEID=0x20000001] > IPv4 > Payload`）。
- `findings`：`Finding` 列表，携带 `code/severity/message` 以及错误锚点
  `anchor_node/anchor_sid/teid/list_id/path_id`。
- `traffic[session:direction]`：`DirectionTraffic`（提供、正确送达、经旧锚点送达、丢失、
  走旧路径包数、分原因丢失计数与每腿 `LegTraffic`）。

整个仿真汇总为 `SimulationReport`：`findings`（全时间片）、`error_anchors`
（按锚点聚合首末片/次数/问题码）、`totals`、`recovery_plan`。

## 状态机

相位：`absent → established → preparing → migrated → recovered → released`，
另含 `switching`、`rebuilding` 过渡相位。关键规则：

- `handover_prepare` 仅允许 `established/migrated/recovered → preparing`，记录目标 UPF、
  新 TEID 与 `target_lists`，并在目标 UPF 安装 `prepared` 流表（不承载流量）。
- `handover_commit` 允许 `preparing`（或直接 `established`）→ `migrated`：更新控制锚点与
  期望 TEID/列表，激活目标流表，把源 UPF 流表标记为 `stale`（**不删除**，以模拟旧流表残留），
  并按数据面实际旧绑定退役旧 TEID。
- `session_rebuild` 同一事件内记录 `→ rebuilding → recovered` 两条迁移，`rebuild_count` 递增，
  可携带全新 TEID 与段列表。
- `sid_update/teid_update/flow_table_flush/path_repair` 只改数据面/不改变生命周期相位，
  从而让“控制面已迁移、数据面未跟进”的漂移可被验证器检出。
- 非法迁移（如 `released` 后 `commit`）抛 `InvalidTransition`。

## 校验规则（FindingCode）

| 代码 | 严重度 | 含义 |
| --- | --- | --- |
| `sid_unknown` | critical | 段列表含注册表中不存在的 SID |
| `sid_conflict` | critical | 同一 SID 被多个节点注册/标记 conflict |
| `sid_duplicate_in_list` | warning | 同一段列表内 SID 重复 |
| `stale_anchor` | critical | N3 上行末段 SID 属主 ≠ 状态机当前控制锚点（错误锚点） |
| `return_path_stale` | critical | 回程 N6 段列表仍指向旧锚点 |
| `anchor_unreachable` | error | 终止 UPF 状态 offline |
| `terminator_mismatch` | error | N3 下行末段不是会话 gNB 的 SID |
| `teid_owner_mismatch` | critical | 报文 TEID 属主与隧道终止节点不一致 |
| `teid_unknown` / `teid_released` | error | TEID 无绑定 / 已释放或 stale |
| `teid_binding_mismatch` | error | 对端当前接纳的 TEID 与封装使用值不一致 |
| `flow_missing` | critical | 终止节点无有效流表 |
| `stale_flow_table` | error | 旧 UPF/gNB 上残留 `state=stale` 流表 |
| `path_disabled` | warning | 路径状态被禁用 |

## 丢失流量模型

流量按方向沿腿链传播（上行 `n3-uplink → n6-uplink`，下行 `n6-downlink → n3-downlink`）：
每腿由 `DataPlane.inspect_leg` 按“SID 注册表 → 终止锚点状态 → TEID 绑定/属主/状态 →
流表状态”顺序判定；命中不可恢复问题即丢弃该批 cohort 并记录原因；若腿转发但终止锚点与
控制锚点不一致，则标记为“经旧锚点/旧路径”，继续向后传播（后续腿仍可能丢包）。
计数为确定性整数包数，便于测试精确断言。

## 恢复顺序

`RecoveryPlanner` 依据末时间片发现生成带依赖阶段的有序计划：

1. `verify_anchor`（校验门，不产生事件）：确认当前锚点 UPF active、锚点 SID 已注册、
   目标流表 active；不就绪则转入重建。
2. `update_segment_list`：对每个 `stale_anchor/return_path_stale` 列表，优先用状态机
   `desired_lists` 中的目标列表段，否则把末段替换为当前锚点（或 gNB）SID；
   顺序为 N3 上行列表先、回程 N6 列表后。
3. `update_teid`：仅处理无法被列表切换/清旧流表消解的 TEID 问题（漂移衍生的 TEID 报错
   自动归并到列表/流表动作）。
4. `flush_flow`：清除旧锚点上的 `stale` 流表。
5. `rebuild_session`：目标侧缺流表/TEID 不可恢复时重建会话。
6. `revalidate`（校验门）：重跑验证器确认归零。

`RecoveryPlan.ordered_events(start_slice)` 把可执行动作映射为连续时间片事件，
`run_with_recovery(scenario, plan, start_slice)` 深拷贝场景并注入事件后复算。
canonical 场景以 `start_slice=8` 复算时：`t=8` 上行恢复、`t=9` 回程恢复、`t=10` 清旧流表，
末片 `t=11` 双向各 100 包全部正确、发现为 0；恢复过程累计丢失 UL 400 / DL 500
（即故障窗口 `t=4..7` 双向 + `t=8` 回程）。

## 编程使用

```python
from srv6_mobility import Simulation, run_with_recovery
from srv6_mobility.scenarios import canonical_scenario

scenario = canonical_scenario()                 # 或 srv6_mobility.load_scenario("x.json")
report = Simulation(scenario).run()

print(report.totals.lost)                        # 1600
for anchor in report.error_anchors:              # 错误锚点
    print(anchor.node_id, anchor.sid, anchor.codes)
for action in report.recovery_plan.actions:      # 恢复顺序
    print(action.order, action.action_type, action.title)

recovered = run_with_recovery(scenario, report.recovery_plan, start_slice=8)
print(recovered.slice_results[-1].findings)      # []
```

## 测试覆盖

`python -m unittest` 共 41 个用例（在 Python 3.8.20 与 3.14 下均全部通过）：

- `tests/test_state_machine.py`：初始相位、prepare→commit 切换序列、直接 commit、
  非法迁移、release 后切换被拒、重建双迁移、非生命周期事件保相位。
- `tests/test_handover.py`：**UPF 切换**——切换前全通、相位演进、切换后双向丢包与精确
  丢失/原因计数、旧段列表/旧回程列表/旧流表状态、错误锚点聚合、恢复计划顺序与事件映射、
  恢复复算归零与分方向累计丢失、JSON 输入加载、CLI 子进程冒烟。
- `tests/test_session_rebuild.py`：**会话重建**——重建计数/相位/新 TEID、故障仅限
  `t=4`、重建片起双向全通且无发现、旧流表清除、新 TEID active、锚点仅聚合在故障片。
- `tests/test_sid_change.py`：**SID 变化**——`sid_update` 后计算路径终止 SID 切换、
  SRH 线序编码、仅改 SID 未同步控制/TEID 时的漂移告警、单点 SID 修复只恢复上行而回程仍故障。
- `tests/test_validator.py`：未知 SID、重复段、双属主 SID 冲突与丢包原因、
  TEID/SID 属主不一致、错误锚点聚合、干净场景零发现。
- `tests/test_cli.py`：`demo` 文本/恢复段、`validate` 正常/`--strict` 退出码 2/`--json` 输出。

## 兼容性说明

- 仅使用标准库（`dataclasses`、`enum`、`json`、`argparse`、`unittest`、`subprocess`、`pathlib`）。
- 类型注解配合 `from __future__ import annotations` 与 `typing` 旧风格容器，
  未使用 3.9+ 语法（如 `X | Y`、`list[int]` 运行时泛型、`match`、`str.removeprefix`），
  可在 Python 3.8.2 运行。
