"""裝置中樞：UDP 接收、裝置狀態、量測錄製、即時資料推播。"""
from __future__ import annotations

import json
import logging
import os
import queue
import socket
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from . import devauth, protocol as P
from .features import Recording

log = logging.getLogger("hub")


@dataclass
class Recorder:
    """一次量測的封包收集器（依時間戳放到正確位置，可容忍掉包與亂序）。"""
    user_id: int
    device_id: str
    mode: str = "sts5"
    arm_support: int = 0
    started_at: float = field(default_factory=time.time)
    emg_frames: list = field(default_factory=list)   # (t_us, uv(n,ch), sat)
    imu_frames: list = field(default_factory=list)   # (t_us, array(n,7))
    fs_emg: int = 1000
    fs_imu: int = 100
    stop_at: float | None = None
    stands: int = 0
    finished: bool = False

    def add(self, pkt: P.Packet):
        b = pkt.body
        if pkt.type == P.PT_EMG:
            self.fs_emg = b["fs"]
            self.emg_frames.append((pkt.t_us, b["uv"], b["sat"]))
        elif pkt.type == P.PT_IMU:
            self.fs_imu = b["fs"]
            arr = np.column_stack([np.rint(b["acc_g"] * 1000), np.rint(b["gyr_dps"] * 10),
                                   np.rint(b["angle_deg"] * 100)]).astype(np.int16)
            self.imu_frames.append((pkt.t_us, arr))
        elif pkt.type == P.PT_EVENT and b["code"] == P.EV_STOOD:
            self.stands = b["stands"]

    @staticmethod
    def _assemble(frames, fs):
        if not frames:
            return None, 0, 0.0, None
        frames = sorted(frames, key=lambda f: f[0])
        t0 = frames[0][0]
        n_total = int(round((frames[-1][0] - t0) * fs / 1e6)) + len(frames[-1][1])
        width = frames[0][1].shape[1]
        out = np.zeros((n_total, width), np.int16)
        filled = np.zeros(n_total, bool)
        for t, arr, *_ in frames:
            i = int(round((t - t0) * fs / 1e6))
            j = min(n_total, i + len(arr))
            out[i:j] = arr[: j - i]
            filled[i:j] = True
        if width >= 3:   # IMU：缺口用前一個值補（姿態連續）
            idx = np.where(filled, np.arange(n_total), 0)
            np.maximum.accumulate(idx, out=idx)
            out = out[idx]
        return out, t0, float(1 - filled.mean()), ~filled

    def to_recording(self, cal: dict | None) -> tuple[Recording, dict]:
        emg, et0, lost_e, gaps = self._assemble([(t, u) for t, u, _ in self.emg_frames], self.fs_emg)
        imu, it0, lost_i, _ = self._assemble(self.imu_frames, self.fs_imu)
        if emg is None or imu is None:
            raise ValueError("沒有收到資料")
        sat = np.zeros(emg.shape, bool)
        for t, u, s in self.emg_frames:
            if s:
                i = int(round((t - et0) * self.fs_emg / 1e6))
                for c in range(emg.shape[1]):
                    if s & (1 << c):
                        sat[i:i + len(u), c] = True
        rec = Recording(fs_emg=self.fs_emg, emg_uv=emg.astype(float), emg_t0_us=et0,
                        fs_imu=self.fs_imu, acc_g=imu[:, 0:3] / 1000.0, gyr_dps=imu[:, 3:6] / 10.0,
                        imu_t0_us=it0, sat_mask=sat, cal=cal or {},
                        lost_frac=max(lost_e, lost_i), gap_mask=gaps)
        raw = {"emg": {"data": emg, "fs": self.fs_emg, "t0_us": et0},
               "imu": {"data": imu, "fs": self.fs_imu, "t0_us": it0}}
        return rec, raw


@dataclass
class Device:
    id: str
    addr: tuple
    last_seen: float = 0.0
    status: dict = field(default_factory=dict)
    cal: dict | None = None
    cal_at: float | None = None
    live_angle: float = 0.0
    live_env: list = field(default_factory=lambda: [0.0, 0.0])
    live_reps: int = 0
    live_sat: int = 0
    monitor_until: float | None = None   # 「訊號偵測」到期時間（不錄製，只看即時訊號）
    recorder: Recorder | None = None
    link: devauth.ServerLink | None = None   # 已驗證的連線；None＝未簽章的舊韌體（只在 allow_unsigned 時存在）

    @property
    def recording(self) -> bool:
        return self.recorder is not None and not self.recorder.finished

    def public(self, timeout: float) -> dict:
        return {"id": self.id, "ip": self.addr[0], "online": time.time() - self.last_seen < timeout,
                "last_seen": self.last_seen, "status": self.status, "cal": self.cal, "cal_at": self.cal_at,
                "recording": self.recording,
                "monitoring": self.monitor_until is not None,
                "rec_user": self.recorder.user_id if self.recorder else None}


class Hub:
    def __init__(self, cfg: dict, on_session_done=None, device_key: bytes | None = None, allow_unsigned: bool = False):
        self.cfg = cfg
        self.device_key, self.allow_unsigned = device_key, allow_unsigned
        self.links: dict[int, devauth.ServerLink] = {}   # 只有簽章正確的封包才會建立
        self.blocked: dict[str, dict] = {}               # 來源 IP → 最近一次被拒絕的原因（給畫面提示）
        self.devices: dict[str, Device] = {}
        self.lock = threading.RLock()
        self.subscribers: list[queue.Queue] = []
        self.on_session_done = on_session_done   # callback(recorder, device) → 在背景分析
        self.sock: socket.socket | None = None
        self.running = False

    # ---------------------------------------------------------------- 網路
    def start(self):
        net = self.cfg["network"]
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if os.name != "nt":
            # Windows 的 SO_REUSEADDR 會讓第二個伺服器也能搶同一個埠（兩個程式同時收資料），所以只在 Linux/macOS 開
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        self.sock.bind(("0.0.0.0", net["udp_data_port"]))
        self.sock.settimeout(0.2)
        self.running = True
        threading.Thread(target=self._rx_loop, daemon=True, name="udp-rx").start()
        threading.Thread(target=self._tick_loop, daemon=True, name="hub-tick").start()
        log.info("UDP listening on %s", net["udp_data_port"])

    def stop(self):
        self.running = False

    def _rx_loop(self):
        while self.running:
            try:
                buf, addr = self.sock.recvfrom(2048)
            except TimeoutError:
                continue
            except OSError:
                break
            try:
                self.on_datagram(buf, addr)
            except devauth.AuthFail as e:
                self._block(addr[0], str(e))
            except P.PacketError:
                continue
            except OSError as e:                 # 回覆送不出去（例如 Wi-Fi 切換中），不影響接收
                log.warning("UDP reply to %s failed: %s", addr[0], e)

    def on_datagram(self, buf: bytes, addr):
        """驗證並處理一個 UDP 封包；不可信的封包丟出 AuthFail，不會改變任何裝置狀態。"""
        if buf[2:3] == bytes([P.VERSION]) or not self.device_key:      # 未簽章（舊韌體）
            if not self.allow_unsigned:
                raise devauth.AuthFail("unsigned")
            pkt = P.decode(buf)
            if pkt.device_id in self.links:                            # 驗證過的裝置不能降級
                raise devauth.AuthFail("unsigned")
            return self.on_packet(pkt, addr)
        pkt, boot, sess = devauth.open_packet(self.device_key, buf)
        with self.lock:
            link = self.links.setdefault(pkt.device_id, devauth.ServerLink(pkt.device_id))
            if link.accept(pkt, boot, sess):
                self.blocked.pop(addr[0], None)
                self.on_packet(pkt, addr, link)
            else:
                self._sendto(link.challenge(self.device_key, boot), addr)

    def _block(self, ip: str, reason: str):
        now = time.time()
        with self.lock:
            b = self.blocked.get(ip)
            if b is None:
                if len(self.blocked) >= 64:      # 偽造來源也不會讓記憶體一直長
                    self.blocked.pop(next(iter(self.blocked)))
                b = self.blocked[ip] = {"count": 0, "logged": 0.0}
            b.update(reason=reason, at=now, count=b["count"] + 1)
            if now - b["logged"] < 60:
                return
            b["logged"] = now
        log.warning("拒絕 %s 的裝置封包（%s）%s", ip, reason,
                    "：韌體沒有簽章，請重新上傳韌體（見安裝說明第 2 節）" if reason == "unsigned" else "")

    def blocked_recent(self, seconds: float = 15.0) -> list[dict]:
        now = time.time()
        with self.lock:
            return [{"ip": ip, "reason": b["reason"]} for ip, b in self.blocked.items() if now - b["at"] < seconds]

    def _sendto(self, data: bytes, addr):
        if self.sock:
            self.sock.sendto(data, (addr[0], self.cfg["network"]["udp_cmd_port"]))

    def send(self, dev_id: str, text: str) -> bool:
        with self.lock:
            d = self.devices.get(dev_id)
            if not d:
                return False
            self._sendto(d.link.command(self.device_key, text) if d.link else text.encode(), d.addr)
        return True

    # ---------------------------------------------------------------- 封包處理
    def on_packet(self, pkt: P.Packet, addr, link: devauth.ServerLink | None = None):
        dev_id = f"{pkt.device_id:08X}"
        with self.lock:
            d = self.devices.get(dev_id)
            if d is None:
                d = self.devices[dev_id] = Device(dev_id, addr)
                log.info("new device %s at %s", dev_id, addr[0])
            d.addr, d.last_seen, d.link = addr, time.time(), link
            if pkt.type == P.PT_STATUS:
                d.status = pkt.body
                # 回覆「我在這裡」，讓裝置鎖定這台電腦
                self.send(dev_id, devauth.HELLO)
            elif pkt.type == P.PT_CAL:
                d.cal, d.cal_at = pkt.body, time.time()
                self.publish({"type": "cal", "device": dev_id, "cal": d.cal})
            elif pkt.type == P.PT_EMG:
                uv = pkt.body["uv"].astype(float)
                d.live_env = [float(np.sqrt(np.mean(uv[:, c] ** 2))) for c in range(uv.shape[1])]
                d.live_sat = int(pkt.body["sat"])
            elif pkt.type == P.PT_IMU:
                d.live_angle = float(pkt.body["angle_deg"][-1])
            elif pkt.type == P.PT_EVENT:
                d.live_reps = pkt.body["stands"]
                self.publish({"type": "event", "device": dev_id, "event": pkt.body})
            rec = d.recorder
            if d.recording and pkt.type in (P.PT_EMG, P.PT_IMU, P.PT_EVENT):
                rec.add(pkt)
                s = self.cfg["session"]
                if rec.mode == "sts5" and rec.stands >= s["sts5_target_reps"] and rec.stop_at is None:
                    rec.stop_at = time.time() + s["post_roll_s"]

    def _tick_loop(self):
        while self.running:
            time.sleep(0.1)
            now = time.time()
            with self.lock:
                for d in self.devices.values():
                    r = d.recorder
                    if d.recording and (
                            (r.stop_at and now >= r.stop_at) or now - r.started_at > self.cfg["session"]["max_duration_s"]):
                        self._finish(d)
                    if d.monitor_until and now >= d.monitor_until:   # 網頁關掉、沒再續約：自動停止
                        self._stop_monitor(d)
                live = [{"id": d.id, "angle": round(d.live_angle, 1), "env": [round(x, 1) for x in d.live_env],
                         "reps": d.live_reps, "recording": d.recording,
                         "monitoring": d.monitor_until is not None, "sat": d.live_sat,
                         "online": now - d.last_seen < self.cfg["network"]["device_timeout_s"]}
                        for d in self.devices.values()]
            if live:
                self.publish({"type": "live", "devices": live})

    # ---------------------------------------------------------------- 量測控制
    def start_session(self, dev_id: str, user_id: int, mode="sts5", arm_support=0) -> Recorder:
        with self.lock:
            d = self.devices.get(dev_id)
            if not d:
                raise KeyError("找不到裝置")
            if d.recording:
                raise RuntimeError("此裝置正在量測中")
            d.monitor_until = None
            d.recorder = Recorder(user_id, dev_id, mode, arm_support)
            d.live_reps = 0
        self.send(dev_id, "START")
        self.publish({"type": "session_started", "device": dev_id, "user_id": user_id})
        return d.recorder

    def start_monitor(self, dev_id: str, seconds: float = 30.0):
        """訊號偵測：請裝置開始傳資料但不錄製。網頁每隔幾秒再呼叫一次續約，沒續約就自動停止。"""
        with self.lock:
            d = self.devices.get(dev_id)
            if not d:
                raise KeyError("找不到裝置")
            if d.recording:
                raise RuntimeError("此裝置正在量測中")
            d.monitor_until = time.time() + seconds
            need_start = d.status.get("state") != "streaming"
        if need_start:   # 已經在傳就不要再送 START（會把裝置手上的半個封包清掉）
            self.send(dev_id, "START")

    def stop_monitor(self, dev_id: str):
        with self.lock:
            d = self.devices.get(dev_id)
            if d and d.monitor_until is not None:
                self._stop_monitor(d)

    def _stop_monitor(self, d: Device):
        d.monitor_until = None
        if not d.recording:
            self.send(d.id, "STOP")

    def stop_session(self, dev_id: str):
        with self.lock:
            d = self.devices.get(dev_id)
            if d and d.recording:
                self._finish(d)

    def _finish(self, d: Device):
        r = d.recorder
        r.finished = True
        self.send(d.id, "STOP")
        self.publish({"type": "session_recorded", "device": d.id, "user_id": r.user_id})
        if self.on_session_done:
            threading.Thread(target=self.on_session_done, args=(r, d), daemon=True).start()

    def device_list(self) -> list[dict]:
        with self.lock:
            return [d.public(self.cfg["network"]["device_timeout_s"]) for d in self.devices.values()]

    # ---------------------------------------------------------------- 推播（SSE）
    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=200)
        with self.lock:
            self.subscribers.append(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            if q in self.subscribers:
                self.subscribers.remove(q)

    def publish(self, msg: dict):
        data = json.dumps(msg, ensure_ascii=False)
        with self.lock:
            subs = list(self.subscribers)
        for q in subs:
            try:
                q.put_nowait(data)
            except queue.Full:
                pass
