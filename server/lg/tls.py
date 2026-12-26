"""家用區網的 HTTPS：自動產生本機憑證，並用一個小型 HTTP 網頁引導手機信任它。

做法：在這台電腦建立一個只屬於它的憑證機構（CA），再由它簽發伺服器憑證。手機只要信任 CA 一次，
之後電腦換 IP 或憑證到期都會自動重簽，不必重新設定。
CA 帶有 name constraints，只能替家用網段與本機名稱簽憑證；就算私鑰外流，也無法拿來冒充其他網站。
私鑰只存在 server/data/tls/，不會上傳 GitHub。
"""
from __future__ import annotations

import datetime as dt
import ipaddress as ipa
import json
import os
import re
import socket
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CA_DAYS, LEAF_DAYS, RENEW_DAYS = 3650, 397, 30
# 家用／內部網段（含 VPN 常用的 100.64.0.0/10），網際網路上的網站不會使用
HOME_NETS = tuple(map(ipa.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16",
                                       "100.64.0.0/10", "127.0.0.0/8")))


class TlsSetupError(RuntimeError):
    pass


@dataclass
class LocalCert:
    cert: Path              # 伺服器憑證＋CA（給 ssl 使用）
    key: Path
    ca_der: bytes           # 給手機安裝的 CA 憑證
    fingerprint: str        # CA 的 SHA-256 指紋，安裝時比對
    new_ca: bool            # True＝手機需要（重新）信任


def local_names(lan_ip: str) -> tuple[list[str], list[str]]:
    """這台電腦的 (主機名稱, IPv4)，都會寫進憑證。"""
    host = socket.gethostname()
    names = ["localhost"]
    if re.fullmatch(r"[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?", host):     # 中文電腦名稱不能放進憑證
        names += [host.lower(), host.lower() + ".local"]
    ips = {"127.0.0.1", lan_ip}
    try:
        # 其他網卡只收內部位址：臨時的公用 IP 會讓憑證機構重建，手機就得重新安裝
        ips.update(i for i in socket.gethostbyname_ex(host)[2] if any(ipa.ip_address(i) in n for n in HOME_NETS))
    except OSError:
        pass
    return names, sorted(ips)


def _write_private(path: Path, data: bytes):
    tmp = path.with_suffix(".tmp")
    tmp.unlink(missing_ok=True)
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def ensure_local_cert(folder: Path, names: list[str], ips: list[str]) -> LocalCert:
    """需要時才產生／重簽，否則沿用現有憑證。"""
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization as ser
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError:
        raise TlsSetupError("HTTPS 需要 cryptography 套件，請先執行：python -m pip install -r requirements-https.txt") from None

    folder.mkdir(parents=True, exist_ok=True)
    ca_pem, ca_key_f, pem, key_f = (folder / n for n in ("ca.pem", "ca_key.pem", "server.pem", "server_key.pem"))
    now = dt.datetime.now(dt.timezone.utc)
    addrs = [ipa.ip_address(i) for i in ips]
    dump_key = lambda k: k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, ser.NoEncryption())
    name = lambda cn: x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Leg Guardian"),
                                 x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def builder(subject, issuer, pub, days):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer).public_key(pub)
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=days))
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(pub), False))

    def load(cert_file, key_file):
        """讀不到、快到期或憑證與私鑰不成對都當作沒有。"""
        try:
            c = x509.load_pem_x509_certificate(cert_file.read_bytes())
            k = ser.load_pem_private_key(key_file.read_bytes(), None)
            ok = c.public_key() == k.public_key() and c.not_valid_after_utc - now > dt.timedelta(days=RENEW_DAYS)
            return (c, k) if ok else (None, None)
        except (OSError, ValueError, TypeError):
            return None, None

    def covers(ca) -> bool:
        allowed = ca.extensions.get_extension_for_class(x509.NameConstraints).value.permitted_subtrees
        nets = [g.value for g in allowed if isinstance(g, x509.IPAddress)]
        dns = [g.value for g in allowed if isinstance(g, x509.DNSName)]
        return (all(any(a in n for n in nets) for a in addrs)
                and all(any(d == p or d.endswith("." + p) for p in dns) for d in names))

    ca, ca_key = load(ca_pem, ca_key_f)
    new_ca = ca is None or not covers(ca)
    if new_ca:
        ca_key = ec.generate_private_key(ec.SECP256R1())
        nets = list(HOME_NETS)
        nets += [ipa.ip_network(a) for a in addrs if not any(a in n for n in nets)]      # 學校／公司的公用 IP
        permitted = [x509.IPAddress(n) for n in nets] + [x509.DNSName(d) for d in names if not d.endswith(".local")]
        permitted.append(x509.DNSName("local"))
        ku = dict.fromkeys(("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                            "key_agreement", "key_cert_sign", "crl_sign", "encipher_only", "decipher_only"), False)
        subject = name(f"Leg Guardian Local CA {now:%Y-%m-%d}")
        ca = (builder(subject, subject, ca_key.public_key(), CA_DAYS)
              .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
              .add_extension(x509.KeyUsage(**{**ku, "key_cert_sign": True, "crl_sign": True}), True)
              .add_extension(x509.NameConstraints(permitted, None), True)
              .sign(ca_key, hashes.SHA256()))
        _write_private(ca_key_f, dump_key(ca_key))
        ca_pem.write_bytes(ca.public_bytes(ser.Encoding.PEM))

    leaf, _ = load(pem, key_f)
    want = {*names, *ips}
    if leaf is not None:
        san = leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        have = {*san.get_values_for_type(x509.DNSName), *map(str, san.get_values_for_type(x509.IPAddress))}
        if new_ca or leaf.issuer != ca.subject or not want <= have:
            leaf = None
    if leaf is None:
        key = ec.generate_private_key(ec.SECP256R1())
        leaf = (builder(name("Leg Guardian"), ca.subject, key.public_key(), LEAF_DAYS)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), False)
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(d) for d in names]
                                                           + [x509.IPAddress(a) for a in addrs]), False)
                .sign(ca_key, hashes.SHA256()))
        _write_private(key_f, dump_key(key))
        pem.write_bytes(leaf.public_bytes(ser.Encoding.PEM) + ca.public_bytes(ser.Encoding.PEM))
    fp = ca.fingerprint(hashes.SHA256()).hex(":").upper()
    return LocalCert(pem, key_f, ca.public_bytes(ser.Encoding.DER), fp, new_ca)


# ---------------------------------------------------------------- 首次設定網頁（HTTP）
PAGE = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>腿力守護者：安全連線設定</title>
<style>body{font:18px/1.7 system-ui,sans-serif;max-width:640px;margin:0 auto;padding:20px;color:#0f172a;background:#fff}
a.b{display:block;text-align:center;padding:14px;border-radius:12px;background:#0369a1;color:#fff;text-decoration:none;margin:12px 0}
a.s{background:#e0f2fe;color:#0c4a6e}code{word-break:break-all;font-size:14px}h2{font-size:20px;margin-top:28px}</style>
<h1>腿力守護者</h1>
<a class="b" href="__URL__">開啟腿力守護者（加密連線）</a>
<h2>第一次使用這支手機或電腦</h2>
<p>請先安裝這台伺服器的憑證，之後就不會出現「不安全」警告。</p>
<a class="b s" href="/ca.crt">下載憑證</a>
<ul><li><b>iPhone／iPad</b>：用 Safari 下載 → 設定 → 一般 → VPN 與裝置管理 → 安裝；再到 設定 → 一般 → 關於本機 → 憑證信任設定 → 開啟「Leg Guardian Local CA」。</li>
<li><b>Android</b>：設定 → 搜尋「CA 憑證」→ 仍要安裝 → 選剛下載的檔案。</li>
<li><b>Windows</b>：開啟檔案 → 安裝憑證 → 目前使用者 → 放入「受信任的根憑證授權單位」。</li></ul>
<p>安裝前請核對指紋與伺服器視窗上顯示的相同（SHA-256）：<br><code>__FP__</code></p>
<p>這張憑證只對家用網路位址與這台電腦有效，不能用於其他網站。不再使用時請從手機移除。</p></html>"""
# 之前用 HTTP 開過網頁的瀏覽器會留著離線快取，改用 HTTPS 後要讓它自行移除
SW_OFF = """self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(caches.keys().then((k) => Promise.all(k.map((x) => caches.delete(x)))).then(() => self.registration.unregister())));
"""


def serve_setup(host: str, port: int, https_port: int, cert: LocalCert, fallback_host: str) -> ThreadingHTTPServer:
    """HTTP 埠只提供設定說明、憑證下載與轉址，不接觸任何帳號或量測資料。"""

    class SetupHandler(BaseHTTPRequestHandler):
        server_version, sys_version, timeout = "LegGuardian", "", 20

        def log_message(self, fmt, *args):
            pass

        def _base(self) -> str:
            h = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            return f"https://{h if re.fullmatch(r'[A-Za-z0-9.-]{1,253}', h) else fallback_host}:{https_port}"

        def _send(self, code: int, ctype: str, body: bytes, **headers):
            self.send_response(code)
            for k, v in {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                         "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                         "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", **headers}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                html = PAGE.replace("__URL__", self._base() + "/").replace("__FP__", cert.fingerprint)
                self._send(200, "text/html; charset=utf-8", html.encode())
            elif path == "/ca.crt":
                self._send(200, "application/x-x509-ca-cert", cert.ca_der,
                           **{"Content-Disposition": 'attachment; filename="leg-guardian-ca.crt"'})
            elif path == "/sw.js":
                self._send(200, "text/javascript; charset=utf-8", SW_OFF.encode())
            elif path.startswith("/api/"):
                self.do_POST()
            else:
                self._send(302, "text/plain", b"", Location=self._base() + "/")

        def do_POST(self):          # 不讀內容、不轉址：避免密碼再次以明文送出
            self.close_connection = True
            self._send(403, "application/json; charset=utf-8",
                       json.dumps({"error": f"請改用加密連線 {self._base()}"}, ensure_ascii=False).encode())

    class SetupServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = os.name != "nt"

        def handle_error(self, request, client_address):
            pass                    # 用戶端中斷連線

    return SetupServer((host, port), SetupHandler)
