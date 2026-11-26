# 🚗 智能车辆健康监控与故障预警平台

> **Vehicle Health Monitor** — 基于CAN总线实时数据采集、边缘端轻量AI异常检测与UDS诊断集成的车辆状态监控系统

[![Python](https://img.shields.io/badge/Python-3.10%2B-blue)](https://www.python.org/)
[![License](https://img.shields.io/badge/License-MIT-green)](LICENSE)
[![Status](https://img.shields.io/badge/Status-P1%20In%20Progress-orange)]()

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
- **CAN数据解析**: 手写DBC解析引擎，支持SAE J1939协议、多帧传输、信号物理值转换
- **时序数据管道**: MQTT实时传输 + TimescaleDB存储，支撑10Hz级车载数据采集
- **AI异常检测**: 基于车辆领域知识的特征工程 + Isolation Forest无监督异常检测
- **UDS诊断集成**: ISO 14229标准诊断服务，DTC故障码与ML预警结果关联映射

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
│   │   ├── dbc_parser.py    # 手写DBC解析引擎
│   │   └── can_decoder.py   # 报文解码器（位提取+物理值转换）
│   ├── data_pipeline/       # P2: 数据采集与存储管道
│   ├── anomaly_detection/   # P3: AI异常检测
│   └── diagnostics/         # P4: UDS诊断集成
├── tests/                   # 单元测试
├── data/
│   ├── dbc_files/           # DBC通信矩阵文件
│   └── sample_can_logs/     # 示例CAN日志
├── docs/                    # 技术文档与设计笔记
├── scripts/                 # 工具脚本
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
pip install -e ".[dev]"

# 3. 运行测试
pytest tests/ -v

# 4. 试用DBC解析器
python -c "
from src.can_parser import DBCParser
parser = DBCParser('data/dbc_files/sample_powertrain.dbc')
print(parser.summary())
"
```

## 📅 开发路线

| 阶段 | 内容 | 周期 | 状态 |
|------|------|------|------|
| **P1** | CAN数据采集：DBC解析 + 报文解码 + 单元测试 | 3周 | 🔨 进行中 |
| P2 | 数据平台：MQTT管道 + TimescaleDB + Grafana看板 | 3周 | ⏳ 计划中 |
| P3 | AI异常检测：领域特征工程 + 模型训练 + 评估 | 4周 | ⏳ 计划中 |
| P4 | 诊断集成：UDS服务 + DTC映射 + 诊断报告 | 3周 | ⏳ 计划中 |

## 📚 技术参考

- SAE J1939-71: Application Layer for Heavy-Duty Vehicles
- ISO 14229 (UDS): Unified Diagnostic Services
- ISO 11898: Controller Area Network (CAN)
- GB/T 32960: 电动汽车远程服务与管理系统技术规范
- 《汽车电子控制技术》(机械工业出版社)
- *Battery Management Systems* by Davide Andrea

## 📄 License

MIT License. See [LICENSE](LICENSE).

---

> 💡 本项目为车辆工程专业实践项目，旨在将课堂所学的汽车电子、CAN通信、电池管理等知识转化为可落地的工程能力。
