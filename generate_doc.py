"""Generate project explanation Word document for mobile reading."""

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

doc = Document()

# -- Styles --
style = doc.styles['Normal']
font = style.font
font.name = 'Microsoft YaHei'
font.size = Pt(11)

# -- Title --
title = doc.add_heading('智能车辆健康监控平台 — 项目讲解', level=0)
title.alignment = WD_ALIGN_PARAGRAPH.CENTER

doc.add_paragraph('')

# ============================================================
# Section 1: Overview
# ============================================================
doc.add_heading('一、这个项目到底在干什么？', level=1)

doc.add_paragraph(
    '想象一辆新能源车。车里有几十个"小电脑"（叫ECU），分别管发动机、电池、空调等。'
    '它们之间通过一根网线（叫CAN总线）互相发消息。'
)
doc.add_paragraph(
    '这个项目就是：用代码模拟这辆车从"跑起来"到"出故障"再到"修好"的全过程。'
    '不需要真车，全部在电脑上完成。'
)

# ============================================================
# Section 2: Five Phases
# ============================================================
doc.add_heading('二、五个阶段分别干了什么？', level=1)

# P1
doc.add_heading('P1：让虚拟的车"跑起来"', level=2)
doc.add_paragraph('问题：真实ECU发的消息是一串十六进制数字，人看不懂。')
doc.add_paragraph('我们做了什么：')
p = doc.add_paragraph(style='List Bullet')
p.add_run('写了一个虚拟ECU').bold = True
p.add_run('：假装自己是车的电池管理器，每100毫秒吐出一条数据，模拟怠速、加速、充电等状态，还能故意制造故障')
p = doc.add_paragraph(style='List Bullet')
p.add_run('写了一个翻译器').bold = True
p.add_run('（DBC解析器+CAN解码器）：把十六进制翻译成"发动机转速1500转、电池电压412伏、电量79.5%"')
doc.add_paragraph('类比：就像你听不懂外语，我们写了个翻译软件，把车的"语言"翻译成中文。')

# P2
doc.add_heading('P2：把数据存下来', level=2)
doc.add_paragraph('问题：数据一闪而过，没法回头分析。')
doc.add_paragraph('我们做了什么：')
p = doc.add_paragraph(style='List Bullet')
p.add_run('搭了一条数据流水线').bold = True
p.add_run('：虚拟ECU产生的数据 → 消息队列（类似快递分拣中心）→ 存入数据库')
p = doc.add_paragraph(style='List Bullet')
p.add_run('写了查询接口').bold = True
p.add_run('：可以按时间、按信号名查历史数据')
doc.add_paragraph('类比：就像行车记录仪，不光能实时看画面，还能回放昨天的录像。')

# P3
doc.add_heading('P3：让AI自动发现异常', level=2)
doc.add_paragraph('问题：数据太多了，人盯不过来。')
doc.add_paragraph('我们做了什么：')
p = doc.add_paragraph(style='List Bullet')
p.add_run('规则检测').bold = True
p.add_run('：根据国家标准，比如"电芯电压不能超过4.2伏"，超了就报警')
p = doc.add_paragraph(style='List Bullet')
p.add_run('AI检测').bold = True
p.add_run('：用机器学习学习"正常数据长什么样"，遇到不一样的就打分')
p = doc.add_paragraph(style='List Bullet')
p.add_run('两者结合').bold = True
p.add_run('：规则占60%，AI占40%，综合评分超过阈值就触发告警')
doc.add_paragraph('类比：就像医院体检，既有硬标准，也有AI根据整体指标判断"组合起来不太对劲"。')

# P4
doc.add_heading('P4：做个监控大屏', level=2)
doc.add_paragraph('问题：数据和告警都在数据库里，不直观。')
doc.add_paragraph('我们做了什么：用Streamlit做了网页看板，实时波形图、告警统计一目了然。')
doc.add_paragraph('类比：就像交警指挥中心的监控大屏。')

# P5
doc.add_heading('P5：模拟4S店的诊断仪', level=2)
doc.add_paragraph('问题：车出了故障码，怎么读出来、怎么清除？')
doc.add_paragraph('我们做了什么：按照国际标准ISO 14229，实现了诊断仪的核心功能：')
for item in [
    '读取车辆VIN码',
    '读取/清除故障码（DTC）',
    '安全解锁（防止随便清故障码）',
    'ECU复位重启',
]:
    doc.add_paragraph(item, style='List Bullet')
doc.add_paragraph('类比：就像4S店技师插上诊断仪，读故障码、修完再清掉。')

# ============================================================
# Section 3: P1 Deep Dive
# ============================================================
doc.add_heading('三、P1详解（面试重点）', level=1)

doc.add_heading('1. DBC解析器 —— "翻译词典"', level=2)
doc.add_paragraph(
    'DBC是一种文本格式的通信词典，定义了CAN总线上每条消息的含义。'
    '比如："ID为1536的消息叫ENGINE_DATA_01，第0位开始的16位是发动机转速，单位rpm"。'
)
doc.add_paragraph(
    '我们手写了一个解析器，逐行读取DBC文件，把这些定义解析成Python对象。'
    '面试时可以说："用现成库当然可以，但手写让我真正理解了位布局规则。"'
)

doc.add_heading('2. CAN解码器 —— "实时翻译官"', level=2)
doc.add_paragraph(
    '核心算法是小端位提取。CAN帧是8个字节，每个信号可能跨字节、不对齐。'
)
doc.add_paragraph('我们的做法：')
doc.add_paragraph('① 把8字节数据当作一个小端整数', style='List Number')
doc.add_paragraph('② 直接移位+掩码提取原始值', style='List Number')
doc.add_paragraph('③ 乘以系数+偏移量得到物理值', style='List Number')
doc.add_paragraph(
    '踩过的坑：最初用大端思维按字节拼接，非字节对齐的信号全部解错。'
    '改成LE整数方案后所有测试通过。这个bug修复过程本身就是很好的面试素材。'
)

doc.add_heading('3. 虚拟ECU仿真器 —— "假车"', level=2)
doc.add_paragraph('它模拟了：')
for item in [
    '5种工况：怠速、加速、减速、充电、混合',
    '3种故障注入：电芯过压、温度失控、通信超时',
    '物理真实性：信号平滑过渡（不会跳变）、传感器噪声、库仑计数SOC',
]:
    doc.add_paragraph(item, style='List Bullet')
doc.add_paragraph(
    '库仑计数SOC就是BMS最基本的电量估算方法：'
    'SOC(t) = SOC(0) - 累计电流×时间 / 电池容量 × 100%'
)

# ============================================================
# Section 4: Resume
# ============================================================
doc.add_heading('四、简历怎么写（通俗版）', level=1)

doc.add_paragraph('智能车辆健康监控与故障预警平台', style='Heading 3')
doc.add_paragraph('独立开发 | Python | GitHub: liucm668/vehicle-health-monitor')

items = [
    '用Python模拟了一辆新能源车的CAN通信过程：解析DBC通信矩阵、解码原始报文为物理信号，并开发了能模拟多种工况和电池故障的虚拟ECU',
    '搭建了数据采集→存储→AI分析的完整管道：消息队列传输 + SQLite时序存储 '
    '+ 国标规则引擎与机器学习融合的异常检测，自动识别电压突变、电芯过压等故障并分级告警',
    '实现了车载诊断仪的核心功能（ISO 14229 UDS协议）：读取VIN和故障码、'
    '安全解锁、清除DTC、ECU复位等7个标准诊断服务',
    '开发了Streamlit实时监控看板；全项目3900+行代码，112个自动化测试，零外部依赖即可运行',
]
for item in items:
    doc.add_paragraph(item, style='List Bullet')

# ============================================================
# Section 5: Interview Tips
# ============================================================
doc.add_heading('五、面试怎么说', level=1)

doc.add_paragraph('30秒版本：', style='Heading 3')
doc.add_paragraph(
    '"我做了一个车辆健康监控平台，用纯Python实现了从CAN数据采集到AI异常检测到UDS诊断的完整链路。'
    '虚拟ECU仿真器模拟5种工况和3种故障注入，手写DBC解析器做小端位提取，'
    '规则引擎加Isolation Forest双轨异常检测，还完整实现了ISO 14229的7个UDS诊断服务。'
    '整个项目3900行代码、112个测试、零外部依赖可运行。"'
)

doc.add_paragraph('高频追问准备：', style='Heading 3')

qa = [
    ('Q: 为什么选手写DBC解析而不是用cantools？',
     'A: cantools封装了细节，手写让我理解了位布局和大小端差异。'
     '实际项目中我会用成熟库，但理解底层原理能帮我排查问题。'),
    ('Q: 小端位提取的坑是什么？',
     'A: 大端思维会按字节偏移拼接，对非字节对齐的信号会算错。'
     '正确做法是把整个帧转LE整数后直接移位。'),
    ('Q: VirtualECU和真实ECU的区别？',
     'A: 接口相同（都输出CANFrame），内部用简化物理模型替代真实电化学。'
     '接入真实硬件只需替换DataSource接口，不改下游代码。'),
    ('Q: 为什么规则权重比ML高？',
     'A: 车辆安全系统中确定性规则的误报率远低于ML。'
     '国标定义的阈值是经过验证的安全边界，ML作为补充捕捉渐变异常。'),
]
for q, a in qa:
    p = doc.add_paragraph()
    p.add_run(q).bold = True
    doc.add_paragraph(a)

# Save
import os

output_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'project_guide.docx')
doc.save(output_path)
print(f'Saved to {output_path}')
