"""The five vocabularies the platform ships: what a subject's own words call each canonical term.

The console labels things with one vocabulary at a time. The first is the platform's own, in
which every term is named as ``GLOSSARY.md`` names it; the other four are the alias packs of
the design's terminology table — 滨江科创园, 实验室工作台, 课题四 / 3GPP and 高速异构 — covering
the same forty terms.

Two rules hold for every vocabulary here, as they do for every ``TerminologyProfile`` the
store accepts:

* a term is kept under the key ``wsim.contracts.term_key`` gives it, which is how the console
  looks a term up;
* ``User`` is the person signed in to the platform. No other term has a label with ``用户`` in
  it, or with the word ``user`` standing on its own: a simulated terminal is a ``Terminal
  Node``, whatever a subject's document calls it.

Where the design's table leaves a cell empty, the subject has no word of its own for the term
and the vocabulary carries the platform's.

The four alias packs are the design's table as corrected, and they say the same words as the
console's own copies of them (``web/src/twin/terminology/builtinProfiles.ts``), at the same
versions. A word the table filed under a term whose thing it does not name is left out, as the
record's correction 3 found them: a blockage by a building and a propagation path are not a
``Logical Link``, the ratio of signal to interference and noise and a propagation loss are not
the received power, and the name of one term is not filed under another. So is every name
``GLOSSARY.md`` lists as one to avoid, in English (``gNB``, ``UE``) and in the Chinese readings of
its lists (the bare 资源块 and 吞吐量, a heatmap, 传播场, 负载). Where a subject's every word for a
term was left out, the vocabulary carries the platform's own name for it. The console labels
things with its copy the moment it opens, and with what the gateway stores under
``GET /api/v1/twin/terminology`` beside it; of two offered under one id it shows the one with the
greater version. Each corrected pack therefore carries a version of its own, and
``tests/test_twin_store/test_terminology.py`` holds the builder and the console's copies to each
other.
"""

from __future__ import annotations

from collections.abc import Sequence

from wsim.contracts import TerminologyProfile

#: The forty canonical terms, in the order of the design's terminology table. A vocabulary
#: keeps a label for each of them, under ``term_key(term)``.
CANONICAL_TERMS: tuple[str, ...] = (
    "Digital Twin",
    "Live Site",
    "Twin Venue",
    "scenario_canonical_digest",
    "Run",
    "TwinSceneBundle",
    "Job",
    "User",
    "Terminal Node",
    "Base Station",
    "Control Knob",
    "AntennaGainGrid",
    "Cell Handover",
    "Logical Link",
    "Venue Obstacle",
    "mob.waypoints.v1",
    "TrafficFlowSpec",
    "Effective Throughput",
    "Physical Resource Block",
    "queue_depth",
    "attempt_id",
    "rx_power_dbm",
    "Interference Coupling",
    "Fault",
    "Control Policy Plugin",
    "Collected Data Asset",
    "ExperimentSpec",
    "baseline_run_id",
    "ConfidenceLevel",
    "Simulation Engine",
    "Job Pipeline",
    "Realtime Ingest",
    "window_ms",
    "Observables",
    "base_seed",
    "Twin Snapshot",
    "Artifact Export",
    "Web Console",
    "Coverage Field",
    "JobStatus",
)

#: How one row of the design's table is read here: the canonical term, what the platform's own
#: vocabulary calls it, and then the aliases of the four subject packs, in the order of
#: 滨江科创园, 实验室工作台, 课题四 / 3GPP and 高速异构.
#: An empty tuple is a cell the table leaves empty. The four columns hold the table's cells as
#: corrected (the module's docstring says how): a word left out is not in them.
_Row = tuple[str, str, Sequence[str], Sequence[str], Sequence[str], Sequence[str]]

_ROWS: tuple[_Row, ...] = (
    (
        "Digital Twin",
        "Digital Twin (数字孪生)",
        ("无线网络数字孪生",),
        ("数字孪生实验室", "孪生引擎"),
        ("业务孪生",),
        ("高速异构网络数字孪生",),
    ),
    ("Live Site", "Live Site (现场)", (), ("现场", "现场 2 台", "恢复现场"), (), ("外场实测节点",)),
    (
        "Twin Venue",
        "Twin Venue (孪生场所)",
        ("园区场景", "三维场景"),
        ("实验场景", "实验室平面"),
        ("三维小园区",),
        ("高速异构仿真场域",),
    ),
    (
        "scenario_canonical_digest",
        "scenario_canonical_digest",
        ("场景版本",),
        ("场景版本", "输入指纹"),
        ("场景版本",),
        ("拓扑配置版本",),
    ),
    (
        "Run",
        "Run (运行)",
        ("仿真", "仿真运行中", "仿真时间"),
        ("任务回放", "仿真时间"),
        ("本轮", "仿真时间"),
        ("仿真推演", "虚拟时钟"),
    ),
    (
        "TwinSceneBundle",
        "TwinSceneBundle (孪生配置包)",
        ("可操作实验",),
        ("实验方案", "实验场景库", "实验时间轴"),
        ("对比实验",),
        ("扫参试验", "想定方案"),
    ),
    (
        "Job",
        "Job (作业)",
        ("运行状态",),
        ("运行路线", "运行记录"),
        ("本轮",),
        ("作业任务", "执行记录"),
    ),
    ("User", "User (用户)", ("登录操作员",), ("登录操作员",), ("登录操作员",), ("平台用户",)),
    (
        "Terminal Node",
        "Terminal Node (终端节点)",
        ("终端（步行/车载/摄像头）",),
        ("机器狗", "AGV", "探针"),
        ("虚拟终端", "行人 A", "终端 B"),
        ("异构终端", "高速终端"),
    ),
    (
        "Base Station",
        "Base Station (基站)",
        ("楼顶基站", "服务站", "站点"),
        ("发射分支", "RRU", "基站"),
        ("基站",),
        ("接入基站", "双接口中继"),
    ),
    (
        "Control Knob",
        "Control Knob (控制旋钮)",
        ("基站参数",),
        ("工参",),
        ("基站工参",),
        ("射频工参",),
    ),
    (
        "AntennaGainGrid",
        "AntennaGainGrid",
        ("全向", "定向天线"),
        ("天线模式", "全向", "定向面板"),
        ("天线方向图",),
        ("定向波束", "相控阵天线"),
    ),
    (
        "Cell Handover",
        "Cell Handover (小区切换)",
        ("移动切换", "接入变化"),
        ("分支选择", "切换优化"),
        ("接入切换",),
        ("Event A3 切换",),
    ),
    (
        "Logical Link",
        "Logical Link (逻辑链路)",
        ("接入连线",),
        ("逻辑链路",),
        ("逻辑链路",),
        ("逻辑链路",),
    ),
    (
        "Venue Obstacle",
        "Venue Obstacle",
        ("楼宇", "道路", "河流", "树木"),
        ("遮挡物", "障碍", "隔断", "设备"),
        ("中心楼", "园区建筑"),
        ("地形与遮挡体",),
    ),
    (
        "mob.waypoints.v1",
        "mob.waypoints.v1",
        ("闭环轨迹", "路线"),
        ("航点", "步行轨迹", "运行路线", "驻留"),
        ("行人步行路线",),
        ("高速航线", "车载轨迹"),
    ),
    (
        "TrafficFlowSpec",
        "TrafficFlowSpec (业务流)",
        ("业务（视频/监控/普通）",),
        ("多路视频回传", "并发业务"),
        ("业务到达速率", "上行", "下行"),
        ("异构业务流",),
    ),
    (
        "Effective Throughput",
        "Effective Throughput (有效吞吐量)",
        ("有效吞吐量", "有效速率"),
        ("有效吞吐量",),
        ("上行速率", "上行总吞吐量"),
        ("端到端有效吞吐量",),
    ),
    (
        "Physical Resource Block",
        "Physical Resource Block (物理资源块)",
        ("物理资源块",),
        ("资源池", "资源竞争"),
        ("PRB", "等效 PRB"),
        ("NR PRB 资源块",),
    ),
    (
        "queue_depth",
        "queue_depth",
        ("排队包数",),
        ("待发队列", "排队数据"),
        ("上行排队",),
        ("缓冲区排队深度",),
    ),
    (
        "attempt_id",
        "attempt_id",
        ("重传",),
        ("协议重传",),
        ("HARQ 传输",),
        ("HARQ 重传",),
    ),
    (
        "rx_power_dbm",
        "rx_power_dbm",
        ("RSRP",),
        ("参考信号估值", "接收功率"),
        ("RSRP",),
        ("RSRP",),
    ),
    (
        "Interference Coupling",
        "Interference Coupling (干扰耦合)",
        ("同频干扰",),
        ("邻区干扰", "注入邻区干扰"),
        ("固定干扰", "干扰增量"),
        ("协同干扰", "宽带/脉冲干扰"),
    ),
    (
        "Fault",
        "Fault",
        ("关闭基站", "开启基站"),
        ("基站开关", "全开", "全关"),
        ("基站故障与恢复",),
        ("节点毁伤", "链路中断"),
    ),
    (
        "Control Policy Plugin",
        "Control Policy Plugin (控制策略插件)",
        ("调度/切换策略",),
        ("调控方案", "调控策略", "策略分支"),
        ("上行调度策略（等权轮询/行人 A 优先）",),
        ("智能调控策略", "MARL 策略"),
    ),
    (
        "Collected Data Asset",
        "Collected Data Asset (真实采集数据资产)",
        (),
        ("实测", "历史测量"),
        (),
        ("外场实测校准数据",),
    ),
    (
        "ExperimentSpec",
        "ExperimentSpec",
        ("推演",),
        ("模型预测", "验证与推演"),
        ("反事实对比",),
        ("反事实推演",),
    ),
    (
        "baseline_run_id",
        "baseline_run_id",
        ("对照",),
        ("设为对照", "参考场", "基准"),
        ("基准策略",),
        ("基线运行",),
    ),
    (
        "ConfidenceLevel",
        "ConfidenceLevel (置信级别)",
        ("本地交互估算", "精确引擎"),
        ("演示模型", "模型预测", "Sionna RT 预计算", "项目归档"),
        ("机制模型", "精确仿真"),
        ("模型假定", "混合校准", "实测回放"),
    ),
    (
        "Simulation Engine",
        "Simulation Engine (仿真底座)",
        ("孪生引擎",),
        ("算法引擎", "ns-3 归档"),
        ("仿真引擎",),
        ("Python 引擎", "5G-LENA 引擎"),
    ),
    (
        "Job Pipeline",
        "Job Pipeline",
        (),
        ("微服务", "调用链", "追踪编号", "服务编排", "扩容"),
        (),
        ("作业调度与计算链路",),
    ),
    (
        "Realtime Ingest",
        "Realtime Ingest (实时数据接入)",
        (),
        ("数据接入", "采集器", "entity_id", "绑定实时位置"),
        (),
        ("实时遥测流", "绑定映射"),
    ),
    (
        "window_ms",
        "window_ms",
        ("统计周期",),
        ("统计窗", "驻留采样", "采样点", "采样比例"),
        ("100 ms 窗口", "逐时隙"),
        ("统计窗口", "采样粒度"),
    ),
    (
        "Observables",
        "Observables",
        ("指标", "性能曲线"),
        ("指标", "读数", "迷你曲线"),
        ("监测指标",),
        ("遥测与性能指标",),
    ),
    ("base_seed", "base_seed", ("固定种子",), ("随机种子",), ("种子",), ("确定性随机种子",)),
    (
        "Twin Snapshot",
        "Twin Snapshot (孪生快照)",
        (),
        ("快照",),
        ("运行记录",),
        ("状态快照", "想定库"),
    ),
    (
        "Artifact Export",
        "Artifact Export",
        ("导出数据",),
        ("导出本次预测 CSV", "导出对照", "导出 250 窗"),
        ("导出当前状态",),
        ("轨迹与指标导出",),
    ),
    (
        "Web Console",
        "Web Console (网页控制台)",
        ("全网概览",),
        ("场景工作台", "演示区", "离线工作台"),
        ("监测面板",),
        ("仿真工作台",),
    ),
    (
        "Coverage Field",
        "Coverage Field (覆盖场)",
        ("信号覆盖",),
        ("覆盖场", "内场覆盖"),
        ("信号分布",),
        ("空间覆盖场",),
    ),
    (
        "JobStatus",
        "JobStatus",
        ("在线基站", "运行中", "已关闭"),
        ("待运行", "已暂停", "已完成", "正在计算"),
        ("本轮已结束",),
        ("在线", "失联", "运行中", "已暂停"),
    ),
)

_PACKS: tuple[tuple[str, str, str, int], ...] = (
    # profile_id, name, description, and the column of ``_ROWS`` the pack reads.
    ("canonical", "平台规范", "The platform's own words, as the glossary names each term.", 1),
    (
        "campus-binjiang",
        "滨江科创园",
        "The words the Binjiang science park's operators use.",
        2,
    ),
    (
        "lab-workbench",
        "实验室工作台",
        "The words the laboratory's researchers use at the workbench.",
        3,
    ),
    ("subject-4-3gpp", "课题四 / 3GPP", "The words of research subject four, in 3GPP's terms.", 4),
    (
        "high-speed-hetero",
        "高速异构",
        "The words the high-speed heterogeneous network team uses.",
        5,
    ),
)


def build_builtin_terminology_profiles() -> tuple[TerminologyProfile, ...]:
    """The five vocabularies the platform ships, the platform's own first."""
    return tuple(_profile(pack) for pack in _PACKS)


def _profile(pack: tuple[str, str, str, int]) -> TerminologyProfile:
    profile_id, name, description, column = pack
    aliases: dict[str, tuple[str, ...]] = {}
    for term, platform_name, *subject_packs in _ROWS:
        if column == 1:
            aliases[term] = (platform_name,)
        else:
            aliases[term] = tuple(subject_packs[column - 2]) or (platform_name,)
    return TerminologyProfile(
        profile_id=profile_id,
        # The platform's own words were never corrected; each alias pack was, after a gateway had
        # seeded the words first read from the design's table, and is stored under a version of its
        # own beside the earlier one.
        version="1.0.0" if column == 1 else "1.1.0",
        name=name,
        description=description,
        aliases=aliases,
    )
