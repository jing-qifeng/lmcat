#!/usr/bin/env python3
"""读取单台 Ascend 主机的逐芯片 HBM 占用，输出单行 JSON。

使用 DCMI 共享库直读（ctypes），不 fork npu-smi，单次全量查询在毫秒级，
适合每分钟一次的周期采集。

单独运行可用于调试：
    python3 probe.py            # 输出紧凑 JSON
    python3 probe.py --pretty   # 便于人眼查看
"""

import ctypes
import json
import os
import socket
import sys
import time

LIB_PATH = os.environ.get("DCMI_LIB", "/usr/local/dcmi/libdcmi.so")

# 见 /usr/local/dcmi/dcmi_interface_api.h
UTIL_AICORE = 2
UTIL_HBM = 6
UTIL_HBM_BW = 10

MAX_PROCS = 128
# dcmi_get_card_list 的 card_num 最大为 64，A2 单机常见 8 张，A3 超节点可以更多。
MAX_CARDS = 64
# 单卡 NPU 个数由 DCMI 返回。A2 的 device_id_max 为 1，A3 为 2；再大的值截断，避免读到脏数据。
MAX_NPUS_PER_CARD = 8


class HbmInfo(ctypes.Structure):
    """struct dcmi_hbm_info"""

    _fields_ = [
        ("memory_size", ctypes.c_ulonglong),       # MB
        ("freq", ctypes.c_uint),
        ("memory_usage", ctypes.c_ulonglong),      # MB
        ("temp", ctypes.c_int),                    # ℃
        ("bandwith_util_rate", ctypes.c_uint),     # %
    ]


class ChipInfo(ctypes.Structure):
    """struct dcmi_chip_info.

    aicore_cnt is not displayed, but it has to be in the buffer. DCMI writes
    the whole struct, and a short buffer corrupts the heap.
    """

    _fields_ = [
        ("chip_type", ctypes.c_char * 32),
        ("chip_name", ctypes.c_char * 32),
        ("chip_ver", ctypes.c_char * 32),
        ("aicore_cnt", ctypes.c_uint),
    ]


class ProcInfo(ctypes.Structure):
    """struct dcmi_proc_info"""

    _fields_ = [
        ("proc_id", ctypes.c_int),
        ("_pad", ctypes.c_int),
        ("proc_mem_usage", ctypes.c_ulong),        # MB
    ]


def load_lib(path=LIB_PATH):
    if not os.path.exists(path):
        raise RuntimeError("DCMI library not found: %s" % path)
    lib = ctypes.CDLL(path)
    lib.dcmi_get_card_list.argtypes = [
        ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int), ctypes.c_int]
    lib.dcmi_get_device_num_in_card.argtypes = [
        ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
    device_ids = getattr(lib, "dcmi_get_device_id_in_card", None)
    if device_ids is not None:
        device_ids.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
        ]
    chip_info = getattr(lib, "dcmi_get_device_chip_info", None)
    if chip_info is not None:
        chip_info.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.POINTER(ChipInfo)]
    lib.dcmi_get_device_hbm_info.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.POINTER(HbmInfo)]
    lib.dcmi_get_device_utilization_rate.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_uint)]
    lib.dcmi_get_device_resource_info.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    return lib


def npu_device_ids(device_id_max=None, device_num=None):
    """返回这张卡上的 NPU device_id。

    ``device_id_max`` 来自 ``dcmi_get_device_id_in_card``，只计 NPU。
    A2 为 1，A3 为 2；等于该值的 id 是 MCU，不查 HBM。
    旧驱动没有这个接口时，退回 ``dcmi_get_device_num_in_card``。
    """
    count = device_id_max if isinstance(device_id_max, int) and device_id_max > 0 else None
    if count is None and isinstance(device_num, int) and device_num > 0:
        count = device_num
    if not count:
        return []
    return list(range(min(count, MAX_NPUS_PER_CARD)))


def _device_ids_for_card(lib, card):
    device_id_max = None
    device_ids = getattr(lib, "dcmi_get_device_id_in_card", None)
    if device_ids is not None:
        npu = ctypes.c_int(0)
        mcu = ctypes.c_int(0)
        cpu = ctypes.c_int(0)
        if device_ids(card, ctypes.byref(npu), ctypes.byref(mcu), ctypes.byref(cpu)) == 0:
            device_id_max = int(npu.value)
    device_num = None
    devs = ctypes.c_int(0)
    if lib.dcmi_get_device_num_in_card(card, ctypes.byref(devs)) == 0:
        device_num = int(devs.value)
    return npu_device_ids(device_id_max, device_num)


def list_devices(lib):
    """返回 [(card_id, device_id)]，按卡/芯片顺序排列。"""
    count = ctypes.c_int(0)
    cards = (ctypes.c_int * MAX_CARDS)()
    rc = lib.dcmi_get_card_list(ctypes.byref(count), cards, MAX_CARDS)
    if rc != 0:
        raise RuntimeError("dcmi_get_card_list rc=%d" % rc)
    present = min(max(count.value, 0), MAX_CARDS)
    devices = []
    for card in list(cards[:present]):
        devices.extend((int(card), dev) for dev in _device_ids_for_card(lib, int(card)))
    return devices


def chip_model(lib, card, dev):
    """芯片名字，例如 Ascend910B / Ascend910C。接口不存在或失败时返回 None。"""
    query = getattr(lib, "dcmi_get_device_chip_info", None)
    if query is None:
        return None
    info = ChipInfo()
    if query(card, dev, ctypes.byref(info)) != 0:
        return None
    name = info.chip_name.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
    return name or None


def utilization(lib, card, dev, kind):
    value = ctypes.c_uint(0)
    if lib.dcmi_get_device_utilization_rate(card, dev, kind, ctypes.byref(value)) == 0:
        return int(value.value)
    return None


def processes(lib, card, dev):
    """返回 (进程数, 进程占用之和 MB)。"""
    count = ctypes.c_int(MAX_PROCS)
    buf = (ProcInfo * MAX_PROCS)()
    if lib.dcmi_get_device_resource_info(card, dev, buf, ctypes.byref(count)) != 0:
        return 0, 0
    n = max(count.value, 0)
    return n, sum(int(buf[i].proc_mem_usage) for i in range(n))


def collect():
    lib = load_lib()
    lib.dcmi_init()  # 重复初始化返回非 0 也无妨，后续接口仍可用

    chips, errors = [], []
    for slot, (card, dev) in enumerate(list_devices(lib)):
        info = HbmInfo()
        rc = lib.dcmi_get_device_hbm_info(card, dev, ctypes.byref(info))
        total = int(info.memory_size)
        if rc != 0 or total <= 0:
            msg = "card%d/dev%d rc=%d" % (card, dev, rc)
            errors.append(msg)
            chips.append({
                "slot": slot, "card": card, "dev": dev,
                "model": None,
                "total_mb": None, "used_mb": None, "pct": None,
                "aicore": None, "hbm_util": None, "hbm_bw": None,
                "temp": None, "procs": None, "proc_mem_mb": None,
                "error": msg,
            })
            continue

        used = max(int(info.memory_usage), 0)
        procs, proc_mem = processes(lib, card, dev)
        chips.append({
            "slot": slot,
            "card": card,
            "dev": dev,
            "model": chip_model(lib, card, dev),
            "total_mb": total,
            "used_mb": used,
            "pct": round(used * 100.0 / total, 1),
            "aicore": utilization(lib, card, dev, UTIL_AICORE),
            "hbm_util": utilization(lib, card, dev, UTIL_HBM),
            "hbm_bw": utilization(lib, card, dev, UTIL_HBM_BW),
            "temp": int(info.temp),
            "procs": procs,
            "proc_mem_mb": proc_mem,
        })

    return {
        "ok": not errors,
        "ts": int(time.time()),
        "hostname": socket.gethostname(),
        "driver": LIB_PATH,
        "chips": chips,
        "errors": errors,
    }


def main(argv):
    try:
        result = collect()
        rc = 0
    except Exception as exc:  # noqa: BLE001 - 需要把错误回传给采集端
        result = {"ok": False, "ts": int(time.time()), "hostname": socket.gethostname(),
                  "chips": [], "errors": ["%s: %s" % (type(exc).__name__, exc)]}
        rc = 1
    if "--pretty" in argv:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
