# 车辆健康监测平台 —— 零基础知识点全解

> **适用对象**：车辆工程专业大二学生，Python零基础或入门阶段
> **配套项目**：[vehicle-health-monitor](https://github.com/liucm668/vehicle-health-monitor)
> **阅读方式**：按章节顺序阅读，每章都有"项目代码对照"，建议边读边打开对应源文件

---

## 目录

- [第一章 Python基础语法](#第一章-python基础语法)
- [第二章 位运算详解](#第二章-位运算详解)
- [第三章 CAN总线与DBC文件格式](#第三章-can总线与dbc文件格式)
- [第四章 P1 CAN解析器实战](#第四章-p1-can解析器实战)
- [第五章 P2 数据管道](#第五章-p2-数据管道)
- [第六章 P3 AI异常检测](#第六章-p3-ai异常检测)
- [第七章 P4 Dashboard集成](#第七章-p4-dashboard集成)
- [第八章 P5 UDS诊断协议](#第八章-p5-uds诊断协议)
- [第九章 P6 实车与云端对接](#第九章-p6-实车与云端对接)
- [第十章 UDS over CAN：把诊断协议搬上总线](#第十章-uds-over-can把诊断协议搬上总线iso-15765-2)
- [第十一章 报警生命周期：把逐帧告警驯成一条有始有终的记录](#第十一章-报警生命周期把逐帧告警驯成一条有始有终的记录)
- [第十二章 热失控前兆预警规则组：把 GB 38031 前兆链做成可组合的规则](#第十二章-热失控前兆预警规则组把-gb-38031-前兆链做成可组合的规则)
- [第十三章 SOH 健康度评估：给电池算一个"还能用几年"的分数](#第十三章-soh-健康度评估给电池算一个还能用几年的分数)
- [第十四章 SOC 荷电状态估计：把库仑计数和电压观测两路独立信息用扩展卡尔曼滤波融合起来](#第十四章-soc-荷电状态估计把库仑计数和电压观测两路独立信息用扩展卡尔曼滤波融合起来)
- [第十五章 实时车端监控链路：从 DBC 编码到控制台看板](#第十五章-实时车端监控链路从-dbc-编码到控制台看板)
- [第十六章 调试实录：把 8 红、1 错误、32 skip 清零到 604 全绿的一天](#第十六章-调试实录把-8-红1-错误32-skip-清零到-604-全绿的一天)
- [第十七章 工程能力总结](#第十七章-工程能力总结)

---

## 第一章 Python基础语法

### 1.1 变量与数据类型

**通俗解释**：变量就是一个贴了标签的盒子，你往里面放东西，以后用标签名就能取出来。

```python
# 整数 (int) —— 没有小数点的数字
engine_rpm = 3000          # 发动机转速
cell_count = 96            # 电芯数量

# 浮点数 (float) —— 带小数点的数字
battery_voltage = 398.5   # 电池包电压(V)
temperature = -15.3        # 可以是负数

# 字符串 (str) —— 用引号包裹的文字
vehicle_id = "HDU-EV-001"
message_name = "BMS_STATUS_01"

# 布尔值 (bool) —— 只有 True/False 两个值
is_charging = True
fault_detected = False

# None —— 表示"什么都没有"
last_alert = None          # 还没有告警时
```

**📌 项目代码对照** (`src/can_capture/virtual_ecu.py`):
```python
MSG_ENGINE_DATA = 1536       # 整数常量，消息ID
MSG_BMS_STATUS = 394240000   # J1939格式的29位扩展ID
cycle_ms = 100               # 报文周期(毫秒)
noise_level = 0.02           # 噪声系数
scenario = "mixed"           # 仿真场景名称
```

> 💡 **命名规范**：Python社区约定变量用小写+下划线(`engine_rpm`)，常量用全大写(`MSG_ENGINE_DATA`)。这不是强制规则，但遵守它能让别人一眼看懂你的代码意图。

### 1.2 列表(list)与字典(dict)

**列表**：有序的元素集合，像一排编了号的储物格。

```python
# 创建列表
signal_names = ["EngineSpeed", "CoolantTemp", "BatteryVoltage"]

# 访问元素（从0开始编号！）
first = signal_names[0]     # "EngineSpeed"
last = signal_names[-1]     # "BatteryVoltage"（-1表示最后一个）

# 添加元素
signal_names.append("SOC")  # 末尾追加

# 遍历列表
for name in signal_names:
    print(f"信号: {name}")   # f-string格式化，{}里放变量

# 列表推导式（一行生成新列表）
upper_names = [n.upper() for n in signal_names]
```

**字典**：键值对集合，像一本词典——通过"词条"(key)查"释义"(value)。

```python
# 创建字典
signal_values = {
    "EngineSpeed": 3000,      # key: value
    "CoolantTemp": 85.5,
    "BatteryVoltage": 398.2,
}

# 访问值
rpm = signal_values["EngineSpeed"]     # 3000
temp = signal_values.get("SOC", 0)     # 0（key不存在时返回默认值）

# 添加/修改
signal_values["SOC"] = 78.5

# 遍历
for name, value in signal_values.items():
    print(f"{name} = {value}")
```

**📌 项目代码对照** (`src/can_parser/dbc_parser.py`):
```python
# MessageDef里的signals就是字典：信号名 → SignalDef对象
signals: dict[str, SignalDef] = field(default_factory=dict)

# 解码时遍历这个字典
for sig_name, sig_def in msg_def.signals.items():
    raw = self._extract_signal(data, sig_def)
```

> 💡 `field(default_factory=dict)` 是dataclass的特殊写法。因为可变默认值(如`{}`)不能直接写在参数里，需要用工厂函数来创建。后面1.5节会详细讲。

### 1.3 条件判断与循环

**if/elif/else**：根据不同情况执行不同代码。

```python
voltage = 4.25

if voltage > 4.2:
    alert_level = "CRITICAL"      # 过压严重
elif voltage > 4.0:
    alert_level = "WARNING"       # 接近上限
else:
    alert_level = "NORMAL"        # 正常
```

**for循环**：遍历序列中的每个元素。

```python
# 遍历列表
for frame in can_frames:
    decoded = decoder.decode(frame.id, frame.data)

# range()生成数字序列
for i in range(10):       # 0, 1, 2, ..., 9
    print(i)

for i in range(5, 15):   # 5, 6, ..., 14
    print(i)
```

**while循环**：条件为真时反复执行。

```python
elapsed = 0.0
while elapsed < duration:
    frame = ecu.stream().__next__()
    process(frame)
    elapsed += cycle_time
```

**📌 项目代码对照** (`src/anomaly_detection/rule_engine.py`):
```python
# ThresholdRule.check() 里的条件判断
if value > self.upper:
    score = min(1.0, (value - self.upper) / self.range_span)
    return AnomalyResult(
        is_anomalous=True,
        score=score,
        reason=f"{self.signal_name}={value:.3f} exceeds upper limit {self.upper}",
        ...
    )
elif value < self.lower:
    score = min(1.0, (self.lower - value) / self.range_span)
    return AnomalyResult(is_anomalous=True, score=score, ...)
else:
    return None  # None表示正常，没有异常
```

### 1.4 函数

**通俗解释**：函数就是一段可以反复调用的代码块，给它输入(参数)，它给你输出(返回值)。

```python
# 定义函数
def raw_to_physical(raw_value: int, factor: float, offset: float) -> float:
    """将CAN原始值转换为物理值
    
    Args:
        raw_value: DBC解析出的原始整数值
        factor: 缩放因子
        offset: 偏移量
    
    Returns:
        物理值（如电压V、温度°C）
    """
    return raw_value * factor + offset

# 调用函数
voltage = raw_to_physical(3985, 0.001, 0.0)  # → 3.985 V
temp = raw_to_physical(850, 0.1, -40.0)       # → 45.0 °C
```

**默认参数**：给参数设默认值，调用时可以省略。

```python
def create_alert(signal_name: str, level: str = "WARNING", score: float = 0.5):
    print(f"[{level}] {signal_name}: score={score}")

create_alert("MaxCellVoltage")                    # 使用默认level和score
create_alert("BatteryTemp", level="CRITICAL")      # 只覆盖level
```

**📌 项目代码对照** (`src/can_parser/dbc_parser.py`):
```python
class SignalDef:
    def raw_to_physical(self, raw_value: int) -> float:
        """原始值 → 物理值: physical = raw * factor + offset"""
        return raw_value * self.factor + self.offset

    def physical_to_raw(self, physical_value: float) -> int:
        """物理值 → 原始值: raw = (physical - offset) / factor"""
        if self.factor == 0:
            raise ValueError(f"Signal '{self.name}' has zero factor")
        return int((physical_value - self.offset) / self.factor)
```

> 💡 `self` 是什么？在类(class)的方法中，`self`代表"当前这个对象自己"。`sig.raw_to_physical(100)` 等价于 `SignalDef.raw_to_physical(sig, 100)`，Python自动把sig传给了self。

### 1.5 类(class)与dataclass

**通俗解释**：类是一个"模板"，用来批量创建结构相同的对象。比如"CAN信号"有很多个，但每个都有名字、起始位、长度等相同属性。

```python
# 传统写法
class SignalDef:
    def __init__(self, name, start_bit, bit_length):
        self.name = name
        self.start_bit = start_bit
        self.bit_length = bit_length
    
    def __repr__(self):
        return f"SignalDef(name={self.name}, start_bit={self.start_bit})"

# dataclass写法（推荐！自动生成__init__/__repr__/__eq__）
from dataclasses import dataclass, field

@dataclass
class SignalDef:
    name: str
    start_bit: int
    bit_length: int
    factor: float = 1.0           # 有默认值的放后面
    offset: float = 0.0
    unit: str = ""
    receivers: list[str] = field(default_factory=list)  # 可变类型用field
```

**继承**：子类可以复用父类的代码，再添加自己的特色。

```python
# 项目中DetectionRule是抽象基类，ThresholdRule继承它
class DetectionRule(ABC):         # ABC = Abstract Base Class
    @abstractmethod
    def check(self, signal_name, value, timestamp): ...

class ThresholdRule(DetectionRule):
    def check(self, signal_name, value, timestamp):
        # 具体实现...
        pass
```

**📌 项目代码对照** (`src/can_parser/can_decoder.py`):
```python
@dataclass
class DecodedSignal:
    """单个信号的解码结果"""
    name: str
    raw_value: int
    physical_value: float
    unit: str
    timestamp: float

@dataclass
class DecodedFrame:
    """一帧CAN报文的完整解码结果"""
    frame_id: int
    message_name: str
    timestamp: float
    signals: dict[str, DecodedSignal]
```

### 1.6 模块导入与包结构

```python
# 从同包导入
from .dbc_parser import DBCParser, SignalDef     # . 表示当前包

# 从标准库导入
import re                                         # 正则表达式
from pathlib import Path                          # 路径处理
from dataclasses import dataclass, field          # 数据类
from abc import ABC, abstractmethod               # 抽象基类
from typing import Optional                       # 类型提示

# 从第三方库导入
import pandas as pd                               # 数据分析
import numpy as np                                # 数值计算
```

**📌 项目包结构**：
```
vehicle-health-monitor/
├── src/
│   ├── can_parser/          ← P1: CAN解析
│   │   ├── __init__.py      ← 包的入口，导出公共接口
│   │   ├── dbc_parser.py
│   │   └── can_decoder.py
│   ├── can_capture/         ← P1: CAN采集
│   ├── data_pipeline/       ← P2: 数据管道
│   ├── anomaly_detection/   ← P3: 异常检测
│   └── uds_protocol/        ← P5: UDS诊断
├── dashboard/               ← P4: Streamlit仪表盘
├── scripts/                 ← 演示脚本
└── tests/                   ← 单元测试
```

### 1.7 异常处理

```python
try:
    result = value / divisor
except ZeroDivisionError:
    print("除数不能为零")
except ValueError as e:
    print(f"数值错误: {e}")
finally:
    print("无论是否出错都会执行")

# 主动抛出异常
if factor == 0:
    raise ValueError(f"Signal '{name}' has zero factor")
```

### 1.8 类型提示(Type Hints)

Python不强制类型，但加上类型提示能让IDE自动补全、让代码更易读：

```python
def decode(frame_id: int, data: bytes, timestamp: float = 0.0) -> Optional[DecodedFrame]:
    #                ↑参数类型              ↑返回类型(可能是None)
    ...

signals: dict[str, SignalDef]     # 字典，key是str，value是SignalDef
values: list[float]               # 浮点数列表
flag: bool                        # 布尔值
name: Optional[str] = None        # 可能是str，也可能是None
```

> 💡 类型提示不影响运行，纯粹是给程序员和工具看的注释。`Optional[X]` 等价于 `X | None`（Python 3.10+）。

---

## 第二章 位运算详解

### 2.1 为什么车辆工程要学位运算？

CAN总线上传输的是**字节(bytes)**，但一个字节里有8个bit，而一个信号可能只占其中的几个bit。比如"发动机转速"可能只占16位，"故障标志"只占1位。**你必须能从一堆字节里精确地抠出某几个bit**，这就是位运算的用武之地。

### 2.2 二进制基础

计算机里所有数据最终都是0和1。一个字节(byte) = 8个bit：

```
十进制 85 的二进制:  0 1 0 1  0 1 0 1
                     ↓              ↓
                  bit7(最高位)   bit0(最低位)

计算: 0×128 + 1×64 + 0×32 + 1×16 + 0×8 + 1×4 + 0×2 + 1×1
    = 64 + 16 + 4 + 1 = 85
```

**十六进制(hex)**：每4个bit用一个hex数字表示，比二进制紧凑得多：

```
二进制:  0101 0101
十六进制:  5    5     → 0x55

二进制:  1111 0000
十六进制:  F    0     → 0xF0
```

Python中表示方式：
```python
a = 0xFF       # 十六进制，等于十进制255
b = 0b1010     # 二进制，等于十进制10
c = 255        # 十进制
print(bin(c))  # '0b11111111'  ← bin()转二进制字符串
print(hex(c))  # '0xff'       ← hex()转十六进制字符串
```

### 2.3 六种位运算符

#### AND (&) —— 掩码提取

**作用**：两位都为1才得1，否则得0。最常用的用途是**掩码(mask)**——把不需要的bit清零。

```
  1011 0110    (0xB6)
& 0000 1111    (0x0F, 掩码：只保留低4位)
-----------
  0000 0110    (0x06)  ← 高4位被清零了
```

```python
raw_byte = 0xB6
low_nibble = raw_byte & 0x0F    # 0x06，取出低4位
high_nibble = (raw_byte >> 4) & 0x0F  # 0x0B，取出高4位
```

**📌 项目代码对照** (`src/can_parser/can_decoder.py:112-113`):
```python
mask = (1 << signal.bit_length) - 1   # 生成掩码
raw = (data_int >> lsb) & mask         # 移位后AND掩码提取
```

#### OR (|) —— 合并/置位

**作用**：任一位为1就得1。用于把多个字段拼到一起，或把某个bit设为1。

```
  0000 0110    (低4位)
| 1011 0000    (高4位)
-----------
  1011 0110    ← 合并完成
```

```python
# 拼接两个字段的值
low = 0x06
high = 0xB0
combined = high | low   # 0xB6
```

#### XOR (^) —— 翻转/加密

**作用**：两位不同得1，相同得0。同一个数XOR两次会还原（自逆性）。

```python
seed = 0xA5A5A5A5
key = seed ^ 0xA5A5A5A5   # = 0x00000000
original = key ^ 0xA5A5A5A5  # = 0xA5A5A5A5  ← 还原了！
```

**📌 项目代码对照** (`src/uds_protocol/services.py` SecurityAccessService):
```python
# UDS安全访问的seed-key机制简化版
expected_key = seed ^ 0xA5A5A5A5
if provided_key == expected_key:
    grant_access()
```

#### NOT (~) —— 取反

```python
~0xFF     # = -256 (Python整数无限精度，~x = -(x+1))
~0b1010   # = -11
```

#### 左移 (<<) —— 乘以2的幂

```python
1 << 0    # = 1   (2^0)
1 << 3    # = 8   (2^3)
1 << 8    # = 256 (2^8)
5 << 2    # = 20  (5 × 4)
```

**📌 项目代码对照** — 生成掩码的经典技巧：
```python
# 要提取12位信号 → 需要12个1的掩码
mask = (1 << 12) - 1    # = 0xFFF = 0b111111111111

# 原理: 1<<12 = 0b1000000000000 (13位)
#       减1   = 0b0111111111111 (12个1)
```

#### 右移 (>>) —— 除以2的幂 / 对齐到最低位

```python
256 >> 4   # = 16  (256 ÷ 16)
0xB6 >> 4  # = 0x0B (高4位移到低4位位置)
```

**📌 项目代码对照** (`can_decoder.py:113`):
```python
raw = (data_int >> lsb) & mask
#      ↑ 先右移，把目标信号的LSB对齐到bit0
#                    ↑ 再用掩码截取指定位数
```

### 2.4 符号扩展(Sign Extension)

如果信号是有符号的(signed)，最高位是符号位。提取出来的原始值是正数形式，需要手动扩展符号：

```python
# 例：12位有符号数，提取到raw=0xFFF (=4095)
# 实际上这应该是 -1（12位全1 = -1）

bit_length = 12
sign_bit = 1 << (bit_length - 1)   # 0x800，第11位

if raw & sign_bit:                  # 检查符号位是否为1
    raw -= 1 << bit_length          # raw = 4095 - 4096 = -1 ✓
```

**📌 项目代码对照** (`can_decoder.py:129-132`):
```python
# Sign extension for signed signals
if signal.value_type == "-" and signal.bit_length > 0:
    sign_bit = 1 << (signal.bit_length - 1)
    if raw & sign_bit:
        raw -= 1 << signal.bit_length
```

### 2.5 int.from_bytes() —— 字节串转整数

这是P1解码器最核心的一行代码：

```python
data = bytes([0x34, 0x12, 0x00, 0x00])

# 小端(Little-Endian): byte[0]是最低位
le_int = int.from_bytes(data, byteorder="little")
# = 0x00001234 = 4660

# 大端(Big-Endian): byte[0]是最高位  
be_int = int.from_bytes(data, byteorder="big")
# = 0x34120000 = 873594880
```

**为什么选little？** 因为CAN小端信号的bit numbering和LE整数的位编号完全一致。转成LE整数后，DBC里的`start_bit`可以直接当移位量用，不需要任何换算。

### 2.6 struct.pack/unpack —— 结构化打包

当信号恰好对齐到字节边界时，可以用struct快速打包/解包：

```python
import struct

# 打包发动机数据: 转速(uint16) + 温度(int16) + 油门(uint8) + 保留(uint8)
data = struct.pack("<HHBB", 3000, 85, 50, 0)
#                   ↑ < = little-endian, H=uint16, h=int16, B=uint8

# 解包
rpm, temp, throttle, _ = struct.unpack("<HHBB", data)
```

> ⚠️ **注意**：struct只能处理字节对齐的数据。对于非对齐信号（如12位从bit4开始），必须用位运算。这也是我们项目里`_extract_signal()`不用struct的原因。

---

## 第三章 CAN总线与DBC文件格式

### 3.1 CAN总线是什么？

**通俗比喻**：CAN总线就像一辆车里的"微信群"。车上几十个ECU（发动机控制器、BMS、ABS等）都在同一个群里发消息。每条消息有一个ID（群昵称），内容最多8字节。谁都可以发，谁都可以收，靠ID区分消息含义。

**关键特性**：
- **广播式**：一条消息所有节点都能收到
- **仲裁**：ID越小优先级越高，同时发送时低优先级的自动退让
- **差分信号**：CAN_H和CAN_L两根线，抗干扰能力强
- **速率**：经典CAN最高1Mbps，CAN FD最高8Mbps

### 3.2 CAN帧结构

```
┌─────────┬──────────────┬─────────┬──────────────┬─────────┬───────┐
│ SOF(1b) │ Arb ID(11/29b)│ RTR(1b) │ Control(6b)  │ Data    │ CRC   │
│ 帧起始  │ 仲裁ID        │ 远程请求 │ DLC等        │ 0-8字节 │ 校验  │
└─────────┴──────────────┴─────────┴──────────────┴─────────┴───────┘
```

- **Arbitration ID**：消息的唯一标识。标准帧11位(0~2047)，扩展帧29位(J1939用)
- **DLC**：Data Length Code，数据域字节数(0~8)
- **Data**：实际载荷，里面的bit怎么解读由DBC文件定义

### 3.3 DBC文件格式详解

DBC是Vector公司定义的CAN数据库格式，本质是一个纯文本文件。本仓库有两份样例：`sample_powertrain.dbc`（3条消息、14个信号，11位标准帧、全Intel小端，用来讲语法）和`sample_bms_gbt38661.dbc`（6条报文、26个信号，29位扩展帧、全Motorola大端，模拟真车BMS，详见3.6节）。

#### BO_ 行：消息定义

```
BO_ 1536 ENGINE_DATA_01: 8 Vector__XXX
```

| 字段 | 含义 | 示例值 |
|------|------|--------|
| 1536 | CAN ID (十进制) | = 0x600 |
| ENGINE_DATA_01 | 消息名称 | 自定义 |
| 8 | DLC (字节数) | 经典CAN最大8 |
| Vector__XXX | 发送节点 | XXX表示未指定 |

#### SG_ 行：信号定义

```
 SG_ EngineSpeed : 0|16@1+ (0.1,0) [0|6500] "rpm" Vector__XXX
```

逐字段解析：

| 字段 | 值 | 含义 |
|------|-----|------|
| EngineSpeed | 信号名 | 自定义标识符 |
| 0 | start_bit | LSB位编号(小端约定) |
| 16 | bit_length | 信号占16个bit |
| @1 | byte_order | 1=小端(Intel), 0=大端(Motorola) |
| + | value_type | +=无符号, -=有符号 |
| (0.1,0) | (factor,offset) | physical = raw × 0.1 + 0 |
| [0\|6500] | [min\|max] | 物理值范围 |
| "rpm" | unit | 单位 |
| Vector__XXX | receivers | 接收节点列表 |

**转换公式**：
```
物理值 = 原始值 × factor + offset
原始值 = (物理值 - offset) / factor

例: EngineSpeed raw=30000 → 30000 × 0.1 + 0 = 3000.0 rpm
```

#### CM_ 行：注释

```
CM_ SG_ 1536 EngineSpeed "Engine crankshaft speed";
```

#### VAL_ 行：枚举值映射

```
VAL_ 1536 GearPosition 0 "Park" 1 "Reverse" 2 "Neutral" 3 "Drive" ;
```

### 3.4 小端位编号规则（最关键）

CAN小端(Intel)的bit numbering不是直觉上的"从左到右"：

```
Byte Index:  [  0  ]  [  1  ]  [  2  ]  [  3  ]
Bit Number: 7 6 5 4 3 2 1 0  15 14 ... 9 8  23 22 ... 17 16
             ↑                     ↑                      ↑
           bit0                  bit8                   bit16
```

**规律**：
- 每个字节内部：bit7(MSB)在左，bit0(LSB)在右
- 跨字节：bit号继续递增，byte[1]的最低位=bit8

所以一个从start_bit=0、length=16的信号，占据bit0~bit15，即byte[0]全部+byte[1]全部。

一个从start_bit=4、length=12的信号，占据bit4~bit15，跨越byte[0]的高4位和byte[1]的低8位。**这种非字节对齐的情况，就是为什么必须用位运算而不是struct**。

### 3.5 大端(Motorola)位编号规则 —— 一个真踩过的坑

3.4节讲的是Intel小端（DBC里写`@1`）。但真车标准（SAE J1939 / GB/T 27930 / GB/T 38661）规定的是**Motorola大端**，DBC里写`@0`。两者的start_bit含义完全相反：

| | Intel `@1` | Motorola `@0` |
|---|---|---|
| start_bit指的是 | **LSB**（最低位） | **MSB**（最高位） |
| 信号延伸方向 | 向高位线性延伸 | 按字节"锯齿"下降 |
| 在LE位编号下 | 一段**连续区间** | **不连续**，会折返 |

**"锯齿"是什么意思**：同一字节内位编号递减，走到该字节的bit0之后，跳到**下一字节**的bit7。

```
Motorola信号 start_bit=3, bit_length=12，按 MSB→LSB 展开成 LE 位编号：

  [3, 2, 1, 0,  15, 14, 13, 12,  11, 10, 9, 8]
   └─ byte[0] ─┘ └─── byte[1] ──┘ └─ byte[1] ─┘
              ↑
        到bit0停住，跳 +15 到下一字节的bit7
```

递推公式只有一行：`pos = pos + 15 if pos % 8 == 0 else pos - 1`

**关键推论**：既然多字节Motorola信号在LE编号下不连续，就**不能**用`lsb = msb - length + 1`这种线性算法。本项目原来正是这么写的，于是有个真bug：

```python
# 旧实现（错的）
msb_le = byte_idx * 8 + bit_in_byte
lsb = msb_le - signal.bit_length + 1      # ← start_bit=3, length=12 时算出 -8
mask = (1 << signal.bit_length) - 1
raw = (data_int >> lsb) & mask            # ← ValueError: negative shift count
```

`start_bit=3, bit_length=12` → `lsb = 3 - 12 + 1 = -8` → 负数移位直接崩。就算不崩（比如位长刚好不越界），读出来的也是错位的值。

**为什么之前一直没发现？** 因为旧样例`sample_powertrain.dbc`的14个信号**全是`@1`（Intel）**，Motorola那条分支从来没被执行过。补上BMS DBC才把它照出来——**测试数据的覆盖面，决定了代码的真实质量**。

修法改成逐位累积（`src/can_parser/can_decoder.py`的`_motorola_bit_positions()`）：

```python
raw = 0
for bit_pos in CANDecoder._motorola_bit_positions(signal.start_bit, signal.bit_length):
    raw = (raw << 1) | ((data_int >> bit_pos) & 1)
```

### 3.6 真车级BMS DBC样例：sample_bms_gbt38661.dbc

`data/dbc_files/sample_bms_gbt38661.dbc`，6条报文、26个信号，**全部29位扩展帧、全部Motorola大端**，模拟纯电动车电池管理系统。

| 报文 | ID | 主要内容 |
|------|-----|---------|
| `BMS_STATUS_01` | 0x18FF01F4 | SOC_Display、ChargePermission、FaultFlag_*、InsulationResistance、EstRemainingChargeTime |
| `BMS_VOLTAGE_01` | 0x18FF02F4 | PackVoltage、PackCurrent、MaxCellVoltage、MinCellVoltage |
| `BMS_TEMP_01` | 0x18FF03F4 | BatteryTemp、MinBatteryTemp、Max/MinTempCellNumber、TempProbeCount |
| `BMS_CHARGE_PARAM_01` | 0x18FF05F4 | MaxAllowCellVoltage、MaxAllowChargeCurrent、MaxAllowPackVoltage、MaxAllowTemp |
| `BMS_STOP_CHARGE_01` | 0x18FF06F4 | StopReason、StopFaultFlags |
| `CHARGER_STATUS_01` | 0x18FF0756 | ChargerOutputVoltage、ChargerOutputCurrent、ChargeMode |

**29位ID怎么拼出来的**（J1939规则）：

```
ID29 = Priority<<26 | DP<<24 | PF<<16 | PS<<8 | SA
       └3位优先级┘  └数据页┘ └─── PGN ───┘ └源地址┘

本项目取值：Priority=6, DP=0, PF=0xFF（J1939专有B格式，此时PS当组扩展用）
           SA: BMS=0xF4, CHARGER=0x56
```

DBC文本里按Vector约定，扩展帧ID要**或上`0x80000000`**，所以`BO_`行写的是`2432762356`这种大数。解析器必须先`_strip_extended_flag()`剥掉标记位，才能拿裸ID去查表——这一点在`CM_`和`VAL_`行里**同样适用**，漏掉就查不到（旧样例写裸ID所以从没暴露，见下文坑2）。

**⚠️ 必须如实说明的溯源边界**（面试最容易被追问穿的地方）：

| 元素 | 真实来源 |
|------|---------|
| 报文名与语义（BSM/BMV/BMT/BCP/BST/CCS） | GB/T 27930-2015 |
| 29位扩展ID / 250 kbit/s / Motorola字节序 | SAE J1939体系硬规定 |
| 故障诊断项设置 | 对应GB/T 38661-2020要求的诊断能力 |
| 安全阈值思路 | 参考GB 38031-2020（动力电池安全） |
| **具体PGN取值、起始位、位长、分辨率、偏移量** | **本项目工程建模，不是任何标准的原文** |

**GB/T 38661是功能与性能要求标准，它本身并不规定CAN报文布局，严格讲不存在"GB/T 38661的DBC"。** GB/T 27930全文付费，作者未能逐位核对。对外描述时应说"参照J1939规则和GB/T 27930报文语义自建了一份BMS通信矩阵"，而不是"这是国标DBC"——前者扎实，后者一问就穿。

**编码时踩的两个坑**（都已写成回归测试锁死）：

**坑1：`@0-`加负offset等于把符号编码了两次**

```
SG_ PackCurrent : 23|16@0- (0.05,-1600) ...   ← 错
SG_ PackCurrent : 23|16@0+ (0.05,-1600) ...   ← 对
```

J1939表示带符号量的正规写法是**无符号raw + 负offset**：充电时raw小（物理值为负），放电时raw大（物理值为正），零电流正好落在raw=32000。

如果再写`-`（二进制补码），解码器会对`raw >= 2^15`的值做符号扩展，同一个符号就被编码了两次：

| raw | 期望物理值 | `@0-`实际解出 |
|-----|-----------|--------------|
| 32768 | +38.40 A | **-3238.40 A** |
| 40000 | +400.00 A | **-2876.80 A** |
| 65535 | +1676.75 A | **-1600.05 A** |

也就是**放电电流一超过38.4 A，就会被读成几千安的负值**——这在真车上会直接触发误保护。更麻烦的是，最初的测试帧`1F 40 75 30 10 68 0F 3C`里PackCurrent恰好落在raw=0x7530=30000（下半区，不触发符号扩展），"测试通过"把bug掩盖了。**不覆盖边界的测试等于没测。**

**坑2：`CM_ BO_`和`VAL_`里的消息ID同样带扩展帧标记位**

`dbc_parser.py`原本只解析`CM_ SG_`（信号级注释），**`CM_ BO_`（消息级注释）在文件头docstring里写了却从没实现**，导致`MessageDef.comment`永远是空串；`VAL_`分支的`msg_id = int(val_match.group(1))`也没剥`0x80000000`，扩展帧报文的枚举值表根本查不到。

两个都是"注释说了、代码没做"的欠账，旧样例用裸ID + 无报文注释，所以一直看不出来。补了`_RE_CM_BO`正则和`_strip_extended_flag()`调用后修好。

**教训**：一份新数据的价值往往不在数据本身，而在于它把老代码里"从没被执行过的分支"全照了一遍。这也是为什么作品集项目该主动造边界数据，而不是只喂happy path。

---

## 第四章 P1 CAN解析器实战

### 4.1 DBC解析器(dbc_parser.py)

**目标**：读取DBC文本文件，解析出所有消息和信号的定义。

**核心技术**：正则表达式(regex)

```python
import re

# BO_行的正则模式
_RE_BO = re.compile(
    r"^BO_\s+(\d+)\s+(\w+)\s*:\s*(\d+)\s+(\w+)"
)
#          ↑ID    ↑名称      ↑DLC   ↑发送节点

# 匹配示例
line = "BO_ 1536 ENGINE_DATA_01: 8 Vector__XXX"
match = _RE_BO.match(line)
if match:
    frame_id = int(match.group(1))    # 1536
    name = match.group(2)             # "ENGINE_DATA_01"
    dlc = int(match.group(3))         # 8
    transmitter = match.group(4)      # "Vector__XXX"
```

**正则速查**：
| 符号 | 含义 | 示例 |
|------|------|------|
| `\d+` | 一个或多个数字 | 匹配1536 |
| `\w+` | 一个或多个字母/数字/下划线 | 匹配ENGINE_DATA_01 |
| `\s+` | 一个或多个空白字符 | 匹配空格/tab |
| `\s*` | 零个或多个空白字符 | 可选空白 |
| `(...)` | 捕获组，提取匹配内容 | group(1)取第一个括号内容 |
| `^` | 行首锚定 | 确保从行首开始匹配 |

**扩展帧ID的标记位**：29位扩展帧在DBC文本里按Vector约定要**或上`0x80000000`**（十进制2147483648）。所以`BO_`行的第一个数字可能是`2432762356`这种大数，解析后必须先剥标记位：

```python
EXTENDED_ID_FLAG = 0x80000000

@staticmethod
def _strip_extended_flag(raw_id: int) -> tuple[int, bool]:
    """返回 (裸ID, 是否扩展帧)"""
    if raw_id & DBCParser.EXTENDED_ID_FLAG:
        return raw_id & ~DBCParser.EXTENDED_ID_FLAG, True
    return raw_id, False
```

**关键陷阱：`CM_`和`VAL_`行里的消息ID同样带这个标记位。** 早期实现只在`BO_`行剥了标记，`CM_ BO_`（消息级注释）压根没解析，`VAL_`（枚举值表）也没剥标记 → 结果`MessageDef.comment`永远是空串、扩展帧报文的枚举值查不到。因为旧样例用的是11位标准帧裸ID，这两个问题一直没暴露，换成29位扩展帧的BMS DBC才照出来。

教训和3.5节那个大端bug是同一个：**一条从没被测试数据走过的分支，等于没实现。**

### 4.2 CAN解码器(can_decoder.py)

**核心算法**：`_extract_signal()` —— 从原始字节中提取一个信号的值

```python
@staticmethod
def _extract_signal(data: bytes, signal: SignalDef) -> int:
    # Step 0: 空数据或非法位长直接返回0（负移位会抛 ValueError）
    if len(data) == 0 or signal.bit_length <= 0:
        return 0

    # Step 1: 把整个数据转为小端整数
    data_int = int.from_bytes(data, byteorder="little")
    mask = (1 << signal.bit_length) - 1

    if signal.byte_order == "little_endian":
        # Step 2a: Intel —— start_bit 就是 LSB，信号连续，一次移位+掩码搞定
        raw = (data_int >> signal.start_bit) & mask
    else:
        # Step 2b: Motorola —— 位不连续，必须逐位累积（见 3.5 节）
        raw = 0
        for bit_pos in CANDecoder._motorola_bit_positions(
            signal.start_bit, signal.bit_length
        ):
            raw = (raw << 1) | ((data_int >> bit_pos) & 1)

    # Step 3: 有符号数符号扩展
    if signal.value_type == "-":
        sign_bit = 1 << (signal.bit_length - 1)
        if raw & sign_bit:
            raw -= 1 << signal.bit_length

    return raw
```

**图解 Step 2a**（Intel，以12位信号、start_bit=4为例）：
```
data_int (LE): ...xxxx BBBB AAAA xxxx    (A=bit4-7, B=bit8-11)

右移4位:       ...xxxx xxxx BBBB AAAA    ← lsb对齐到bit0
掩码0xFFF:     ...0000 0000 BBBB AAAA    ← 只保留12位
结果:          BBBB AAAA                  ← 12位原始值
```

**为什么 Step 2b 不能也用一次移位**：Motorola 的位在 LE 编号下是锯齿状的（`3,2,1,0 → 15,14,13,12 → 11,10,9,8`），不是一段连续区间。旧版硬套 `lsb = msb_le - bit_length + 1`，`start_bit=3, bit_length=12` 时算出 `lsb = -8`，直接 `ValueError: negative shift count`。完整推导见 **3.5 节**。

**Step 3 的符号扩展什么时候该做**：只有 `value_type == "-"`（DBC 里写 `@0-`/`@1-`）才做。像 J1939 的电流信号那种"无符号 raw + 负 offset"（`@0+` 配 `(0.1,-800)`）**不能**加 `-`，否则符号被编码两次，raw ≥ 32768 全部读成负值。这个坑的实测数据见 **3.6 节坑1**。

### 4.3 VirtualECU虚拟ECU

**设计思想**：没有真实硬件也能测试整个系统。VirtualECU模拟真实ECU的行为：

```python
class VirtualECU(CANDataSource):
    # 5种驾驶场景
    # idle: 怠速, accel: 加速, decel: 减速, charge: 充电, mixed: 混合
    
    # 物理模型
    # - 发动机转速: 怠速800rpm ± 波动
    # - 冷却液温度: 冷启动25°C → 工作温度90°C (一阶滞后)
    # - SOC: 库仑计数法 dSOC = I × dt / Capacity
    # - 所有信号叠加高斯噪声
```

**一阶滞后平滑**（模拟热惯性）：
```python
# 新值不会瞬间到达目标值，而是逐渐逼近
alpha = dt / (tau + dt)    # tau=时间常数
smoothed = alpha * target + (1 - alpha) * smoothed_prev
```

**库仑计数SOC估算**：
```python
# SOC变化量 = 电流 × 时间 / 电池容量
delta_soc = current * dt / capacity_ah / 3600
soc += delta_soc
```

---

## 第五章 P2 数据管道

### 5.1 Pub/Sub消息模型

**通俗比喻**：
- **Publisher**(发布者) = 快递寄件人，把包裹送到分拣中心
- **Broker**(消息代理) = 分拣中心，按地址分发
- **Subscriber**(订阅者) = 收件人，登记自己想要的地址
- **Topic**(主题) = 收件地址，支持通配符

```python
# 发布
publisher.publish_decoded(vehicle_id="EV001", decoded_frame=frame)
# → topic: "vehicle/EV001/can/decoded"

# 订阅
subscriber.subscribe("vehicle/EV001/#")  # # = 匹配任意层级
# 能收到 vehicle/EV001/can/decoded 和 vehicle/EV001/alert
```

**项目中的InProcessBroker**用Python `queue.Queue`模拟MQTT，线程安全，无需安装任何外部服务。

### 5.2 SQLite时序存储

```python
# 建表语句
CREATE TABLE signals (
    timestamp REAL,
    vehicle_id TEXT,
    message_name TEXT,
    signal_name TEXT,
    value REAL,
    unit TEXT,
    raw_value INTEGER
);

# 复合索引加速查询
CREATE INDEX idx_signal_query ON signals(vehicle_id, signal_name, timestamp);
```

**WAL模式**：Write-Ahead Logging，写入不阻塞读取，适合实时数据场景。

**批量写入**：攒够500条再INSERT，比逐条插入快几十倍。

```python
# 缓冲队列
self._buffer = []
if len(self._buffer) >= self.batch_size:
    self._flush()  # 批量INSERT
```

### 5.3 查询API

```python
api = DataQueryAPI(store)

# 按时间范围+信号名查询
results = api.query_signals(
    vehicle_id="EV001",
    signal_names=["EngineSpeed", "BatteryVoltage"],
    start_time=t0,
    end_time=t1,
    limit=1000
)

# 统计摘要
summary = api.get_signal_summary("EV001", "BatteryVoltage", t0, t1)
# → {"min": 380.2, "max": 402.1, "avg": 395.6, "count": 500}
```

---

## 第六章 P3 AI异常检测

### 6.1 规则引擎(Rule Engine)

**为什么先做规则再做AI？** 在车辆功能安全(ISO 26262)中，确定性规则是ASIL等级的基础。ML只是辅助层。

三种规则类型：

| 规则 | 原理 | 例子 |
|------|------|------|
| ThresholdRule | 值超出[min,max] | MaxCellVoltage > 4.2V |
| RateOfChangeRule | 变化率超限 | SOC 1秒内跳变 > 5% |
| ConsistencyRule | 多信号逻辑矛盾 | PackVoltage ≠ ΣCellVoltage |

```python
# 创建规则
rules = [
    ThresholdRule("MaxCellVoltage", lower=2.5, upper=4.2),
    ThresholdRule("BatteryTemp", lower=-40, upper=55),
    RateOfChangeRule("SOC", max_rate=5.0),  # 每秒最多变化5%
]

# 检查
engine = RuleEngine(rules)
results = engine.check_all("MaxCellVoltage", 4.35, timestamp=10.0)
# → [AnomalyResult(is_anomalous=True, score=0.375, reason="exceeds upper limit")]
```

### 6.2 滑动窗口特征工程

**目的**：把单个数据点变成一个"窗口"的统计特征，捕捉趋势和波动。

```python
# window_size=50, step_size=10
# 每收到10个新数据点，输出一次8维特征向量

features = [mean, std, min, max, range, trend, skewness_proxy, zscore_latest]
```

**O(1)增量计算**：不需要每次重算整个窗口。

```python
# 维护running sum和sum of squares
self._sum += new_value - old_value    # 滑出旧值，滑入新值
mean = self._sum / window_size        # O(1)得到均值
```

### 6.3 Isolation Forest

**原理**：随机选特征、随机选切分点，构建隔离树。异常点因为"与众不同"，更容易被少量切分就孤立出来（路径短）。

```python
from sklearn.ensemble import IsolationForest

model = IsolationForest(n_estimators=100, contamination=0.05)
model.fit(feature_matrix)
scores = model.decision_function(new_features)  # 越小越异常
```

**项目中的融合策略**：
```
final_score = rule_weight × rule_score + ml_weight × ml_score
             (0.6)                        (0.4)

AlertLevel:
  score < 0.3 → NORMAL
  0.3 ≤ score < 0.6 → WARNING
  score ≥ 0.6 → CRITICAL
```

---

## 第七章 P4 Dashboard集成

### 7.1 Pipeline编排

PipelineOrchestrator把P1-P3串联起来：

```
VirtualECU.stream() → CANDecoder.decode() → MqttPublisher.publish()
                                                    ↓
                                          InProcessBroker
                                                    ↓
                                          MqttSubscriber
                                                    ↓
                                    TimeSeriesStore.insert()
                                                    ↓
                                    AnomalyScorer.evaluate()
                                                    ↓
                                    alerts table (if anomalous)
```

### 7.2 Streamlit仪表盘

Streamlit是纯Python的Web框架，不需要写HTML/CSS/JS：

```python
import streamlit as st

st.title("车辆健康监控平台")
selected_signal = st.selectbox("选择信号", signal_list)
df = api.query_signals(signal_names=[selected_signal])
st.line_chart(df.pivot(index="timestamp", columns="signal_name", values="value"))
```

---

## 第八章 P5 UDS诊断协议

### 8.1 什么是UDS？

UDS(Unified Diagnostic Services, ISO 14229)是车载诊断的国际标准协议。诊断仪(Tester)和ECU之间通过请求-响应通信：

```
Tester → ECU:  [SID] [SubFunction] [Data...]    (请求)
ECU → Tester:  [SID+0x40] [Data...]             (正响应)
ECU → Tester:  [0x7F] [SID] [NRC]               (负响应)
```

### 8.2 会话状态机

```
         ┌──────────┐
         │ DEFAULT  │ ← 上电默认
         │ (0x01)   │
         └────┬─────┘
              │ 0x10 02
         ┌────▼─────┐
         │PROGRAMMING│ ← 刷写用
         │ (0x02)    │
         └────┬─────┘
              │ 0x10 03
         ┌────▼─────┐
         │ EXTENDED │ ← 读写DTC、安全访问
         │ (0x03)   │
         └──────────┘
```

某些服务(如ClearDTC、SecurityAccess)只在Extended会话下可用。

### 8.3 Seed-Key安全访问

```
Tester: 0x27 01          → 请求种子(level 1)
ECU:    0x67 01 [seed]   → 返回种子(4字节)
Tester: 0x27 02 [key]    → 发送密钥(key = seed XOR 0xA5A5A5A5)
ECU:    0x67 02          → 解锁成功
```

### 8.4 DTC状态位掩码

每个DTC有一个8位状态字节，每位含义不同：

```
Bit 0: testFailed        (本次测试失败)
Bit 1: testFailedThisOperationCycle
Bit 2: pendingDTC        (待定故障)
Bit 3: confirmedDTC      (确认故障) ← 最重要
Bit 4: testNotCompletedSinceLastClear
...
```

用IntFlag枚举操作：
```python
class DTCStatus(IntFlag):
    TEST_FAILED = 0x01
    PENDING = 0x04
    CONFIRMED = 0x08

status = DTCStatus.CONFIRMED | DTCStatus.TEST_FAILED
if DTCStatus.CONFIRMED in status:
    print("确认故障")
```

---

## 第九章 P6 实车与云端对接

### 9.1 为什么要有「适配层」：可替换性设计

P1 到 P5 全程用 `VirtualECU` 造数据、用 `InProcessBroker` 传消息，一行真实硬件代码都没有。
但主循环、管道编排、看板**从头到尾没为这件事改过一行** —— 因为 P1 就把接口定死了：

```python
# src/can_capture/base.py
class CANDataSource(ABC):
    @abstractmethod
    def open(self) -> None: ...
    @abstractmethod
    def close(self) -> None: ...
    @abstractmethod
    def stream(self) -> Iterator[CANFrame]: ...
```

于是同一份消费代码可以挂三种数据源，P6 只是把第三种补上：

| 实现 | 用途 | 依赖 |
|------|------|------|
| `VirtualECU` | 开发/演示，5 工况 + 3 故障注入 | 零依赖 |
| `LogReplayer` | 回归测试，回放 CSV/Parquet 历史日志 | pyarrow（可选） |
| `CANBusReader` | **P6 新增**：实车 / OBD-II / CAN 分析仪 | python-can |

**📌 项目代码对照** (`src/can_capture/__init__.py`)：模块 docstring 从 P1 起就写了
「`CANBusReader`: python-can适配层，对接真实OBD-II/CAN分析仪」，但 `__all__` 里一直没有它。
P6 的第一件事不是写新功能，而是**把文档里承诺过的东西兑现** —— 这种「文档先行、实现补位」的
欠账在长期项目里很常见，识别它的方法是 grep 类名，看命中数是不是全在注释里。

### 9.2 CANBusReader：把 python-can 包成项目自己的形状

python-can 支持 22 种 interface（`can.VALID_INTERFACES` 实测），从几十块的 USB-CAN
到 Vector 专业设备都在里面。适配层要解决三个问题：

**① 惰性 import，别让可选依赖变成硬依赖**

```python
@staticmethod
def _require_can() -> Any:
    try:
        import can
    except ImportError:
        raise ImportError(
            "python-can is required for real CAN bus capture: pip install python-can"
        )
    return can
```

没装 python-can 的人照样能 `import can_capture`、跑仿真、跑测试 —— 这是本项目从 P1
贯穿到 P6 的原则：**只有 numpy 是顶层硬依赖**，其余全部惰性导入 + 给可读的安装提示。

**② 四级错误提示，让最常见的错最先被说清楚**

`open()` 里的检查顺序是刻意的，报错优先级 = 用户犯错概率：

| 顺序 | 报错 | 典型场景 |
|------|------|---------|
| 1 | `ImportError: pip install python-can` | 没装库 |
| 2 | `ValueError: 未知的 CAN interface 'xxx'` + 列出 22 个合法名 | 接口名手误 |
| 3 | `ValueError: 必须显式指定 channel` + 列出默认值对照 | 用了 etas/ixxat 这类无默认通道的接口 |
| 4 | `RuntimeError: 初始化失败` + 原始异常 | 设备没插、串口被占用 |

`DEFAULT_CHANNELS` 表放在**适配层而不是脚本里**，就是为了保住这个顺序 —— 一开始把兜底
写在 `scripts/can_capture.py`，结果 `--interface bogus_iface` 报出来的是「没有默认通道」，
把最该提示的「接口名写错了」盖住了。

**③ `data` 必须复制成 `bytes`**

```python
data=bytes(msg.data),  # python-can 给的是 bytearray
```

`can.Message.data` 实测是 `bytearray` 不是 `bytes`。有些驱动会**复用同一块缓冲区**，
如果不复制，之前 yield 出去的帧会被后面的帧悄悄改写 —— 这种 bug 在单步调试时永远复现不了，
因为一停下来缓冲区就不动了。

**④ 采集时长必须用单调时钟，而且要压在 recv 上**

```python
deadline = None if self.duration is None else time.monotonic() + self.duration
...
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        break
    timeout = min(self.recv_timeout, remaining)   # 别让 recv 睡过头
    msg = bus.recv(timeout=timeout)
```

两个坑：
- 用 `time.time()` 会被 NTP 校时拨动，长时间采集可能提前结束或永不结束 → 用 `monotonic()`
- **时长检查不能写在 `for frame in source.stream():` 循环体里**。原来的 `scripts/can_capture.py`
  就是这么写的，仿真 ECU 每周期必产帧所以从来没暴露；接真实总线时只要总线上没有报文，
  循环体一次都不执行，`--duration 2` 就变成永久阻塞。所以 deadline 必须下沉到适配层。

### 9.3 MqttBroker：从进程内队列到真实 broker

`mqtt_bridge.py` 的模块 docstring 从 P2 起就写着「提供进程内MQTT模拟器和真实paho-mqtt
适配器的统一接口……部署时切换到真实broker只需改配置」，但真实适配器一直不存在。P6 补上
`mqtt_real_broker.py`，与 `InProcessBroker` 实现同一个 `MessageBroker` ABC：

```python
# 单机开发
PipelineOrchestrator(InProcessBroker(), store)
# 云端部署 —— 只换这一个实参
PipelineOrchestrator(MqttBroker(host="mqtt.example.com", port=1883), store)
```

**① paho-mqtt 1.x / 2.x 双兼容**

2.0 是不兼容升级：`Client()` 第一个参数变成了强制的 `callback_api_version`，回调签名也多了一个
`properties`。用探测而不是版本判断来兼容：

```python
callback_api_version = getattr(mc, "CallbackAPIVersion", None)
if callback_api_version is not None:          # 2.x
    self._api_version = 2
    self._client = mc.Client(callback_api_version=callback_api_version.VERSION2, ...)
else:                                         # 1.x
    self._api_version = 1
    self._client = mc.Client(client_id=..., ...)
```

回调统一用 `*args` 接，因为**两代形态下 `args[1]` 恰好都是结果码**：
1.x 是 `on_connect(client, userdata, flags, rc)`，2.x 是 `on_connect(client, userdata, flags, reason_code, properties)`。

**② 重连后必须自己重放订阅**

```python
def _on_connect(self, client, userdata, *args):
    ...
    self._resubscribe()      # paho 重连后 broker 不会替你恢复订阅
```

这是真实 broker 与进程内队列最本质的区别：`InProcessBroker` 的订阅表在自己内存里，
永远不丢；而 MQTT 的订阅状态在 broker 上，网络一断就没了。不重放的话，掉线一次就
**永久收不到数据，而且不报错** —— 这类静默失效在车联网场景里比崩溃危险得多。

同理，`reconnects` 计数不能用 `was_connected = self._connected` 判断：paho 的重连序列是
`on_disconnect → on_connect`，进 `_on_connect` 时 `_connected` 已经被置回 False 了，
计数器永远是 0。要单独维护 `_ever_connected`。

**③ 失败语义对齐，上层代码才不用改**

`InProcessBroker.publish()` 在队列满时 `_stats["dropped"] += 1` 然后返回，不抛异常。
`MqttBroker.publish()` 在未连接时也照做：

```python
if self._client is None or not self._connected:
    self._stats["dropped"] += 1
    return
```

顺带一个陷阱：**不要调用 `MQTTMessageInfo.is_published()`**。未连接时它会抛
`RuntimeError: Message publish failed: The client is not currently connected.`，
而我们要的恰恰是「未连接时安静地计入 dropped」。

**④ 启动要「连不上就失败」，不要「连不上就静默丢数据」**

```python
if not self._connect_event.wait(timeout=self.connect_timeout):
    self.stop()
    raise ConnectionError(...)
```

`connect_async` + `loop_start` 是非阻塞的，不等待的话 `start()` 会立刻返回成功，
然后所有消息静默进 dropped。部署时这种「看起来在跑其实一条没发出去」最难查。

### 9.4 测试策略：四层，让「没装依赖」也是一种被测状态

`tests/test_mqtt_real_broker.py` 46 个用例分四层，`tests/test_can_bus_reader.py` 26 个同构：

| 层 | 门控 | 测什么 |
|----|------|--------|
| 纯函数 | 无 | `_reason_is_success` 对 int / ReasonCode / None / 垃圾输入的判定 |
| **缺依赖** | 无（任何环境都跑） | `sys.modules` 里塞 `None` 模拟没装库，断言给出 `pip install xxx` 提示 |
| 测试替身 | `skipUnless(HAS_PAHO)` | `FakePahoClient` 驱动回调，覆盖重连、重订阅、错误帧、并发 |
| **真 TCP** | `skipUnless(HAS_AMQTT and HAS_PAHO)` | 进程内起 amqtt broker，走完整 MQTT 协议栈 |

第二层是最容易被跳过、但最有价值的一层：它保证**裸环境 `python -m unittest` 不会因为
ImportError 崩掉**，而是 skip 掉 34 个用例、剩下 124 个照跑。

```python
@contextlib.contextmanager
def fake_paho(api_version=2):
    paho = types.ModuleType("paho"); paho.__path__ = []
    mc = types.ModuleType("paho.mqtt.client")
    if api_version == 2:
        mc.CallbackAPIVersion = SimpleNamespace(VERSION1=..., VERSION2=...)
    with mock.patch.dict(sys.modules, {"paho": paho, "paho.mqtt": ..., "paho.mqtt.client": mc}):
        yield mc
```

第四层的真 TCP 用例有个必须绕开的死锁：**amqtt 不能和 paho 跑在同一个线程的同一个
event loop 里**。paho 的 `connect_async` + `Event.wait()` 是同步阻塞调用，而 amqtt 处理
CONNECT 报文依赖 asyncio loop 转起来 —— 同线程就是互相等待，5 秒后超时报
`ConnectionError: 5.0s 内未能连上 MQTT broker`，看起来像连接失败，其实是自己把自己锁死了。

```python
def _run(self):
    loop = asyncio.new_event_loop()          # 独立线程 + 独立事件循环
    asyncio.set_event_loop(loop)
    loop.run_until_complete(self.broker.start())
    self.ready.set()                          # threading.Event 通知主线程
    loop.run_until_complete(self.stop_event.wait())
    loop.run_until_complete(self.broker.shutdown())
```

### 9.5 P6 踩坑记录

| 坑 | 现象 | 根因与修法 |
|----|------|-----------|
| `--duration` 死等 | 静默总线上 `--duration 2` 挂死 90s | 时长检查写在 for 循环体内；下沉到适配层用 monotonic deadline |
| 报错优先级错位 | 接口名写错却提示「没有默认通道」 | 默认通道表从脚本移进 `CANBusReader.DEFAULT_CHANNELS` |
| `reconnects` 恒为 0 | 重连统计不涨 | `on_disconnect` 先把 `_connected` 置 False；改用 `_ever_connected` |
| 主动 stop 弄脏 `last_error` | 正常关闭后显示「disconnected: 0」 | `on_disconnect` 里只在原因码非 0 时记录 |
| `assertGreater(uptime, 0.0)` 偶发失败 | Windows 上刚 start 完 uptime 是 0.0 | `time.monotonic()` 精度约 15.6ms；改 `assertGreaterEqual` |
| `publish_alert` 不计数 | `messages_published` 少算所有告警 | **既存 bug**，P6 测试顺带抓出；补 `self._msg_count += 1` |
| amqtt 降级 websockets | streamlit 的 websockets 17.4 → 15.0.1 | amqtt 硬 pin；实测 streamlit 要求 `<18,>=12.0.0`，15.0.1 两边都满足 |
| Windows 控制台崩溃 | demo 脚本 print ✅ 直接 `UnicodeEncodeError` | **既存 bug**；入口处 `sys.stdout.reconfigure(encoding="utf-8")` |

最后两条值得单独说：amqtt 只是测试依赖，却因为硬 pin 影响了运行时依赖树 —— 所以它被
单独放进 `testbroker` extra，而不是塞进 `dev`。**依赖分组不是按「开发时要不要」分，
是按「谁会被它连累」分。**

---

## 第十章 UDS over CAN：把诊断协议搬上总线（ISO 15765-2）

> 本章对应 `src/uds_protocol/isotp.py` + `src/uds_protocol/can_transport.py` + `scripts/uds_over_can_demo.py`，共 114 个新用例（isotp 80 + uds_over_can 34）。

### 10.1 为什么 UDS 需要传输层

第八章的 UDS 是**进程内直连**：`UdsClient.send()` 直接调 `self.ecu.process_request(raw)`，一来一回都在同一个 Python 进程里，字节数组直接传递。这在演示协议逻辑时很方便，但真车上不成立。

真车上诊断仪和 ECU 是两块独立的硬件，中间只有一条 CAN 总线。而经典 CAN 一个帧的数据场**最多 8 字节**。UDS 报文动辄几十字节：

| 报文 | 长度 | 能否塞进一个 CAN 帧 |
|------|------|-------------------|
| `3E 00`（TesterPresent） | 2 | ✅ 能 |
| `22 F1 90`（读 VIN 请求） | 3 | ✅ 能 |
| `62 F1 90 + 17字节VIN`（VIN 响应） | 20 | ❌ 不能 |
| `59 02 FF + 4条DTC×4字节`（DTC 列表） | 19 | ❌ 不能 |

所以 ISO 14229（UDS 应用层）下面必须垫一层 **ISO 15765-2（CAN 传输层，业界通称 ISO-TP / CAN-TP）**，负责把长报文切片、传输、重组。这就是本章要手写的东西。

诊断地址按 OBD-II 惯例分工：

```
诊断仪 (Tester) ──── 0x7E0 ────▶ ECU
诊断仪 (Tester) ◀─── 0x7E8 ───── ECU
（0x7DF 是功能寻址，一条请求同时发给所有 ECU；本项目暂未实现）
```

### 10.2 四种帧型：PCI 就是第一个字节的高 4 位

ISO-TP 把每个 CAN 帧的第一个字节（或前两个）叫 **PCI（Protocol Control Information）**，高 4 位是帧型：

| 帧型 | 高4位 | 名字 | 作用 |
|------|-------|------|------|
| `0x0_` | 0 | **SF** Single Frame | 报文 ≤ 7 字节，一帧装完 |
| `0x1_` | 1 | **FF** First Frame | 多帧报文的**第一帧**，带总长度 |
| `0x2_` | 2 | **CF** Consecutive Frame | 多帧报文的**后续帧**，带序号 |
| `0x3_` | 3 | **FC** Flow Control | 接收方回给发送方的**流控帧**，带块大小和间隔 |

以「读 VIN」为例，21 字节的响应在线上长这样（实测 `describe_frame` 输出）：

```
诊断仪 → ECU : 04 22 00 F1 90                    SF   长度=4，载荷 22 00 F1 90
ECU → 诊断仪 : 10 15 62 00 F1 90 4C 53           FF   总长=0x015=21，本帧带前 6 字节
诊断仪 → ECU : 30 00 00                          FC   CTS，BS=0（一次全发），STmin=0
ECU → 诊断仪 : 21 56 41 55 32 31 38 30           CF   SN=1，7 字节
ECU → 诊断仪 : 22 4E 32 31 32 33 34 35           CF   SN=2，7 字节
ECU → 诊断仪 : 23 36 00 00 00 00 00              CF   SN=3，1 字节有效 + 填充
```

**1 个 FF + 3 个 CF = 4 个数据帧**，加 1 个 FC，一共 6 帧才传完 21 字节。这就是「分段传输」的实际代价。

### 10.3 那个把 CAN-FD 单帧打成流控帧的 bug

写 `isotp.py` 时踩了一个非常有代表性的坑，值得单独讲。

SF 的 PCI 是 `0x0L`，低 4 位存长度。经典 CAN 数据场 8 字节，减去 1 字节 PCI 只剩 7 字节容量，`L` 最大 7，4 位够用。但 **CAN-FD 数据场最大 64 字节**，单帧能装 63 字节，4 位就装不下了。

我最初的实现是 `bytes([total]) + payload`，在 CAN-FD 下 `total = 63` 时：

```python
bytes([63])[0] >> 4  ==  0x3F >> 4  ==  0x3   # ← 帧型变成了 FLOW_CONTROL！
```

**一个 63 字节的单帧，被对端当成流控帧解析了。** 测试报的错也很误导人：

```
IsoTpProtocolError: 接收侧收到了流控帧(FC)；FC 属于发送流程，应交给 handle_flow_control()
```

看错误信息会以为是测试写错了——把 FC 喂给了 `feed()`。实际是**编码侧根本没生成 SF**。

ISO 15765-2:2016 §8.1 给的解法是**转义形态**：载荷超过 15 字节时，首字节写 `0x00`（低 4 位为 0 表示「长度在下一字节」），第二字节存真实长度。

```python
if total <= SF_DL_ESCAPE_LIMIT:      # 0x0F
    return self._pad(bytes([total]) + payload)          # 常规：PCI 低 4 位就是长度
return self._pad(bytes([0x00, total]) + payload)        # 转义：首字节 0x00 + 第二字节长度
```

解码侧对应地要判断：

```python
length = frame[0] & 0x0F
pci_len = 1
if length == 0:                       # 转义形态
    if len(frame) < 2:
        raise IsoTpProtocolError("...首字节为 0x00（转义形态）但缺少第二字节的长度")
    length = frame[1]
    pci_len = 2
    if length == 0:
        raise IsoTpProtocolError("...单帧长度为 0")
    if length <= SF_DL_ESCAPE_LIMIT:
        raise IsoTpProtocolError(f"...用转义形态却只声明 {length} 字节，≤15 应当用 1 字节 PCI")
```

注意最后那个校验：**用转义形态却声明 ≤15 字节是违规的**，必须拒收，否则同一份报文有两种合法编码，对端实现不一致时就会出现幽灵 bug。

`single_frame_capacity` 也随之改成取两种形态的较大值：

```python
one_byte_pci = min(SF_DL_ESCAPE_LIMIT, self.max_frame_len - 1)   # 经典 CAN → 7
two_byte_pci = self.max_frame_len - 2                            # CAN-FD → 62
if two_byte_pci > one_byte_pci and two_byte_pci > SF_DL_ESCAPE_LIMIT:
    return two_byte_pci
return one_byte_pci
```

所以 CAN-FD 的单帧容量是 **62 而不是 63**——那 2 字节 PCI 占掉了两格，63 字节的载荷必须走多帧。

> **教训**：位布局约束比数值上限约束更容易漏。写 `bytes([total])` 时脑子里想的是「total ≤ 63 能塞进一个字节」，但协议规定的是「低 4 位是帧型，只有低 4 位能放长度」。**能塞进去 ≠ 能正确表达。**

### 10.4 流控：BS 与 STmin

FC 帧的三个字段：

```
30  00  00
│   │   └── STmin：两帧之间的最小间隔
│   └────── BS (Block Size)：一次允许发多少 CF，0 = 不限制、一口气全发
└────────── 0x30 = FC + CTS（Continue To Send）
```

status 还有两个值：`0x31` WAIT（我还没准备好，等着）和 `0x32` OVERFLOW（你发的太大，我装不下，放弃）。

**STmin 的编码是分段的**，这是标准里容易看漏的细节：

| 原始值 | 含义 |
|--------|------|
| `0x00`–`0x7F` | 0–127 **毫秒** |
| `0x80`–`0xF0` | 保留，实现自定义 |
| `0xF1`–`0xF9` | 100–900 **微秒**（注意单位变了！） |
| `0xFA`–`0xFF` | 保留 |

```python
@staticmethod
def st_min_to_seconds(raw: int) -> float:
    if raw <= 0x7F:
        return raw / 1000.0
    if 0xF1 <= raw <= 0xF9:
        return (raw - 0xF0) * 0.0001
    return 0.127          # 保留值，保守地当成最大的 127ms
```

`BS > 0` 时接收方要**数着 CF 帧**，收满一块就再发一个 FC。这里也有个坑：我最初写的是

```python
received_in_block = len(self._rx_buffer) // cap        # ❌
if received_in_block % self.config.block_size == 0: ...
```

**整数除法在 FF 载荷不是 cap 整数倍时会算错**（FF 只带 6 字节，CF 带 7 字节，两者不同）。改成独立计数器才对：

```python
if self.config.block_size > 0:
    self._rx_cf_in_block += 1
    if self._rx_cf_in_block >= self.config.block_size:
        self._rx_cf_in_block = 0
        self._rx_fc_pending = self._build_flow_control(FLOW_STATUS_CTS)
```

**收到 WAIT 时怎么办？** `handle_flow_control()` 返回 `False`，调用方**不推进**发送、也**不重置 deadline**，原地继续等。这里有个工程上的权衡：如果 ECU 一直回 WAIT，诊断仪会一直等到 `p2_timeout` 才报错。对演示脚本够用，但量产诊断仪应该单独给 WAIT 计数设上限。

### 10.5 分层：让协议逻辑不碰硬件

`isotp.py` 有一条硬约束：**不 import python-can、不做任何 I/O、不 sleep**。它是一个纯字节状态机：

```python
feed(frame: bytes) -> bytes | None            # 喂进一帧，返回完整载荷或 None
take_flow_control() -> bytes | None           # 取出待发的流控帧
start_send(payload: bytes) -> bytes           # 开始发送，返回第一帧
handle_flow_control(frame: bytes) -> bool     # 处理对端的 FC
pending_consecutive_frames() -> list[bytes]   # 拿到当前窗口内该发的 CF
```

收发这件事交给 `CanLink` 抽象：

```python
class CanLink(ABC):
    @abstractmethod
    def send_frame(self, arb_id: int, data: bytes, is_extended: bool = False) -> None: ...
    @abstractmethod
    def recv_frame(self, timeout: float) -> tuple[int, bytes, bool] | None: ...
    def drain(self, timeout: float = 0.0) -> None: ...
```

**为什么返回 `tuple[int, bytes, bool]` 而不是复用 `CANFrame`？** 因为 `CANFrame` 在 `can_capture` 包里，而 `uds_protocol` 不该反向依赖它——否则单独用 UDS 协议栈就得把 python-can 一起装上。一个三元组把耦合切断，代价只是调用处多写一次解包。

于是同一个协议栈有了两种链路实现：

| 实现 | 用途 | 需要硬件吗 |
|------|------|-----------|
| `CanBusReaderLink` | 包住 `CANBusReader`，走真实 CAN | 要 |
| `QueueLink`（测试里的替身） | 两个 `queue.Queue` 背靠背 | 不要 |

**80 个 isotp 用例 + 29 个 in-process 传输用例，全部裸环境可跑**，靠的就是这个分层。

#### UdsTransport：结构化类型让 UdsClient 零改动

`UdsClient` 原本写死了 `def __init__(self, ecu: EcuSimulator)`。要换成走 CAN，最笨的办法是加一堆 `if`。这里用了 `typing.Protocol`：

```python
@runtime_checkable
class UdsTransport(Protocol):
    def process_request(self, raw: bytes) -> bytes: ...
```

只要一个对象有 `process_request(raw: bytes) -> bytes` 这个方法，它就**是**一个 `UdsTransport`——不需要继承、不需要注册。`EcuSimulator` 本来就有这个方法（`ecu_simulator.py:75`，docstring 还写着「对应真实ECU中CAN TP接收后的处理流程」，说明原作者早留了口子），`UdsCanTransport` 也实现同样签名，于是：

```python
client = UdsClient(EcuSimulator())                          # 进程内直连，教学用
client = UdsClient(UdsCanTransport(CanBusReaderLink(reader)))  # 走真实 CAN
```

**`UdsClient` 里除了构造签名，一行业务代码都没改。** 这就是结构化类型（duck typing 的静态版本）的价值：接口由「行为」定义，不由「血缘」定义。

为了不破坏既有示例，构造里同时留了 `self.ecu = transport` 这个别名。

#### 两侧的角色差别

| | 诊断仪侧 `UdsCanTransport` | ECU 侧 `UdsEcuCanNode` |
|---|---|---|
| 谁先发 | **主动**发请求 | **被动**收请求 |
| config | `tx_id=0x7E0, rx_id=0x7E8` | 传诊断仪的配置，内部 `.swapped()` 自动对调 |
| 主要方法 | `process_request(raw) -> bytes` | `handle_one(timeout) -> bool` / `serve(duration, stop_event) -> int` |
| 超时含义 | P2 超时（等响应） | N_Cr 超时（等下一帧） |

`UdsCanTransport.process_request()` 的骨架：

```python
self.tp.reset()
self._last_trace = []
self.link.drain(timeout=0.0)              # ← 清掉上一轮超时残留的帧
first = self.tp.start_send(raw)
self._send(first, "SF/FF")
deadline = time.monotonic() + self.p2_timeout
while response is None:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise IsoTpTimeoutError(...)
    response = self._pump(min(remaining, 0.05))
```

`_pump()` 里有两个必须做的过滤，都是踩过才知道：

1. **按 `rx_id` 过滤**：`if arb_id != self.config.rx_id or is_extended != self.config.is_extended: return None`。真实总线上有几十个 ECU 在说话，不过滤会把别人的报文当成自己的响应。
2. **丢弃不期而至的 FC**：`if self.tp.send_complete: return None`。当 `receive_own_messages=True` 时，自己发出的 FC 会被回灌到 RX，如果不丢掉，状态机会把自己的流控帧当成对端的响应。

### 10.6 踩坑记录

| 坑 | 症状 | 根因 / 修法 |
|----|------|------------|
| **ECU 节点被一个畸形帧打死** | 灌入 `b"\x00"*8` 后，后续所有请求超时 | `_feed_single` 抛 `IsoTpProtocolError`，而 `handle_one` 只把 `process_request` 包在 try 里、**没包 `_receive`**，异常穿透到服务线程 → while 循环终止 → 线程静默死亡。修法：`_receive` 也包进 `except IsoTpError`，计数 + `tp.reset()` + `return False`，节点继续服务下一条 |
| **CAN-FD 单帧被当成流控帧** | `IsoTpProtocolError: 接收侧收到了流控帧(FC)` | `bytes([63])[0] >> 4 == 0x3`。改用 ISO 15765-2:2016 §8.1 的 2 字节 PCI 转义形态，单帧容量随之从 63 修正为 62 |
| **演示脚本打印了上一步的报文** | 第 6 步失败时，「线上报文」区显示的却是第 5 步的 DTC 列表 | `transport.last_trace` 是「最近一次事务」的残留。请求根本没发出去时不该打印它。修法：用 `stats["requests"]` 的前后差判断是否真的上过线 |
| **`RESET_TYPE.HARD` 不存在** | `AttributeError: type object 'RESET_TYPE' has no attribute 'HARD'` | 真实成员名是 `HARD_RESET`。既有代码（`tests/test_uds_protocol.py:186`、`scripts/uds_demo.py:71`）本来就用对了，只有新写的 demo 记错 |
| **`VirtualBus was not properly shut down`** | 退出时冒一条 python-can 告警 | ECU 侧的 `CANBusReader` 从没 close。修法：`finally` 里按「stop_event → join 线程 → close ECU reader → close 诊断仪 reader」的顺序关，反过来会让 serve 循环在已关闭的 bus 上 recv |
| **BS 计数用整数除法** | 特定载荷长度下流控帧数量不对 | FF 带 6 字节、CF 带 7 字节，`len(buffer) // cap` 会算错块边界。改用独立计数器 `_rx_cf_in_block` |
| **陈旧 FC 被当成对端流控** | 状态机错乱 | `receive_own_messages=True` 时自家 FC 会回灌。`_pump()` 里先判 `tp.send_complete` 再决定处理还是丢弃 |
| **会话前置条件忘了** | `clear_all_dtcs()` 返回 False | `ClearDiagnosticInformation(0x14)` 要求 Extended 会话（`services.py:240`），默认会话下必回 NRC `0x22` CONDITIONS_NOT_CORRECT。测试改成先断言被拒、再切会话、再断言成功——顺带把「会话前置条件」也覆盖了 |

> **协议实现里最贵的 bug，往往不是算错的那个，而是没算的那种情况。** ECU 节点被畸形帧打死，测试写出来之前我完全没想过——因为「正常流程」里对端不会发畸形帧。但真实总线上会：噪声、别的诊断仪、恶意注入。

---

## 第十一章 报警生命周期：把逐帧告警驯成一条有始有终的记录

> 本章对应 `src/anomaly_detection/alarm_manager.py` + `src/data_pipeline/time_series_store.py` 的生命周期列 + `dashboard/app.py` 活跃报警面板，共 31 个新用例（`tests/test_alarm_manager.py`），演示脚本 `scripts/alarm_lifecycle_demo.py`（纯逻辑零依赖，秒级跑完）。

### 11.1 为什么逐帧告警是场灾难

第六章的异常检测是**帧级判定**：每帧进来 → 规则引擎打分 → 分数越线就发一条告警。逻辑上没毛病，但落到存储和值班体验上是灾难。

BMS 每 100ms 上报一帧 `BMS_VOLTAGE_01`。假设电芯过压持续了 10 秒：

| 问题 | 逐帧告警的表现 |
|------|--------------|
| **告警风暴** | 100 条几乎相同的记录落库，值班人打开看板被同一件事刷屏 |
| **没有终点** | 没有任何一条记录告诉你「电压什么时候恢复正常的」 |
| **没有时长** | 想回答「这次报警持续了多久」，只能人工对首尾两条的时间戳 |
| **抖动刷屏** | 值在阈值附近来回抖时，告警-恢复-告警交替，刷得更凶 |

监控系统真正想要的是**一次报警 = 一条有始有终的记录**：何时触发、何时恢复、持续多久、最高烧到几级。这就是报警生命周期（alarm lifecycle），也是商用监控系统（Zabbix/Prometheus Alertmanager）的标配语义。

### 11.2 五状态状态机

`AlarmManager` 为每个信号 key 维护一条独立通道，通道在五个状态间迁移：

```
                    violated 连续 ≥ confirm_frames
      ┌──────────────────────────────────────────▶┐
      │                                           │
   NORMAL ◀── 冷却到期+normal ── COOLDOWN ◀── cleared 事件
      ▲                            ▲   │
      │ normal                     │   │ violated（冷却期内）
      │                            │   ▼
   PENDING ◀────────────────────┐  │  抑制(suppressed)
      │ violated 连续<confirm    │  │
      └──────────────────────────┘  │
                                    │
   ACTIVE ── normal 连续 < clear_frames ──▶ RECOVERING
      ▲  │                                    │
      │  └── violated（severity更高→escalated）│
      └─────────── violated（打断恢复）────────┘
```

迁移表（`update()` 的完整语义）：

| 当前状态 | 输入 | 条件 | 下一状态 | 事件 |
|---------|------|------|---------|------|
| NORMAL / PENDING | violated | 连击 < confirm_frames | PENDING | 无（去抖中） |
| NORMAL / PENDING | violated | 连击 ≥ confirm 且 ts < 冷却到期 | PENDING | 无（suppressed+1，同一轮只记一次） |
| NORMAL / PENDING | violated | 连击 ≥ confirm 且冷却已过 | ACTIVE | **triggered** |
| ACTIVE / RECOVERING | violated | severity 更高 | ACTIVE | **escalated** |
| ACTIVE / RECOVERING | violated | severity 同级或更低 | ACTIVE | 无（刷新 last_ts/violation_frames/peak_score） |
| ACTIVE / RECOVERING | normal | 连击 < clear_frames | RECOVERING | 无 |
| ACTIVE / RECOVERING | normal | 连击 ≥ clear_frames | COOLDOWN | **cleared** |
| COOLDOWN | normal | ts ≥ 冷却到期 | NORMAL | 无 |
| 任意 | normal | — | — | deferred 抑制标记复位 |

`update()` 的返回值就是事件：`AlarmEvent | None`——**None 不代表没观测，代表「这一刻不值得打扰你」**。

### 11.3 去抖：confirm_frames 连续帧才算事

单帧越限不能报警。CAN 总线有位错误、传感器有毛刺、量化边界会抖一下。默认 `confirm_frames=3`：以 100ms 帧率算，异常必须持续 300ms 才触发。

关键的细节是**连击会被一帧正常打断**：

```python
feed(mgr, [True, True, False, True, True])   # confirm_frames=3
# → 没有任何事件：两串 2 连击都不到 3，中间那帧 normal 把 viol_streak 清零
```

权衡很直白：confirm 太大 → 真报警迟到；太小 → 毛刺漏进来。默认 3 帧是「延迟可感知上限（300ms）内最能滤毛刺」的折中，且可以按信号覆盖（见 11.8 的 policies）。

### 11.4 恢复闭环：clear_frames 连续正常帧才写终点

报警触发后进入 ACTIVE。值回到正常范围**一帧不算恢复**——可能只是抖动间隙。连续 `clear_frames` 帧正常才发 **cleared** 事件，携带这次报警的完整档案：

```python
cleared.details = {
    "duration_sec": 0.6,        # last_ts - trigger_ts，这次报警活了多久
    "violation_frames": 2,      # 期间总共越限几帧
    "peak_score": 0.8,          # 烧到过的最高分
    "clear_frames": 3,
}
```

恢复中途再越限会**打断恢复**：norm_streak 清零、状态回 ACTIVE，不产生任何事件——从外面看这次报警从未恢复过，最终 cleared 的 `violation_frames` 把打断前那次也计入（测试 `test_recovery_interrupted_resets_norm_streak`：`V,N,N,V,N,N,N` 只产生 triggered+cleared 各一条，violation_frames=2）。

### 11.5 冷却期：抑制但不丢失

cleared 之后通道进入 COOLDOWN，持续 `cooldown_sec`（默认 30s）。冷却期内同一信号再越限，**不触发新报警**，只做两件事：

1. `stats["suppressed"] += 1`——事件被压制了，但压制本身被计数，看板/统计可见，不是静默丢弃；
2. `deferred = True`——同一轮冷却期内的后续越限帧**不重复计数**，一轮只记一次抑制。

一帧正常会把 deferred 复位，所以同一冷却期内「越限→正常→又越限」会计 2 次抑制（`test_deferred_reset_allows_second_suppression`）。冷却到期后的第一帧越限立刻重新触发——这就是防抖动刷屏的完整机制：**报警可以有始有终地重复出现，但绝不在阈值边上高频横跳**。

边界语义：`ts >= cooldown_until` 即可触发（等号含在内），冷却为 0 时 cleared 后下一帧越限立即重触发。

### 11.6 严重级只升不降

`SEVERITY_ORDER = {"info": 0, "warning": 1, "critical": 2}`。ACTIVE 期间来了更高 rank 的帧 → 发 **escalated** 事件（`details: {"from": "warning", "to": "critical"}`），数据库**原地 UPDATE** 那一行的 severity，不插新行。

来了**更低** rank 的帧 → 忽略。报警保持它烧到过的最高级，cleared 时也带最高级。理由：一次报警的严重性应该回答「这件事最坏到什么程度」，warning→critical→warning 的降级序列对值班人只是噪音；真要表达「在缓解」，看 peak_score 和后续帧就够了。

`AlarmPolicy(severity="critical")` 可以强制某信号的报警级别（比如绝缘电阻越限直接顶格），此时事件 severity 用策略值覆盖帧评分值。

### 11.7 数据库：alerts 表加三列，旧库原地迁移

```sql
CREATE TABLE alerts (
    ...原六列不动...
    alarm_id   TEXT,                   -- "MaxCellVoltage@1000.100000"，triggered/cleared 配对用
    status     TEXT DEFAULT 'instant', -- instant(旧行为) / active(进行中) / cleared(已闭环)
    clear_time REAL                    -- 恢复时刻，闭环时回填
);
CREATE INDEX idx_alerts_status ON alerts(status);
CREATE INDEX idx_alerts_alarm  ON alerts(alarm_id);
```

三个设计点：

- **`alarm_id = f"{key}@{trigger_ts:.6f}"`**：不用 UUID——可排序、可读、可复现（同样的输入必然生成同样的 ID），triggered 插入和 cleared 闭环靠它精确配对；
- **旧库迁移 `ensure_alerts_schema(conn)`**：`PRAGMA table_info` 查现有列 → 缺哪列 `ALTER TABLE ADD COLUMN` 补哪列。SQLite 的带默认值 ADD COLUMN 不重写表，线上库零停机升级；旧行自动 `status='instant'`。函数幂等，表不存在时直接 no-op（`open()` 和 `QueryAPI.open()` 都调它，谁先打开谁迁移）；
- **闭环是 UPDATE 不是 INSERT**：`clear_alert(alarm_id, clear_time)` 把 `status='active'` 的那行改成 `'cleared'` 并回填时间。一次报警从头到尾**恒为一行**，`COUNT(*)` 就是事件数而不是帧数。

`QueryAPI.query_alerts(status=...)` 加状态过滤，`get_active_alerts()` 是 `status="active"` 的快捷方式——dashboard 的活跃报警面板就靠它。

### 11.8 管道接线：一个开关，默认旧行为

`PipelineOrchestrator` 的接线遵循**向后兼容第一**：

```python
pipeline.enable_anomaly_detection()          # 帧级检测，和以前一样
pipeline.enable_alarm_lifecycle(             # 新增开关，不调 = 行为一字不变
    confirm_frames=2, clear_frames=2, cooldown_sec=0.0,
    policies={"InsulationResistance": AlarmPolicy(confirm_frames=1, severity="critical")},
)
```

事件流（`_run_anomaly_detection` → MQTT → `_on_alert_message` → store）：

```
fused = scorer.fuse(...)                          # 帧级评分，不变
ev = alarm_manager.update(key, violated, ts, severity=..., score=..., value=...)
  ├─ None        → return（去抖/抑制中，什么都不发）
  ├─ triggered   → publish_alert(lifecycle="triggered", alarm_id=..., timestamp=ts)
  │                 → insert_alert(status="active")
  ├─ escalated   → publish_alert(lifecycle="escalated", ...)
  │                 → update_alert_severity(alarm_id, sev)   # 原地 UPDATE
  └─ cleared     → publish_alert(lifecycle="cleared", ...)
                    → clear_alert(alarm_id, clear_time=ts)   # 闭环 UPDATE
```

两个容易踩的细节：

1. **cleared 必须带观测时间戳**（`timestamp=ts` 而不是落库时刻）——MQTT 派发是异步的，用 `time.time()` 会把闭环时长算上排队延迟；
2. **帧级计数器保持旧语义**：`stats["anomaly_detection"]` 里的 warnings/criticals 仍按帧计数（4 帧越限就是 4），生命周期计数在 `alarm_lifecycle` 子字典里（triggered/escalated/cleared/suppressed 各 1）。两套数字回答两个问题：「检测器看到了多少异常帧」和「实际发生了多少起报警」。

### 11.9 看板：活跃报警置顶

`dashboard/app.py` 在告警历史上方加「🔥 活跃报警（未恢复）」面板：复用已查询的 `all_alerts` 本地过滤 `status=="active"`（不多查一次库），`st.error` 计数 + 逐条显示 🔴🟡🔵 级别、已持续秒数、score 与前两条 reason。历史列表的每条也加状态徽标：`🔥活跃` / `✅已恢复(持续 X.Xs)`。

值班体验的变化：打开看板第一眼看到的是**还没结束的事**，而不是按时间倒序的最新帧。

### 11.10 效果对比与设计决策

`scripts/alarm_lifecycle_demo.py` 实测（confirm=3, clear=2, cooldown=15s 的 29 帧时间线）：

| | 旧行为（逐帧） | v1.1 生命周期 |
|---|---|---|
| 16 帧越限落库记录数 | **16 条** | **2 条** |
| 何时恢复 | ❌ 无记录 | ✅ clear_time |
| 持续多久 / 烧到几级 | ❌ 人工对时间戳 | ✅ duration_sec / peak severity |
| 阈值边抖动 | ❌ 告警-恢复横跳刷屏 | ✅ 冷却期抑制（suppressed 计数可见） |

| 决策 | 备选 | 为什么这么选 |
|------|------|-------------|
| 状态机纯内存、零 I/O | 每次判定查库 | `update()` 在每帧热路径上，只有产生事件才碰数据库 |
| alarm_id = key@触发时间戳 | UUID | 可排序、可读、可复现，配对不依赖额外存储 |
| escalated 原地 UPDATE | 插新行 | 一次事件恒一行，行数=事件数 |
| 默认关闭（不调 enable 即旧行为） | 默认开启 | 向后兼容：现有用户的告警行为一字不变 |
| `reset()` 清通道不清 stats | 全清 | 观测/触发计数是累计监控指标，通道状态是运行时状态，语义不同 |
| suppressed 走计数不走事件 | 静默丢弃 | 「被压制的报警」本身是重要信号，必须可观测 |

测试 31 例分四层：策略校验（5）、状态机行为（15）、存储列与迁移（9）、管道端到端 + 旧行为对照组（2）。端到端用例里 InProcessBroker 是异步派发线程，断言前用 `wait_until(pred, timeout)` 轮询代替定长 `sleep`——这是异步测试防 flake 的标准姿势；对照组用例证明**不开生命周期开关时，逐帧 instant 告警的旧行为一字未变**。

---

## 第十二章 热失控前兆预警规则组：把 GB 38031 前兆链做成可组合的规则

> 对应代码：`src/anomaly_detection/thermal_rules.py`（394 行）+ `tests/test_thermal_rules.py`（36 用例）
> + `scripts/thermal_runaway_demo.py`。管道接线：`PipelineOrchestrator.enable_thermal_protection()`。

### 12.1 为什么单信号规则不够

GB 38031-2020 要求电池系统具备热失控报警能力。热失控不是突变，有一条可观测的前兆链：

```
内短路 → 单体电压骤降 / 压差拉大 → 温升加速 → 绝缘劣化 → 热失控
```

拿现有的三种规则去套这条链，每一种都差一口气：

| 现有规则 | 看什么 | 套热失控链的缺口 |
|---------|--------|-----------------|
| ThresholdRule | 单点越限 | 绝缘缓慢劣化时**任何单点都在范围内** |
| RateOfChangeRule | 相邻两帧之差 | 帧间差 1.2kΩ 不显眼；且 `abs()` **不辨方向**，涨也报 |
| ConsistencyRule | 两信号互相对账 | 压差 0.35V 可能只是一致性老化，单看是 warning |

真实前兆的画像是「**多个弱信号在时间上关联出现**」——温升快可能是快充，压差大可能是老化，但两者在 10 秒内同时成立，就是内短路发展期。所以 v1.1-② 补的不是阈值，是三种**新的判定维度**：带方向的骤降、拉窗看走向的趋势、跨信号跨时间的复合。

### 12.2 四条规则一览

| # | 规则 | 信号 | 判据 | 抓什么 |
|---|------|------|------|--------|
| 1 | `RateOfChangeRule`（复用） | BatteryTemp | \|dT/dt\| > 1.0 °C/s | 温升加速 |
| 2 | `PlungeRule` | MinCellVoltage | 2s 窗口内**向下**跳水 ≥ 0.3V | 内短路电压特征 |
| 3 | `TrendRule` | InsulationResistance | 20 点窗口最小二乘斜率 ≤ -1 kΩ/s 且 R² ≥ 0.5 | 绝缘持续劣化 |
| 4 | `CompositeRule` | （温升+压差） | 「规则1 + 压差>0.1V」10s 内同时命中 | 热失控前兆，**critical** |

分数设计对齐 `AnomalyScorer`（score ≥ 0.6 → critical）：Plunge/Trend 刚触发 ≈ 0.4（warning），超限越多分越高（`(overshoot-1)*0.5+0.4` / `(overshoot-1)*0.6+0.4`，封顶 1.0）；Composite 触发即 `0.6 + 0.4*avg(子分数)` ≥ 0.6——**热失控前兆没有"温和"档**。

### 12.3 PlungeRule：带方向的变化率

`RateOfChangeRule` 用 `abs()`，电压上跳（充电恢复）也会报；内短路的特征是**只跌**。PlungeRule 在滑动时间窗口（`deque[(ts, value)]`）内比较窗口首值与当前值：

```python
while self._window and timestamp - self._window[0][0] > self.window_sec:
    self._window.popleft()          # 驱逐过期点（含当前点保留）
drop = head_value - value           # 有符号：只有下跌为正
if drop < self.max_drop: return None
```

**窗口边界是个刻意的选择**：驱逐条件是 `> window_sec` 而非 `>=`，所以 t=31 时窗口仍含 t=29 的头点（31-29=2 不大于 2），跳水余波还能报一帧——骤降是**事件不是状态**，报完 t30~t31 两帧就闭嘴，之后的持续下探由复合规则接力。

### 12.4 TrendRule：滑窗最小二乘 + R² 门控

阈值规则看"点"，变化率规则看"两帧"，趋势规则看"一段历史的走向"。窗口满 `window_size` 个点后做最小二乘拟合：

```python
slope = sxy / sxx
r2 = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0   # 常数序列视为完美拟合
violated = slope <= -self.min_slope                  # direction="falling"
if not violated or r2 < self.min_r2: return None
```

`min_r2` 是**区分"持续劣化"与"来回震荡"**的关键：锯齿波的整体斜率也可能为负，但线性拟合优度低，不算趋势。演示里绝缘电阻以 -1.2 kΩ/s 匀速劣化，t24 时窗口（5 个恒定点 + 15 个下降点）拟合出斜率 -1.047、R²=0.973——比"纯下降段凑满 20 点"更早报警，因为拟合看的是整段走向。

### 12.5 CompositeRule：组合判定的三个坑

「多个子条件在关联时间窗内**同时满足**才触发」听起来简单，实现里踩了三个必须绕开的坑：

1. **子规则必须 deepcopy**。`CompositeRule` 的子条件里有 `RateOfChangeRule("BatteryTemp")`，引擎顶层也挂了一条同信号的实例。若共享引用，两处 `check()` 交替消费同一个 `_prev_value`，变化率计算全乱。构造时 `[copy.deepcopy(c) for c in conditions]` 从物理上隔绝。
2. **ConsistencyRule 的参考值要转发**。引擎在 `_run_anomaly_detection` 里只对自己**直属**的 ConsistencyRule 调 `update_reference()`，不知道复合规则肚子里还藏了一条。所以 `check()` 第一步把每个 `(signal, value)` 转发给所有 ConsistencyRule 子规则，否则参考值永远停在初始状态。
3. **fired_now 门控防告警轰炸**。命中记录在 `correlation_sec` 内保鲜（每个子规则一条 `deque(maxlen=4)`），若不做门控，保鲜期内**任何无关信号**的评估都会重新满足 `all(...)` 而带发一条 critical。修法是只有本次调用有子规则**新命中**才做组合判定；条件持续时子规则每帧再命中、复合随之再触发，语义等价。

判定核心：

```python
satisfied = all(dq for dq in self._hits)      # require="all"
score = min(1.0, 0.6 + 0.4 * avg_score)       # 分数下限 → 必 critical
```

### 12.6 管道接线：enable_thermal_protection()

```python
pipeline.enable_anomaly_detection()      # 7 条 BMS 标准规则
pipeline.enable_thermal_protection()     # 追加 4 条热失控规则（共 11 条）
pipeline.enable_alarm_lifecycle(...)     # 可与 v1.1-① 叠加
```

- 没开 `enable_anomaly_detection()` 时自动先开（热失控规则组默认建立在标准规则组之上）；
- 四条规则追加进**同一个 RuleEngine**，评估路径、评分融合、MQTT 告警链路零改动；
- `RuleEngine.reset()` 改为鸭子类型识别（`hasattr(rule, "reset")`），旧规则中只有 RateOfChangeRule 有 reset()，**行为与之前完全一致**；
- 与生命周期叠加时复合规则天然受益：触发即 critical 走状态机，持续命中不轰炸，恢复后闭环；
- `stats["anomaly_detection"]["thermal_protection"] = True` 标记可观测。

### 12.7 演示：41 帧讲完一条前兆链

`scripts/thermal_runaway_demo.py` 把 t0~t40 分成四幕：正常（t0-4）→ 绝缘缓慢劣化 -1.2kΩ/s（t5-29）→ 内短路征兆：温升 +1.5°C/s、MinCell 3.88→3.55 跳水、压差拉到 0.35V（t30）→ 热失控发展（t31-40）。连续帧告警折叠成事件流后输出：

```
⚠️ [warning ] trend_InsulationResistance…  t24~t40 ×17帧   ← 单点都在范围内也能看见"持续变坏"
⚠️ [warning ] rate_BatteryTemp_max1.0°C/s  t30~t40 ×11帧   ← 温升单看可能是快充
⚠️ [warning ] plunge_MinCellVoltage…       t30~t31 ×2帧    ← 骤降是事件不是状态
🔥 [critical] thermal_runaway_precursor    t30~t40 ×11帧   ← 两个 warning 关联成立 = 内短路画像
```

### 12.8 测试里的两个教训

- **IEEE754 浮点陷阱**：`3.90 - 3.60 = 0.29999…978 < 0.3`，阈值边界测试"应该触发"却不触发。十进制小数在二进制下不精确，**边界用例必须用二进制可精确表示的值**（如 max_drop=0.5、4.0→3.5）。
- **suppressed 的语义**：active 期间的重复越限**不计** suppressed（防轰炸的证据是落库仍只有一条记录），suppressed 只记冷却期被压制的违规——冷却时长为 0 时恒为 0。测试断言写错过一次，逼着把语义在注释里钉死。

36 个用例分九类：Plunge(9) / Trend(9) / Composite(8) / 预设规则组(2) / 引擎集成(2) / 评分分级(2) / 管道端到端(2) / 生命周期叠加(1) / 旧行为对照组(1)。端到端用例断言精确到条数：即时模式下 8 帧时间线**恰好 4 条告警**（t5 温升+复合各 1，t6/t7 复合在 MaxCell 评估上各 1，无关信号不带发）——这条断言就是 fired_now 门控的回归保护。

### 12.9 设计决策表

| 决策 | 备选 | 为什么这么选 |
|------|------|-------------|
| 复合规则做成 DetectionRule 子类 | 独立评估层 | 直接 add_rule 进现有引擎，评分/MQTT/生命周期链路零改动 |
| 子规则 deepcopy | 共享引用 + 手动同步 | 状态串扰是最难查的 bug，物理隔绝一劳永逸 |
| score 下限 0.6 | 子分数加权平均 | 热失控前兆必须 critical，不能被平均成 warning |
| 命中保鲜 correlation_sec | 只认同帧同时命中 | 前兆的信号有先后（温升先到、压差后到），关联窗才符合物理过程 |
| fired_now 门控 | 保鲜期内任意评估可触发 | 无关信号带发告警 = 告警轰炸，v1.1-① 刚治好的病不能复发 |
| reset() 鸭子类型 | isinstance 白名单 | 新有状态规则即插即用，引擎不用再改 |
| 默认关闭（不调 enable 即旧行为） | 默认开启 | 与 v1.1-① 同一原则：向后兼容，现有告警行为一字不变 |

---

## 第十三章 SOH 健康度评估：给电池算一个"还能用几年"的分数

> 对应代码：`src/anomaly_detection/soh_estimator.py`（纯标准库，约 430 行）
> 管道接线：`pipeline.enable_soh_estimation()`
> 测试：`tests/test_soh_estimator.py`（42 个用例）
> 演示：`python scripts/soh_degradation_demo.py`（另有 `--pipeline` 模式接生产链路）

### 13.1 SOC 和 SOH 是两回事

| 指标 | 回答的问题 | 时间尺度 | 类比 |
|------|-----------|---------|------|
| SOC | 电池**现在**还剩多少电？ | 秒级波动 | 油箱还剩多少油 |
| SOH | 电池**本身**退化到什么程度了？ | 月/年级慢变 | 发动机还能跑多少万公里 |

SOC 掉到 20% 加个油（充电）就回来；SOH 掉到 80% 永远回不来——
行业惯例 SOH=80% 即容量寿命终点（EOL），车用退役后转储能梯次利用。

难点：SOH 的"真值"是满充满放测出来的实际容量，车上不可能天天做这种测试。
所以工程上全是**间接估计**——从日常行驶数据里挖退化痕迹。

### 13.2 五个子项，一个加权分

```python
DEFAULT_WEIGHTS = {
    "resistance":       0.35,  # 整包内阻涨幅（老化最硬的物理证据）
    "cycles":           0.30,  # 循环次数 → 经验容量保持率
    "cell_consistency": 0.20,  # 单体压差 MaxCellVoltage-MinCellVoltage
    "temp_consistency": 0.05,  # 温差 MaxBatteryTemp-MinBatteryTemp
    "insulation":       0.10,  # 绝缘电阻（对数域插值）
}
```

每个子项独立打 0~1 分，加权求和得 SOH。设计要点：

1. **内阻权重最高**：内阻上升是电化学老化（SEI 膜增厚、活性锂损失）最直接的
   宏观表现，且不受"今天开了多少公里"干扰。
2. **压差/温差是一致性子项**：健康电池包单体之间高度一致；某几颗先老化，
   压差/温差就会拉开——这是被动均衡救不回来的退化。
3. **缺失子项自动重归一化**：车上没装绝缘检测？没关系——
   剩余子项权重按比例放大（`w/Σw`），评估照样能跑。这是给真实项目留的活口：
   传感器配置千差万别，算法不能假设全都齐。

分级（`SOH_GRADES`，从高到低判 `soh >= threshold`）：

| SOH | 等级 | 动作 |
|-----|------|------|
| ≥0.9 | healthy | 无 |
| ≥0.8 | attention | 无（快照里可见趋势） |
| ≥0.7 | degraded | **warning** 告警落库 |
| <0.7 | replace | **critical** 告警落库 |

### 13.3 核心难点：从行驶数据里"拟合"出内阻

单帧算 `R = V/I` 是错的。电池端电压 ≈ 开路电压 OCV − I·R，
OCV 本身随 SOC 在 350~430V 之间漂，而内阻压降 I·R 只有几伏
（150mΩ × 100A = 15V 满打满算）——单帧根本分不开 OCV 和 IR。

解法：**欧姆定律是线性的，拿一堆不同电流下的电压做最小二乘**：

```python
# ResistanceTracker：V = b + m·I  →  R = -m × 1000 (mΩ)
# 窗口 200 点，deque 存 (current, voltage)
def estimate(self) -> float | None:
    # 三道准入门槛，宁缺毋滥：
    # 1. 样本 < 8            → None（点太少拟合不稳）
    # 2. 电流跨度 < 10A      → None（全是相近电流，斜率病态）
    # 3. sxx <= 0            → None（电流恒定，数学上无解）
    ...
```

充电（负电流）和放电（正电流）的样本都要——电流方向越分散，
斜率估计越稳。`min_abs_current=2.0` 把 |I|<2A 的样本拒之门外：
小电流下 IR 压降淹没在测量噪声里，收进来反而污染拟合。

**一个真 bug：跨帧错配**。第一版把"最近一次电压"和"最近一次电流"
配对入样——但总线是广播的，BMS_VOLTAGE 和 BMS_CHARGE_PARAM 是
**不同报文**，各自到达。旧电压配新电流，拟合出的内阻是物理上不存在的
杂交值（实测 263mΩ ≠ 270mΩ）。修法：只有当 V 和 I 的时间戳**严格相等**
（同一帧解码出来的）才收样本。

### 13.4 EMA 平滑与节流

```python
# evaluate() 尾部
if self._soh is None:
    self._soh = score.raw_soh              # 首次直赋
else:
    self._soh = α * raw + (1-α) * prev     # α=0.3
```

为什么不用原始加权分直接输出？两个原因：
1. **单帧毛刺**：某个传感器坏帧让压差瞬间读数 0.5V，raw_soh 骤降——
   EMA 把它摊薄成几次小幅下探，不会误报 replace。
2. **SOH 本来就是慢变量**：真实退化以月计，评估值却秒级刷新毫无意义。
   `min_interval_sec=60` 节流：`maybe_evaluate()` 距上次不足 60s 直接返回
   None，管道每帧调用也不浪费 CPU。

`raw_soh` 同时保留在 SohScore 里——EMA 抹掉了多少毛刺、趋势是否真实，
对比 raw 和 soh 两条曲线一目了然。

### 13.5 管道接线：三行代码

```python
pipeline = PipelineOrchestrator(broker=broker, store=store, vehicle_id="EV001")
pipeline.enable_soh_estimation()          # 就这一行，默认 60s 节流
pipeline.start()
```

内部数据流（`pipeline_orchestrator.py`）：

```
on_decoded_frame → 每信号 observe()（只认 8 个信号名，其余静默忽略）
                 → maybe_evaluate()（节流闸）
                 → 出分：publish_soh() 发 {prefix}/soh 快照
                        to_alert() 非 None → publish_alert("soh_degradation")
                        → 走既有告警路径 instant 落库
```

两个设计决策：

- **与 enable_anomaly_detection() 完全独立**。异常检测盯"这一帧坏没坏"，
  SOH 盯"这块电池老没老"——正常帧恰恰是 SOH 的养料（内阻拟合要的
  就是日常行驶数据）。两个开关互不依赖，可任意组合。
- **告警走 instant 落库，不进 AlarmManager 生命周期**。报警生命周期
  （第十一章）解决的是"逐帧轰炸去抖成一条记录"；SOH 告警本身低频
  （60s 最多一条）且每次评估都携带最新数值，再去抖反而丢信息。
  慢变量用慢通道，快变量用快通道。

### 13.6 演示：一辆车的五年

`scripts/soh_degradation_demo.py` 分段喂四个生命阶段的真实特征量
（每段 20 帧，电流 -60~130A 拉满跨度）：

```
阶段      车龄   内阻mΩ  循环   SOH    等级       内阻  循环  压差  温差  绝缘
出厂      0年     150     50   0.998  ✅healthy   1.00  0.99  1.00  1.00  1.00
正常使用  1年     165    300   0.956  ✅healthy   0.90  0.97  1.00  1.00  1.00
中年退化  3年     210    900   0.711  ⚠️degraded  0.60  0.91  0.63  0.67  0.70
接近寿终  5年     300   1800   0.287  🔥replace   0.00  0.82  0.13  0.17  0.08
```

每个数字都可手算复核：3 年内阻 210mΩ = 出厂 1.4 倍 →
`(2.0-1.4)/(2.0-1.0) = 0.60`；900 循环 → `1-0.2×900/2000 = 0.91`；
绝缘 2500kΩ 对数插值 → `ln(2500/500)/ln(5000/500) = 0.70`。
加权：`0.35×0.60+0.30×0.91+0.20×0.625+0.05×0.667+0.10×0.699 = 0.711` → degraded。

`--pipeline` 模式把"接近寿终"的帧喂进真管道：23 条 `/soh` MQTT 快照、
23 条 critical 退化告警落库、`pipeline.stats["soh"]` 汇总——
从总线字节到健康度分数的完整链路。

### 13.7 一个浮点边界坑

演示第一版，"1 年"阶段（压差恰好 0.02V = 健康值）打出矛盾输出：
子项得分 1.00，reasons 里却写着"单体压差 0.02V **超过**健康值 0.02V"。

根因：`3.85 - 3.83` 在 IEEE 754 双精度下 = `0.020000000000000018`，
`spread > healthy` 判真。分数公式连续插值不受影响（0.9999999998 ≈ 1.00），
但离散比较中招了。修法：reason 条件加相对容差——

```python
if spread > healthy * (1.0 + 1e-9):   # 浮点减法余数不算"超过"
```

教训：**连续量做阈值比较，永远想一下"恰好等于"时浮点余数站哪边**。
测试里没暴露（合成数据都是安全余量），演示数据恰好踩线才现形——
这也是"demo 也是测试"的又一例证。

### 13.8 面试问答

**Q: 你的 SOH 和真实 BMS 的 SOH 差在哪？**
A: 真值 SOH 要满充满放标定容量，车端 BMS 通常用安时积分+OCV 修正的
容量模型，再用 EKF/粒子滤波融合。我这里没有电流积分（那需要 SOC 观测，
是路线图 v1.1-④ 的事），用的是"退化痕迹加权打分"——内阻涨幅、循环数、
一致性、绝缘四类证据各打一分再加权。定位是车队级健康筛查（哪台车该进店），
不是电芯级精确计量。这个边界我清楚，也写在了代码 docstring 里。

**Q: 为什么内阻用拟合而不是 EKF？**
A: EKF 需要电池等效电路模型（RC 参数随 SOC/温度变化，标定成本高）。
最小二乘拟合 V-I 斜率是无模型方法：只要一段行程里电流有足够跨度，
200 点窗口就能出数，且三道准入门槛（样本数/电流跨度/sxx）保证宁缺毋滥。
对"健康筛查"这个精度要求，简单方法的鲁棒性比高级方法的精度更值钱。

**Q: 五个子项的权重怎么定的？**
A: 工程判断 + 可配置：内阻是最硬的物理证据给 0.35；循环数是行业通用
寿命代理给 0.30；一致性两项 0.25；绝缘更多是安全项而非寿命项给 0.10。
`SohEstimator(weights={...})` 一行可覆盖，`SohBaseline` 可整体替换——
不同化学体系（磷酸铁锂循环寿命 3000+）换 baseline 就行，不用改代码。

---

## 第十四章 SOC 荷电状态估计：把库仑计数和电压观测两路独立信息用扩展卡尔曼滤波融合起来

> 对应代码：`src/anomaly_detection/soc_estimator.py`（纯标准库 + math，约 543 行）
> 管道接线：`pipeline.enable_soc_estimation()`
> 测试：`tests/test_soc_estimator.py`（61 个用例）
> 演示：`python scripts/soc_drive_cycle_demo.py`（驾驶循环 + 传感器偏差，纯逻辑零依赖）

### 14.1 SOC 为什么不能直接测，只能估

油箱里的油可以用浮子直接量液位，电池的 SOC（荷电状态，剩百分之多少电）却没有
任何一个传感器能直接读出来——它是电池内部的电化学状态。车上唯一能拿到的是
**电流**（霍尔/分流器）和**端电压**这两个外部可测量。所以 SOC 永远是一个
**估计问题**：从电流和电压反推内部状态。

工程上有两条互相独立的路子，各有致命短板：

| 路子 | 原理 | 优点 | 致命短板 |
|------|------|------|---------|
| 库仑计数 | 电流对时间积分：进出多少安时 | 短期精确、响应快 | **电流传感器有偏差**，偏差被时间积分无限放大，越跑越偏且自己不知道 |
| OCV-SOC 查表 | 静置开路电压 OCV 与 SOC 一一对应 | 绝对值准、不累积漂移 | **带载时端电压被极化/IR 污染**，大电流下查表完全失真 |

一个短期准但会漂，一个绝对值准但带载失真——这正好是**卡尔曼滤波**的经典
用武之地：用库仑计数做预测（process），用 OCV 查表做观测（measurement），
按各自的可信度加权融合。

### 14.2 库仑计数：积分电流，但要除以"真实容量"

```python
# observe_current() 核心（discharge_negative=True，放电为正）
sign = 1.0 if self.discharge_negative else -1.0
delta_soc = sign * current_a * dt / (q_eff * 3600.0) * 100.0
self._soc = min(100.0, max(0.0, self._soc + delta_soc))
self._var += self.process_noise_per_sec * dt   # 预测不确定性随时间增长
```

三个关键点：

1. **`q_eff` 不是额定容量**，而是 `额定 × SOH × 温度因子`。老化的电池（SOH=0.8）
   和低温的电池（0°C 时温度因子 0.9）实际能装的安时更少，同样的电流 SOC 掉得更快。
   这里**联动了第十三章的 SOH 估计**——`soh_provider` 回调拿当前 SOH，容量自动缩水，
   SOC 不再乐观。温度因子由 `TEMP_CAPACITY_CURVE`（-20°C→0.75，0°C→0.90，25°C→1.0）插值。
2. **`dt > max_step_sec`（默认 300s）判定为数据断档**：两帧之间隔太久，中间的电流
   无从积分，此时不硬积分，而是把方差抬到 `gap_variance`（默认 25）——告诉滤波器
   "我现在很不确定"，等下一次 OCV 观测来重新收敛。
3. **方差随时间线性增长**（`process_noise_per_sec × dt`）：库仑计数跑得越久越不可信，
   这是它"会漂"的数学表达，也是 EKF 愿意在下次观测时多采信 OCV 的原因。

### 14.3 OCV-SOC 查表：把端电压还原成开路电压再查表

```python
OCV_SOC_CURVE = (          # 13 点磷酸铁锂近似曲线（电压V, SOC%）
    (3.00, 0), (3.30, 2), (3.50, 5), (3.60, 10), (3.65, 20),
    (3.70, 30), (3.75, 40), (3.80, 50), (3.85, 60), (3.92, 70),
    (4.00, 80), (4.10, 90), (4.20, 100),
)
```

观测更新分两步：

**第一步 IR 修正**——带载时端电压 `V = OCV − I·R`，直接拿 V 查表会把放电中的
SOC 估低。所以先用电流和内阻把 IR 压降补回去：

```python
ocv_est = voltage_v - current_a * cell_resistance_mohm * 1e-3
z = ocv.soc_from_ocv(ocv_est)   # 查表得观测值 z（超出电压范围返回 None，不外推）
```

**第二步卡尔曼更新**——用观测值 z 修正预测值：

```python
K = P / (P + r)              # 卡尔曼增益：P=当前方差, r=观测方差
self._soc += K * (z - self._soc)
self._var = (1 - K) * P      # 更新后方差变小（更确定）
```

增益 K 的物理意义：`P` 大（库仑漂久了不确定）或 `r` 小（观测干净）→ K 接近 1 →
大幅采信观测；反之 K 接近 0 → 基本保留库仑预测。**这就是"自动权重调度"**。

### 14.4 权重调度：大电流时主动把 OCV 观测降权

IR 修正只能补掉欧姆压降 `I·R`，补不掉**极化过电位**（电化学动力学造成的额外
电压偏移，大电流时显著）。所以大电流下的 OCV 估计本身就脏，不能全信。
代码用观测方差膨胀来表达这个"不信任"：

```python
r = self.ocv_measurement_variance          # 静置小电流：观测干净，方差小
if abs(current_a) > self.quiet_current_a:  # 默认 5A 阈值
    r *= self.load_variance_inflation      # 大电流：方差 ×4，增益自动变小
```

静置/小电流时观测方差小、增益大、修正强（OCV 此刻最可信）；城市走停、高速、
快充等大电流时观测方差膨胀、增益小、以库仑预测为主。演示里能看到 σ（标准差）
从冷启动的 5.0 一路收敛到 0.36——每次干净的 OCV 观测都把不确定性压下去一点。

### 14.5 BMS 自报的 SOC_Display：留作独立校验，绝不融合

车上 BMS 自己也会报一个 SOC（`SOC_Display` 信号）。**最省事的做法是把它也当
观测融进 EKF——但这是错的**：如果 BMS 的 SOC 本身就漂了（它的算法可能还不如
你这个），把它融进来等于让错误估计去带偏你的好估计，而且你永远发现不了 BMS 在说谎。

所以本实现把 `SOC_Display` **完全隔离**：不参与任何融合，只做一件事——和 EKF
的独立估计比对，持续偏差大就告警：

```python
# observe_display_soc()：不碰 _soc / _var，只累计偏差
deviation = abs(self._soc - soc_display)
if deviation > self.disagreement_threshold_pct:   # 默认 10%
    self._disagree_run += 1
    if self._disagree_run >= self.disagreement_frames:  # 默认连续 5 帧
        self._disagree_pending = {...}   # 挂起告警，take_disagreement_alert() 消费
```

这是一个工程判断：**两路独立估计互不污染，它们的分歧本身就是一个有价值的诊断
信号**（`soc_disagreement` 告警，warning 级）。如果 EKF（电压/电流物理量推出来）
和 BMS 自报值长期对不上，要么是传感器坏了，要么是 BMS 标定漂了——都该查。

### 14.6 冷启动、断档、复位的完整状态机

| 情形 | 行为 |
|------|------|
| 冷启动（`_soc` 为 None） | 首个 OCV 观测直接置 `_soc = z`，方差设 `initial_variance`；或首个 SOC_Display 锚定（`initialized_by="display"`） |
| 时间倒退（`dt < 0`） | 拒绝并计入 `out_of_order`，不污染积分 |
| 数据断档（`dt > max_step_sec`） | 计入 `gaps`，方差抬到 `gap_variance`，等观测重新收敛 |
| OCV 超曲线范围 | `soc_from_ocv` 返回 None，计入 `ocv_rejected`，不做外推 |
| `reset()` | 回到冷启动态，清空所有计数与偏差跟踪 |

`estimate(timestamp)` 返回一个 `SocEstimate` 快照（soc/sigma/kalman_gain/soc_ocv/
soc_display/soh_used/temp_factor/corrections/initialized_by），`.stats` 暴露全部
诊断计数，方便看板和测试观察"这一路是怎么估出来的"。

### 14.7 管道接线：一行 `enable_soc_estimation()`

```python
pipeline.enable_soc_estimation(
    rated_capacity_ah=100.0,   # 额定容量
    min_interval_sec=5.0,      # /soc 快照节流（SOC 是快变量但估计已平滑）
    link_soh=True,             # 用第十三章的 SOH 反哺有效容量
    cell_resistance_mohm=1.0,  # IR 修正用的内阻
    disagreement_threshold_pct=10.0,
)
```

接线后 `_feed_soc_estimator` 从解码帧里取 `BatteryTemp`（缓存温度）、`PackCurrent`
（喂库仑计数）、`MaxCellVoltage`/`MinCellVoltage`（取均值喂 OCV 观测）、
`SOC_Display`（独立校验），再由 `_maybe_publish_soc` 按节流周期发一条
`{prefix}/soc` 快照（含 soc/sigma/soc_ocv/soc_display/soh_used/kalman_gain），
并在检测到持续分歧时发 `soc_disagreement` 告警。不开这个开关，行为一字不变。

### 14.8 演示与实测：传感器有偏差时 EKF 完胜纯库仑

`scripts/soc_drive_cycle_demo.py` 造了一段 101 帧（10s/帧，约 17 分钟）的驾驶循环
（静置→城市走停→高速恒流→快充→静置再锚定），并**故意给电流传感器注入 +2A 系统偏差**：

```
全程 RMSE：纯库仑 0.38%   EKF 融合 0.18%   改善 2.2×
终点误差：纯库仑 0.56%   EKF 0.00%（末段静置重新锚定到真值）
```

单元测试里还有一个 2 小时恒流 + 同样 +2A 偏差的场景，漂移被时间放大得更明显：

```
纯库仑 RMSE 2.3% / 终点误差 4%   vs   EKF RMSE 0.5% / 终点误差 <2%（改善 4.3×）
```

结论一目了然：**纯库仑对传感器偏差毫无抵抗**（偏差被积分放大，且永远不知道自己
错了），而 EKF 每次拿到干净的 OCV 观测就把漂移拉回来。快充段还能看到库仑误差
跳到 +0.7%（+2A 偏差叠加 +80A 充电→高估），EKF 靠观测死死咬住真值。

### 14.9 面试问答

**Q: 为什么不用一个完整的扩展卡尔曼滤波（多状态：SOC + 内阻 + 温度）？**
A: 本实现是 SOC 单状态的**标量卡尔曼滤波**——库仑计数做预测、OCV 查表做观测。
对作品集而言这已经覆盖了 EKF 的核心思想（预测-更新、增益自动调度、方差管理），
且纯标准库可读可测。多状态联合估计（同时辨识内阻）是 v1.2 的方向，难点在
可观测性——内阻和 SOC 在电压方程里耦合，需要激励足够丰富才能解耦。

**Q: OCV-SOC 曲线是磷酸铁锂还是三元？平台区怎么办？**
A: 曲线是磷酸铁锂近似（13 点）。磷酸铁锂的麻烦是 30%~80% 有一段**电压平台**
（OCV 几乎不变），这一段 `soc_from_ocv` 的观测信息量很低——同样用方差表达：
平台区斜率小，查表对电压噪声极敏感，实际部署应给平台区的观测方差额外加权。
当前实现用统一的 `ocv_measurement_variance` + 大电流膨胀，是简化处理。

**Q: 为什么 SOC_Display 不融合，万一 BMS 比你的 EKF 准呢？**
A: 关键是"独立"二字。融合两路估计会得到一个介于两者之间的值，但如果其中一路
坏了，融合值也被带偏，且你失去了发现故障的能力。保持独立后，两者的**分歧**
本身成了诊断信号——这比"融合出一个看似更准的数"更有工程价值。真要用 BMS 值，
也应该是"当 EKF 长期分歧时报警让人来判"，而不是无脑融进去。

**Q: 电流积分的累积误差怎么彻底消除？**
A: 靠 OCV 观测的"重锚定"。每次静置（小电流、极化消退）拿到的干净 OCV 观测
都会把库仑累积的漂移拉回绝对值。所以 EKF 的长期精度由 OCV 观测决定，短期精度
由库仑计数决定——这正是融合的意义。演示末段"静置再锚定"就是这个过程，终点
误差归零。

---

## 第十五章 实时车端监控链路：从 DBC 编码到控制台看板

> v1.1-⑤ 新增。前面十四章都在「离线」世界里打转——解析录好的帧、跑模拟数据、
> 做单元测试。这一章把链路接成「实时」：一个虚拟 BMS 节点按 DBC 把物理值编码
> 成 CAN 帧发上总线，编排器解码、估计、告警，控制台看板实时刷新。

### 15.1 为什么需要自己的编码器

仓库里早就有 `DBCParser.physical_to_raw()`，但它有个隐蔽的截断偏差：

```python
# dbc_parser.py L43
def physical_to_raw(self, phys: float) -> int:
    return int((phys - self.offset) / self.factor)   # int() 向零截断！
```

`MaxAllowCellVoltage = 4.2V`，factor=0.001 → `(4.2-0)/0.001 = 4199.999...` →
`int()` 截断成 **4199** 而非 4200。解码回来 `4199*0.001 = 4.199V`，差 1mV。
单看无所谓，但编码器是给「虚拟 BMS 发帧」用的——发出去的帧再被自己的解码器
读回来，值对不上，测试里 `assertAlmostEqual(4.2, 4.199, places=3)` 就挂了。

**修法**：新写 `DBCEncoder`，用 `round()` 而非 `int()`：

```python
# dbc_encoder.py
raw = round((value - sig.offset) / sig.factor)
```

`round(4199.999) = 4200`，精确。这不是「重新实现一遍 physical_to_raw」，
而是**编码路径的语义修正**——解码路径（raw→physical）不受影响，因为
`raw * factor + offset` 本来就是精确的浮点乘法。

### 15.2 DBCEncoder：物理值 → CAN 帧位打包

```python
class DBCEncoder:
    def __init__(self, parser: DBCParser) -> None: ...
    def encode(self, message_name: str, values: dict[str, float],
               strict: bool = True) -> EncodedFrame: ...
    def encode_message(self, msg: MessageDef, values: dict[str, float],
                       strict: bool = True) -> EncodedFrame: ...
```

核心是 `_pack_signals()`：把每个信号的 raw 值按 Motorola 位序塞进 DLC 字节数组。

**Motorola 位序的单一真相来源**：编码器和解码器必须用同一套位映射，否则
「编进去的值解不出来」。解码器 `CANDecoder._motorola_bit_positions(start_bit,
bit_length)` 已经实现了 Motorola 位序的 LE 位编号递推：

```python
pos = start_bit
for _ in range(bit_length):
    positions.append(pos)
    pos = pos + 15 if pos % 8 == 0 else pos - 1   # 字节边界跳跃
```

编码器**直接复用**这个静态方法（`CANDecoder._motorola_bit_positions`），
而不是自己再写一遍。这是「单一真相来源」原则——位映射逻辑只有一份，
编解码天然一致。

`strict=True`（默认）时，值超出 `[minimum, maximum]` 范围会抛 `ValueError`；
`strict=False` 则钳位到边界。VirtualBms 用 `strict=False`，因为故障注入
（如 `cell_overvolt` 把 MaxCellVoltage 拉到 4.35V）故意越界。

### 15.3 VirtualBms：虚拟 BMS 节点

```python
class VirtualBms:
    def __init__(self, dbc_path=None, scenario="drive", realtime=True,
                 cycle_sec=0.1, duration=None, seed=None,
                 fault_after=None, fault_type=None) -> None: ...
    def stream(self) -> Generator[CANFrame, None, None]: ...
    def inject_fault(self, fault_type: str) -> None: ...
```

**场景状态机**：`drive`（行驶，PackCurrent 负=放电）、`charge`（充电，正）、
`idle`（静置，≈0）、`mixed`（周期切换）。每个场景是一组 `(signal_name,
target_value)` 的渐变目标，`_update_pack_state()` 用指数平滑逼近：

```python
self._pack_current += (target - self._pack_current) * 0.3
```

**负电流=放电约定**：BMS DBC 里 `PackCurrent` 的 offset=-1600、factor=0.05，
物理值 0A 对应 raw=32000。放电时物理值为负（如 -60A），raw=2000。
早期版本误把 pack_current 钳成 `max(0.0, ...)`，导致 drive 场景电流全为 0——
这是 DBC 约定理解错误，不是代码 bug。

**故障注入**：`fault_after` 指定「虚拟秒」（= `frames * cycle_sec`），到时刻
后 `_apply_fault()` 修改对应信号的目标值：
- `thermal_runaway`：BatteryTemp 升率 ≥1.5°C/s + MaxCellVoltage/MinCellVoltage 压差拉大 → 经管道触发 `thermal_runaway_precursor` critical 告警
- `cell_overvolt`：MaxCellVoltage → 4.35V（超 4.2V 阈值）
- `degradation`：InsulationResistance → ~800kΩ + BatteryCycleCount → 1800
- `sensor_fault`：SOC_Display 偏 +15% → EKF 独立校验 → `soc_disagreement` 告警

**realtime=False 虚拟时钟**：`stream()` 不睡墙钟，timestamp 按 `cycle_sec`
精确步进。配合 `seed` 参数，同 seed 同场景产出的帧字节序列**完全一致**——
这是测试可复现性的基石。`test_virtual_bms.py` 里
`test_same_seed_reproducible` 就断言两次 run 的帧 bytes 全等。

**OCV 内联副本**：VirtualBms 内部有一份 OCV-SOC 曲线（11 个锚点），与
`soc_estimator.OCV_SOC_CURVE` 逐点一致。`test_virtual_bms.py` 的
`test_dbc_curve_sync` 断言两者相等——防止将来改了一处忘了另一处。

### 15.4 live_monitor.py：控制台实时看板

```python
@dataclass
class MonitorState:
    vehicle_id: str
    signals: dict[str, float]
    soc: dict | None          # SocEstimate 快照
    soh: dict | None          # SoHEstimate 快照
    alerts: deque[dict]       # maxlen=8 滚动窗
    frames: int; decoded: int
    alerts_warn: int; alerts_crit: int
    soc_updates: int; soh_updates: int
    ...

def render_dashboard(state: MonitorState, width: int = 100,
                     use_color: bool = True) -> str: ...
```

**render_dashboard 是纯函数**：输入 MonitorState，输出字符串。不碰 I/O、
不碰全局状态——这让它可以被单元测试直接断言（`test_render_dashboard` 检查
输出含 SOC 值、SOH grade、告警文本；`use_color=False` 时无 ANSI 转义）。

**4 主题订阅**：`build_pipeline()` 里 orchestrator.start() 后，额外订阅
`vehicle/{vid}/can/decoded`、`/soc`、`/soh`、`/alert` 四个主题，回调更新
MonitorState。orchestrator 内部的 `_on_alert_message` 也订阅了 `/alert`
（用于 store 落库），两者不冲突——InProcessBroker 支持多订阅者。

**非 TTY 降级**：`sys.stdout.isatty()` 为 False（管道/重定向）时，不画
ANSI 看板，改为每 tick 打一行 `frames=N decoded=M soc=X.X% alerts=W/C`。
这让 `--quiet` 和 CI 日志都可读。

**SIGINT 优雅退出**：注册 signal handler，设 `state.running = False`，
主循环检测到后 break，最后打印汇总（总帧数、告警计数、SOC/SOH 终值）。

### 15.5 冒烟实录

```
$ python scripts/live_monitor.py --source virtual --scenario drive \
    --no-realtime --duration 55 --seed 42 --fault-after 30 --fault-type sensor_fault
```

225 帧 / 55.0s 虚拟时长。t=30s 注入 sensor_fault 后，SOC_Display 偏 +15%，
EKF 独立校验发现偏差 >10% 连续 5 帧 → 发布 `soc_disagreement` 告警 →
看板告警区滚动显示 `⚠️ soc_disagreement: SOC_Display=98.0% vs EKF=83.3%`。

### 15.6 边界：虚拟数据 ≠ 实车

VirtualBms 是**演示和测试工具**，不是实车 BMS 的替代品。它的帧是按 DBC
编码的「理想信号」，没有真实总线的仲裁延迟、位错误、电磁干扰。
`--source real` 路径（python-can 接真实 USB-CAN 适配器）才是实车，
但需要硬件（见 `docs/hardware_guide.md` 硬件指南）。

---

## 第十六章 调试实录：把 8 红、1 错误、32 skip 清零到 604 全绿的一天

> v1.1-⑥ 新增。上一章把实时链路接了起来，这一章是它的「验收日」——一份完整的调试
> 实录。你会看到：怎么读测试体检单、怎么判断"测试错还是实现错"、四个真实的检测链路
> bug（falsy 时间戳、量化噪声、仿真器失真、死规则）、浮点数边界语义、依赖安装怎么把
> skip 和 error 清零，以及两个和业务代码完全无关的工程大坑——git 凭证与 CRLF 换行符。
> 所有数字都是当天实测，全部可复现。

### 16.1 先读体检单再动手：FAIL / ERROR / SKIP 是三种病

当天的起始体检单：

```
Ran 559 tests in 116s
FAILED (failures=11, errors=1, skipped=32)
```

收工体检单：

```
Ran 604 tests
OK (skipped=5)
```

新手看到"不绿"最容易犯的错，是把这三种情况当同一种病治。它们的病因和处方完全不同：

| 类型 | 含义 | 典型病因 | 处方 |
|------|------|---------|------|
| **failure** | 测试跑完了，断言不成立 | 实现 bug / 测试期望写错 / 数据语义变了 | 看断言 diff，沿数据流找根因 |
| **error** | 测试没跑完，抛了异常 | import 崩（缺依赖）、setUp 炸 | 看 traceback，缺什么补什么 |
| **skip** | 测试被守卫主动跳过 | `skipUnless` 条件不满足（缺可选依赖、没硬件） | 装依赖 / 接硬件解锁，或确认守卫合理 |

当天的 failures=11 拆开是：3 个管道集成测试（§16.3）+ 7 个 bench_capture（§16.9、§16.11）
+ 1 个虚拟时钟边界（§16.8）。两个容易忽略的细节：

1. **loader error**：测试文件顶层 `import paho.mqtt` 失败时，整个文件 46 个用例**一个都
   不会跑**，只在汇总里贡献 1 个 error。所以装完依赖后测试总数从 559 涨到 604——
   46 个用例从"占位"变成真跑。
2. **管道用 `tail` 不用 `head`**：`python -m unittest ... | head -5` 会提前关闭管道，
   写入方收到 SIGPIPE 退出码非零，看起来像"测试炸了"，其实只是输出被截断。unittest
   的汇总打在最后，取汇总永远用 `| tail -5`。

修复顺序也有讲究：**先 failure（真 bug）→ 再 error（缺依赖）→ 最后审视 skip（守卫是否
合理）**，每修一轮跑全量回归，防止修好一处撞坏另一处。

### 16.2 第一课：集成测试必须对着真实接口写

当天第一个任务是修 `test_degradation_lowers_soh`——它调用了 `SohEstimator` 上**根本不
存在**的方法（凭印象猜的 API）。处理这类问题的纪律是：**先读源码拿真实接口，不猜方法
名，也不为了让测试跑通给实现擅自加方法**。

`src/anomaly_detection/soh_estimator.py` 里其实有两组容易混淆的 API：

```python
class ResistanceTracker:              # 内阻拟合子部件
    def observe(self, voltage: float, current: float, timestamp: float = 0.0) -> bool   # :187
    def estimate(self) -> float | None                                                  # :205

class SohEstimator:                   # 五子项加权健康度评估（第十三章）
    def observe(self, signal_name: str, value: float, timestamp: float = 0.0) -> None   # :295
    def evaluate(self, timestamp: float) -> SohScore | None                             # :405
```

`estimate()` 是 ResistanceTracker 的方法；SohEstimator 对外只有 `evaluate()`。修好的测试
（`tests/test_virtual_bms.py:454-478`）逐帧喂退化信号、末尾单次评估：

```python
soh.observe("InsulationResistance", values["InsulationResistance"], ts)
soh.observe("BatteryCycleCount", values["BatteryCycleCount"], ts)
...
score = soh.evaluate(last_status_ts)
self.assertLess(score.soh, 0.9)
```

还有三个坑直接写进了测试注释（:472-475）：`SohScore.soh` 是 0~1 量纲（不是百分数）；
不能逐帧 `maybe_evaluate`（默认 60s 节流 > 测试的 30s 窗口，只会在故障注入前评估一次）；
单次 `evaluate` 没有 EMA 历史，raw 即本次结果。

**教训**：写集成测试前，打开实现文件把签名读完。接口靠猜，一分钟省下的阅读会换来
一小时的调试。

### 16.3 三个红的集成测试，七层根因（RC0–RC6）

`TestPipelineIntegration`（`tests/test_virtual_bms.py:317`）里三个红的用例——
`test_sensor_fault_raises_soc_disagreement`（:428）、`test_thermal_fault_raises_precursor`
（:435）、`test_overvolt_raises_threshold_alert`（:446）——症状一模一样：**故障场景喂进
管道，查告警表，空的**。

直觉会喊"检测坏了"，但沿数据流逐层排查，挖出了七个相互独立的根因（Root Cause 0~6），
**全部在测试侧，实现一行没动**：

| # | 根因 | 证据位置 |
|---|------|---------|
| RC0 | 没调 `orch.start()`——订阅者只在 start() 里注册，管道根本没接线 | `src/data_pipeline/pipeline_orchestrator.py:245-268` |
| RC1 | 异步竞态：分发在后台线程，喂完帧立刻查库必空；~1700 条消息要轮询 `stats.delivered` 稳定后再 `store.flush()` | 绿色姿势参照 `tests/test_data_pipeline.py:273-275` |
| RC2 | `store.get_active_alerts(200)`——200 绑到了**第一个位置参数 `vehicle_id`**，SQL 变成 `WHERE vehicle_id=200`，永远查空 | `src/storage/time_series_store.py:248` |
| RC3 | `get_active_alerts` 只返回 `status='active'`，而 active 只在启用报警生命周期后出现；不开生命周期时应改用 `get_alert_history(limit=5000)` | `time_series_store.py:250` |
| RC4 | 没调 `enable_soc_estimation()`——它是 `soc_disagreement` 告警的**唯一来源** | `pipeline_orchestrator.py:195` |
| RC5 | 没调 `enable_thermal_protection()`——`thermal_runaway_precursor` 复合规则不在手动 add 的 7 条标准规则里 | `pipeline_orchestrator.py:146-164` |
| RC6 | 断言对象错了：规则告警的 `alert_type` 是 `f"anomaly_{signal_name}"`，复合规则名只进 `details.reasons`（`"[thermal_runaway_precursor] ..."`） | `pipeline_orchestrator.py:488,500` |

RC4 的修复还带着两个必须与仿真器对齐的参数：`enable_soc_estimation(rated_capacity_ah=60.0,
discharge_negative=True)`——60Ah 与 `VirtualBms.CAPACITY_AH` 一致，`discharge_negative`
对应「负电流=放电」约定（第十五章 15.3）。

顺带一提，第五个用例 `test_healthy_drive_has_no_critical`（:398）当时是**「错的原因而
绿」**：管道压根没启动（RC0），当然一条告警都没有——断言"无 critical"空洞地成立。
集成测试里"绿"也要问一句：是因为系统正确，还是因为系统没跑？

**方法论**：集成测试全红时别盯着断言 diff 空想，**沿数据流把链路逐环打勾**：管道启动了
吗 → 消息送达了吗 → 查询写对了吗 → 检测器开了吗 → 断言的字段对吗。给每层根因编号
（RC0、RC1……）的价值在于：每层都有独立证据，修完一层重跑一层，不会互相掩盖。

### 16.4 RC7：`ts=0.0` 是 falsy——一个 `or` 吞掉了虚拟时钟

RC0-RC6 修完，5 个集成测试全绿（全套件 failures 11→8）。但对健康场景做告警扫描时露出
马脚：**没注入任何故障，却出现 19 条 `soc_disagreement` 误报**。沿告警链路追时间戳，
抓到一个实现层的 quirk：

```python
# src/data_pipeline/pipeline_orchestrator.py:289（修前）
ts = timestamp or time.time()
```

虚拟时钟的**首帧 timestamp 恰好是 0.0**——Python 里 `0.0` 是 falsy，`or` 直接短路到
`time.time()`，把墙钟时间（约 17.6 亿秒）混进了虚拟时间轴（0~55 秒）。下游一切按
时间戳比较的逻辑——滑窗、变化率、节流——全被这一个点打乱。

```python
# 修后（:299）
ts = timestamp if timestamp is not None else time.time()
```

**新手必背**：Python 的 falsy 家族有 `0`、`0.0`、`""`、`[]`、`{}`、`None`。
`x = value or default` 在 value 为**任何** falsy 值时都会走 default；「只在 None 时用
默认值」的正确写法永远是 `value if value is not None else default`。车辆数据里 0 是
合法物理值（0A 电流、0°C 温差、t=0 起始帧），这条纪律是保命的。

### 16.5 RC8：1°C 量化的谎言——表观温升速率 10°C/s

健康场景还剩一批 `anomaly_BatteryTemp` 误报。看数据：仿真里 BatteryTemp 30 秒从 25°C
爬到 30°C，真实斜率只有 0.11~0.18°C/s，远低于 1.0°C/s 的告警阈值，可规则 30 秒内报了
5 次 critical。为什么？

**DBC 里 BatteryTemp 的分辨率是 1°C**（factor=1.0，廉价 BMS 常见的整数上报），采样周期
0.1s。温度序列是台阶状的：25,25,25,...,26,26,...,27。跨整数边界的瞬间单帧差分
ΔT=1.0、Δt=0.1，**表观速率 = 10°C/s**——阈值的 10 倍；不跨边界时表观速率 = 0。
单帧变化率规则在量化信号上只能看到 0 或 10°C/s 两种取值，**与真实升温快慢完全无关**。

修法不是调阈值（调到 10°C/s 以上会漏掉真热失控），而是换判据——用滑窗最小二乘的
`TrendRule` 替换 `RateOfChangeRule`（`src/anomaly_detection/thermal_rules.py`）：

```python
# 修前：单帧变化率，量化台阶上必然误报
RateOfChangeRule("BatteryTemp", max_rate=1.0, unit="°C/s")
# 修后：20 点（≈2s@100ms 周期）窗口回归斜率 + R² 门控
TrendRule("BatteryTemp", direction="rising", window_size=20,
          min_slope=1.0, min_r2=0.5, unit="°C")
```

窗口回归把量化台阶平均掉：健康台阶的窗口斜率 ≈ 真实斜率 0.18 ≪ 1.0，沉默；热失控
每帧 +1°C 的真实斜率 10°C/s ≫ 1.0，照样抓住。R²≥0.5 保证是「持续上升」而不是两次
随机跳动。代价是晚 ~2s 触发——对「前兆」类告警完全可接受。实测：健康行驶误报
critical×5→0；单帧版曾在过充/劣化工况把正常温升的台阶叠加压差条件后误报
`thermal_runaway_precursor` ×252/×190 条，窗口版归零；热失控故障场景检出保持。

**教训**：`(T[n] − T[n−k]) / (k·dt)` 是真实 BMS 工程里温升速率的标准算法。设计阈值前
先问信号的**分辨率与采样间隔**——否则会把测量仪器的刻度当成物理世界的变化。

### 16.6 RC9：仿真器自己撒了谎——端电压少了内阻压降

当天最深的 bug。症状：健康场景 EKF 估计的 SOC 恒定在 ~90.5%，而仿真器真值 ~80%——
**+10.5 个百分点的系统性偏差**，连续 5 帧超过 10% 阈值就报 `soc_disagreement`（16.4
那 19 条误报的主力）；真该报警的 sensor_fault 场景反而检不出来。

排查先排除库仑计数：估计值从 90.5 缓慢漂到 89.08，斜率与 SOC_Display 一致，积分本身
正常。问题出在 **OCV 锚点**——EKF 用电压观测做修正，假设 `端电压 V = OCV(SOC) + I·R`，
观测时先减掉 I·R 再查 OCV-SOC 表（第十四章）。但 `VirtualBms` 发帧时**把 OCV 值直接当
端电压用了**——没有内阻压降。估计器多减了一次不存在的 I·R，OCV 查表就系统性偏移。

修复在仿真器侧（`src/can_capture/virtual_bms.py:371-376`）：

```python
# 端电压含压降（CELL_RESISTANCE_MOHM = 1.0，与 SocEstimator 默认一致）
v_cell_sag = current * self.CELL_RESISTANCE_MOHM * 1e-3
vmax = cell_v + v_cell_sag + st["spread"] / 2 + noise_v
```

放电时电流为负 → 端电压低于 OCV，物理正确。还有一个建模决策值得注意：degradation
场景的「内阻×4」（`r_pack_mult`）**没有**乘进 sag——×4 建模的是包级接触电阻增长，
单体直流内阻保持基准值，两个电阻不在一个层级，不能混用。

结果：健康场景误报 19→0；sensor_fault 场景 EKF 估计 79.3% 贴合真值、BMS 自报
SOC_Display=93.6%（+15% 故障偏移），偏差 14.7 > 10 → 稳定检出 ×49 条。

**教训**：**数据源也是被测系统的一部分**。仿真器越逼真，测试才越可信——它失真时，
整条检测链路跟着瞎，还会嫁祸给下游（这个 bug 第一眼看像"EKF 标定不行"，真凶却是
上游发帧的物理模型）。

### 16.7 RC10：severity_weight=1 的死规则——过压告警永远不响

最后一个红：`test_overvolt_raises_threshold_alert`。过充场景 MaxCellVoltage 已拉到
4.35V（超限 4.2V），告警表还是空的。这次不是测试的锅——是规则本身「死」了：

规则引擎的评分公式是 `score = severity_weight × 归一化超限位置`。过压规则的
`severity_weight=1`，电压顶到天上去，得分也只有零点几，**永远够不到 warning 线
（0.3）**——这条规则从上线起就没响过一声。改成 `severity_weight=30`
（`src/data_pipeline/pipeline_orchestrator.py:99`），并用真实数字做端到端标定：

| MaxCellVoltage | 得分 | 等级 |
|---|---|---|
| 4.242V | 0.30 | warning 下限 |
| 4.25V | 0.357 | warning |
| 4.284V | 0.60 | critical 下限 |
| 4.30V | 0.714 | critical |
| 4.35V（故障注入值） | 1.00 | critical |

测试实测检出 ×11 条 critical。`tests/test_alarm_manager.py` 的夹具同步按 4.25V/4.35V
两档做了端到端标定断言。

**教训**：加了规则 ≠ 规则生效。每条规则都要用边界数字**端到端标定**——warning 下限在
哪、critical 下限在哪、故障注入值落在哪一档——标定表写进测试断言，才算闭环。

### 16.8 浮点累加的边界：为什么是 11 帧而不是 10 帧

当天最后一个 failure 是 `test_virtual_clock_timestamps_step_exactly`（:151）：
duration=1.0s、周期 0.1s，应该产几帧？直觉说 10 帧（0.0~0.9），实测却有 11 个时间点
（0.0~1.0）。谁对？

答案藏在浮点数里。虚拟钟是累加推进的（`virtual_bms.py:211` `_clock += cycle_sec`，
循环条件 `:190` `_clock < duration`），而 0.1 累加 10 次**不等于 1.0**，等于
0.9999999999999999——仍然小于 1.0，于是第 11 个 cycle 照样执行，时间戳舍入到 1.0。
这不是 bug，是 IEEE 754 浮点加法的自然结果；末帧「该不该有」是**语义问题**而非数值
问题。与维护者确认按闭区间语义后，测试对齐 11 个点：

```python
expected = [round(i * 0.1, 6) for i in range(11)]   # tests/test_virtual_bms.py:158
self.assertEqual(stamps, expected)
```

**教训**：测浮点时间轴，先问清区间语义（开/闭），再按实现的实际累加方式推期望帧数；
拿 `duration / cycle` 心算，迟早栽在 off-by-one 上。

### 16.9 清零 skip 与 error：依赖安装的正确姿势

failure 修完，回头清 32 个 skip 和 1 个 error——这不是「面子工程」，每个 skip 背后
都是一段没被覆盖的检测路径：

1. **`pip install python-can`**（pyproject 的 `hardware` extra）：解锁
   `test_can_bus_reader.py` 22 个 `skipUnless` 用例，全过；bench_capture 的 capture 模式
   用例（虚拟 CAN 口收发）也靠它，之前红的 7 个 bench 用例里 2 个由此转绿。
2. **`pip install paho-mqtt amqtt`**：`test_mqtt_real_broker.py` 的 loader error 消失，
   46 个用例从「没跑」变成真跑——amqtt 在测试进程里起一个**真实 MQTT broker**，
   paho 客户端连它做发布/订阅/断线重连，全过。测试总数 559→604。

安装过程有个坑值得记录：amqtt **硬 pin** `websockets<16`，pip 日志出现

```
Attempting uninstall: websockets
  Found existing installation: websockets 16.0
  Successfully uninstalled websockets-16.0
Successfully installed ... websockets-15.0.1 ...
```

——已有的 websockets 16.0 被**降级**到 15.0.1。仓库里 streamlit 也依赖 websockets，
降级会不会弄坏看板？实测 dashboard 正常，无冲突；这个结论写进了 pyproject.toml 注释，
免得后人再纠结一遍。

**教训**：装依赖要读 pip 的 uninstall/降级日志；版本被改动时，**实测受影响的其他
依赖方**，并把结论留在配置文件里。

最终体检单 `Ran 604 tests — OK (skipped=5)`。剩下 5 个 skip 全是正当环境守卫——
**不是所有 skip 都要清零**，分清「该解锁的」和「该保留的」，本身就是测试治理的一部分。

### 16.10 代码之外的两大工程坑

#### 坑一：git push 报 SEC_E_NO_CREDENTIALS——凭证明明在

症状：`git fetch / push` 直接失败：

```
fatal: schannel: AcquireCredentialsHandle failed: error calling
       AcquireCredentialsHandle (SEC_E_NO_CREDENTIALS)
```

排查三步：

1. `git config --list | grep credential` —— **空的**。这套 git 从没配置过凭证助手，
   schannel（Windows 原生 TLS 后端）不知道去哪拿凭证。
2. `cmdkey /list | findstr git` —— Windows 凭据库里**有** `git:https://github.com`
   条目（用户名 + PAT）。凭证存在，只是 git 不会去读。
3. 验证凭证有效：`git -c credential.helper=wincred credential fill`（stdin 喂
   `protocol=https` / `host=github.com`）——能吐出用户名和 token。

修复一行：`git config credential.helper wincred`（写入仓库级 .git/config）——
wincred 助手会从 Windows 凭据库读凭证，git 与凭证库就此接上。

还有个**红鲱鱼**：`gh auth status` 同时报 "token invalid"，差点得出"令牌真失效了"的
结论。实际上 gh 的校验请求走 `api.github.com`，而校园网 DNS 把这个域名污染解析到了
8.8.4.4；`github.com` 本身解析正常、443 可达，git push 根本不走 api.github.com——
所以 git 全程不受影响。**教训**：「凭证失效」和「网络不通」是两种病，先分清工具访问的
是哪个域名，再分别验证解析（`Resolve-DnsName`）与连通（`Test-NetConnection -Port 443`）。
另外自动化脚本里加 `GIT_TERMINAL_PROMPT=0`，防止 git 弹交互式提示把脚本挂死。

#### 坑二：CRLF——16 行改动伪装成 916 行 diff

提交前 `git diff --stat` 吓一跳：

```
src/can_capture/virtual_bms.py  | 916 +++++-----
tests/test_virtual_bms.py       | 959 +++++-----
```

virtual_bms.py 当天只改了 16 行，哪来的 916 行？一条命令看穿：

```
git diff --ignore-cr-at-eol --stat
src/can_capture/virtual_bms.py  |  16 ++-
tests/test_virtual_bms.py       | 157 +++++---
```

忽略行尾差异后，diff 缩回真实大小——**整个文件的行尾被翻转了**。字节级验证：HEAD
版本 CRLF=0、LF=453（Unix 行尾），工作区版本 CRLF=463、LF=0（Windows 行尾）。某个
编辑器/工具重写文件时按 CRLF 保存，git 认为"每一行都变了"。

处理分两步：

1. **治标**：把翻转的文件字节级转回 LF（`data.replace(b"\r\n", b"\n")`），diff 收敛到
   真实的 221+/85−，再提交。
2. **治本**：仓库根加 `.gitattributes`：

```
* text=auto eol=lf
*.docx binary
```

`text=auto` 让 git 自动识别文本文件、入库统一 LF；`eol=lf` 规定检出也是 LF——无论哪个
编辑器怎么保存，git 侧都稳定。`*.docx binary` 显式豁免仓库里唯一的二进制文件
（knowledge_guide.docx），防止被当文本做行尾转换而损坏。

**新手背景**：Unix 用 `\n`（LF）换行，Windows 用 `\r\n`（CRLF）。同一段文字两种字节
表示，跨平台协作若不约定行尾，每次保存都可能变成「全文件重写」，code review 时真实
改动被淹没在噪声里。

### 16.11 顺手发现的小坑：脚本资源路径不能依赖 CWD

`scripts/bench_capture.py` 找 DBC 文件用的是相对路径 `data/dbc_files/sample_bms_gbt38661.dbc`
——从仓库根跑没问题；测试框架用 subprocess 从 `tests/` 目录调它，loopback 模式 4 个用例
全报「❌ DBC 文件不存在」。文件明明在仓库里——**相对路径是相对当前工作目录（CWD）
解析的，不是相对脚本所在位置**。

修法：用 `__file__` 定位仓库根：

```python
REPO_ROOT = Path(__file__).resolve().parent.parent   # scripts/ 的上一级 = 仓库根
sys.path.insert(0, str(REPO_ROOT / "src"))
dbc_path = REPO_ROOT / "data/dbc_files/sample_bms_gbt38661.dbc"
```

用户传入的 `--dbc` 参数保持 CLI 语义：相对路径先按 CWD 解析，找不到再回退仓库根。
修完从 tests/ 目录和仓库根各跑一遍，18/18 全绿。

**教训**：脚本里的路径分两类——**自带资源**（DBC、配置、模型文件）用 `__file__` 相对
定位；**用户输入**用 CWD 相对定位。混用会让脚本「换个目录就坏」。

### 16.12 方法论复盘：调试是一场证据游戏

回看这一天的每一处修复，都带着数字证据：

| 问题 | 症状 | 根因 | 修法 | 证据 |
|------|------|------|------|------|
| 3 个红集成测试 | 查告警永远为空 | RC0-RC6 七层测试侧设置问题 | 逐层修测试 helper | 5/5 绿，failures 11→8 |
| falsy 时间戳 | 首帧 ts 混入墙钟 | `timestamp or time.time()` 吞掉 0.0 | `if timestamp is not None` | 时间轴恢复，误报源头之一消除 |
| 温升误报 | 健康 30s critical×5 | 1°C 量化 × 0.1s 采样 = 表观 10°C/s | TrendRule 窗口回归 + R² | 误报→0，过充误报 ×252→0 |
| SOC 系统偏差 | est 90.5 vs 真值 80（+10.5pp） | 仿真器端电压缺 IR sag | VirtualBms 加 I·R 压降 | 误报 19→0，故障检出 ×49 |
| 过压死规则 | 4.35V 不报警 | severity_weight=1，得分永远低于线 | weight=30 + 边界标定 | 4.25V→warning，4.35V→critical×11 |
| 11 帧还是 10 帧 | 时间戳断言失败 | 浮点累加 0.9999... < 1.0 | 确认闭区间语义，对齐 11 点 | test_virtual_bms 全绿 |
| 32 skip + 1 error | 检测路径未覆盖 | 可选依赖缺失 | python-can、paho-mqtt、amqtt | 604 用例 OK（skipped=5） |

三条可以带走的原则：

1. **先分类，再对症。** failure / error / skip 三种「不绿」的排查路径完全不同，混着修
   会互相掩盖。
2. **每处修复都要有数字对照。** 「误报 19→0」「检出 ×49」比「应该修好了」诚实得多；
   数字也防止修好一处撞坏另一处——所以每轮都要全量回归。
3. **测试与实现打架时，先问谁错了。** RC0-RC6 七层全是测试错，RC7-RC10 全是实现错。
   判断标准不是「哪边改起来省事」，而是**哪边违背了物理事实或接口契约**：0.0 是合法
   时间戳（实现错）、量化台阶不是温升（实现错）、SOC 端电压必须含内阻压降（仿真器
   错）、weight=1 够不到告警线（实现错）；而调不存在的方法（测试错）、把 200 绑错
   位置参数（测试错）。

当天提交：`33e803a`（RC7-RC10 修复 + 测试对齐）、`50ffe82`（bench_capture 工具 +
硬件指南 + 18 测试）、`edcb84a`（脚本路径与 CWD 解耦）、`c298230`（.gitattributes）。

---

## 第十七章 工程能力总结

### 17.1 项目技术栈一览

| 层级 | 技术 | 简历关键词 |
|------|------|-----------|
| CAN解析 | 手写DBC Parser + 位运算解码 | SAE J1939, DBC Protocol |
| 数据采集 | VirtualECU + LogReplay + **CANBusReader(python-can)** | HIL仿真, SIL测试, OBD-II |
| 数据传输 | InProcess Pub/Sub + **MqttBroker(paho-mqtt)** | MQTT, 消息中间件, 云端部署 |
| 时序存储 | SQLite WAL + Parquet | TSDB, 批量写入优化 |
| 异常检测 | 规则引擎 + IsolationForest | ISO 26262, GB/T 38661 |
| 报警管理 | **报警生命周期状态机**（去抖/升级/闭环/冷却抑制） | Alert Lifecycle, active/cleared |
| 热失控预警 | **热失控前兆规则组**（骤降/趋势拟合/复合判定，触发即 critical） | GB 38031, dT/dt, Composite Rules |
| SOH评估 | **五子项加权健康度**（内阻最小二乘拟合 + 缺失重归一化 + EMA平滑 + 分级告警） | Battery SOH, State of Health, 退化评估 |
| SOC估计 | **标量卡尔曼滤波**（库仑计数预测 + OCV-SOC查表观测，负载方差膨胀权重调度，SOH×温度容量联动，BMS自报独立校验） | Battery SOC, State of Charge, Kalman Filter, EKF |
| 诊断协议 | UDS ISO 14229全栈实现 + **ISO 15765-2 (ISO-TP) 传输层** | OBD-II, DTC管理, UDS over CAN |
| 可视化 | Streamlit Dashboard | 实时监控, 数据看板 |
| 测试 | unittest 604个用例全绿（依赖装齐后仅 5 个环境守卫 skip；可选依赖缺失时相应用例 skip 守护） | TDD, 覆盖率, 测试替身 |

### 17.2 面试话术要点

1. **不要说"我用了Python"** → 说"基于SAE J1939标准实现了CAN报文解析链路"
2. **不要说"做了异常检测"** → 说"设计了规则+ML融合的BMS异常评分体系，符合GB/T 38661"
3. **不要说"用了SQLite"** → 说"设计了WAL模式下的批量写入时序存储，支撑实时查询"
4. **不要说"接了python-can"** → 说"用抽象基类把仿真/回放/实车三种数据源统一到 `CANDataSource`，
   换硬件不改主循环；适配层做了四级错误提示和 monotonic 采集时限"
5. **不要说"用了MQTT"** → 说"`InProcessBroker` 与 `MqttBroker` 实现同一 ABC，
   处理了 paho 1.x/2.x 回调签名差异和重连后订阅丢失，失败语义对齐到 dropped 计数"
6. **不要说"实现了ISO-TP"** → 说"手写了 ISO 15765-2 的分段重组状态机：处理了 CAN-FD 单帧的
   2 字节 PCI 转义、块大小与 STmin 流控、连续帧序号 15→0 回绕；再用 `UdsTransport` Protocol
   把进程内直连和 CAN 传输层做成可互换，`UdsClient` 和 7 个 UDS 服务一行没改"
7. **强调踩坑经历**：大小端位提取bug、12位非对齐信号、`bytearray` 缓冲区复用、
   静默总线上 `--duration` 死等、amqtt 与 paho 同线程事件循环互锁、
   Windows 控制台 GBK 打印 emoji 崩溃、ECU 服务线程被一帧畸形数据打死、
   `ts or time.time()` 吞掉虚拟时钟的 0.0、1°C 量化造出 10°C/s 表观温升、
   仿真器端电压缺内阻压降把 EKF 带偏 10.5 个百分点、severity_weight=1 的死规则、
   schannel SEC_E_NO_CREDENTIALS 与 DNS 污染的双重假象、CRLF 翻转把 16 行改动
   伪装成 916 行 diff——这些证明你真的动手做过
8. **不要说"做了告警功能"** → 说"设计了报警生命周期状态机：连帧确认去抖、严重级只升不降原地改写、
   恢复确认后 clear_time 闭环、冷却期抑制防抖——16 帧越限只落 2 条记录，
   还能回答每次报警持续多久、烧到过几级；旧库 ALTER TABLE 原地迁移，不开开关行为一字不变"
9. **不要说"加了几个热失控规则"** → 说"把 GB 38031 热失控前兆链做成可组合规则组：带方向的骤降规则、
   滑窗最小二乘+R²门控的趋势规则、跨信号关联窗的复合规则——温升快和压差大单看都是 warning，
   10 秒内同时成立就是内短路画像，复合判定分数下限 0.6 保证触发即 critical；
   子规则 deepcopy 杜绝状态串扰，fired_now 门控杜绝告警轰炸"
10. **不要说"加了个健康度评分"** → 说"设计了五子项加权 SOH 评估：内阻不看单帧 V/I
    （OCV 漂移淹没 IR 压降），用 200 点窗口最小二乘拟合 V=b+m·I 取斜率，
    三道准入门槛宁缺毋滥，还修掉了跨帧 V/I 错配污染拟合的真 bug；
    缺失子项权重自动重归一化，传感器少装一个评估照样跑；
    EMA 平滑 + 60s 节流，慢变量走慢通道，degraded/replace 分级告警落库"

11. **不要说"加了个SOC估计"** → 说"设计了 SOC 标量卡尔曼滤波：库仑计数做预测、
    OCV-SOC 查表做观测，有效容量联动 SOH×温度因子（老化/低温同样电流掉得更多）；
    大电流时观测方差自动膨胀降权（极化污染 OCV），IR 修正还原端电压背后的真实 OCV；
    BMS 自报 SOC_Display 不融合、留作独立校验，持续分歧触发 soc_disagreement 告警——
    +2A 传感器偏差、2 小时恒流场景纯库仑 RMSE 2.3% vs EKF 0.5%"

### 17.3 后续提升方向

| 方向 | 具体行动 | 难度 | 状态 |
|------|---------|------|------|
| ~~接入真实硬件~~ | ~~买USB-CAN适配器，替换VirtualECU~~ | ⭐⭐ | ✅ P6 已完成（`CANBusReader`，22种interface） |
| ~~真MQTT~~ | ~~部署Mosquitto，替换InProcessBroker~~ | ⭐⭐ | ✅ P6 已完成（`MqttBroker`，paho 1.x/2.x） |
| 实车验证 | 拿真实USB-CAN适配器跑通 OBD-II 0x7DF 功能寻址，采集一段真实报文补进 `data/sample_can_logs/` | ⭐⭐ | ⏳ 缺硬件 |
| 真实DBC | 已补 `sample_bms_gbt38661.dbc`（6报文/26信号，29位扩展帧、全Motorola大端），报文语义参照 GB/T 27930，诊断项对应 GB/T 38661-2020；但 **PGN 取值、起始位、位长、分辨率仍是工程建模而非标准原文**，真车还需整车厂通信矩阵 | ⭐ | 🟡 部分完成（见 3.6 节溯源边界） |
| 真TSDB | 接入InfluxDB/TDengine，替换SQLite | ⭐⭐⭐ | ⏳ |
| Docker化 | 编写docker-compose.yml一键部署（broker + 管道 + dashboard） | ⭐⭐ | ⏳ |
| 更多UDS服务 | 实现WriteDataByIdentifier(0x2E)、RoutineControl(0x31) | ⭐⭐⭐ | ⏳ |
| ~~UDS over CAN~~ | ~~把 `uds_client` 挂到 `CANBusReader` 上，走 ISO-TP 分段传输~~ | ⭐⭐⭐ | ✅ 已完成（`isotp.py` + `can_transport.py` + 114 个用例，见第十章） |
| CAN-FD | ISO-TP 已支持 64 字节 DLC 与单帧 PCI 转义，但 `CANBusReader` 还只发经典帧 | ⭐⭐ | ⏳ 缺硬件 |
| SOH容量标定 | v1.1-③ 用退化痕迹加权打分；真值 SOH 需安时积分容量标定（依赖 SOC 观测），再用 EKF 融合两路证据 | ⭐⭐⭐ | 🟡 SOC 观测已随 v1.1-④ 落地，容量标定融合待做 |
| SOC 多状态 EKF | v1.1-④ 是 SOC 单状态标量卡尔曼；下一步联合辨识内阻/SOC（多状态 EKF），难点在电压方程里两者耦合、需激励充分才可观测 | ⭐⭐⭐ | ⏳ |
| ~~检测链路校准~~ | ~~故障注入全场景验证：误报清零、检出率标定~~ | ⭐⭐ | ✅ v1.1-⑥ 已完成（RC7-RC10，见第十六章） |
| ~~测试套件全绿~~ | ~~FAIL/ERROR/SKIP 逐项清零~~ | ⭐⭐ | ✅ v1.1-⑥ 已完成（604 用例 OK，见第十六章） |
| ~~台架采集脚本~~ | ~~probe/loopback/capture 三模式 CLI + 硬件指南~~ | ⭐ | ✅ v1.1-⑥ 已完成（`scripts/bench_capture.py` + `docs/hardware_guide.md`） |

---

> 📝 **文档版本**: v1.8 | **最后更新**: 2026-12-12
> **配套仓库**: https://github.com/liucm668/vehicle-health-monitor
