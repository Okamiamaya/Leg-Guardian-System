<div align="center">

# Leg Guardian: A Home-Based Sit-to-Stand Assessment System Combining Surface Electromyography and Inertial Sensing

**Yi-Hsuan Tseng (曾翊軒)**

Entry for the 6th National High School Medical Technology Innovation Competition (第六屆全國高中醫療科技創意競賽)

[繁體中文](README.md) | **English**

![version](https://img.shields.io/badge/version-1.7.1-0ea5e9)
![license](https://img.shields.io/badge/license-MIT-22c55e)
![status](https://img.shields.io/badge/stage-research%20prototype-f59e0b)

</div>

---

## Abstract

**Background:** The five-times sit-to-stand test is widely used in sarcopenia assessment, but it yields only a completion time and does not explain why a person is slow.
**Objective:** We designed a system that people can operate at home to measure the effort, activation order and co-contraction of the anterior and posterior thigh muscles during sit-to-stand, and to interpret changes against each person's own baseline.
**Methods:** Two-channel surface electromyography (EMG, 1 kHz) and a six-axis inertial measurement unit (IMU, 100 Hz) are recorded. After segmentation, feature extraction and a quality gate, explainable rules are fused with multilabel logistic regression to identify eight movement problems. The personal baseline combines a fixed anchor baseline with a decaying baseline that has a 28-day half-life.
**Results:** In 320 synthetic measurements not used for training, none of the 116 healthy samples produced a false finding. Across seven problems, the fused F1 score was 0.715–1.000 and the AUC was 0.988–1.000. In hardware tests by team members, the RMS deviation between fabric and medical gel electrodes was 11.7%, and the intraclass correlation coefficient (ICC) after refitting on a second day was 0.81; both met criteria set in advance.
**Conclusion:** Team testing gives initial support for the usability and test-retest stability of the fabric electrodes. The interpretation algorithm is feasible on synthetic data, although reduced quadriceps effort and co-contraction are still confused with each other. **No data from older adults are available yet**, and these figures are not clinical evidence.

**Keywords:** five-times sit-to-stand test, surface electromyography, inertial measurement unit, sarcopenia, co-contraction, personalized baseline, explainable artificial intelligence

## Contents

[1 Introduction](#1-introduction) · [2 System design](#2-system-design) · [3 Methods](#3-methods) · [4 Experiments and results](#4-experiments-and-results) · [5 Discussion](#5-discussion) · [6 Conclusion and future work](#6-conclusion-and-future-work) · [7 Reproducibility](#7-reproducibility) · [Statements](#statements) · [References](#references)

> The app interface and the supplementary documents are currently available in Traditional Chinese only.

---

## 1 Introduction

The five-times sit-to-stand test is one of the physical performance measures adopted in the 2019 consensus of the Asian Working Group for Sarcopenia (AWGS) [1]. The test is simple, but its only output is a completion time. Two people with the same delay may be slow for different reasons: reduced effort in the anterior thigh, early activation of the posterior thigh, excessive co-contraction, or fatigue during the task. Each calls for different training.

Surface EMG can provide this information, but using it with older adults at home raises two difficulties. First, EMG amplitude depends on electrode position, subcutaneous fat and skin impedance, so values should not be compared directly between people; the SENIAM project has also issued recommendations for sensors and their placement [2]. Second, the usual normalization requires a maximal voluntary contraction (MVC), which raises safety concerns in older adults.

This work has three design goals:

1. Build a two-channel EMG and inertial sensing device from off-the-shelf boards and modules, with an analysis system that runs entirely on a local computer.
2. Replace population norms and MVC with a personal baseline that tracks short-term change and long-term decline.
3. Fuse explainable rules with machine learning so that every finding comes with its evidence and can be refined through therapist labels.

## 2 System design

### 2.1 Architecture

The system has three tiers: a wearable device, a local server and a browser application (Figure 1). All data are stored on the user's own computer and are never uploaded to the cloud.

```mermaid
flowchart LR
  D["<b>Wearable device</b><br/>Arduino UNO R4 WiFi<br/>MyoWare 2.0 ×2 · MPU-6050<br/>sampling, filtering, orientation, counting"]
  S["<b>Local server (Python)</b><br/>packet reassembly → features<br/>→ rule and AI fusion<br/>→ baselines and storage (SQLite)"]
  C["<b>Browser application (PWA)</b><br/>Older adults and families: results, body map, advice<br/>Therapists: trends, triage, labelling"]
  D -- "Wi-Fi UDP<br/>EMG 1 kHz · IMU 100 Hz" --> S
  S -- "START / STOP / CAL" --> D
  S -- "HTTP(S) + SSE" --> C
  C -- "HTTP(S)" --> S
```

**Figure 1.** System architecture and data flow.

### 2.2 Hardware

**Table 1.** Hardware components.

| Component | Model | Purpose |
|---|---|---|
| Main board | Arduino UNO R4 WiFi | 14-bit ADC, 1 kHz sampling, orientation estimation, UDP streaming |
| EMG sensors | MyoWare 2.0 ×2 (RAW output) | Vastus lateralis (VL, anterior) and biceps femoris (BF, posterior) |
| Inertial sensor | MPU-6050 (GY-521) | Thigh angle, repetition segmentation and counting |
| Electrodes and sleeve | 2 sets of conductive fabric electrodes (14 mm diameter) in a wrap-around thigh sleeve with hook-and-loop fastening | Moistened with water, aligned with a mark above the knee, self-worn |

EMG is sampled in a hardware timer interrupt and stored in a ring buffer, to avoid sample loss during Wi-Fi transmission. Thigh angle is estimated with a gravity-vector complementary filter and defined as the angle between the current orientation and a seated reference vector, so it does not depend on how the sensor is attached.

### 2.3 Application and security

The interface for older adults presents results as a traffic light, a body map and plain-language text, with spoken counting, a large-text mode and report printing. The therapist interface offers case triage, long-term trends, waveforms for each session, initial and follow-up assessments, personal threshold adjustment and a command-center overview for institutions. The system provides role-based access, separation between institutions, access auditing and login rate limiting. Packets between device and server are authenticated in both directions with HMAC-SHA256 and protected against replay. The web interface can run over HTTPS with an automatically generated certificate.

## 3 Methods

### 3.1 Measurement protocol

After a 3-second seated calibration, the participant performs five sit-to-stands following voice prompts, once a day. This movement was chosen because the VL is a prime mover during rising, the seated period before movement serves as a resting reference, and the fixed conditions favour within-person comparison.

### 3.2 Signal processing and segmentation

EMG signals are notch filtered at 60 Hz and its harmonics and band-pass filtered at 20–450 Hz with zero phase. Repetitions are segmented from the inertial signal: a stand is identified when the thigh angle crosses 60°, and movement start is found by searching backwards for an angular velocity below 15 °/s with a thigh angle below 15°.

Muscle onset is detected with the standard deviation method [3]. The rectified signal is low-pass filtered at 6 Hz to obtain an envelope, and onset is the first point at which the envelope exceeds the following threshold for 25 consecutive milliseconds:

```math
T=\mu+k\sigma,\qquad k=3
```

where $`\mu`$ and $`\sigma`$ are the mean and standard deviation of the envelope during the seated period before the first movement. The Teager–Kaiser energy operator (TKEO) [4] is also implemented as an alternative. It confirms muscle activity with a 15 SD threshold taken from a gait study [5], then walks back to the point where the signal was last at its resting mean and takes that as onset. The two methods are compared in Section 4.3.

### 3.3 Features and quality gate

**Table 2.** Main features.

| Feature | Definition | Interpretation |
|---|---|---|
| Relative effort | VL RMS ÷ personal baseline | Anterior thigh effort |
| Anterior share | VL ÷ (VL + BF) | Distribution between anterior and posterior thigh |
| Onset time | Muscle onset − movement start (ms) | Delayed activation |
| Onset difference | BF onset − VL onset (ms) | Activation order |
| Co-contraction index (CCI) | See below [6] | Degree of simultaneous activation |
| Rise time and its slope | From inertial segmentation | Speed, fatigue |
| Log dimensionless jerk (LDLJ) | See below [7] | Movement smoothness |
| Median frequency (MDF) slope | Change across repetitions (%) | Fatigue (exploratory) |

The co-contraction index and movement smoothness are defined as:

```math
\mathrm{CCI}=\frac{2\sum\min(a,b)}{\sum(a+b)},\qquad
\mathrm{LDLJ}=-\ln\!\left(\frac{T_d^{3}}{v_{peak}^{2}}\int \ddot v^{2}\,dt\right)
```

where $`a`$ and $`b`$ are the envelopes of the two channels, $`T_d`$ is the movement duration and $`v`$ is the angular velocity. Each feature is summarized as the median of the five repetitions.

Signals must pass a quality gate before they are used. It checks ADC saturation, mains interference, spikes, signal strength and packet loss. If fewer than 60% of repetitions pass, EMG interpretation is disabled and the user is asked to refit the device.

### 3.4 Personal baseline

Two baselines are used together. The **anchor baseline** is the median of daily values from days 8–35, with dispersion estimated as 1.4826×MAD. It stays fixed once established and is used to detect slow decline. The **decaying baseline** is an exponentially weighted mean and variance, extended from an incremental algorithm [8], and is used to detect short-term change:

```math
d=0.5^{\Delta t/28},\quad W\leftarrow dW+1,\quad \delta=x-\mu,\quad \mu\leftarrow\mu+\frac{\delta}{W},\quad S\leftarrow dS+\delta\,(x-\mu),\quad \sigma^2=\frac{S}{W}
```

where $`\Delta t`$ is the number of days since the previous measurement. With a moving baseline alone, slow decline would gradually be absorbed into the baseline, which is why a fixed anchor is needed. Movement problems already present during the baseline period are marked in the therapist's initial assessment so that they are not treated as normal for that person.

### 3.5 Fusion of rules and machine learning

**Table 3.** Movement problems and rule cut-offs. All cut-offs except the five-repetition time are estimates awaiting calibration.

| Code | Movement problem | Rule cut-off |
|---|---|---|
| `QUAD_UNDERUSE` | Anterior thigh effort below personal baseline | Relative effort < 0.75, or anterior share < 0.70 |
| `COCONTRACTION` | Excessive co-contraction | CCI > 0.60 |
| `LATE_QUAD_ONSET` | Delayed anterior thigh activation | VL onset later than 120 ms before movement start |
| `HAMSTRING_FIRST` | Posterior thigh activates first | Onset difference < 30 ms |
| `SLOW_STS` | Slow sit-to-stand | Five-repetition time > 12 s [1], or personal z-score > 2 |
| `JERKY` | Uneven movement or mid-way pauses | LDLJ < −7, or ≥ 2 angular velocity peaks |
| `FATIGUE` | Fatigue during the task | Average of MDF falling > 4% and rise time growing > 4% per repetition |
| `ASYMMETRY` | Left-right asymmetry (two-leg setup) | Symmetry index > 0.20 |

Each rule converts the amount $`m`$ by which its cut-off is exceeded into a probability with a logistic function. The result is then combined with the output of the multilabel logistic regression:

```math
p_{rule}=\frac{1}{1+e^{-m/s}},\qquad p=(1-w)\,p_{rule}+w\,p_{AI},\qquad w=0.3+0.4\min\!\left(1,\frac{n}{100}\right)
```

where $`s`$ controls the width of the transition and $`n`$ is the number of real measurements labelled by therapists. Currently $`n=0`$, so $`w=0.3`$. A problem is reported with a yellow light when $`p\ge0.5`$ and a red light when $`p\ge0.8`$. `ASYMMETRY` is assessed by rules only.

The regression model uses 15 features with L2 regularization and was trained on 1200 synthetic measurements. Training labels are the problems injected by the data generator, not the output of the rules. Activity levels in the exercise advice refer to the World Health Organization 2020 guidelines [9].

## 4 Experiments and results

Results in Sections 4.1 to 4.3 were obtained on a computer with synthetic data. Section 4.4 reports measurements with team members wearing the device.

### 4.1 Software and firmware verification

**Table 4.** Verification results.

| Item | Criterion | Result |
|---|---|---|
| Firmware filters vs Python reference | Point-by-point relative error < 0.1% | Passed |
| Firmware orientation (random attachment angles) | Gravity vector error < 0.2° | Passed |
| End-to-end pipeline (5% UDP packet loss) | Measurement and interpretation completed | Passed |
| Unit and integration tests | All pass | 77/77 |
| &emsp;of which security and transport tests | All pass | 38/38 |
| Automated web tests (including mobile width and printing) | All pass | 25/25 |
| Worn measurement on real hardware | Tested by team members | See Section 4.4 |

### 4.2 Interpretation performance

We generated 320 synthetic measurements from random seeds not used in training: 116 healthy samples, and the rest with one or more injected problems. All five repetitions were identified correctly in every measurement, and the median error of the five-repetition time was −0.06 s. None of the 116 healthy samples produced a false finding. Table 5 gives the results for each problem.

**Table 5.** Performance for each problem (n = 320, decision threshold 0.5).

| Problem | Positives | Rule F1 | AI F1 | Fused F1 | Fused precision | Fused recall | Fused AUC |
|---|---|---|---|---|---|---|---|
| `QUAD_UNDERUSE` | 44 | 0.715 | 1.000 | 0.715 | 0.557 | 1.000 | 1.000 |
| `COCONTRACTION` | 40 | 0.748 | 1.000 | 0.777 | 0.635 | 1.000 | 1.000 |
| `LATE_QUAD_ONSET` | 44 | 0.940 | 0.989 | 0.940 | 1.000 | 0.886 | 0.999 |
| `HAMSTRING_FIRST` | 34 | 0.821 | 0.939 | 0.842 | 0.762 | 0.941 | 0.988 |
| `SLOW_STS` | 33 | 0.892 | 0.985 | 0.985 | 0.971 | 1.000 | 1.000 |
| `JERKY` | 30 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |
| `FATIGUE` | 41 | 0.988 | 1.000 | 1.000 | 1.000 | 1.000 | 1.000 |

### 4.3 Comparison of onset detection methods

**Table 6.** Two onset detection methods on the same samples.

| Metric | Linear envelope, 3 SD (adopted) | TKEO with walk-back | TKEO, 15 SD only |
|---|---|---|---|
| Healthy samples without a false finding | 116/116 (100%) | 116/116 (100%) | 87/116 (75.0%) |
| Median onset error | −27.6 ms | −11.8 ms | +54.6 ms |
| `LATE_QUAD_ONSET` fused F1 | 0.940 | 0.989 | 0.512 |
| `HAMSTRING_FIRST` fused F1 | 0.842 | 0.800 | 0.490 |

With the 15 SD threshold alone, all 29 false findings in healthy samples were `LATE_QUAD_ONSET`. TKEO reflects energy, so a gradually activating muscle crosses the threshold late and onset is systematically delayed. No false findings remained after the walk-back step was added.

### 4.4 Hardware tests by team members

Team members wore the device in three tests, with pass criteria set before measurement (Table 7).

**Table 7.** Results of the team hardware tests.

| ID | Question | Method | Criterion set in advance | Result |
|---|---|---|---|---|
| T1 | Are fabric electrodes usable? | Fabric and medical gel electrodes measured in turn | RMS deviation ≤ 12% | 11.7%, met |
| T2 | Are measurements stable across days? | Same person on 2 days, refitted each time | ICC ≥ 0.75 | 0.81, met |
| T3 | Does EMG improve recognition? | Recognizing normal, E1, E2 and E3 stands: motion only vs motion + EMG | Accuracy gain ≥ 15 percentage points | 75.3% (see below) |

E1, E2 and E3 are reduced anterior effort, simultaneous anterior and posterior effort, and delayed anterior activation. Results are taken from the competition proposal for this work; the number of participants, raw measurements and confidence intervals are not yet included in this repository. The T3 criterion is the difference in accuracy between the two methods. The available record gives only 75.3% and does not state the motion-only accuracy, so whether the criterion was met cannot yet be determined.

## 5 Discussion

**Interpretation performance.** The fused AUC was at least 0.988 for every problem, yet precision was only 0.557 for `QUAD_UNDERUSE` and 0.635 for `COCONTRACTION`. The main weakness is therefore the decision cut-off rather than ranking ability. On closer inspection, all 35 false positives for `QUAD_UNDERUSE` came from samples with injected co-contraction and were triggered by the anterior share rule, while relative effort did not fall below its cut-off. All 23 false positives for `COCONTRACTION` came from samples with reduced quadriceps effort. More posterior effort and less anterior effort both change the ratio between the two sides, so ratio-based features alone should not be used to separate these problems.

**Role of machine learning.** The AI model alone had higher F1 scores, but its training and test data came from the same generator, so this advantage cannot be assumed to hold for real people. The system therefore relies mainly on rules until real labels are available.

**Onset detection.** The linear envelope was adopted because TKEO has not been calibrated on sit-to-stand data from real people, not because the linear method is superior. On synthetic samples, the corrected TKEO and the linear method each perform better on different findings. Previous studies report that TKEO improves onset detection accuracy [5, 10, 11]. Synthetic signals have smooth activation and simple background noise, and do not represent real conditions.

**Hardware tests.** T1 and T2 give initial support for repeated home measurement with fabric electrodes. However, the T1 deviation is close to the 12% limit and T2 has no confidence interval, so both need confirmation with more participants.

**Limitations.**

1. Hardware tests were limited to team members. There are no data from older adults, so the results cannot be generalized to the target population.
2. The interpretation performance in Section 4.2 comes from synthetic data, in which problems are more distinct than in reality, so it may be overestimated.
3. Most cut-offs are estimates that have not been calibrated with measurements or reviewed by a physiotherapist.
4. Inertial timing starts when the thigh begins to rotate, which differs from the clinical stopwatch procedure. The 12-second cut-off is for reference only.
5. The CCI is not yet normalized to the personal baseline and is sensitive to differences in electrode contact between channels.
6. Firmware filter delays are not compensated. Device packets are authenticated but not encrypted, and the firmware that signs them has not yet been tested on real hardware.

**EMG normalization.** We also used the literature and simulation to assess whether a submaximal reference contraction (a seated knee-extension hold) should serve as the amplitude denominator. In simulation, it outperformed the current personal baseline only when the amplitude variation caused by re-wearing the sleeve exceeded the day-to-day variation of the reference contraction itself. For a reference variation of 10%, the crossover was about 12%. Neither value has been measured on this device, so the current method is kept; see [Section 12.6 of the technical report](docs/技術報告.md#126-次大參考收縮評估模擬) (in Chinese).

For the full list and planned remedies, see [Section 13 of the technical report](docs/技術報告.md#13-限制與已知問題) (in Chinese).

## 6 Conclusion and future work

This work presents a home-based sit-to-stand assessment prototype that covers sensing, transmission, analysis and presentation. Personal baselines and explainable fused interpretation add information that completion time alone cannot provide. Team tests and results on synthetic data give initial support for its technical feasibility; clinical validity remains to be established. Future work, in order:

- [ ] After ethics approval, collect human data to calibrate the quality gate, onset threshold and rule cut-offs
- [ ] Have physiotherapists review the exercise advice, and retrain the model on real labels
- [ ] Verify the firmware with packet authentication (v2.2) on real hardware
- [ ] Measure the variability caused by re-wearing the sleeve and that of submaximal reference contractions, then decide whether to adopt reference normalization

## 7 Reproducibility

### 7.1 Installation and execution

Python 3.10 or later is required (Windows, macOS or Linux). The only dependencies are numpy and scipy; HTTPS also needs cryptography.

```bash
git clone https://github.com/Okamiamaya/Leg-Guardian-System.git
cd Leg-Guardian-System/server
pip install -r requirements.txt
python run.py --demo                          # load demo data, then open http://localhost:8000
python tools/fake_device.py                   # in a second terminal: simulated device
python -m unittest discover -s tests -t .     # automated tests
```

On Windows, you can also run `啟動伺服器.bat` to start the server, or `建立示範帳號.bat` to add the demo accounts later. When using the physical device, start the server once to generate the device key before uploading the firmware.

**Table 8.** Demo accounts.

| Role | Username | Password |
|---|---|---|
| Therapist | `demo_pt`, `demo_pt2`, `demo_pt3` | `demo1234` |
| Older adult / family | `wang`, `chen`, `lin` | `123456` |
| Administrator | `admin` (sign in from the therapist entrance) | Generated on first launch; see the server window or `server/data/FIRST_LOGIN.txt` |

> **Note:** The demo passwords are public. Before real use, disable the demo accounts and enable HTTPS with `啟動伺服器_HTTPS.bat` (or `python run.py --https`); see [Section 11 of the technical report](docs/技術報告.md#11-帳號權限與資安) (in Chinese).

### 7.2 Repository structure

```
firmware/      Arduino UNO R4 WiFi firmware, sensor test sketches, desktop DSP tests
server/lg/     Protocol, signal processing, features, interpretation, storage, API and access control
server/app/    Browser application (PWA)
server/tools/  Simulated device, model training, demo data, automated web tests
server/tests/  Unit, API, security and firmware cross-validation tests
docs/          Technical report, including setup and contribution guides
scripts/       GitHub sync tools
```

### 7.3 Supplementary documents

These documents are in Traditional Chinese.

| Document | Contents |
|---|---|
| [Technical report](docs/技術報告.md) | Full design decisions, algorithms, parameter table, validation and limitations |
| [Setup and user guide](docs/技術報告.md#附錄-c安裝與使用) | Wiring, firmware flashing, calibration, operation and FAQ |
| [Contributing on GitHub](docs/技術報告.md#附錄-dgithub-協作) | How to contribute and report issues |
| [Changelog](CHANGELOG.md) | Changes in each version |

## Statements

**Medical use:** This system is a research prototype and not an approved medical device. Results are for reference only and do not replace assessment by a doctor or physiotherapist.

**Research ethics:** Human testing so far has been limited to team members, with no older adults or other external participants. Before using the system in human research, obtain ethics approval and informed consent as required by local law.

**Data and code availability:** The source code and synthetic data generator are included in this repository under the [MIT License](LICENSE). Please report questions and suggestions through [Issues](https://github.com/Okamiamaya/Leg-Guardian-System/issues).

**How to cite:**

```bibtex
@software{tseng_leg_guardian_2026,
  author  = {Tseng, Yi-Hsuan},
  title   = {Leg Guardian: A Home-Based Sit-to-Stand Assessment System Combining Surface Electromyography and Inertial Sensing},
  year    = {2026},
  version = {1.7.1},
  url     = {https://github.com/Okamiamaya/Leg-Guardian-System}
}
```

## References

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
