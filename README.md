# 🚗 智能车辆健康监控与故障预警平台

> **Vehicle Health Monitor** — 基于CAN总线实时数据采集、边缘端轻量AI异常检测与UDS诊断集成的车辆状态监控系统

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/Tests-604%20passing-brightgreen)]()
[![Status](https://img.shields.io/badge/Status-v1.1%20done-blue)]()

## 📋 项目概述

本项目面向**新能源汽车健康监测**场景，构建从CAN总线数据采集到云端可视化分析的完整技术链路：

```
┌─────────────┐    CAN Bus     ┌──────────────┐    MQTT     ┌─────────────┐
│  ECU/BMS    │ ◄────────────► │  Edge Node   │ ──────────► │ Cloud Server│
│  (实车/仿真) │   J1939/OBD-II │  DBC解析+AI  │             │ TSDB+API    │
└─────────────┘                └──────────────┘             └──────┬──────┘
                                                                   │
                                                            ┌──────▼──────┐
                                                            │  Dashboard  │
                                                            │  Grafana/Web│
                                                            └─────────────┘
```

### 核心能力
- **CAN数据解析**: 手写DBC解析引擎，Intel(小端@1)/Motorola(大端@0)双字节序位提取、29位扩展帧、信号物理值转换；附一份 29 位扩展帧的 BMS 通信矩阵样例
- **时序数据管道**: InProcessBroker消息队列 + SQLite WAL存储，零外部依赖的数据采集链路
- **AI异常检测**: GB/T 38661规则引擎 + 滑动窗口特征工程 + Isolation Forest融合评分
- **报警生命周期**: 去抖确认→严重级升级→恢复闭环→冷却抑制的五状态状态机，把逐帧告警驯成「一条有始有终的记录」（active/cleared），看板置顶高亮未恢复报警
- **热失控前兆预警**: GB 38031 四条热失控规则——温升速率 dT/dt、电压骤降 PlungeRule（带方向）、绝缘劣化 TrendRule（滑窗最小二乘斜率+R²门控）、「温升快+压差大」CompositeRule 复合判定（触发即 critical，深拷贝子规则杜绝状态串扰），`enable_thermal_protection()` 一行接入管道
- **SOH健康度评估**: 最小二乘在线拟合内阻（压降/电流）+ 五子项加权（容量保持率/内阻增长率/温度敏感度/一致性/循环次数，缺失项重归一化）+ EMA平滑 + 分级退化告警，`enable_soh_estimation()` 一行接入管道，容量保持率直接反哺 SOC 估计
- **SOC荷电状态估计**: 扩展卡尔曼滤波(EKF)融合库仑计数(电流积分)与 OCV-SOC 查表观测两路独立信息，大电流时观测方差自动膨胀降权、IR修正还原端电压背后的 OCV、有效容量随 SOH×温度因子联动；估计器把 BMS 自报的 SOC_Display 留作独立校验不融合（专抓 BMS 说谎），持续大偏差触发 `soc_disagreement` 告警，`enable_soc_estimation()` 一行接入管道
- **UDS诊断协议**: ISO 14229完整实现（7个核心服务），会话状态机 + DTC状态位掩码 + 安全访问
- **UDS over CAN**: ISO 15765-2 (ISO-TP) 分段传输层，SF/FF/CF/FC 四种帧型 + 块大小/STmin 流控，诊断仪侧与 ECU 侧各一个状态机，`UdsClient` 靠结构化类型换传输层而一行不改
- **可视化看板**: Streamlit实时监控面板，信号波形 + 异常趋势 + 告警分析一体化展示
- **实车/云端对接**: `CANBusReader`(python-can 适配层，22 种接口) 与 `MqttBroker`(真实 MQTT broker)，与 `VirtualECU`/`InProcessBroker` 实现同一套抽象基类，换实现类即可从单机仿真切到实车+云端，上层代码零改动
- **检测链路校准**: v1.1-⑥ 故障注入全场景验证——健康场景误报清零、过压/SOC说谎/热失控/SOH退化检出阈值标定（RC7-RC10，详见学习文档第十六章）；配 `bench_capture.py` 台架采集 CLI（probe/loopback/capture 三模式）与 `docs/hardware_guide.md` 硬件指南

## 🎯 对标岗位

| 方向 | 目标企业 | 核心技能匹配 |
|------|---------|-------------|
| BMS算法工程师 | 宁德时代、比亚迪、中创新航 | SOC估算、电池建模、C/Simulink |
| 车联网/诊断工程师 | 吉利、零跑、德赛西威 | CAN/UDS、DBC、数据平台 |
| 测试标定工程师 | 博世、大陆、联合电子 | 信号分析、自动化测试、HIL |

## 🏗️ 项目结构

```
vehicle-health-monitor/
├── src/
│   ├── can_parser/          # P1: CAN总线数据解析
│   │   ├── dbc_parser.py    # 手写DBC解析引擎 (BO_/SG_/CM_/VAL_)
│   │   └── can_decoder.py   # 报文解码器（LE位提取 + 物理值转换）
│   ├── can_capture/         # P1: CAN实时采集 + P6: 实车对接
│   │   ├── base.py          # CANFrame 数据类 + CANDataSource 抽象基类
│   │   ├── virtual_ecu.py   # 虚拟ECU仿真器（5工况 + 3故障注入）
│   │   └── virtual_bms.py   # v1.1-⑤: VirtualBms 虚拟BMS节点（按DBC编码6报文26信号，4场景+故障注入+seed复现）
│   │   ├── log_replayer.py  # CSV/Parquet日志回放
│   │   ├── log_writer.py    # 带轮转的CAN日志记录器
│   │   └── can_bus_reader.py # P6: python-can适配层（22种interface，实车/OBD-II）
│   ├── data_pipeline/       # P2: 数据采集与存储管道
│   │   ├── mqtt_bridge.py   # InProcessBroker消息队列（主题通配符匹配）+ MqttPublisher/Subscriber
│   │   ├── mqtt_real_broker.py # P6: 真实MQTT broker（paho-mqtt 1.x/2.x 双兼容）
│   │   ├── time_series_store.py  # SQLite WAL时序存储（批量写入+周期刷新+报警生命周期列）
│   │   ├── query_api.py     # 信号查询API（时间/信号/车辆多维过滤）
│   │   └── pipeline_orchestrator.py  # CAN→MQTT→Store管道编排
│   ├── anomaly_detection/   # P3: AI异常检测
│   │   ├── rule_engine.py   # GB/T 38661规则引擎（阈值/变化率/一致性）
│   │   ├── feature_engine.py # O(1)滑动窗口特征工程（8维特征）
│   │   ├── ml_detector.py   # Isolation Forest无监督检测
│   │   ├── anomaly_scorer.py # 规则+ML融合评分（WARNING/CRITICAL分级）
│   │   ├── alarm_manager.py # v1.1-①: 报警生命周期状态机（去抖/升级/恢复/冷却）
│   │   ├── thermal_rules.py # v1.1-②: 热失控前兆规则（骤降/趋势拟合/复合判定）
│   │   ├── soh_estimator.py # v1.1-③: SOH健康度（内阻拟合+五子项加权+EMA+分级告警）
│   │   ├── soc_estimator.py # v1.1-④: SOC荷电状态（EKF融合库仑计数+OCV观测，独立校验BMS自报）
│   │   └── dbc_encoder.py   # v1.1-⑤: DBCEncoder 物理值→CAN帧位打包（Motorola复用解码器位序，round()修截断偏差）
│   └── uds_protocol/        # P5: UDS诊断协议 (ISO 14229) + P6: UDS over CAN
│       ├── constants.py     # SID/NRC/Session/DTC枚举定义
│       ├── message.py       # UDS消息序列化/反序列化
│       ├── session_manager.py # 会话状态机（Default/Extended/Programming）
│       ├── dtc_store.py     # DTC存储 + 状态位掩码过滤
│       ├── services.py      # 7个UDS服务处理器
│       ├── ecu_simulator.py # ECU仿真器（无需真实硬件）
│       ├── uds_client.py    # 高层诊断API（UdsTransport Protocol，传输层可替换）
│       ├── isotp.py         # P6: ISO 15765-2 分段/重组状态机（纯字节逻辑，零I/O）
│       └── can_transport.py # P6: CanLink抽象 + 诊断仪侧/ECU侧两个传输实现
├── dashboard/
│   └── app.py               # Streamlit实时监控面板（v1.1 含AI异常分析+活跃报警面板）
├── tests/                   # 单元测试 (604 tests)
├── data/dbc_files/          # DBC通信矩阵文件
│   ├── sample_powertrain.dbc      # 3报文/14信号，11位标准帧，全Intel小端（讲语法用）
│   └── sample_bms_gbt38661.dbc    # 6报文/26信号，29位扩展帧，全Motorola大端（真车BMS）
├── scripts/                 # 演示脚本
│   ├── can_capture.py       # CAN采集CLI工具
│   ├── data_pipeline_demo.py # 端到端数据管道演示
│   ├── anomaly_detection_demo.py # AI异常检测演示
│   ├── alarm_lifecycle_demo.py # v1.1-①: 报警生命周期演示（去抖→升级→恢复→冷却抑制→再触发）
│   ├── thermal_runaway_demo.py # v1.1-②: 热失控前兆演示（绝缘劣化→内短路→前兆critical全链路）
│   ├── soh_degradation_demo.py # v1.1-③: SOH退化时间线演示（出厂→1年→3年→近寿终四阶段打分）
│   ├── soc_drive_cycle_demo.py # v1.1-④: SOC驾驶循环演示（+2A传感器偏差下纯库仑漂移 vs EKF修正，打印RMSE对比）
│   ├── uds_demo.py          # UDS诊断流程演示（进程内直连）
│   ├── uds_over_can_demo.py # P6: UDS over CAN演示（打印线上每一帧的分段过程）
│   ├── live_monitor.py      # v1.1-⑤: 实时车端监控控制台（VirtualBms→DBC编码→CAN帧→解码→编排→ANSI看板，4主题订阅）
│   └── bench_capture.py     # v1.1-⑥: 台架采集CLI（probe/loopback/capture 三模式，DBC路径CWD无关）
├── docs/
│   └── hardware_guide.md    # v1.1-⑥: USB-CAN适配器硬件台架指南（接线/安全规程/FAQ）
├── knowledge_guide.md       # 学习文档 v1.8（17章，零基础友好，含第十六章调试实录）
├── knowledge_guide.docx     # 由 generate_knowledge_doc.py 从 md 生成
└── pyproject.toml           # Python项目配置
```

## 🚀 Quick Start

```bash
# 1. 克隆仓库
git clone https://github.com/liucm668/vehicle-health-monitor.git
cd vehicle-health-monitor

# 2. 创建虚拟环境并安装依赖
#    方式一（推荐，uv 更快且本机已装 uv 0.11）：
uv venv .venv --python 3.12
uv pip install --python .venv/Scripts/python.exe -e ".[dev,viz,ml,hardware,mqtt]"
#    ⚠ 若直连 pypi.org 超时（本机实测 126s 后 operation timed out），换国内镜像：
#    Windows PowerShell:  $env:UV_DEFAULT_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"
#    Linux / macOS:       export UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
#    然后重跑上面的 uv pip install（pip 用户则加 -i <镜像地址>）
#    方式二（标准 venv + pip）：
python -m venv .venv
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\activate   # Windows

# 3. 运行全部测试 (604 tests, ~135s；可选依赖缺失时相应用例 skip)
python -m unittest discover -s tests -p "test_*.py" -v
# 3b. 实时车端监控（虚拟BMS，无需硬件）
python scripts/live_monitor.py --source virtual --scenario drive --no-realtime --duration 60
# 3c. 注入传感器故障（SOC_Display偏+15%→EKF独立校验→soc_disagreement告警）
python scripts/live_monitor.py --source virtual --scenario drive --no-realtime --duration 60 --fault-after 10 --fault-type sensor_fault

# 4. 运行演示脚本
python scripts/can_capture.py --source virtual --scenario mixed --duration 5
#    接真实 OBD-II / CAN 分析仪（需 pip install python-can pyserial）：
# python scripts/can_capture.py --source real --interface slcan --channel COM3 --bitrate 500000 --duration 10 --decode
#    树莓派/Linux 上的 SocketCAN：
# python scripts/can_capture.py --source real --interface socketcan --channel can0 --duration 10 --decode
#    没硬件也想验证链路，用 python-can 自带的虚拟总线：
# python scripts/can_capture.py --source real --interface virtual --channel vcan0 --duration 5 --decode
python scripts/data_pipeline_demo.py
python scripts/anomaly_detection_demo.py
#    报警生命周期：一帧帧喂越限观测，打印状态机每个事件（纯逻辑，零依赖，秒级跑完）
python scripts/alarm_lifecycle_demo.py
#    热失控前兆：41帧时间线演绎「绝缘劣化→内短路→前兆critical」全链路（纯逻辑，零依赖）
python scripts/thermal_runaway_demo.py
#    SOH退化时间线：出厂→1年→3年→近寿终四阶段打分，内阻拟合+子项分解（纯逻辑，零依赖）
python scripts/soh_degradation_demo.py
#    SOC驾驶循环：+2A传感器偏差下纯库仑漂移 vs EKF融合修正，打印RMSE对比（纯逻辑，零依赖）
python scripts/soc_drive_cycle_demo.py
python scripts/uds_demo.py
#    UDS over CAN：在 python-can 的虚拟总线上自起 ECU 侧节点，逐帧打印 ISO-TP 分段过程
#    （需 pip install python-can pyserial；接实车则加 --no-loopback --interface slcan --channel COM3）
python scripts/uds_over_can_demo.py

# 5. 启动Streamlit看板 (需要 pip install streamlit pandas)
streamlit run dashboard/app.py
```

## 📅 开发路线

| 阶段 | 内容 | 测试数 | 状态 |
|------|------|--------|------|
| **P1** | CAN数据采集：DBC解析 + 报文解码 + VirtualECU仿真 | 53 | ✅ 完成 |
| **P2** | 数据平台：消息队列 + SQLite时序存储 + 查询API | 20 | ✅ 完成 |
| **P3** | AI异常检测：规则引擎 + 特征工程 + Isolation Forest | 22 | ✅ 完成 |
| **P4** | Dashboard集成：Streamlit看板 + 管道自动告警 | 5 | ✅ 完成 |
| **P5** | UDS诊断协议：ISO 14229服务 + 会话管理 + DTC | 34 | ✅ 完成 |
| **P6** | OBD-II实车对接 + 云端部署：CANBusReader适配层 + 真实MQTT broker + UDS over CAN(ISO-TP) | 187 | ✅ 完成 |
| **v1.1-①** | 报警生命周期：AlarmManager状态机 + alerts表active/cleared闭环 + 看板活跃报警面板 | 31 | ✅ 完成 |
| **v1.1-②** | 热失控前兆规则组：PlungeRule/TrendRule/CompositeRule + `enable_thermal_protection()` 管道接线 | 36 | ✅ 完成 |
| **v1.1-③** | SOH健康度评估：内阻最小二乘拟合 + 五子项加权(缺失重归一化) + EMA平滑 + `/soh`快照 + 分级退化告警 + `enable_soh_estimation()` 管道接线 | 42 | ✅ 完成 |
| **v1.1-④** | SOC荷电状态估计：EKF融合库仑计数+OCV-SOC观测 + IR修正 + SOH/温度容量联动 + BMS自报独立校验(soc_disagreement告警) + `enable_soc_estimation()` 管道接线 | 61 | ✅ 完成 |
| **v1.1-⑤** | 实时车端监控链路：DBCEncoder(物理值→CAN帧) + VirtualBms(虚拟BMS节点,4场景+故障注入) + live_monitor.py(控制台ANSI看板,4主题订阅) | 91 | ✅ 完成 |
| **v1.1-⑥** | 检测链路校准与台架采集：故障注入全场景误报清零、检出标定(RC7-RC10：falsy时间戳/TrendRule量化免疫/IR sag/severity_weight) + bench_capture.py三模式CLI + docs/hardware_guide.md + 测试套件全绿 | 18 | ✅ 完成 |

### 测试统计

两种等价跑法，本机（Windows / CPython 3.12.10，`.venv` 由 uv 创建）实测：

```bash
# 方式一：pytest（推荐，需装 dev extra）
python -m pytest tests -q
# 388 passed in 80.45s                              ← v1.1-② 时点
# 430 passed in 93.25s                              ← v1.1-③ 时点
# 592 passed in 105.76s                             ← v1.1-④ 时点
# 604 passed in 134.49s                             ← 当前（v1.1-⑥），全量依赖，0 skip

# 方式二：标准库 unittest —— 零额外依赖，裸环境也能跑
python -m unittest discover -s tests -p "test_*.py"
# Ran 388 tests in 78.371s — OK                     ← v1.1-② 时点
# Ran 430 tests in 90.934s — OK                     ← v1.1-③ 时点
# Ran 592 tests in 103.293s — OK                    ← v1.1-④ 时点
# Ran 604 tests in 131.610s — OK                    ← 当前（v1.1-⑥），全量依赖，0 skip

# 带覆盖率（.coverage / htmlcov/ 已在 .gitignore 中）
python -m pytest tests --cov=src --cov-report=term-missing
```

**测试数随依赖浮动**：可选依赖缺失时对应用例是 skip 而不是失败。
裸环境（只有 numpy）`566 passed, 38 skipped`（= 全量 604 减去下表的依赖门控 skip；
SOC/SOH/热失控/报警等纯逻辑用例不依赖任何可选包，裸环境照跑），
每处 skip 都有 `@unittest.skipUnless(find_spec(...))` 门控：

| 缺的包 | skip 数 | 门控的测试类 |
|--------|---------|-------------|
| `scikit-learn` | 5 | [tests/test_anomaly_detection.py:178](tests/test_anomaly_detection.py) `TestIsolationForestDetector` |
| `python-can` | 27 | [tests/test_can_bus_reader.py](tests/test_can_bus_reader.py) `TestCANBusReaderVirtual`(15) / `TestCANBusReaderErrorPaths`(7)；[tests/test_uds_over_can.py:552](tests/test_uds_over_can.py) `TestUdsOverVirtualCan`(5) |
| `paho-mqtt` + `amqtt` | 6 | [tests/test_mqtt_real_broker.py:627](tests/test_mqtt_real_broker.py) `TestMqttBrokerRealTcp`（真 TCP 端到端） |

反过来说，**没装 `paho-mqtt` 也能测 MQTT broker**：`TestMqttBrokerWithFakePaho`(28) 往
`sys.modules` 里注入一个假的 `paho.mqtt.client` 模块，靠测试替身驱动 paho 的回调，
所以它不需要真 paho，也不门控。这是 ISO-TP 那 80 个用例（`test_isotp.py`）能全裸跑的同一套思路：
**协议逻辑与 I/O 分层，分层之后纯逻辑那层就不需要任何硬件或第三方库。**

补齐依赖：

```bash
uv pip install --python .venv/Scripts/python.exe scikit-learn python-can paho-mqtt pyserial
# 真 MQTT broker 的端到端用例还需要（仅测试用，运行时代码不依赖）：
uv pip install --python .venv/Scripts/python.exe amqtt
# 或者装完整 extra（需要 PEP 517 构建环境可用）：
# uv pip install --python .venv/Scripts/python.exe -e ".[dev,viz,ml,parquet,hardware,mqtt,testbroker,docs]"
```

### 依赖说明

代码遵循「硬依赖最小化 + 惰性导入」原则，只有 `numpy` 是顶层 import 的硬依赖
（[src/anomaly_detection/ml_detector.py:20](src/anomaly_detection/ml_detector.py)），
其余按需拆分到 extras，未安装时会给出明确的 `ImportError` 提示而非崩溃：

| extra | 包 | 代码位置 |
|-------|-----|---------|
| `ml` | scikit-learn | `ml_detector.py:24` IsolationForest |
| `parquet` | pyarrow | `log_replayer.py:128` Parquet 回放 |
| `viz` | streamlit, pandas | `dashboard/app.py` 看板 |
| `hardware` | python-can, pyserial | `can_bus_reader.py` 实车/OBD-II 对接；pyserial 是 slcan 后端的运行期依赖 |
| `mqtt` | paho-mqtt | `mqtt_real_broker.py` 真实 MQTT broker（1.x / 2.x 双兼容） |
| `testbroker` | amqtt | 仅测试用：进程内起真 broker，让端到端用例走真实 TCP 协议栈 |
| `docs` | python-docx, lxml | `generate_doc.py` / `generate_knowledge_doc.py` 生成 `knowledge_guide.docx`；lxml 是 python-docx 的传递依赖，显式列出只为收紧下限 |
| `dev` | pytest, pytest-cov, ruff, mypy, pre-commit | 开发工具链 |

## 💼 简历撰写要点

### P1 CAN解析器（一份新数据照出两个隐藏 bug）

- **Motorola 大端位序重写**：旧 `_extract_signal` 对大端信号套 `lsb = msb_le - bit_length + 1`，多字节信号在 LE 编号下位不连续，`start_bit=3, bit_length=12` 直接算出 `lsb=-8` → `ValueError: negative shift count`。改为按 `pos = pos + 15 if pos % 8 == 0 else pos - 1` 逐位累积
- **扩展帧标记位在 `CM_`/`VAL_` 行同样存在**：`MessageDef.comment` 永远空串（`CM_ BO_` 写了 docstring 却没实现）、`VAL_` 查不到表（没剥 `0x80000000`），都因旧样例是 11 位裸 ID 而从未暴露
- **`@0-` 配负 offset = 符号编码两次**：J1939 的电流信号正规写法是「无符号 raw + 负 offset」，误写成 `@0-` 后 raw ≥ 32768 会被二次符号扩展，实测放电 38.4 A 读成 **-3238.40 A**、400 A 读成 **-2876.80 A**——真车上会直接触发误保护。而最初的测试帧恰好落在下半区，「测试通过」把 bug 盖住了
- **补 22 个用例把 `pipeline_orchestrator.py` 覆盖率从 64% 拉到 99%**（仓库 TOTAL 88% → 90%），全链路 DBC → 解码 → Pub/Sub → SQLite → 7 条 GB/T 规则 → 告警
- **诚实标注溯源边界**：`sample_bms_gbt38661.dbc` 的报文语义参照 GB/T 27930-2015、诊断项对应 GB/T 38661-2020、安全阈值参考 GB 38031-2020，但 **PGN 取值/起始位/位长/分辨率是工程建模而非标准原文**——GB/T 38661 本身不规定报文布局，严格讲不存在「GB/T 38661 的 DBC」

### P5 UDS诊断协议（面试高频考点）
- **ISO 14229合规实现**：手写7个核心UDS服务，非调用python-uds/canopen库
- **会话状态机**：Default→Extended→Programming三级会话切换 + 超时自动复位
- **DTC故障码管理**：GB/T 38661状态位掩码（TEST_FAILED/PENDING/CONFIRMED等8位）
- **安全访问机制**：Seed-Key算法 + 会话权限校验（防止未授权清除DTC）
- **NRC负响应码**：正确使用 conditionsNotCorrect/serviceNotSupported/subFunctionNotSupported

### P6 实车与云端对接（可替换性设计）
- **抽象基类统一三种数据源**：`CANDataSource` 之下 `VirtualECU`(仿真) / `LogReplayer`(回放) / `CANBusReader`(实车) 可互换，主循环代码一行不改
- **python-can 适配层**：覆盖 22 种 interface，惰性 import + 中文错误提示（缺库/接口名写错/缺 channel/设备打不开分四级报错）
- **真实 MQTT broker**：`MqttBroker` 与 `InProcessBroker` 实现同一 `MessageBroker` ABC，paho-mqtt 1.x/2.x 双兼容，`on_connect` 里重放订阅（paho 重连后 broker 不会替你恢复）
- **静默总线不死等**：采集时长用 `time.monotonic()` 算 deadline，`recv` 超时压到剩余时间，总线一帧不发也能按时返回

### P6 UDS over CAN（ISO 15765-2 传输层）
- **手写 ISO-TP 分段/重组**：SF/FF/CF/FC 四种帧型全实现，块大小(BS)分块、STmin 节流（含 0xF1-0xF9 的微秒段）、连续帧序号 15→0 回绕、CAN-FD 64 字节与「载荷 >15 字节必须用 2 字节 PCI 转义」的单帧形态
- **协议与 I/O 彻底分层**：`isotp.py` 是纯字节状态机，不 import python-can、不 sleep、不做任何 I/O，80 个用例裸环境全跑；收发交给 `CanLink` ABC，实车用 `CanBusReaderLink`、测试用 `QueueLink`
- **`UdsClient` 靠结构化类型换传输层**：`UdsTransport` 是个只要求 `process_request(raw: bytes) -> bytes` 的 `Protocol`，`EcuSimulator`(进程内直连) 与 `UdsCanTransport`(走 CAN) 都天然满足，客户端高层 API 一行未改
- **ECU 节点扛得住畸形帧**：总线上出现长度自相矛盾/序号跳变的帧是常态，`handle_one` 把协议错误吃下来、复位状态机、继续服务下一条，绝不让服务线程退出——这个 bug 是测试逼出来的，不是想出来的
- **诊断仪侧按 rx_id 过滤 + 丢弃陈旧 FC**：`receive_own_messages=True` 时自己发的流控帧会回灌，不先按 ID 过滤就会把自家 FC 当成对端的；`send_complete` 之后收到的 FC 一律丢弃

### 项目整体亮点
- **零外部依赖设计**：InProcessBroker替代MQTT、SQLite替代TSDB，展示架构权衡能力
- **端到端数据链路**：VirtualECU → CAN解码 → MQTT → 时序存储 → AI检测 → Dashboard
- **604个单元测试**：覆盖解析器、管道、AI模型、报警生命周期、热失控前兆、SOH/SOC估计、检测链路校准、UDS协议、ISO-TP、实车适配层、台架采集全链路；可选依赖缺失时 skip 而非失败，裸环境 566 个照跑
- **车辆工程视角**：DBC/SAE J1939/GB/T 38661/ISO 14229/ISO 15765-2标准驱动开发

## 📚 技术参考

- ISO 14229-1: Unified Diagnostic Services (UDS) — Application Layer
- ISO 15765-2: Diagnostic communication over CAN — Transport protocol and network layer services
- ISO 11898-1/2: Controller Area Network (CAN) — Data Link Layer & Physical Signalling
- SAE J1939-71: Application Layer for Heavy-Duty Vehicles
- SAE J1939-21: Data Link Layer（29 位 ID 组成：Priority/DP/PF/PS/SA）
- GB/T 27930-2015: 电动汽车非车载传导式充电机与电池管理系统之间的通信协议
- GB/T 38661-2020: 电动汽车用电池管理系统技术条件
- GB 38031-2020: 电动汽车用动力蓄电池安全要求
- GB/T 32960: 电动汽车远程服务与管理系统技术规范
- 《汽车电子控制技术》(机械工业出版社)
- *Battery Management Systems* by Davide Andrea

## 📄 License

MIT License. See [LICENSE](LICENSE).

---

> 💡 本项目为车辆工程专业实践项目，旨在将课堂所学的汽车电子、CAN通信、电池管理等知识转化为可落地的工程能力。
