"""UDP 封包解碼／編碼（與 firmware/LegGuardianR4/protocol.h 一一對應）。"""
from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass, field

import numpy as np

MAGIC = b"LG"
VERSION = 1
PT_EMG, PT_IMU, PT_EVENT, PT_STATUS, PT_CAL = 1, 2, 3, 4, 5
EV_MOTION_START, EV_STOOD, EV_SAT, EV_CAL_START = 1, 2, 3, 10
STATE_NAMES = {0: "idle", 1: "streaming", 2: "calibrating"}

HEADER = struct.Struct("<2sBBIIQ")            # 20 B
EMG_HEAD = struct.Struct("<HBBBB")            # 6 B
IMU_HEAD = struct.Struct("<HBB")              # 4 B
IMU_SAMPLE = np.dtype([("ax", "<i2"), ("ay", "<i2"), ("az", "<i2"),
                       ("gx", "<i2"), ("gy", "<i2"), ("gz", "<i2"),
                       ("angle", "<i2"), ("rate", "<i2")])   # 16 B
EVENT = struct.Struct("<BBBBff")
STATUS = struct.Struct("<BBBbHHHBBIIIH")
CAL = struct.Struct("<BBBB2f2f2f3f3f")


def crc16(data: bytes) -> int:
    """CRC16-CCITT（init 0xFFFF, poly 0x1021），與韌體相同。"""
    return binascii.crc_hqx(data, 0xFFFF)


class PacketError(ValueError):
    pass


@dataclass
class Packet:
    type: int
    device_id: int
    seq: int
    t_us: int
    body: dict = field(default_factory=dict)


def decode(buf: bytes) -> Packet:
    if len(buf) < HEADER.size + 2:
        raise PacketError("too short")
    payload, crc = buf[:-2], int.from_bytes(buf[-2:], "little")
    if crc16(payload) != crc:
        raise PacketError("crc mismatch")
    return parse(payload, VERSION)


def parse(payload: bytes, version: int) -> Packet:
    """解析去掉 CRC（與簽章）後的內容；長度與欄位不符時一律丟出 PacketError。"""
    try:
        return _parse(payload, version)
    except PacketError:
        raise
    except (struct.error, ValueError) as e:
        raise PacketError(str(e)) from e


def _parse(payload: bytes, version: int) -> Packet:
    magic, ver, ptype, dev, seq, t_us = HEADER.unpack_from(payload, 0)
    if magic != MAGIC or ver != version:
        raise PacketError("bad magic/version")
    off = HEADER.size
    body: dict = {}
    if ptype == PT_EMG:
        fs, n, ch, sat, _ = EMG_HEAD.unpack_from(payload, off)
        if not (fs and n and ch):
            raise PacketError("empty EMG block")
        off += EMG_HEAD.size
        data = np.frombuffer(payload, dtype="<i2", count=n * ch, offset=off).reshape(n, ch)
        body = {"fs": fs, "n": n, "ch": ch, "sat": sat, "uv": data.astype(np.int16)}
    elif ptype == PT_IMU:
        fs, n, _ = IMU_HEAD.unpack_from(payload, off)
        if not (fs and n):
            raise PacketError("empty IMU block")
        off += IMU_HEAD.size
        s = np.frombuffer(payload, dtype=IMU_SAMPLE, count=n, offset=off)
        body = {
            "fs": fs, "n": n,
            "acc_g": np.stack([s["ax"], s["ay"], s["az"]], 1) / 1000.0,
            "gyr_dps": np.stack([s["gx"], s["gy"], s["gz"]], 1) / 10.0,
            "angle_deg": s["angle"] / 100.0,
            "rate_dps": s["rate"] / 10.0,
        }
    elif ptype == PT_EVENT:
        code, stands, reps, _, v1, v2 = EVENT.unpack_from(payload, off)
        body = {"code": code, "stands": stands, "reps": reps, "v1": v1, "v2": v2}
    elif ptype == PT_STATUS:
        (fw_maj, fw_min, state, rssi, batt, emg_fs, imu_fs, emg_ch, imu_ok,
         dropped, uptime, overruns, reps) = STATUS.unpack_from(payload, off)
        body = {"fw": f"{fw_maj}.{fw_min}", "state": STATE_NAMES.get(state, str(state)),
                "rssi": rssi, "battery_mv": batt, "emg_fs": emg_fs, "imu_fs": imu_fs,
                "emg_ch": emg_ch, "imu_ok": bool(imu_ok), "dropped": dropped,
                "uptime_s": uptime, "overruns": overruns, "reps": reps}
    elif ptype == PT_CAL:
        v = CAL.unpack_from(payload, off)
        body = {"ok": bool(v[0]), "still": bool(v[1]), "n_ch": v[2],
                "rest_rms_uv": list(v[4:6]), "mains_ratio": list(v[6:8]),
                "mid_mv": list(v[8:10]), "gyro_bias": list(v[10:13]), "up_ref": list(v[13:16])}
    else:
        raise PacketError(f"unknown type {ptype}")
    return Packet(ptype, dev, seq, t_us, body)


# ---------------------------------------------------------------------------
# 編碼（給模擬裝置與測試使用）
# ---------------------------------------------------------------------------
def _wrap(ptype: int, dev: int, seq: int, t_us: int, payload: bytes) -> bytes:
    raw = HEADER.pack(MAGIC, VERSION, ptype, dev, seq, t_us) + payload
    return raw + crc16(raw).to_bytes(2, "little")


def encode_emg(dev, seq, t_us, fs, uv: np.ndarray, sat: int = 0) -> bytes:
    uv = np.clip(np.rint(uv), -32768, 32767).astype("<i2")
    n, ch = uv.shape
    return _wrap(PT_EMG, dev, seq, t_us, EMG_HEAD.pack(fs, n, ch, sat, 0) + uv.tobytes())


def encode_imu(dev, seq, t_us, fs, acc_g, gyr_dps, angle_deg, rate_dps) -> bytes:
    n = len(angle_deg)
    s = np.zeros(n, dtype=IMU_SAMPLE)
    clip = lambda v: np.clip(np.rint(v), -32768, 32767)
    s["ax"], s["ay"], s["az"] = (clip(acc_g[:, i] * 1000) for i in range(3))
    s["gx"], s["gy"], s["gz"] = (clip(gyr_dps[:, i] * 10) for i in range(3))
    s["angle"], s["rate"] = clip(np.asarray(angle_deg) * 100), clip(np.asarray(rate_dps) * 10)
    return _wrap(PT_IMU, dev, seq, t_us, IMU_HEAD.pack(fs, n, 0) + s.tobytes())


def encode_event(dev, seq, t_us, code, stands=0, reps=0, v1=0.0, v2=0.0) -> bytes:
    return _wrap(PT_EVENT, dev, seq, t_us, EVENT.pack(code, stands, reps, 0, v1, v2))


def encode_status(dev, seq, t_us, state=0, rssi=-50, battery_mv=0, emg_fs=1000, imu_fs=100,
                  dropped=0, uptime_s=0, overruns=0, reps=0) -> bytes:
    return _wrap(PT_STATUS, dev, seq, t_us,
                 STATUS.pack(1, 0, state, rssi, battery_mv, emg_fs, imu_fs, 2, 1,
                             dropped, uptime_s, overruns, reps))


def encode_cal(dev, seq, t_us, ok=True, still=True, rest_rms=(6, 7), mains=(0.01, 0.02),
               mid=(2500, 2500), bias=(0, 0, 0), up=(0, 0, 1)) -> bytes:
    return _wrap(PT_CAL, dev, seq, t_us,
                 CAL.pack(int(ok), int(still), 2, 0, *rest_rms, *mains, *mid, *bias, *up))
