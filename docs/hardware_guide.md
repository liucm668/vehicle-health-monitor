# 硬件指南：台架 CAN 采集（v1.2）

> 面向「USB-CAN 适配器 + 开发板/台架」场景。实车采集另见安全规程章节。

## 1. 硬件选型清单

### 1.1 USB-CAN 适配器（必选，二选一）

| 型号 | 接口名 | 价格区间 | 优点 | 缺点 |
| --- | --- | --- | --- | --- |
| **CANable / USB2CAN** | `slcan` | ¥80–150 | 最便宜、开源固件、社区大 | 需装串口驱动、吞吐一般 |
| **candleLight** | `gs_usb` | ¥150–250 | 免驱（WinUSB）、吞吐高、固件开源 | 略贵 |
| PCAN-USB | `pcan` | ¥800+ | 工业级稳定 | 贵 |
| CANalyst-II | `canalystii` | ¥200–300 | 国产、双通道 | 驱动偶有兼容问题 |

**推荐**：入门选 **CANable**（slcan），追求稳定选 **candleLight**（gs_usb）。

### 1.2 台架节点（发帧端，三选一）

| 方案 | 成本 | 说明 |
| --- | --- | --- |
| **第二台 USB-CAN 适配器 + 电脑** | ¥80–150 | 跑 `VirtualBms` 发帧，最灵活 |
| STM32/ESP32 开发板 + CAN 收发器 | ¥30–80 | 需自己写固件发帧 |
| 树莓派 + PiCAN HAT | ¥150–250 | 跑 Linux socketcan，可当独立节点 |

**推荐**：用**第二台 CANable** 接电脑跑 `VirtualBms`，零固件开发。

### 1.3 辅材

- **终端电阻**：120Ω × 2（CAN 总线两端各一个，多数适配器自带一个）
- **杜邦线/接线端子**：CAN_H、CAN_L、GND 三根
- **万用表**：量终端电阻、查线序
- **USB 隔离器**（可选但推荐）：¥50–100，防止地环路烧适配器

## 2. 接线图

```
┌─────────────────┐         CAN 总线          ┌─────────────────┐
│   电脑 A        │                           │   电脑 B        │
│  (采集端)       │                           │  (发帧端)       │
│                 │                           │                 │
│  bench_capture  │                           │  VirtualBms     │
│  --mode capture │                           │  (Python)       │
└────────┬────────┘                           └────────┬────────┘
         │ USB                                         │ USB
    ┌────▼────┐                                   ┌────▼────┐
    │ CANable │                                   │ CANable │
    │  (slcan)│                                   │  (slcan)│
    └────┬────┘                                   └────┬────┘
         │                                             │
    CAN_H├─────────────┬───────────────────────────────┤CAN_H
    CAN_L├─────────────┼───────────────────────────────┤CAN_L
     GND ├─────────────┼───────────────────────────────┤ GND
         │             │                               │
         │        ┌────▼────┐                          │
         │        │ 120Ω ×2 │  ← 终端电阻（总线两端）    │
         │        └─────────┘                          │
         │                                             │
    [120Ω 内置]                                   [120Ω 内置]
```

**关键**：
- CAN_H ↔ CAN_H，CAN_L ↔ CAN_L（**反了会烧收发器**）
- GND 必须连通（共地）
- 总线两端各一个 120Ω 终端电阻（万用表量 CAN_H-CAN_L 应为 60Ω，两个并联）

## 3. 软件准备

```bash
# 1. 安装 hardware extra（python-can + pyserial）
pip install -e ".[hardware]"

# 2. 硬件自检
python scripts/bench_capture.py --mode probe

# 3. 环回测试（无需硬件，验证编解码链路）
python scripts/bench_capture.py --mode loopback

# 4. 正式采集（接好硬件后）
python scripts/bench_capture.py --mode capture --interface slcan --channel COM3 --bitrate 500000

# 5. 采集 + 完整管道（SOC/SOH/告警）
python scripts/bench_capture.py --mode capture --interface slcan --channel COM3 --pipeline
```

## 4. 安全规程

### 4.1 台架安全（低压，风险低）

- ✅ 确认终端电阻 120Ω（断电量 CAN_H-CAN_L）
- ✅ 确认共地（适配器 GND ↔ 台架 GND）
- ✅ 确认线序（CAN_H→CAN_H, CAN_L→CAN_L）
- ✅ 采集过程中不要插拔适配器
- ⚠️ 建议用 USB 隔离器（防止地环路）

### 4.2 实车安全（高压，风险极高）

> **警告**：实车 BMS 采集涉及高压电池系统，操作不当可能导致：
> - 电池短路 → 起火/爆炸
> - 高压触电 → 人身伤亡
> - 干扰行车电脑 → 车辆失控

**实车采集前提**（缺一不可）：
1. ✅ 有高压电工资质或专业人员在场
2. ✅ 车辆处于**断电状态**（拔掉维修开关/MSD）
3. ✅ 佩戴绝缘手套、使用绝缘工具
4. ✅ 有灭火设备（D 类灭火器）
5. ✅ 有人在车外监控，能紧急断电
6. ✅ 采集设备与车辆电源**完全隔离**（光纤/隔离器）
7. ✅ 只接 CAN 通信线，**绝不接动力线**

**本项目不提供实车采集的技术支持**——`bench_capture.py` 仅面向台架/开发板。
实车操作请咨询有资质的汽车电子工程师。

## 5. 常见问题

### Q1: `--mode probe` 显示「串口设备: 无」
- 适配器没插好，或驱动没装
- Windows：设备管理器 → 端口，看有没有 COM 口
- CANable 需装 [SLCAN 驱动](https://canable.io/updater/)

### Q2: `--mode capture` 报「无法打开 CAN 接口」
- 串口号错了（用 `--mode probe` 查实际 COM 口）
- 串口被其他程序占用（关掉串口监视器/其他采集工具）
- 波特率不匹配（台架节点和适配器要一致，默认 500kbps）

### Q3: 采集到帧但解码失败（decode_count < frame_count）
- DBC 文件与台架节点的报文定义不匹配
- 帧 ID 不对（检查台架节点发的 ID 是否在 DBC 里）
- 字节序不对（DBC 里 Motorola/Intel 要与实际一致）

### Q4: 采集到的帧全是错误帧
- 终端电阻没接或阻值不对（量 CAN_H-CAN_L 应为 60Ω）
- 线序接反（CAN_H/CAN_L 互换）
- 波特率不匹配
- 总线短路（CAN_H 或 CAN_L 碰到 GND/电源）

### Q5: 吞吐太低（< 1000 帧/s）
- slcan 固件吞吐有限（~2000 帧/s），换 candleLight（gs_usb）可达 8000+
- 串口波特率太低（slcan 默认 115200，可改 921600）
- 电脑 USB 口带宽不足（换 USB 3.0 口）

## 6. 进阶：双适配器环回

用两台 CANable 对连，一台发帧、一台采集，验证完整链路：

```bash
# 终端 1：发帧端（电脑 B）
python -c "
from src.can_capture.virtual_bms import VirtualBms
from src.can_parser.dbc_parser import DBCParser
from src.can_parser.dbc_encoder import DBCEncoder
import can, time

parser = DBCParser('data/dbc_files/sample_bms_gbt38661.dbc')
encoder = DBCEncoder(parser)
bus = can.Bus(interface='slcan', channel='COM3', bitrate=500000)

bms = VirtualBms(scenario='drive', realtime=True, cycle_sec=0.1)
for frame in bms.stream():
    msg = can.Message(arbitration_id=frame.frame_id, data=frame.data, is_extended_id=True)
    bus.send(msg)
"

# 终端 2：采集端（电脑 A）
python scripts/bench_capture.py --mode capture --interface slcan --channel COM4 --pipeline
```

---

> 📝 **文档版本**: v1.0 | **最后更新**: 2026-12-12
> 🎯 **适用**: vehicle-health-monitor v1.2+ | **面向**: 台架/开发板 CAN 采集
