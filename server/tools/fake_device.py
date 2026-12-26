"""模擬 UNO R4 WiFi 裝置：送出與真實韌體完全相同格式的 UDP 封包。

沒有硬體時可用它測試整套系統（伺服器 → App 的量測流程）。
用法：
  python tools/fake_device.py                       # 健康的長者
  python tools/fake_device.py --problems COCONTRACTION LATE_QUAD_ONSET --severity 0.8
  python tools/fake_device.py --server 192.168.1.20 # 指定電腦 IP（預設廣播尋找）
封包簽章用的金鑰讀自 server/data/device_key.txt（伺服器第一次啟動時產生）。在另一台電腦執行時用 --key-file 指定。
"""
import argparse
import socket
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from lg import devauth, motion  # noqa: E402
from lg import protocol as P  # noqa: E402
from lg import synthetic as S  # noqa: E402
from lg.config import DATA_DIR  # noqa: E402

DATA_PORT, CMD_PORT = 45454, 45455


class FakeDevice:
    def __init__(self, args):
        self.a = args
        self.dev = args.device_id
        self.seq = 0
        self.state = 0
        self.server = args.server
        self.link = None if args.unsigned else devauth.DeviceLink(devauth.load_or_create_key(Path(args.key_file)), self.dev)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", args.cmd_port))
        self.sock.settimeout(0.05)
        self.t0 = time.time()
        self.stream_thread = None
        self.stop_flag = threading.Event()
        self.reps = 0
        self.person = S.Person.random(np.random.default_rng(args.seed))

    def now_us(self):
        return int((time.time() - self.t0) * 1e6)

    def send(self, data: bytes):
        dst = self.server or "255.255.255.255"
        self.sock.sendto(self.link.seal(data) if self.link else data, (dst, self.a.data_port))
        self.seq += 1

    def status(self):
        self.send(P.encode_status(self.dev, self.seq, self.now_us(), self.state, -48, 0,
                                  uptime_s=int(time.time() - self.t0), reps=self.reps))

    def calibrate(self):
        self.state = 2
        time.sleep(3)
        n = self.person.noise_uv
        self.send(P.encode_cal(self.dev, self.seq, self.now_us(), rest_rms=(n, n * 1.1), mains=(0.01, 0.015),
                               mid=(2500, 2500)))
        self.state = 0
        print("[cal] 已送出校正結果")

    def stream(self):
        rng = np.random.default_rng()
        rec, truth = S.generate(self.person, S.SessionSpec(problems=set(self.a.problems), severity=self.a.severity), rng)
        angle, rate = motion.tilt_from_imu(rec.acc_g, rec.gyr_dps, rec.fs_imu)
        print(f"[stream] 開始：{rec.duration_s:.1f} 秒，問題={truth['problems'] or '無'}")
        fe, fi = rec.fs_emg, rec.fs_imu
        ef, imf = 100, 10                                  # 每包 100 ms（實機為 120／200 ms，電腦端不在意長度）
        base_us = self.now_us()
        n_frames = len(rec.emg_uv) // ef
        st, stands, motion_on = "seated", 0, False
        start = time.time()
        for k in range(n_frames):
            if self.stop_flag.is_set():
                break
            target = start + (k + 1) * ef / fe
            delay = target - time.time()
            if delay > 0:
                time.sleep(delay)
            if self.a.loss and rng.random() < self.a.loss:
                continue                                  # 模擬 Wi-Fi 掉包
            t_us = base_us + int(k * ef / fe * 1e6)
            self.send(P.encode_emg(self.dev, self.seq, t_us, fe, rec.emg_uv[k * ef:(k + 1) * ef]))
            i0, i1 = k * imf, (k + 1) * imf
            if i1 <= len(angle):
                self.send(P.encode_imu(self.dev, self.seq, t_us, fi, rec.acc_g[i0:i1], rec.gyr_dps[i0:i1],
                                       angle[i0:i1], rate[i0:i1]))
                # 與韌體相同的遲滯計次
                for j in range(i0, i1):
                    if st == "seated" and not motion_on and rate[j] > 15 and angle[j] < 60:
                        motion_on = True
                        self.send(P.encode_event(self.dev, self.seq, t_us, P.EV_MOTION_START, stands, self.reps))
                    if st == "seated" and angle[j] > 60:
                        st, stands, motion_on = "standing", stands + 1, False
                        self.send(P.encode_event(self.dev, self.seq, t_us, P.EV_STOOD, stands, self.reps))
                        print(f"  站起 {stands}")
                    elif st == "standing" and angle[j] < 10:
                        st, self.reps = "seated", self.reps + 1
                        self.send(P.encode_event(self.dev, self.seq, t_us, P.EV_SAT, stands, self.reps))
        # 錄完合成資料後若還沒收到 STOP，持續送靜止資料
        while not self.stop_flag.is_set():
            t_us = self.now_us()
            self.send(P.encode_emg(self.dev, self.seq, t_us, fe, rng.normal(0, 4, (ef, 2))))
            time.sleep(ef / fe)
        print("[stream] 停止")

    def handle(self, cmd: str, addr):
        if cmd == devauth.HELLO:
            if not self.server:
                self.server = addr[0]
                print(f"[net] 找到電腦 {self.server}")
            return
        print(f"[cmd] {cmd}")
        if cmd == "START" and self.state != 1:
            self.state, self.reps = 1, 0
            self.stop_flag.clear()
            self.stream_thread = threading.Thread(target=self.stream, daemon=True)
            self.stream_thread.start()
        elif cmd == "STOP":
            self.stop_flag.set()
            self.state = 0
        elif cmd == "CAL":
            threading.Thread(target=self.calibrate, daemon=True).start()
        self.status()

    def run(self):
        print(f"模擬裝置 {self.dev:08X} 啟動，送往 {self.server or '廣播'}:{self.a.data_port}")
        last = 0
        while True:
            try:
                data, addr = self.sock.recvfrom(256)
                cmd = self.link.open(data) if self.link else data.decode(errors="ignore").strip()
                if cmd:
                    self.handle(cmd, addr)
                else:
                    print(f"[auth] 拒絕來自 {addr[0]} 的指令")
            except TimeoutError:
                pass
            if time.time() - last > (1 if self.server else 2):
                last = time.time()
                self.status()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--server", default="", help="電腦 IP；空白＝廣播")
    ap.add_argument("--problems", nargs="*", default=[], choices=S.PROBLEMS)
    ap.add_argument("--severity", type=float, default=0.7)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--loss", type=float, default=0.0, help="掉包率 0~1")
    ap.add_argument("--device-id", type=lambda x: int(x, 16), default=0x4D0BEEF4)
    ap.add_argument("--data-port", type=int, default=DATA_PORT)
    ap.add_argument("--cmd-port", type=int, default=CMD_PORT)
    ap.add_argument("--key-file", default=str(DATA_DIR / "device_key.txt"), help="裝置金鑰檔")
    ap.add_argument("--unsigned", action="store_true", help="模擬沒有簽章的舊韌體")
    FakeDevice(ap.parse_args()).run()


if __name__ == "__main__":
    main()
