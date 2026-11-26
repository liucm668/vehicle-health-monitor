"""CAN总线数据解析模块

支持DBC文件解析、多帧传输协议(J1939 TP)、信号解码与物理值转换。
"""

from .dbc_parser import DBCParser
from .can_decoder import CANDecoder

__all__ = ["DBCParser", "CANDecoder"]
