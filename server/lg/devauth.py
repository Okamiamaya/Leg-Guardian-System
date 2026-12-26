"""裝置封包身分驗證（HMAC-SHA256）與防重放，與 firmware/LegGuardianR4/secure.h 一一對應。

裝置 → 電腦：[Header(version=2)][Payload][boot u64][sess u64][tag 16 B][CRC16 2 B]
電腦 → 裝置：b"LC" | ver | 0 | device_id u32 | boot u64 | sess u64 | ctr u32 | 文字指令 | tag 16 B
  tag  = HMAC-SHA256(裝置金鑰, tag 之前的全部內容) 的前 16 byte
  boot = 裝置每次開機（或重新尋找電腦）都不同的編號：舊的電腦指令不能拿來重放
  sess = 電腦發給裝置的連線編號，只會變大：舊的裝置資料不能拿來重放

連線流程：裝置送 STATUS（sess=0）→ 電腦回 LGSRV（帶新的 sess）→ 裝置之後的封包都帶這個 sess，
電腦收到帶新 sess 的封包才登記裝置並接受資料。封包有驗證但沒有加密。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import struct
import time
from pathlib import Path

from . import protocol as P

SIGNED_VERSION = 2
KEY_LEN, TAG_LEN = 32, 16
TRAILER = struct.Struct("<QQ")
CMD_HEAD = struct.Struct("<2sBBIQQI")
CMD_TEXT_MAX = 31
HELLO = "LGSRV"                 # 電腦宣告自己的位置
MAX_PENDING = 8


class AuthFail(P.PacketError):
    """沒有簽章、簽章錯誤、連線編號過期或重放。"""


# ---------------------------------------------------------------- 金鑰檔
def load_or_create_key(path: Path) -> bytes:
    """讀取裝置金鑰；沒有就產生一把 256-bit 隨機金鑰（檔案只留在這台電腦）。"""
    if path.exists():
        try:
            key = bytes.fromhex(path.read_text(encoding="ascii").strip())
        except ValueError:
            key = b""
        if len(key) != KEY_LEN:
            raise ValueError(f"裝置金鑰檔格式錯誤：{path}（應為 {2 * KEY_LEN} 個十六進位字元；刪除後重新啟動會產生新的，"
                             "但所有裝置都要重新上傳韌體）")
        return key
    key = secrets.token_bytes(KEY_LEN)
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="ascii") as f:
        f.write(key.hex() + "\n")
    return key


def write_firmware_key(key: bytes, firmware_dir: Path) -> bool:
    """把金鑰寫成韌體的 device_key.h；內容有變（需要重新上傳韌體）才回傳 True。"""
    if not firmware_dir.is_dir():
        return False
    text = ("// 由伺服器自動產生，請勿修改或上傳到 GitHub；內容改變時要重新上傳韌體\n"
            f'#pragma once\n#define DEVICE_KEY "{key.hex()}"\n')
    f = firmware_dir / "device_key.h"
    if f.exists() and f.read_text(encoding="utf-8") == text:
        return False
    f.write_text(text, encoding="utf-8")
    return True


# ---------------------------------------------------------------- 共用
def _tag(key: bytes, msg: bytes) -> bytes:
    return hmac.new(key, msg, hashlib.sha256).digest()[:TAG_LEN]


class ReplayWindow:
    """序號只能用一次；容許 Wi-Fi 造成 32 個以內的亂序。"""

    def __init__(self):
        self.top, self.seen = -1, 0

    def accept(self, n: int) -> bool:
        k = n - self.top
        if k > 0:
            self.seen = ((self.seen << k) | 1) & 0xFFFFFFFF if k < 32 else 1
            self.top = n
            return True
        if -k >= 32 or (self.seen >> -k) & 1:
            return False
        self.seen |= 1 << -k
        return True


def seal_packet(key: bytes, raw: bytes, boot: int, sess: int) -> bytes:
    """把舊格式封包（含 CRC）改成簽章格式。"""
    body = raw[:2] + bytes([SIGNED_VERSION]) + raw[3:-2] + TRAILER.pack(boot, sess)
    body += _tag(key, body)
    return body + P.crc16(body).to_bytes(2, "little")


def open_packet(key: bytes, buf: bytes) -> tuple[P.Packet, int, int]:
    """檢查 CRC 與簽章後解析，回傳 (封包, boot, sess)。內容在簽章通過後才解析。"""
    if len(buf) < P.HEADER.size + TRAILER.size + TAG_LEN + 2 or buf[:2] != P.MAGIC:
        raise P.PacketError("too short")
    if buf[2] != SIGNED_VERSION:
        raise AuthFail("unsigned")
    body = buf[:-2]
    if P.crc16(body) != int.from_bytes(buf[-2:], "little"):
        raise P.PacketError("crc mismatch")
    signed, tag = body[:-TAG_LEN], body[-TAG_LEN:]
    if not hmac.compare_digest(_tag(key, signed), tag):
        raise AuthFail("bad tag")
    boot, sess = TRAILER.unpack_from(signed, len(signed) - TRAILER.size)
    return P.parse(signed[:-TRAILER.size], SIGNED_VERSION), boot, sess


def seal_command(key: bytes, dev: int, boot: int, sess: int, ctr: int, text: str) -> bytes:
    t = text.encode()
    if not 0 < len(t) <= CMD_TEXT_MAX:
        raise ValueError("指令長度錯誤")
    msg = CMD_HEAD.pack(b"LC", SIGNED_VERSION, 0, dev, boot, sess, ctr) + t
    return msg + _tag(key, msg)


# ---------------------------------------------------------------- 電腦端：每台裝置一條連線
class ServerLink:
    def __init__(self, dev: int):
        self.dev = dev
        self.boot = self.sess = self.ctr = 0
        self.window = ReplayWindow()
        self.pending: dict[int, list[int]] = {}      # boot → [sess, 已送出的 ctr]，等裝置用新 sess 回應

    def accept(self, pkt: P.Packet, boot: int, sess: int) -> bool:
        """True＝可信且沒收過的封包。False＝連線編號還沒建立，呼叫端應回覆 challenge()。"""
        if self.sess and (boot, sess) == (self.boot, self.sess):
            if not self.window.accept(pkt.seq):
                raise AuthFail("replay")
            return True
        p = self.pending.get(boot)
        if sess and p and p[0] == sess:
            self.boot, self.sess, self.ctr = boot, sess, p[1]
            self.window = ReplayWindow()
            self.pending.clear()
            return self.window.accept(pkt.seq)
        if pkt.type != P.PT_STATUS:
            raise AuthFail("stale session")
        return False

    def challenge(self, key: bytes, boot: int) -> bytes:
        """發新的連線編號。既有連線不受影響，直到裝置真的用新編號回應（重放舊封包無法把人踢下線）。"""
        p = self.pending.get(boot)
        if p is None:
            if len(self.pending) >= MAX_PENDING:
                self.pending.pop(next(iter(self.pending)))
            floor = max([self.sess] + [q[0] for q in self.pending.values()])
            p = self.pending[boot] = [max(int(time.time() * 1000) << 20 | secrets.randbits(20), floor + 1), 0]
        p[1] += 1
        return seal_command(key, self.dev, boot, p[0], p[1], HELLO)

    def command(self, key: bytes, text: str) -> bytes:
        self.ctr += 1
        return seal_command(key, self.dev, self.boot, self.sess, self.ctr, text)


# ---------------------------------------------------------------- 裝置端（給模擬裝置與測試使用）
class DeviceLink:
    def __init__(self, key: bytes, dev: int, boot: int | None = None):
        self.key, self.dev = key, dev
        self.boot = secrets.randbits(63) if boot is None else boot
        self.sess = 0
        self.window = ReplayWindow()

    def seal(self, raw: bytes) -> bytes:
        return seal_packet(self.key, raw, self.boot, self.sess)

    def open(self, buf: bytes) -> str | None:
        """驗證電腦的指令；不可信就回傳 None。"""
        if not CMD_HEAD.size + TAG_LEN < len(buf) <= CMD_HEAD.size + CMD_TEXT_MAX + TAG_LEN:
            return None
        magic, ver, _, dev, boot, sess, ctr = CMD_HEAD.unpack_from(buf)
        msg, tag = buf[:-TAG_LEN], buf[-TAG_LEN:]
        if (magic, ver, dev, boot) != (b"LC", SIGNED_VERSION, self.dev, self.boot) or not sess \
                or not hmac.compare_digest(_tag(self.key, msg), tag):
            return None
        text = msg[CMD_HEAD.size:].decode(errors="replace")
        if sess != self.sess:
            if sess < self.sess or text != HELLO:
                return None
            self.sess, self.window = sess, ReplayWindow()
        return text if self.window.accept(ctr) else None
