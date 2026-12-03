# 🚗 智能车辆健康监控与故障预警平台

> **Vehicle Health Monitor** — 基于CAN总线实时数据采集、边缘端轻量AI异常检测与UDS诊断集成的车辆状态监控系统

[![CI](https://github.com/liucm668/vehicle-health-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/liucm668/vehicle-health-monitor/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/Tests-112%20passing-brightgreen)]()
[![Coverage](https://codecov.io/gh/liucm668/vehicle-health-monitor/branch/main/graph/badge.svg)](https://codecov.io/gh/liucm668/vehicle-health-monitor)
[![Status](https://img.shields.io/badge/Status-P6%20CI%2FCD-blue)]()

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
- **CAN数据解析**: 手写DBC解析引擎，支持SAE J1939协议、大小端位提取、信号物理值转换
- **时序数据管道**: InProcessBroker消息队列 + SQLite WAL存储，零外部依赖的数据采集链路
- **AI异常检测**: GB/T 38661规则引擎 + 滑动窗口特征工程 + Isolation Forest融合评分
- **UDS诊断协议**: ISO 14229完整实现（7个核心服务），会话状态机 + DTC状态位掩码 + 安全访问
- **可视化看板**: Streamlit实时监控面板，信号波形 + 异常趋势 + 告警分析一体化展示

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
│   ├── can_capture/         # P1: CAN实时采集
│   │   ├── virtual_ecu.py   # 虚拟ECU仿真器（5工况 + 3故障注入）
│   │   ├── log_replayer.py  # CSV/Parquet日志回放
│   │   └── log_writer.py    # 带轮转的CAN日志记录器
│   ├── data_pipeline/       # P2: 数据采集与存储管道
│   │   ├── mqtt_bridge.py   # InProcessBroker消息队列（主题通配符匹配）
│   │   ├── time_series_store.py  # SQLite WAL时序存储（批量写入+周期刷新）
│   │   ├── query_api.py     # 信号查询API（时间/信号/车辆多维过滤）
│   │   └── pipeline_orchestrator.py  # CAN→MQTT→Store管道编排
│   ├── anomaly_detection/   # P3: AI异常检测
│   │   ├── rule_engine.py   # GB/T 38661规则引擎（阈值/变化率/一致性）
│   │   ├── feature_engine.py # O(1)滑动窗口特征工程（8维特征）
│   │   ├── ml_detector.py   # Isolation Forest无监督检测
│   │   └── anomaly_scorer.py # 规则+ML融合评分（WARNING/CRITICAL分级）
│   └── uds_protocol/        # P5: UDS诊断协议 (ISO 14229)
│       ├── constants.py     # SID/NRC/Session/DTC枚举定义
│       ├── message.py       # UDS消息序列化/反序列化
│       ├── session_manager.py # 会话状态机（Default/Extended/Programming）
│       ├── dtc_store.py     # DTC存储 + 状态位掩码过滤
│       ├── services.py      # 7个UDS服务处理器
│       ├── ecu_simulator.py # ECU仿真器（无需真实硬件）
│       └── uds_client.py    # 高层诊断API
├── dashboard/
│   └── app.py               # Streamlit实时监控面板（v0.3 含AI异常分析）
├── tests/                   # 单元测试 (112 tests)
├── data/dbc_files/          # DBC通信矩阵文件
├── scripts/                 # 演示脚本
│   ├── can_capture.py       # CAN采集CLI工具
│   ├── data_pipeline_demo.py # 端到端数据管道演示
│   ├── anomaly_detection_demo.py # AI异常检测演示
│   └── uds_demo.py          # UDS诊断流程演示
└── pyproject.toml           # Python项目配置
```

## 🚀 Quick Start

```bash
# 1. 克隆仓库
git clone https://github.com/YOUR_USERNAME/vehicle-health-monitor.git
cd vehicle-health-monitor

# 2. 创建虚拟环境并安装依赖
python -m venv .venv
source .venv/bin/activate  # Linux/Mac
# .venv\Scripts\activate   # Windows

# 3. 运行全部测试 (112 tests, ~29s)
python -m unittest discover -s tests -p "test_*.py" -v

# 4. 运行演示脚本
python scripts/can_capture.py --source virtual --scenario mixed --duration 5
python scripts/data_pipeline_demo.py
python scripts/anomaly_detection_demo.py
python scripts/uds_demo.py

# 5. 启动Streamlit看板 (需要 pip install streamlit pandas)
streamlit run dashboard/app.py
```

## 📅 开发路线

| 阶段 | 内容 | 测试数 | 状态 |
|------|------|--------|------|
| **P1** | CAN数据采集：DBC解析 + 报文解码 + VirtualECU仿真 | 31 | ✅ 完成 |
| **P2** | 数据平台：消息队列 + SQLite时序存储 + 查询API | 20 | ✅ 完成 |
| **P3** | AI异常检测：规则引擎 + 特征工程 + Isolation Forest | 22 | ✅ 完成 |
| **P4** | Dashboard集成：Streamlit看板 + 管道自动告警 | 5 | ✅ 完成 |
| **P5** | UDS诊断协议：ISO 14229服务 + 会话管理 + DTC | 34 | ✅ 完成 |
| P6 | OBD-II实车对接 + 云端部署（可选扩展） | - | ⏳ 计划中 |

### 测试统计
```
python -m unittest discover -s tests -p "test_*.py"
# Ran 112 tests in ~29s — OK (skipped=5)
```

## 💼 简历撰写要点

### P5 UDS诊断协议（面试高频考点）
- **ISO 14229合规实现**：手写7个核心UDS服务，非调用python-uds/canopen库
- **会话状态机**：Default→Extended→Programming三级会话切换 + 超时自动复位
- **DTC故障码管理**：GB/T 38661状态位掩码（TEST_FAILED/PENDING/CONFIRMED等8位）
- **安全访问机制**：Seed-Key算法 + 会话权限校验（防止未授权清除DTC）
- **NRC负响应码**：正确使用 conditionsNotCorrect/serviceNotSupported/subFunctionNotSupported

### 项目整体亮点
- **零外部依赖设计**：InProcessBroker替代MQTT、SQLite替代TSDB，展示架构权衡能力
- **端到端数据链路**：VirtualECU → CAN解码 → MQTT → 时序存储 → AI检测 → Dashboard
- **112个单元测试**：覆盖解析器、管道、AI模型、UDS协议全链路
- **车辆工程视角**：DBC/SAE J1939/GB/T 38661/ISO 14229标准驱动开发

## 📚 技术参考

- ISO 14229-1: Unified Diagnostic Services (UDS) — Application Layer
- ISO 11898-1/2: Controller Area Network (CAN) — Data Link Layer & Physical Signalling
- SAE J1939-71: Application Layer for Heavy-Duty Vehicles
- GB/T 38661-2020: 电动汽车用电池管理系统技术条件
- GB/T 32960: 电动汽车远程服务与管理系统技术规范
- 《汽车电子控制技术》(机械工业出版社)
- *Battery Management Systems* by Davide Andrea

## 📄 License

MIT License. See [LICENSE](LICENSE).

---

> 💡 本项目为车辆工程专业实践项目，旨在将课堂所学的汽车电子、CAN通信、电池管理等知识转化为可落地的工程能力。
