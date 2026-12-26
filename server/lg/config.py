"""全系統設定。

可在 data/settings.json 覆寫任何欄位（同名鍵），不必改程式碼。

門檻分三層（步驟 20 A1）——每個值都標【估計】或【已校準】＋來源：
  第一層 濾波（固定）   dsp.band_* / mains_hz / env_* / onset_tkeo_lp_hz：訊號前處理，原則上不改
  第二層 品質閘門       quality.*：決定「這次起立的資料能不能用」
  第三層 判讀           dsp.onset_tkeo_h（起點）→ rules.* / personal.z_threshold（人有沒有變）

校準順序（步驟 20 A2）：前一層定案後才調下一層
  ① 品質閘門（C6、E1／E3 實驗） → ② Onset 的 h（T6） → ③ z 門檻與規則切點
  理由：Onset 門檻 μ＋h·σ 的 μ、σ 來自「濾波後」的靜坐段；濾波或閘門一改，μ、σ 就變，h 必須重校
  （Solnik 2010：無 TKEO 時 h=3、有 TKEO 時 h=15，可見 h 依前處理而定）。
  所以改了第一、二層任何值，請把 calibration.filter_version／gate_version 加 1；
  分析時若與 onset_h_calibrated_with 不同，報告會出現「Onset h 需重新校準」（A3）。

治療師只能調「個人參數」（personal_params，有範圍、有紀錄）；以上三層屬系統層，只能由團隊依實測統一校準（E3）。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
APP_DIR = ROOT / "app"

DEFAULTS: dict = {
    "network": {
        "udp_data_port": 45454,   # 裝置 → 電腦
        "udp_cmd_port": 45455,    # 電腦 → 裝置
        "http_host": "0.0.0.0",   # 0.0.0.0 讓同 Wi-Fi 的手機也能連
        "http_port": 8000,
        "https_port": 8443,            # --https 時使用；http_port 只剩憑證安裝說明
        "device_timeout_s": 6,
    },
    "session": {
        "sts5_target_reps": 5,
        "post_roll_s": 1.5,          # 第 5 次站直後多錄 1.5 秒（與 v3 設計一致）
        "max_duration_s": 90,
        "min_reps_for_analysis": 3,
    },
    # 電極配置：預設單腿「主動肌＋拮抗肌」；也可改雙腿股外側肌（bilateral）
    "placements": {
        "single_leg": [
            {"ch": 0, "muscle": "VL", "side": "R", "name": "股外側肌（大腿前側）", "region": "front_thigh"},
            {"ch": 1, "muscle": "BF", "side": "R", "name": "股二頭肌（大腿後側）", "region": "back_thigh"},
        ],
        "bilateral": [
            {"ch": 0, "muscle": "VL", "side": "L", "name": "左股外側肌", "region": "front_thigh"},
            {"ch": 1, "muscle": "VL", "side": "R", "name": "右股外側肌", "region": "front_thigh"},
        ],
    },
    # ===================== 第一層：濾波（固定）＋動作分段 =====================
    "dsp": {
        "band_low_hz": 20.0,         # 【已校準：文獻】表面肌電帶通下限，去動作假影（SENIAM 建議 10–20 Hz）
        "band_high_hz": 450.0,       # 【已校準：文獻】表面肌電主要能量 < 450 Hz（取樣 1 kHz 的 Nyquist 以內）
        "mains_hz": 60.0,            # 【已校準：台灣市電】陷波頻率
        "env_lp_hz": 6.0,            # 【估計】包絡線低通（常用 3–10 Hz）
        "onset_method": "linear",    # "linear"（線性包絡＋k·SD，目前使用）或 "tkeo"（v1.6.4 已修正偏晚；切換前建議先做 T6 實測比較，並重設個案的錨點基準）
        "onset_tkeo_lp_hz": 50.0,    # 【已校準：文獻】TKEO 整流後低通（Solnik 2010）
        "onset_min_ms": 25,          # 【已校準：文獻】連續超過門檻的最短時間（Solnik 2010，1 kHz 下 25 點）
        # ----- 第三層①：Onset 門檻（屬判讀層；濾波與閘門定案後才校準，見 calibration）-----
        "onset_k_sd": 3.0,           # 【已校準：文獻】linear 用：Hodges & Bui 1996 型，基準平均＋3 SD
        "onset_tkeo_h": 15.0,        # 【估計】tkeo 用：μ＋h·σ 只用來確認有出力（Solnik 2010，走路），起點再往回找到靜息平均；待 T6 實測校準
        # ----- 動作分段（IMU）-----
        "angle_stand_deg": 60.0,     # 【估計】大腿傾角超過 → 站起；待 E1 實測
        "angle_sit_deg": 10.0,       # 【估計】低於 → 坐回（遲滯）；待 E1 實測
        "motion_dps": 15.0,          # 【估計】角速度超過 → 動作開始；待 E1 實測
        "min_rep_s": 0.6,            # 【估計】短於此的起立視為抖動
    },
    # ===================== 第二層：品質閘門（v3 的 C3/C6/C7） =====================
    "quality": {
        "max_saturation_frac": 0.01,   # 【估計】ADC 飽和比例上限（v3 C3）
        "max_mains_ratio": 0.10,       # 【估計】60 Hz 能量比上限；由 0.05 放寬到 0.10（v3 C7 模擬結果，待 C6 實測）
        "spike_k": 10.0,               # 【估計】局部中位數 × k（且 > 300 µV）視為突波
        "max_spike_frac": 0.0005,      # 【估計】突波比例上限
        "min_active_snr": 2.0,         # 【估計】起立相 RMS ÷ 靜息 RMS 下限（待 E1／E3）
        "max_gap_frac": 0.25,          # 【估計】起立相掉包超過 25% → 不判讀
        "rest_rms_good_uv": 15.0,      # 【估計】靜息雜訊「良好」上限（電極接觸顯示用）
        "rest_rms_fair_uv": 30.0,      # 【估計】靜息雜訊「尚可」上限
        "min_session_quality": 0.6,    # 【估計】整次通過閘門的起立比例下限；低於 → 肌電判讀停用
    },
    # ===================== 第三層②：判讀門檻（全部【估計】，待物理治療師審閱與實測校準） =====================
    "rules": {
        "quad_rel_low": 0.75,          # 【估計】股四頭肌起身 RMS ÷ 個人基準（振幅類）
        "quad_share_low": 0.70,        # 【估計：合成資料】VL ÷ (VL+BF)（振幅類）
        "cci_high": 0.60,              # 【估計】共同收縮指數（振幅類）
        "vl_onset_late_ms": -120.0,    # 【估計，待 T4′】VL 啟動相對大腿動作起點；預期提前約 200 ms（負值）
        "bf_minus_vl_onset_low_ms": 30.0,  # 【估計，待 T4′】BF − VL 啟動差低於此 → 後側先發力
        "sts5_slow_s": 12.0,           # 【已校準：文獻】AWGS 2019 切點（但 IMU 計時與碼錶不同，僅供參考）
        "trend_z": 2.0,                # 【估計】預設 z 門檻；實際使用個人參數 personal.z_threshold
        "ldlj_low": -7.0,              # 【估計】起身平順度（越負越不平順）
        "hesitation_peaks": 2.0,       # 【估計】起身角速度峰值數 ≥2 → 中途停頓再起
        "fatigue_mdf_slope_pct": -4.0, # 【估計，探索性】每次起立 MDF 變化 %
        "fatigue_rise_slope_pct": 4.0, # 【估計】每次起身時間增加 %
        "asym_si": 0.20,               # 【估計】對稱指數（振幅類）
    },
    # 規則分類（B2／B3）：振幅類跨人不可比，需「基準已建立＋治療師初評」才下結論；時序類從第 1 次就輸出「初步」
    "rule_classes": {
        "amplitude": ["QUAD_UNDERUSE", "COCONTRACTION", "ASYMMETRY"],
        "timing": ["HAMSTRING_FIRST", "LATE_QUAD_ONSET"],
    },
    # 治療師初評標籤 ↔ 對應規則與方向指標（C2／C3）【待團隊確認對應】
    "error_labels": {
        "E1": {"name": "前側出力不足", "codes": ["QUAD_UNDERUSE"], "metric": "ag_rms", "better": "up"},
        "E2": {"name": "前後同時用力／後側多出力", "codes": ["COCONTRACTION", "HAMSTRING_FIRST"], "metric": "cci_rise", "better": "down"},
        "E3": {"name": "前側太晚用力", "codes": ["LATE_QUAD_ONSET"], "metric": "ag_onset_ms", "better": "down"},
    },
    # 基準期（步驟 19 錨點＋步驟 20 A4）
    "baseline": {
        "familiarization_days": 7,     # 【已校準：v3 設計】第 1–7 天練習效應，不納入
        "window_days": 28,             # 錨點基準期：第 8–35 天（重設後：重設日起 28 天）
        "min_valid_days": 10,          # 【估計】有效天數 < 10 → 灰燈「基準建立中」
        "review_every_days": 28,       # 【估計】治療師定期複評週期（接「錨點每月對照」）→ 第 5、9、13… 週
    },
    # 系統層設定版本（A3）：改了第一層或第二層任何值，請把對應版本號加 1
    "calibration": {
        "filter_version": 1,
        "gate_version": 1,
        "onset_h_calibrated_with": {"filter_version": 1, "gate_version": 1},
    },
    # 治療師可調的個人參數（E2）：只限這幾項，超出範圍存不進去
    "personal_params": {
        "z_threshold": {"default": 2.0, "min": 1.5, "max": 3.0, "label": "個人提醒靈敏度 z 門檻【估計】"},
        "vl_onset_late_ms": {"default": -120.0, "min": -300.0, "max": 0.0, "label": "前側啟動晚於此值算太晚 (ms)【估計，T4′ 前】"},
        "bf_minus_vl_onset_low_ms": {"default": 30.0, "min": -50.0, "max": 150.0, "label": "後側−前側啟動差低於此值算後側先 (ms)【估計，T4′ 前】"},
    },
    "fusion": {
        "ml_weight_min": 0.30,         # 只有合成資料時 ML 權重
        "ml_weight_max": 0.70,         # 治療師標記 ≥ full_at 筆後
        "ml_full_at": 100,
        "report_threshold": 0.5,
    },
    "storage": {
        "db_file": "leg_guardian.sqlite3",
        "half_life_days": 28,          # 【已校準：步驟 19 定案】遞減基準：28 天前的資料權重剩一半（系統層，治療師不可調）
        "raw_full_days": 14,           # 完整原始訊號至少保留 14 天
        "env_keep_days": 180,          # 降解析度（50 Hz 包絡線）保留 180 天
        "retention_raw_threshold": 0.5,
        "retention_env_threshold": 0.12,
        "env_fs": 50,
    },
    # 帳號密碼與登入逾時設定在 lg/auth.py；第一次啟動會自動建立治療師帳號 admin（見 data/FIRST_LOGIN.txt）
}


def _deep_update(base: dict, upd: dict) -> dict:
    for k, v in upd.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v
    return base


def load_settings(path: Path | None = None) -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    p = path or (DATA_DIR / "settings.json")
    if p.exists():
        _deep_update(cfg, json.loads(p.read_text(encoding="utf-8")))
    return cfg


def calibration_warnings(cfg: dict) -> list[str]:
    """A3：濾波或閘門版本與 Onset h 校準時不同 → 提示重新校準。"""
    c = cfg.get("calibration", {})
    w = c.get("onset_h_calibrated_with", {})
    out = []
    if c.get("filter_version") != w.get("filter_version") or c.get("gate_version") != w.get("gate_version"):
        out.append(f"Onset h 需重新校準：濾波 v{c.get('filter_version')}／閘門 v{c.get('gate_version')} "
                   f"與 h 校準時（濾波 v{w.get('filter_version')}／閘門 v{w.get('gate_version')}）不同；"
                   "μ、σ 來自濾波後的靜坐段，h 必須重新以 T6 校準")
    return out


SETTINGS = load_settings()
