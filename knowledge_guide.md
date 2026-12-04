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
- [第九章 工程能力总结](#第九章-工程能力总结)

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

DBC是Vector公司定义的CAN数据库格式，本质是一个纯文本文件。我们的`sample_powertrain.dbc`定义了3条消息、14个信号。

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

### 4.2 CAN解码器(can_decoder.py)

**核心算法**：`_extract_signal()` —— 从原始字节中提取一个信号的值

```python
@staticmethod
def _extract_signal(data: bytes, signal: SignalDef) -> int:
    # Step 1: 把整个数据转为小端整数
    data_int = int.from_bytes(data, byteorder="little")
    
    # Step 2: 根据字节序计算LSB位置
    if signal.byte_order == "little_endian":
        lsb = signal.start_bit   # 小端直接用
    else:
        # 大端需要换算（略复杂，此处省略）
        msb_le = (msb_be // 8) * 8 + (msb_be % 8)
        lsb = msb_le - signal.bit_length + 1
    
    # Step 3: 移位 + 掩码提取
    mask = (1 << signal.bit_length) - 1
    raw = (data_int >> lsb) & mask
    
    # Step 4: 有符号数符号扩展
    if signal.value_type == "-":
        sign_bit = 1 << (signal.bit_length - 1)
        if raw & sign_bit:
            raw -= 1 << signal.bit_length
    
    return raw
```

**图解Step 3**（以12位信号、start_bit=4为例）：
```
data_int (LE): ...xxxx BBBB AAAA xxxx    (A=bit4-7, B=bit8-11)

右移4位:       ...xxxx xxxx BBBB AAAA    ← lsb对齐到bit0
掩码0xFFF:     ...0000 0000 BBBB AAAA    ← 只保留12位
结果:          BBBB AAAA                  ← 12位原始值
```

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

## 第九章 工程能力总结

### 9.1 项目技术栈一览

| 层级 | 技术 | 简历关键词 |
|------|------|-----------|
| CAN解析 | 手写DBC Parser + 位运算解码 | SAE J1939, DBC Protocol |
| 数据采集 | VirtualECU + LogReplay | HIL仿真, SIL测试 |
| 数据传输 | InProcess Pub/Sub | MQTT, 消息中间件 |
| 时序存储 | SQLite WAL + Parquet | TSDB, 批量写入优化 |
| 异常检测 | 规则引擎 + IsolationForest | ISO 26262, GB/T 38661 |
| 诊断协议 | UDS ISO 14229全栈实现 | OBD-II, DTC管理 |
| 可视化 | Streamlit Dashboard | 实时监控, 数据看板 |
| 测试 | unittest 112个用例 | TDD, 覆盖率 |

### 9.2 面试话术要点

1. **不要说"我用了Python"** → 说"基于SAE J1939标准实现了CAN报文解析链路"
2. **不要说"做了异常检测"** → 说"设计了规则+ML融合的BMS异常评分体系，符合GB/T 38661"
3. **不要说"用了SQLite"** → 说"设计了WAL模式下的批量写入时序存储，支撑实时查询"
4. **强调踩坑经历**：大小端位提取bug、12位非对齐信号、sandbox权限问题——这些证明你真的动手做过

### 9.3 后续提升方向

| 方向 | 具体行动 | 难度 |
|------|---------|------|
| 接入真实硬件 | 买USB-CAN适配器(PCAN/Kvaser)，替换VirtualECU | ⭐⭐ |
| 真MQTT | 部署Mosquitto，替换InProcessBroker | ⭐⭐ |
| 真TSDB | 接入InfluxDB/TDengine，替换SQLite | ⭐⭐⭐ |
| Docker化 | 编写docker-compose.yml一键部署 | ⭐⭐ |
| CI/CD | GitHub Actions自动测试+发布 | ⭐⭐ |
| 更多UDS服务 | 实现WriteDataByIdentifier(0x2E)、RoutineControl(0x31) | ⭐⭐⭐ |

---

> 📝 **文档版本**: v1.0 | **最后更新**: 2026-12-03
> **配套仓库**: https://github.com/liucm668/vehicle-health-monitor
