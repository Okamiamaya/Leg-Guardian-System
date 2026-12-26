"""傳輸安全的攻擊測試：冒充裝置、竄改、重放、搶走連線、偽造電腦指令，以及 HTTPS 部署。"""
import http.client
import json
import socket
import ssl
import struct
import tempfile
import threading
import time
import unittest
from importlib.util import find_spec
from pathlib import Path

import numpy as np

from lg import devauth, protocol as P
from lg.api import Service, serve
from lg.config import load_settings
from lg.hub import Hub
from lg.tls import ensure_local_cert, serve_setup

DEV = 0x4D0BEEF4
ADDR, EVIL = ("192.168.1.50", 45455), ("192.168.1.66", 6666)


class FakeSock:
    """記下伺服器送出的 UDP 封包，不經過真的網路。"""
    def __init__(self):
        self.out = []

    def sendto(self, data, addr):
        self.out.append((data, addr))


def status(seq, state=0, dev=DEV):
    return P.encode_status(dev, seq, seq * 1000, state)


class DeviceAuth(unittest.TestCase):
    def setUp(self):
        self.key = bytes(range(32))
        self.hub = Hub(load_settings(Path("不存在")), device_key=self.key)
        self.hub.sock = self.sock = FakeSock()
        self.dev = devauth.DeviceLink(self.key, DEV, boot=1 << 32)

    def rx(self, raw, addr=ADDR):
        self.hub.on_datagram(raw, addr)

    def reply(self):
        return self.sock.out.pop()

    def connect(self, seq=0):
        self.rx(self.dev.seal(status(seq)))
        self.assertEqual(self.dev.open(self.reply()[0]), "LGSRV")
        self.rx(self.dev.seal(status(seq + 1)))
        self.assertEqual(self.dev.open(self.reply()[0]), "LGSRV")
        return self.hub.devices[f"{DEV:08X}"]

    def assertBlocked(self, raw, addr=EVIL):
        with self.assertRaises(P.PacketError):
            self.rx(raw, addr)

    def test_handshake_then_commands(self):
        self.rx(self.dev.seal(status(0)))
        self.assertEqual(self.hub.devices, {})                      # 光是打招呼還不算數（可能是重放）
        self.dev.open(self.reply()[0])
        self.rx(self.dev.seal(status(1)))
        d = self.hub.devices[f"{DEV:08X}"]
        self.assertEqual(self.dev.open(self.reply()[0]), "LGSRV")
        for text in ("CAL", "START", "STOP"):
            self.assertTrue(self.hub.send(d.id, text))
            raw, addr = self.reply()
            self.assertEqual(addr[0], ADDR[0])
            self.assertEqual(self.dev.open(raw), text)
            self.assertIsNone(self.dev.open(raw))                   # 同一個指令不能重放

    def test_forged_and_tampered_packets(self):
        d = self.connect()
        good = self.dev.seal(P.encode_emg(DEV, 2, 0, 1000, np.full((112, 2), 500)))
        self.assertBlocked(status(9))                               # 舊格式、沒有簽章
        self.assertBlocked(devauth.seal_packet(bytes(32), status(9), self.dev.boot, self.dev.sess))   # 猜的金鑰
        for i in range(0, len(good) - 2, 7):                        # 改內容再把 CRC 修對
            bad = bytearray(good[:-2])
            bad[i] ^= 1
            self.assertBlocked(bytes(bad) + P.crc16(bytes(bad)).to_bytes(2, "little"))
        self.assertEqual(d.live_env, [0.0, 0.0])
        self.assertEqual(d.addr, ADDR)
        self.rx(good)
        self.assertEqual(d.live_env, [500.0, 500.0])

    def test_replay_and_reorder(self):
        d = self.connect()
        pk = [self.dev.seal(status(i, state=1)) for i in range(2, 40)]
        for i in (0, 2, 1, 3, 30):                                  # Wi-Fi 亂序可以接受
            self.rx(pk[i])
        for i in (0, 1, 2, 3, 30):
            self.assertBlocked(pk[i])
        self.rx(pk[29])
        self.assertEqual(d.addr, ADDR)                              # 重放不能把裝置位址換成攻擊者

    def test_old_session_replay_after_reboot(self):
        self.connect()
        old = [self.dev.seal(status(5, state=1)), self.dev.seal(P.encode_event(DEV, 6, 0, P.EV_STOOD, stands=9))]
        self.dev = devauth.DeviceLink(self.key, DEV, boot=2 << 32)  # 裝置重新開機，序號從 0 開始
        d = self.connect()
        self.rx(old[0], EVIL)                                       # 舊的 STATUS 只會換到一個沒用的回覆
        self.assertBlocked(old[1])                                  # 其他舊資料直接拒絕
        self.assertEqual((d.status["state"], d.live_reps, d.addr), ("idle", 0, ADDR))

    def test_hello_replay_cannot_kick_session(self):
        hello = self.dev.seal(status(0))
        d = self.connect()
        for _ in range(20):
            self.rx(hello, EVIL)                                    # 重放打招呼封包：只會得到一個沒用的回覆
        self.assertEqual(d.addr, ADDR)
        self.rx(self.dev.seal(status(7, state=1)))
        self.assertEqual(d.status["state"], "streaming")

    def test_no_downgrade_even_when_unsigned_allowed(self):
        self.hub.allow_unsigned = True
        self.connect()
        self.assertBlocked(status(50))                              # 驗證過的裝置不能改用舊格式冒充
        self.rx(status(0, dev=0x1234), EVIL)                        # 過渡模式才接受其他舊韌體
        self.assertIn("00001234", self.hub.devices)
        self.assertEqual(self.reply()[0], b"LGSRV")

    def test_no_key_means_reject(self):
        h = Hub(load_settings(Path("不存在")))
        with self.assertRaises(devauth.AuthFail):
            h.on_datagram(status(0), EVIL)
        self.assertEqual(h.devices, {})

    def test_server_restart_recovers(self):
        self.connect()
        time.sleep(0.005)                                           # 連線編號以毫秒時間為主，實際重開一定超過 1 ms
        self.hub = Hub(self.hub.cfg, device_key=self.key)           # 伺服器重開，忘了連線
        self.hub.sock = self.sock = FakeSock()
        self.connect(seq=10)

    def test_command_from_old_boot_or_forger(self):
        d = self.connect()
        self.hub.send(d.id, "START")
        start = self.reply()[0]
        self.dev = devauth.DeviceLink(self.key, DEV, boot=2 << 32)
        self.assertIsNone(self.dev.open(start))
        for raw in (b"START", b"LGSRV", start[:-1], devauth.seal_command(bytes(32), DEV, 2 << 32, 1 << 62, 1, "LGSRV")):
            self.assertIsNone(self.dev.open(raw))

    def test_blocked_reason_visible_and_bounded(self):
        with self.assertLogs("hub", "WARNING"):
            for i in range(200):
                self.hub._block(f"10.0.0.{i}", "unsigned")
        self.assertLessEqual(len(self.hub.blocked), 64)
        self.assertEqual(self.hub.blocked_recent()[-1]["reason"], "unsigned")

    def test_malformed_packets_do_not_stop_receiver(self):
        """格式錯誤的封包（簽章或 CRC 正確）只能被丟掉，不能讓接收執行緒停止。真的 UDP。"""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as a, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as b:
            a.bind(("127.0.0.1", 0))
            b.bind(("127.0.0.1", 0))
            data_port, cmd_port = a.getsockname()[1], b.getsockname()[1]
        cfg = load_settings(Path("不存在"))
        cfg["network"].update(udp_data_port=data_port, udp_cmd_port=cmd_port)
        hub = Hub(cfg, device_key=self.key, allow_unsigned=True)
        hub._block = lambda *a: None                                # 不把預期中的拒絕訊息印滿畫面
        hub.start()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.bind(("127.0.0.1", cmd_port))
                s.settimeout(3)
                to = ("127.0.0.1", data_port)
                bad = [P._wrap(t, DEV, 1, 0, body) for t in range(7) for body in
                       (b"", b"\0" * 4, struct.pack("<HBBBB", 1000, 255, 2, 0, 0), struct.pack("<HBB", 100, 0, 0))]
                for raw in bad:
                    s.sendto(raw, to)
                    s.sendto(self.dev.seal(raw), to)
                s.sendto(b"\x00", to)
                s.sendto(self.dev.seal(status(0)), to)
                self.assertEqual(self.dev.open(s.recv(256)), "LGSRV")
                s.sendto(self.dev.seal(status(1)), to)
                self.assertEqual(self.dev.open(s.recv(256)), "LGSRV")
                self.assertTrue(hub.devices[f"{DEV:08X}"].link)
        finally:
            hub.stop()
            time.sleep(0.3)
            hub.sock.close()

    def test_key_file(self):
        tmp = Path(tempfile.mkdtemp())
        k = devauth.load_or_create_key(tmp / "d" / "device_key.txt")
        self.assertEqual((len(k), devauth.load_or_create_key(tmp / "d" / "device_key.txt")), (32, k))
        self.assertFalse(devauth.write_firmware_key(k, tmp / "沒有韌體資料夾"))
        self.assertTrue(devauth.write_firmware_key(k, tmp))
        self.assertFalse(devauth.write_firmware_key(k, tmp))
        self.assertIn(k.hex(), (tmp / "device_key.h").read_text(encoding="utf-8"))
        (tmp / "bad.txt").write_text("abc")
        with self.assertRaises(ValueError):
            devauth.load_or_create_key(tmp / "bad.txt")


@unittest.skipUnless(find_spec("cryptography"), "需要 cryptography（pip install -r requirements-https.txt）")
class Https(unittest.TestCase):
    NAMES = ["localhost", "leg-pc", "leg-pc.local"]

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.cert = ensure_local_cert(cls.tmp / "tls", cls.NAMES, ["127.0.0.1", "192.168.1.20"])
        cls.ca = ssl.DER_cert_to_PEM_cert(cls.cert.ca_der)
        cls.svc = Service(db_path=cls.tmp / "t.sqlite3")
        cls.httpd = serve(cls.svc, "127.0.0.1", 0, cls.cert.cert, cls.cert.key)
        cls.port = cls.httpd.server_address[1]
        cls.setup_srv = serve_setup("127.0.0.1", 0, cls.port, cls.cert, "192.168.1.20")
        for s in (cls.httpd, cls.setup_srv):
            threading.Thread(target=s.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        for s in (cls.httpd, cls.setup_srv):
            s.shutdown()
            s.server_close()

    def ctx(self):
        return ssl.create_default_context(cadata=self.ca)

    def test_login_over_trusted_tls(self):
        c = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.ctx(), timeout=5)
        c.request("POST", "/api/auth/login", json.dumps({
            "username": "admin", "password": self.svc.first_login["password"], "portal": "therapist"}),
            {"Content-Type": "application/json"})
        r = c.getresponse()
        self.assertEqual(r.status, 200, r.read())
        self.assertIn("Secure", r.getheader("Set-Cookie"))
        self.assertIsNone(r.getheader("Strict-Transport-Security"))
        with ssl.create_default_context(cadata=self.ca).wrap_socket(
                socket.create_connection(("127.0.0.1", self.port), 5), server_hostname="localhost") as s:
            self.assertIn(s.version(), ("TLSv1.2", "TLSv1.3"))

    def test_untrusted_or_wrong_host_rejected(self):
        for ctx, host in ((ssl.create_default_context(), "localhost"), (self.ctx(), "evil.example.com")):
            with self.assertRaises(ssl.SSLCertVerificationError):
                ctx.wrap_socket(socket.create_connection(("127.0.0.1", self.port), 5), server_hostname=host)

    def test_silent_client_does_not_block_others(self):
        idle = [socket.create_connection(("127.0.0.1", self.port), 5) for _ in range(5)]   # 連上卻不做握手
        try:
            t = time.time()
            c = http.client.HTTPSConnection("127.0.0.1", self.port, context=self.ctx(), timeout=5)
            c.request("GET", "/")
            self.assertEqual(c.getresponse().status, 200)
            self.assertLess(time.time() - t, 3)
        finally:
            for s in idle:
                s.close()

    def test_http_port_serves_no_data(self):
        def req(method, path, host="192.168.1.20:8000"):
            c = http.client.HTTPConnection("127.0.0.1", self.setup_srv.server_address[1], timeout=5)
            c.request(method, path, headers={"Host": host})
            r = c.getresponse()
            return r, r.read()
        r, body = req("GET", "/")
        self.assertIn(self.cert.fingerprint.encode(), body)
        self.assertIn(f"https://192.168.1.20:{self.port}/".encode(), body)
        self.assertEqual(req("GET", "/ca.crt")[1], self.cert.ca_der)
        for m, p in (("POST", "/api/auth/login"), ("GET", "/api/users"), ("POST", "/")):
            self.assertEqual(req(m, p)[0].status, 403)
        r, _ = req("GET", "/app.js")
        self.assertEqual((r.status, r.getheader("Location")), (302, f"https://192.168.1.20:{self.port}/"))
        self.assertNotIn(b"<script>", req("GET", "/", 'x"><script>')[1])
        self.assertNotIn(b"PRIVATE", req("GET", "/../data/tls/ca_key.pem")[1])

    def test_reuse_renew_and_new_network(self):
        d = Path(tempfile.mkdtemp())
        a = ensure_local_cert(d, self.NAMES, ["127.0.0.1", "192.168.1.20"])
        first = a.cert.read_bytes()
        b = ensure_local_cert(d, self.NAMES, ["127.0.0.1", "192.168.1.20"])
        self.assertEqual((a.new_ca, b.new_ca, b.cert.read_bytes()), (True, False, first))
        c = ensure_local_cert(d, self.NAMES, ["127.0.0.1", "172.20.10.3"])       # 換成手機熱點：只重簽伺服器憑證
        self.assertEqual((c.new_ca, c.fingerprint), (False, a.fingerprint))
        self.assertNotEqual(c.cert.read_bytes(), first)
        e = ensure_local_cert(d, self.NAMES, ["127.0.0.1", "140.112.8.9"])       # 公用 IP：原 CA 不允許，要重建
        self.assertTrue(e.new_ca)
        self.assertNotEqual(e.fingerprint, a.fingerprint)
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(e.cert, e.key)

    def test_stolen_ca_cannot_impersonate_other_sites(self):
        """就算 CA 私鑰外流，替其他網站簽的憑證也不會被接受（name constraints）。"""
        import datetime as dt
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization as ser
        from cryptography.x509.oid import NameOID
        ca = x509.load_pem_x509_certificate((self.tmp / "tls" / "ca.pem").read_bytes())
        key = ser.load_pem_private_key((self.tmp / "tls" / "ca_key.pem").read_bytes(), None)
        now = dt.datetime.now(dt.timezone.utc)
        for host, ok in (("bank.example.com", False), ("leg-pc", True)):
            leaf = (x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
                    .issuer_name(ca.subject).public_key(key.public_key()).serial_number(1)
                    .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=5))
                    .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), False)
                    .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
                    .sign(key, hashes.SHA256()))
            f = self.tmp / f"{host}.pem"
            f.write_bytes(leaf.public_bytes(ser.Encoding.PEM))
            sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            sctx.load_cert_chain(f, self.tmp / "tls" / "ca_key.pem")
            inb, outb, sin, sout = (ssl.MemoryBIO() for _ in range(4))
            cli = self.ctx().wrap_bio(inb, outb, server_hostname=host)
            srv = sctx.wrap_bio(sin, sout, server_side=True)
            err = None
            for _ in range(6):
                for side in (cli, srv):
                    try:
                        side.do_handshake()
                    except ssl.SSLWantReadError:
                        pass
                    except ssl.SSLCertVerificationError as e:
                        err = e
                sin.write(outb.read())
                inb.write(sout.read())
                if err:
                    break
            self.assertEqual(err is None, ok, f"{host}: {err}")


if __name__ == "__main__":
    unittest.main()
