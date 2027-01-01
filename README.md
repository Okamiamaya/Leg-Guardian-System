<div align="center">

# 腿力守護者 Leg Guardian：<br>結合表面肌電與慣性感測之居家起立坐下發力評估系統

*Leg Guardian: A Home-Based Sit-to-Stand Assessment System Combining Surface Electromyography and Inertial Sensing*

**曾翊軒（Yi-Hsuan Tseng）**

第六屆全國高中醫療科技創意競賽參賽作品

**繁體中文** | [English](README.en.md)

![version](https://img.shields.io/badge/version-1.7.1-0ea5e9)
![license](https://img.shields.io/badge/license-MIT-22c55e)
![status](https://img.shields.io/badge/stage-research%20prototype-f59e0b)

</div>

---

## 摘要

**背景**：五次起立坐下測驗常用於肌少症評估，但只能量得完成時間，無法說明動作變慢的原因。
**目的**：本研究設計一套可在家中自行操作的系統，量測起立時大腿前、後側肌肉的出力大小、啟動順序與共同收縮，並以受試者自身的基準判讀變化。
**方法**：系統以雙通道表面肌電（1 kHz）與六軸慣性感測器（100 Hz）擷取訊號，經分段、特徵擷取與品質閘門後，融合可解釋規則與多標籤邏輯斯迴歸，判讀八類發力問題。個人基準由固定的錨點基準與半衰期 28 天的遞減基準組成。
**結果**：在 320 筆未用於訓練的合成量測中，116 筆健康樣本均未出現誤報；七類問題的融合 F1 為 0.715–1.000，AUC 為 0.988–1.000。隊員實機測試中，布電極與醫用凝膠電極的 RMS 偏差為 11.7%，隔日重新穿戴的組內相關係數（ICC）為 0.81，均符合事先訂定的標準。
**結論**：隊員測試初步支持布電極訊號的可用性與重測穩定度；判讀演算法在合成資料上可行，但前側出力不足與共同收縮仍會互相混淆。**目前尚無長者實測資料**，上述數據不構成臨床證據。

**關鍵詞**：五次起立坐下測驗、表面肌電、慣性感測器、肌少症、共同收縮、個人化基準、可解釋人工智慧

## 目錄

[1 緒論](#1-緒論) · [2 系統設計](#2-系統設計) · [3 方法](#3-方法) · [4 實驗與結果](#4-實驗與結果) · [5 討論](#5-討論) · [6 結論與未來工作](#6-結論與未來工作) · [7 重現方法](#7-重現方法) · [聲明](#聲明) · [參考文獻](#參考文獻)

---

## 1 緒論

五次起立坐下測驗是亞洲肌少症工作小組（AWGS）2019 年共識採用的身體功能評估方法之一 [1]。此測驗簡便，但結果僅為單一的完成時間。完成時間同樣延長的兩人，原因可能是大腿前側出力不足、後側肌群搶先啟動、前後側肌肉過度共同收縮，或動作中逐漸疲勞，而各種原因適合的訓練方式並不相同。

表面肌電能提供上述資訊，但應用於居家長者有兩項困難。第一，肌電振幅受電極位置、皮下脂肪與皮膚阻抗影響，不宜直接跨人比較；SENIAM 計畫亦對感測器與貼放方式提出建議 [2]。第二，常見的正規化方法須量測最大自主收縮（MVC），對長者有安全疑慮。

本研究的設計目標如下：

1. 以市售開發板與感測模組，建立雙通道肌電與慣性感測裝置，以及完全在本地端運算的分析系統。
2. 以個人基準取代族群常模與 MVC，追蹤受試者自身的短期變化與長期退化。
3. 融合可解釋規則與機器學習，使每項判讀都附上依據，並可由治療師標記持續修正。

## 2 系統設計

### 2.1 系統架構

系統由穿戴裝置、本地端伺服器與瀏覽器應用程式三層組成（圖 1）。所有資料均儲存於使用者的電腦，不上傳雲端。

```mermaid
flowchart LR
  D["<b>穿戴裝置</b><br/>Arduino UNO R4 WiFi<br/>MyoWare 2.0 ×2 · MPU-6050<br/>取樣、濾波、姿態、計次"]
  S["<b>本地端伺服器（Python）</b><br/>封包重組 → 特徵擷取<br/>→ 規則與 AI 融合<br/>→ 個人基準與儲存（SQLite）"]
  C["<b>瀏覽器應用程式（PWA）</b><br/>長者／家屬：燈號、部位圖、建議<br/>治療師：趨勢、分診、標記"]
  D -- "Wi-Fi UDP<br/>肌電 1 kHz · 動作 100 Hz" --> S
  S -- "START／STOP／CAL" --> D
  S -- "HTTP(S)＋SSE" --> C
  C -- "HTTP(S)" --> S
```

**圖 1** 系統架構與資料流。

### 2.2 硬體

**表 1** 硬體組成。

| 元件 | 型號 | 用途 |
|---|---|---|
| 主控板 | Arduino UNO R4 WiFi | 14 bit ADC、1 kHz 取樣、姿態估計、UDP 傳輸 |
| 肌電感測器 | MyoWare 2.0 ×2（RAW 輸出） | 股外側肌（VL，前側）、股二頭肌（BF，後側） |
| 慣性感測器 | MPU-6050（GY-521） | 大腿傾角、起立分段與計次 |
| 電極與護套 | 導電布電極 2 組（直徑 14 mm）、魔鬼氈包覆式大腿護套 | 以清水沾濕後使用，對準膝上標記，可自行穿戴 |

肌電由硬體計時器中斷取樣並存入環形緩衝，以避免 Wi-Fi 傳輸造成漏點。大腿傾角以重力向量互補濾波估計，定義為目前姿態與坐姿參考向量的夾角，因此不受感測器黏貼方向影響。

### 2.3 應用程式與資訊安全

長者端以燈號、身體部位圖與白話文字呈現結果，並提供語音報數、大字模式與報告列印。治療師端提供個案分診、長期趨勢、單次波形、初評與複評、個人門檻調整，以及供機構使用的戰情室總覽。系統具備角色權限、機構隔離、存取稽核與登入嘗試限制。裝置與伺服器之間的封包以 HMAC-SHA256 雙向驗證並防止重放；網頁可啟用 HTTPS，憑證由程式自動產生。

## 3 方法

### 3.1 量測流程

受試者靜坐 3 秒完成校正後，依語音提示完成五次起立坐下，每日一次。選用此動作的理由是起立時股外側肌為主要作用肌、動作前的靜坐段可作為靜息參考，且動作條件固定，有利於個人內比較。

### 3.2 訊號處理與分段

肌電訊號經 60 Hz 及其諧波陷波，與 20–450 Hz 零相位帶通濾波。慣性訊號用於分段：以大腿傾角越過 60° 辨識起立，再往回找到角速度低於 15 °/s 且傾角低於 15° 的時間作為動作起點。

肌肉啟動時間採標準差法 [3]。整流後經 6 Hz 低通得到包絡線，連續 25 ms 超過下列門檻的第一點為啟動點：

```math
T=\mu+k\sigma,\qquad k=3
```

其中 $`\mu`$ 與 $`\sigma`$ 為第一次動作前靜坐段包絡線的平均與標準差。系統另實作 Teager–Kaiser 能量運算子（TKEO）[4] 作為備用方法，以步行研究的 15 倍標準差 [5] 確認肌肉出力，再往回找到訊號回到靜息平均的位置作為啟動點。兩者的比較見第 4.3 節。

### 3.3 特徵與品質閘門

**表 2** 主要特徵。

| 特徵 | 定義 | 反映的現象 |
|---|---|---|
| 相對出力 | VL 的 RMS ÷ 個人基準 | 前側出力大小 |
| 前側占比 | VL ÷ (VL＋BF) | 前後側出力分配 |
| 啟動時間 | 肌肉啟動 − 動作起點（ms） | 是否延遲用力 |
| 啟動差 | BF 啟動 − VL 啟動（ms） | 啟動順序 |
| 共同收縮指數（CCI） | 見下式 [6] | 前後側同時用力的程度 |
| 起身時間與其斜率 | 由慣性訊號分段計算 | 速度、疲勞 |
| 對數無因次急動度（LDLJ） | 見下式 [7] | 動作平順度 |
| 中位頻率（MDF）斜率 | 各次起立間的變化（%） | 疲勞（探索性） |

共同收縮指數與動作平順度分別定義為：

```math
\mathrm{CCI}=\frac{2\sum\min(a,b)}{\sum(a+b)},\qquad
\mathrm{LDLJ}=-\ln\!\left(\frac{T_d^{3}}{v_{peak}^{2}}\int \ddot v^{2}\,dt\right)
```

其中 $`a`$、$`b`$ 為兩通道的包絡線，$`T_d`$ 為動作時間，$`v`$ 為角速度。各特徵取五次起立的中位數。

訊號須先通過品質閘門才納入計算，檢查項目包括 ADC 飽和、市電干擾、突波、訊號強度與掉包比例。通過閘門的起立次數低於 60% 時，系統停止肌電判讀並提示重新穿戴。

### 3.4 個人基準

系統並用兩種基準。**錨點基準**取第 8–35 天每日值的中位數，離散度以 1.4826×MAD 估計，建立後固定，用於偵測慢性退化。**遞減基準**為指數加權的平均與變異數，由增量演算法 [8] 延伸而得，用於偵測短期變化：

```math
d=0.5^{\Delta t/28},\quad W\leftarrow dW+1,\quad \delta=x-\mu,\quad \mu\leftarrow\mu+\frac{\delta}{W},\quad S\leftarrow dS+\delta\,(x-\mu),\quad \sigma^2=\frac{S}{W}
```

其中 $`\Delta t`$ 為距上次量測的天數。若只採用移動基準，緩慢的退化會逐漸被基準吸收，因此需要固定的錨點。基準期內既有的發力錯誤，則由治療師初評標記，避免被視為受試者的常態。

### 3.5 規則與機器學習融合

**表 3** 判讀項目與規則切點。除五次起立時間外，切點均為待校準的估計值。

| 代碼 | 發力問題 | 規則切點 |
|---|---|---|
| `QUAD_UNDERUSE` | 前側出力少於自身基準 | 相對出力 < 0.75，或前側占比 < 0.70 |
| `COCONTRACTION` | 前後側過度共同收縮 | CCI > 0.60 |
| `LATE_QUAD_ONSET` | 前側延遲啟動 | VL 啟動晚於動作起點前 120 ms |
| `HAMSTRING_FIRST` | 後側搶先啟動 | 啟動差 < 30 ms |
| `SLOW_STS` | 起立坐下偏慢 | 五次時間 > 12 秒 [1]，或個人 z 值 > 2 |
| `JERKY` | 動作不流暢或中途停頓 | LDLJ < −7，或角速度峰值 ≥ 2 個 |
| `FATIGUE` | 動作中疲勞 | MDF 每次降 > 4% 與起身時間每次增 > 4%，兩者平均 |
| `ASYMMETRY` | 左右不對稱（雙腿配置） | 對稱指數 > 0.20 |

每條規則以 logistic 函數將超過切點的量 $`m`$ 轉為機率，再與多標籤邏輯斯迴歸的輸出加權融合：

```math
p_{rule}=\frac{1}{1+e^{-m/s}},\qquad p=(1-w)\,p_{rule}+w\,p_{AI},\qquad w=0.3+0.4\min\!\left(1,\frac{n}{100}\right)
```

其中 $`s`$ 控制過渡寬度，$`n`$ 為治療師標記的真實量測數。目前 $`n=0`$，故 $`w=0.3`$。$`p\ge0.5`$ 時列為發現並顯示黃燈，$`p\ge0.8`$ 時顯示紅燈。`ASYMMETRY` 僅由規則判讀。

迴歸模型採用 15 項特徵與 L2 正則化，以 1200 筆合成量測訓練。訓練標籤為資料產生器注入的問題，而非規則的輸出。運動建議的活動量參考世界衛生組織 2020 年指引 [9]。

## 4 實驗與結果

第 4.1 至 4.3 節的結果以合成資料在電腦上取得，第 4.4 節為隊員穿戴裝置的實測結果。

### 4.1 軟體與韌體驗證

**表 4** 驗證結果。

| 項目 | 標準 | 結果 |
|---|---|---|
| 韌體濾波器與 Python 參考實作比對 | 逐點相對誤差 < 0.1% | 通過 |
| 韌體姿態估計（隨機穿戴方向） | 重力向量誤差 < 0.2° | 通過 |
| 端到端流程（5% UDP 掉包） | 完成量測與判讀 | 通過 |
| 單元與整合測試 | 全數通過 | 77/77 |
| 　其中資安與傳輸安全測試 | 全數通過 | 38/38 |
| 網頁自動測試（含手機寬度、列印） | 全數通過 | 25/25 |
| 實機穿戴量測 | 隊員實測 | 見第 4.4 節 |

### 4.2 判讀表現

以未用於訓練的亂數種子產生 320 筆合成量測，其中健康樣本 116 筆，其餘注入一項以上的問題。系統在全部 320 筆中均正確辨識五次起立，五次時間誤差的中位數為 −0.06 秒。116 筆健康樣本均未出現任何誤報。各類問題的表現見表 5。

**表 5** 各類問題的判讀表現（n = 320，判定門檻 0.5）。

| 問題 | 陽性數 | 規則 F1 | AI F1 | 融合 F1 | 融合精確率 | 融合召回率 | 融合 AUC |
|---|---|---|---|---|---|---|---|
| `QUAD_UNDERUSE` | 44 | 0.715 | 1.000 | 0.715 | 0.557 | 1.000 | 1.000 |
| `COCONTRACTION` | 40 | 0.748 | 1.000 | 0.777 | 0.635 | 1.000 | 1.000 |
| `LATE_QUAD_ONSET` | 44 | 0.940 | 0.989 | 0.940 | 1.000 | 0.886 | 0.999 |
| `HAMSTRING_FIRST` | 34 | 0.821 | 0.939 | 0.842 | 0.762 | 0.941 | 0.988 |
| `SLOW_STS` | 33 | 0.892 | 0.985 | 0.985 | 0.971 | 1.000 | 1.000 |
| `JERKY` | 30 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| `FATIGUE` | 41 | 0.988 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |

### 4.3 肌肉啟動偵測方法比較

**表 6** 兩種啟動偵測方法在同一組樣本上的表現。

| 指標 | 線性包絡線，3 SD（採用） | TKEO，往回修正 | TKEO，僅 15 SD |
|---|---|---|---|
| 健康樣本無誤報 | 116/116（100%） | 116/116（100%） | 87/116（75.0%） |
| 啟動時間誤差中位數 | −27.6 ms | −11.8 ms | +54.6 ms |
| `LATE_QUAD_ONSET` 融合 F1 | 0.940 | 0.989 | 0.512 |
| `HAMSTRING_FIRST` 融合 F1 | 0.842 | 0.800 | 0.490 |

只用 15 倍標準差時，29 筆健康誤報全部為 `LATE_QUAD_ONSET`。TKEO 反映能量，肌肉緩慢出力時較晚才超過門檻，因此啟動點系統性偏晚；加入往回修正後不再出現誤報。

### 4.4 隊員實機測試

由隊員穿戴裝置進行三項測試，通過標準均在量測前訂定（表 7）。

**表 7** 隊員實機測試結果。

| 編號 | 研究問題 | 測試方法 | 事先訂定的標準 | 結果 |
|---|---|---|---|---|
| T1 | 布電極是否可用 | 布電極與醫用凝膠電極輪流量測 | RMS 偏差 ≤ 12% | 11.7%，符合 |
| T2 | 隔日量測是否穩定 | 同一人量測 2 天，每次重新穿戴 | ICC ≥ 0.75 | 0.81，符合 |
| T3 | 肌電是否提升辨識能力 | 辨識正常、E1、E2、E3 起立，比較「僅動作」與「動作＋肌電」 | 準確率提升 ≥ 15 個百分點 | 75.3%（見下） |

E1、E2、E3 分別為前側出力不足、前後側同時用力與前側延遲啟動。結果取自本作品的競賽說明書；受試人數、原始量測值與信賴區間尚未收錄於本儲存庫。T3 的標準是兩種方法的準確率差距，現有紀錄僅載明 75.3%，未列出「僅動作」的準確率，因此尚無法判定是否符合標準。

## 5 討論

**判讀表現。** 融合 AUC 均在 0.988 以上，但 `QUAD_UNDERUSE` 與 `COCONTRACTION` 的精確率僅 0.557 與 0.635，表示主要問題在判定切點，而非排序能力。進一步檢查發現，35 筆 `QUAD_UNDERUSE` 偽陽性全部來自注入共同收縮的樣本，且均由「前側占比」規則觸發，相對出力並未低於切點；23 筆 `COCONTRACTION` 偽陽性則全部來自前側出力不足的樣本。後側出力增加與前側出力減少都會改變兩側比例，因此這兩類問題不宜只依比例類特徵區分。

**機器學習的角色。** AI 單獨使用時 F1 較高，但其訓練與測試資料來自同一產生器，此優勢不能推論至真人。因此在缺乏真實標記時，系統仍以規則為主。

**啟動偵測方法。** 本研究採用線性包絡線，是因為 TKEO 尚未以起立坐下的真人資料校準，並不表示線性法較佳。修正後的 TKEO 在合成樣本上與線性法互有優劣。既有研究指出 TKEO 可提升啟動偵測的準確度 [5, 10, 11]；合成訊號的啟動過程平滑且背景雜訊單純，無法代表真實情況。

**實機測試。** T1 與 T2 初步支持以布電極進行居家重複量測。然而 T1 的偏差接近 12% 的上限，T2 亦未附信賴區間，兩者都需要以更多受試者確認。

**研究限制。**

1. 實機測試僅限隊員，尚無長者資料，不能推論至目標族群。
2. 第 4.2 節的判讀表現來自合成資料，其問題特徵較真實情況分明，表現可能高估。
3. 多數判讀切點為估計值，未經實測校準或物理治療師審閱。
4. 慣性感測計時自大腿開始轉動起算，與臨床碼錶流程不同，12 秒切點僅供參考。
5. CCI 尚未以個人基準正規化，易受兩通道電極接觸差異影響。
6. 韌體濾波延遲未補償。裝置封包有身分驗證但未加密，且簽章版韌體尚未於實機測試。

**肌電正規化。** 本研究另以文獻與模擬評估，是否應以次大參考收縮（坐姿伸膝維持）作為振幅的分母。模擬顯示，只有重新穿戴造成的振幅變動大於參考收縮本身的日間變動時，此法才優於現行的個人基準；例如參考收縮變動為 10% 時，交叉點約為 12%。由於兩者在本裝置上均無實測值，目前維持現行做法，詳見[技術報告第 12.6 節](docs/技術報告.md#126-次大參考收縮評估模擬)。

完整的限制與處理方向見[技術報告第 13 節](docs/技術報告.md#13-限制與已知問題)。

## 6 結論與未來工作

本研究完成一套涵蓋感測、傳輸、分析與呈現的居家起立坐下評估原型，並以個人基準及可解釋的融合判讀，補足僅以完成時間評估的不足。隊員實測與合成資料的結果初步支持其技術可行性，臨床效度仍待驗證。後續工作依序為：

- [ ] 完成倫理審查後收案，以實測資料校準品質閘門、啟動門檻與規則切點
- [ ] 由物理治療師審閱運動建議，並以真實標記重新訓練模型
- [ ] 在實機上驗證加入身分驗證的韌體（v2.2）
- [ ] 以實測比較重新穿戴與次大參考收縮的變動，決定是否導入參考收縮正規化

## 7 重現方法

### 7.1 安裝與執行

需要 Python 3.10 以上版本（Windows、macOS 或 Linux），相依套件僅 numpy 與 scipy；啟用 HTTPS 時另需 cryptography。

```bash
git clone https://github.com/Okamiamaya/Leg-Guardian-System.git
cd Leg-Guardian-System/server
pip install -r requirements.txt
python run.py --demo                          # 載入示範資料，開啟 http://localhost:8000
python tools/fake_device.py                   # 另開終端機執行：無硬體時的模擬裝置
python -m unittest discover -s tests -t .     # 自動測試
```

Windows 使用者也可直接執行 `啟動伺服器.bat`；需要補建示範帳號時執行 `建立示範帳號.bat`。使用實體裝置時，須先啟動一次伺服器以產生裝置金鑰，再上傳韌體。

**表 8** 示範帳號。

| 角色 | 帳號 | 密碼 |
|---|---|---|
| 治療師 | `demo_pt`、`demo_pt2`、`demo_pt3` | `demo1234` |
| 長者／家屬 | `wang`、`chen`、`lin` | `123456` |
| 系統管理者 | `admin`（由治療師入口登入） | 首次啟動時產生，見伺服器視窗或 `server/data/FIRST_LOGIN.txt` |

> **注意**：示範帳號的密碼是公開的。正式使用前請停用示範帳號，並改以 `啟動伺服器_HTTPS.bat`（或 `python run.py --https`）啟用 HTTPS，見[技術報告第 11 節](docs/技術報告.md#11-帳號權限與資安)。

### 7.2 儲存庫結構

```
firmware/      Arduino UNO R4 WiFi 韌體、感測器測試程式、電腦端 DSP 測試
server/lg/     通訊協定、訊號處理、特徵擷取、判讀引擎、儲存、API 與權限
server/app/    瀏覽器應用程式（PWA）
server/tools/  模擬裝置、模型訓練、示範資料、網頁自動測試
server/tests/  單元、API、資安與韌體交叉驗證測試
docs/          技術報告（含安裝與協作說明）
scripts/       GitHub 同步工具
```

### 7.3 補充文件

| 文件 | 內容 |
|---|---|
| [技術報告](docs/技術報告.md) | 完整的設計決策、演算法、參數總表、驗證與限制 |
| [安裝與使用](docs/技術報告.md#附錄-c安裝與使用) | 接線、韌體燒錄、裝置校準、操作與常見問題 |
| [GitHub 協作](docs/技術報告.md#附錄-dgithub-協作) | 貢獻方式與問題回報 |
| [版本紀錄](CHANGELOG.md) | 各版本的變更 |

## 聲明

**醫療用途**：本系統為研究原型，並非經主管機關核准的醫療器材。結果僅供參考，不能取代醫師或物理治療師的專業評估。

**研究倫理**：目前的真人測試僅限隊員，未納入長者或其他外部受試者。使用本系統進行人體研究前，應依所在地法規取得倫理審查核准與受試者知情同意。

**資料與程式碼**：原始碼與合成資料產生器均收錄於本儲存庫，以 [MIT License](LICENSE) 授權。問題與建議請提交至 [Issues](https://github.com/Okamiamaya/Leg-Guardian-System/issues)。

**引用方式**：

```bibtex
@software{tseng_leg_guardian_2026,
  author  = {Tseng, Yi-Hsuan},
  title   = {Leg Guardian: A Home-Based Sit-to-Stand Assessment System Combining Surface Electromyography and Inertial Sensing},
  year    = {2026},
  version = {1.7.1},
  url     = {https://github.com/Okamiamaya/Leg-Guardian-System}
}
```

## 參考文獻

1. Chen LK, Woo J, Assantachai P, et al. Asian Working Group for Sarcopenia: 2019 consensus update on sarcopenia diagnosis and treatment. *J Am Med Dir Assoc*. 2020. doi:[10.1016/j.jamda.2019.12.012](https://doi.org/10.1016/j.jamda.2019.12.012)
2. Hermens HJ, Freriks B, Disselhorst-Klug C, Rau G. Development of recommendations for SEMG sensors and sensor placement procedures. *J Electromyogr Kinesiol*. 2000. doi:[10.1016/S1050-6411(00)00027-4](https://doi.org/10.1016/S1050-6411(00)00027-4)
3. Hodges PW, Bui BH. A comparison of computer-based methods for the determination of onset of muscle contraction using electromyography. *Electroencephalogr Clin Neurophysiol*. 1996. doi:[10.1016/S0013-4694(96)95190-5](https://doi.org/10.1016/S0013-4694(96)95190-5)
4. Kaiser JF. On a simple algorithm to calculate the 'energy' of a signal. *ICASSP*. 1990. doi:[10.1109/ICASSP.1990.115702](https://doi.org/10.1109/ICASSP.1990.115702)
5. Solnik S, Rider P, Steinweg K, DeVita P, Hortobágyi T. Teager–Kaiser energy operator signal conditioning improves EMG onset detection. *Eur J Appl Physiol*. 2010. doi:[10.1007/s00421-010-1521-8](https://doi.org/10.1007/s00421-010-1521-8)
6. Falconer K, Winter DA. Quantitative assessment of co-contraction at the ankle joint in walking. *Electromyogr Clin Neurophysiol*. 1985.
7. Balasubramanian S, Melendez-Calderon A, Burdet E. A robust and sensitive metric for quantifying movement smoothness. *IEEE Trans Biomed Eng*. 2012. doi:[10.1109/TBME.2011.2179545](https://doi.org/10.1109/TBME.2011.2179545)
8. West DHD. Updating mean and variance estimates: an improved method. *Commun ACM*. 1979. doi:[10.1145/359146.359153](https://doi.org/10.1145/359146.359153)
9. Bull FC, Al-Ansari SS, Biddle S, et al. World Health Organization 2020 guidelines on physical activity and sedentary behaviour. *Br J Sports Med*. 2020. doi:[10.1136/bjsports-2020-102955](https://doi.org/10.1136/bjsports-2020-102955)
10. Solnik S, DeVita P, Rider P, Long B, Hortobágyi T. Teager–Kaiser Operator improves the accuracy of EMG onset detection independent of signal-to-noise ratio. *Acta Bioeng Biomech*. 2008;10(2):65–68. [PMC2596643](https://pmc.ncbi.nlm.nih.gov/articles/PMC2596643/)
11. Li X, Zhou P, Aruin AS. Teager–Kaiser energy operation of surface EMG improves muscle activity onset detection. *Ann Biomed Eng*. 2007. doi:[10.1007/s10439-007-9320-z](https://doi.org/10.1007/s10439-007-9320-z)
