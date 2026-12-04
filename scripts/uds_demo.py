#!/usr/bin/env python3
"""UDS诊断协议演示脚本

模拟完整的车载诊断流程:
1. 建立诊断会话
2. 读取车辆信息 (VIN)
3. 读取DTC故障码
4. 安全访问解锁
5. 清除DTC
6. ECU复位

用法:
    python scripts/uds_demo.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from uds_protocol.constants import RESET_TYPE, SESSION_TYPE
from uds_protocol.ecu_simulator import EcuSimulator
from uds_protocol.uds_client import UdsClient

# Windows 控制台默认 GBK/CP936，直接 print ✅ ▶ 💾 等字符会抛 UnicodeEncodeError，
# 所以入口处统一把标准输出切到 UTF-8。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def print_section(title: str):
    print(f"\n{'='*60}")
    print(f"  {title}")
    print(f"{'='*60}")


def print_exchange(client: UdsClient, description: str):
    exchange = client.last_exchange
    status = "✅ OK" if exchange.get("is_positive") else "❌ NRC"
    print(f"  [{status}] {description}")
    print(f"         TX: {exchange.get('request', 'N/A')}")
    print(f"         RX: {exchange.get('response', 'N/A')}")


def main():
    print("=" * 60)
    print("  UDS (ISO 14229) 诊断协议演示")
    print("  Vehicle Health Monitor - P5 Module")
    print("=" * 60)

    # Initialize ECU simulator with sample DTCs
    ecu = EcuSimulator(load_sample_dtcs=True)
    client = UdsClient(ecu)

    # ─── Step 1: Read VIN in default session ────────────────
    print_section("Step 1: 读取车辆识别码 (ReadDataByIdentifier 0x22)")
    vin = client.read_vin()
    print_exchange(client, f"VIN = {vin}")

    # ─── Step 2: Read DTCs in default session ───────────────
    print_section("Step 2: 读取DTC故障码 (ReadDTCInformation 0x19)")
    count = client.read_number_of_dtcs(0xFF)
    print_exchange(client, f"DTC总数 = {count}")

    dtcs = client.read_dtcs_by_status(0xFF)
    for dtc in dtcs:
        print(f"         DTC {dtc['dtc_hex']} | Status: 0x{dtc['status']:02X}")

    # ─── Step 3: Try ECU Reset (should fail in default session) ──
    print_section("Step 3: 尝试ECU复位 (应被拒绝 - 需要扩展会话)")
    result = client.ecu_reset(RESET_TYPE.HARD_RESET)
    print_exchange(client, f"ECU Reset = {'成功' if result else '被拒绝'}")

    # ─── Step 4: Switch to Extended Diagnostic Session ──────
    print_section("Step 4: 切换到扩展诊断会话 (DiagnosticSessionControl 0x10)")
    result = client.switch_session(SESSION_TYPE.EXTENDED)
    print_exchange(client, f"Extended Session = {'成功' if result else '失败'}")

    # ─── Step 5: Security Access ────────────────────────────
    print_section("Step 5: 安全访问 (SecurityAccess 0x27)")
    seed = client.security_access_request_seed()
    print_exchange(client, f"Seed = 0x{seed:08X}" if seed else "Seed request failed")

    if seed is not None:
        key = seed ^ 0xA5A5A5A5  # Simple XOR algorithm
        result = client.security_access_send_key(key)
        print_exchange(client, f"Key = 0x{key:08X} → {'解锁成功' if result else '解锁失败'}")

    # ─── Step 6: Clear DTCs (now allowed in extended session) ──
    print_section("Step 6: 清除所有DTC (ClearDiagnosticInformation 0x14)")
    result = client.clear_all_dtcs()
    print_exchange(client, f"Clear DTCs = {'成功' if result else '失败'}")

    remaining = client.read_number_of_dtcs(0xFF)
    print(f"         剩余DTC数量 = {remaining}")

    # ─── Step 7: TesterPresent (keep session alive) ─────────
    print_section("Step 7: TesterPresent心跳 (0x3E)")
    for i in range(3):
        client.tester_present(suppress_response=True)
    print("  ✅ 发送了3次TesterPresent (suppress positive response)")

    # ─── Step 8: ECU Reset (now allowed) ────────────────────
    print_section("Step 8: ECU硬复位 (ECUReset 0x11)")
    result = client.ecu_reset(RESET_TYPE.HARD_RESET)
    print_exchange(client, f"Hard Reset = {'成功' if result else '失败'}")

    # ─── Summary ────────────────────────────────────────────
    print_section("演示完成")
    print("""
  📋 覆盖的UDS服务:
     • 0x10 DiagnosticSessionControl (会话控制)
     • 0x11 ECUReset (ECU复位)
     • 0x19 ReadDTCInformation (读取故障码)
     • 0x14 ClearDiagnosticInformation (清除故障码)
     • 0x22 ReadDataByIdentifier (读取数据标识符)
     • 0x27 SecurityAccess (安全访问)
     • 0x3E TesterPresent (测试在线)

  🎯 面试要点:
     • ISO 14229 标准合规的服务实现
     • 会话状态机管理 (Default→Extended→Programming)
     • 安全访问的种子-密钥机制
     • DTC状态位掩码过滤 (GB/T 38661)
     • NRC负响应码的正确使用
""")


if __name__ == "__main__":
    main()
