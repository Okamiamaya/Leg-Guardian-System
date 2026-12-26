"""腿力守護者 本地端伺服器。

用法：  python run.py            （預設 http://0.0.0.0:8000 、UDP 45454）
        python run.py --demo     （建立示範長者與 6 個月模擬資料，方便沒有硬體時展示）
        python run.py --https    （加密連線 https://…:8443；首次使用的手機先開 http://…:8000 安裝憑證）
"""
import argparse
import logging
import socket
import threading
import time
from pathlib import Path

from lg.api import Service, serve
from lg.analysis.engine import MODEL_PATH
from lg.config import DATA_DIR, SETTINGS
from lg.devauth import load_or_create_key, write_firmware_key
from lg.storage.retention import compact
from lg.tls import TlsSetupError, ensure_local_cert, local_names, serve_setup

FIRMWARE_DIR = Path(__file__).resolve().parent.parent / "firmware" / "LegGuardianR4"


def lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def server_running(port: int) -> bool:
    """這台電腦上是否已經有伺服器在聽這個埠（直接連線測試，不受 TIME_WAIT 誤判）。"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def maintenance_loop(svc: Service):
    """每天整理一次資料庫（分層壓縮）。"""
    while True:
        time.sleep(24 * 3600)
        try:
            logging.info("compact: %s", compact(svc.store, svc.cfg))
        except Exception:  # noqa: BLE001
            logging.exception("compact failed")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=SETTINGS["network"]["http_port"])
    ap.add_argument("--demo", action="store_true", help="建立示範資料")
    ap.add_argument("--db", default=None, help="資料庫檔案路徑（預設 data/leg_guardian.sqlite3）")
    ap.add_argument("--https", action="store_true", help="自動產生本機憑證並啟用加密連線")
    ap.add_argument("--https-port", type=int, default=SETTINGS["network"]["https_port"])
    ap.add_argument("--cert", default=None, help="自備的 HTTPS 憑證檔（.pem，例如正式網域），搭配 --key，直接用 --port 提供 HTTPS")
    ap.add_argument("--key", default=None, help="自備的 HTTPS 私鑰檔（.pem）")
    ap.add_argument("--allow-unsigned", action="store_true",
                    help="暫時接受沒有簽章的舊韌體（同網路的人可以冒充裝置，只供升級過渡）")
    a = ap.parse_args()
    if bool(a.cert) != bool(a.key) or (a.https and a.cert):
        ap.error("--cert 與 --key 要一起使用，且不能和 --https 同時使用")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

    # 先確認沒有舊的伺服器還在執行（否則新程式會改到資料庫，但網頁其實還是舊伺服器在回應）
    port = a.https_port if a.https else a.port
    busy = next((p for p in {a.port, port} if server_running(p)), None)
    if busy:
        print(f"\n[錯誤] 已經有一個腿力守護者伺服器在執行（port {busy}）。")
        print("       請先關掉舊的伺服器視窗（或在工作管理員結束 python.exe），再重新啟動。\n")
        raise SystemExit(1)

    ip = lan_ip()
    local = None
    try:
        device_key = load_or_create_key(DATA_DIR / "device_key.txt")
        reflash = write_firmware_key(device_key, FIRMWARE_DIR)
        if a.https:
            local = ensure_local_cert(DATA_DIR / "tls", *local_names(ip))
    except (OSError, ValueError, TlsSetupError) as e:
        print(f"\n[錯誤] {e}\n")
        raise SystemExit(1) from None

    svc = Service(db_path=Path(a.db) if a.db else None, device_key=device_key, allow_unsigned=a.allow_unsigned)
    if not MODEL_PATH.exists():
        logging.info("找不到 AI 模型，背景訓練中（約 1–3 分鐘）；這段時間先用規則判讀。")
        svc.retrain()
    if a.demo:
        from tools.seed_demo import seed
        seed(svc)

    try:
        svc.hub.start()
        host = SETTINGS["network"]["http_host"]
        httpd = serve(svc, host, port, local.cert if local else a.cert, local.key if local else a.key, hsts=bool(a.cert))
        if local:
            setup = serve_setup(host, a.port, port, local, ip)
            threading.Thread(target=setup.serve_forever, daemon=True, name="http-setup").start()
    except OSError as e:
        print(f"\n[錯誤] 無法使用網路埠（{e}）。可能已有另一個伺服器在執行，請先關掉舊視窗再啟動。\n")
        raise SystemExit(1) from None
    scheme = "https" if a.cert or local else "http"
    threading.Thread(target=maintenance_loop, args=(svc,), daemon=True).start()
    print("\n=== 腿力守護者 本地端已啟動 ===")
    print(f"  電腦開啟： {scheme}://localhost:{port}")
    print(f"  手機開啟： {scheme}://{ip}:{port}   （手機需連同一個 Wi-Fi）")
    print(f"  裝置資料： UDP {SETTINGS['network']['udp_data_port']}（UNO R4 WiFi 會自動找到這台電腦）")
    if local:
        print(f"  首次使用的手機先開： http://{ip}:{a.port}   （安裝憑證，只需一次）")
        print(f"  憑證指紋（SHA-256，安裝前請核對）：\n    {local.fingerprint}")
        if local.new_ca:
            print("  ※ 這次產生了新的憑證機構：之前安裝過憑證的手機要重新安裝")
    elif not a.cert:
        print("  ※ 目前是未加密的 HTTP：同一個 Wi-Fi 的人可能看到密碼與資料。正式使用請改用 --https")
    if a.allow_unsigned:
        print("  ※ 已允許未簽章的裝置：同一個 Wi-Fi 的人可以冒充裝置，升級韌體後請拿掉 --allow-unsigned")
    elif reflash:
        print("  ※ 已把裝置金鑰寫入 firmware/LegGuardianR4/device_key.h：請重新上傳一次韌體，裝置才會被接受")
    if svc.first_login:
        print("  ┌──────── 第一次啟動：治療師登入帳號（只顯示這一次，也存在 data/FIRST_LOGIN.txt）")
        print(f"  │ 帳號：{svc.first_login['username']}　　密碼：{svc.first_login['password']}")
        print("  └──────── 登入後會要求立刻修改密碼")
    print("  按 Ctrl+C 結束\n")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        svc.hub.stop()
        if local:
            setup.server_close()
        httpd.server_close()


if __name__ == "__main__":
    main()
