// 韌體純 C++ 模組的電腦端測試（g++）：濾波器、姿態、起立偵測、封包、簽章
// 由 server/tests/test_firmware_crosscheck.py 呼叫，並與 Python 版逐點比對
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <string>
#include <vector>
#include "../LegGuardianR4/dsp_filters.h"
#include "../LegGuardianR4/attitude.h"
#include "../LegGuardianR4/sts_detector.h"
#include "../LegGuardianR4/emg_channel.h"
#include "../LegGuardianR4/protocol.h"
#include "../LegGuardianR4/secure.h"

static std::vector<std::vector<float>> readCsv(const char* path) {
  std::vector<std::vector<float>> rows;
  FILE* f = fopen(path, "r");
  if (!f) { fprintf(stderr, "cannot open %s\n", path); exit(2); }
  char line[1024];
  while (fgets(line, sizeof line, f)) {
    std::vector<float> r; char* p = line;
    while (*p) { char* e; float v = strtof(p, &e); if (e == p) break; r.push_back(v); p = (*e == ',') ? e + 1 : e; }
    if (!r.empty()) rows.push_back(r);
  }
  fclose(f);
  return rows;
}

static std::vector<uint8_t> unhex(const std::string& s) {
  std::vector<uint8_t> v;
  for (size_t i = 0; i + 1 < s.size(); i += 2) v.push_back((uint8_t)strtol(s.substr(i, 2).c_str(), nullptr, 16));
  return v;
}

static void printHex(FILE* out, const uint8_t* d, size_t n) {
  for (size_t i = 0; i < n; ++i) fprintf(out, "%02x", d[i]);
  fputc('\n', out);
}

int main(int argc, char** argv) {
  if (argc < 3) { fprintf(stderr, "usage: test_dsp <mode> <in.csv> [out]\n"); return 2; }
  std::string mode = argv[1];
  auto in = readCsv(argv[2]);
  FILE* out = argc > 3 ? fopen(argv[3], "wb") : stdout;

  if (mode == "biquad") {           // 欄：x  → 輸出 lp(6Hz) hp(20Hz) notch(60Hz) @1000Hz
    auto lp = dsp::Biquad::lowpass(1000, 6), hp = dsp::Biquad::highpass(1000, 20), nt = dsp::Biquad::notch(1000, 60, 8);
    for (auto& r : in) fprintf(out, "%.6f,%.6f,%.6f\n", lp.process(r[0]), hp.process(r[0]), nt.process(r[0]));
  } else if (mode == "emgchain") {  // 欄：mV → µV（完整韌體訊號鏈）
    EmgChannel ch; EmgChannelConfig c; c.fs = 1000; ch.begin(c);
    ch.beginCalibration();
    for (auto& r : in) fprintf(out, "%.5f\n", ch.process(r[0]));
    ch.endCalibration();
    fprintf(stderr, "rest_rms=%.3f mains_ratio=%.4f mid=%.1f\n", ch.restRmsUv(), ch.mainsRatio(), ch.midlineMv());
  } else if (mode == "tilt") {      // 欄：ax ay az gx gy gz（g, °/s） → up.x up.y up.z
    att::GravityComplementary comp;
    for (auto& r : in) {
      att::Vec3 a(r[0], r[1], r[2]), g(r[3], r[4], r[5]);
      comp.update(a, g * att::DEG2RAD, 0.01f);
      fprintf(out, "%.6f,%.6f,%.6f\n", comp.up.x, comp.up.y, comp.up.z);
    }
  } else if (mode == "sts") {       // 欄：ax..gz → 用 TiltTracker＋Detector 計次
    att::TiltTracker t; t.begin(100, 5); sts::Detector d;
    int i = 0;
    for (auto& r : in) {
      att::Vec3 a(r[0], r[1], r[2]), g(r[3], r[4], r[5]);
      t.update(a, g, 0.01f);
      if (i == 100) t.setReference();   // 第 1 秒當坐姿參考
      auto ev = d.update(t.angleDeg, t.rateDps, (uint32_t)(i * 10));
      if (ev == sts::Event::Stood) fprintf(out, "STOOD %u rise=%.2f\n", d.stands, d.lastRiseMs / 1000.0);
      if (ev == sts::Event::Sat) fprintf(out, "SAT %u\n", d.reps);
      ++i;
    }
    fprintf(out, "TOTAL stands=%u reps=%u\n", d.stands, d.reps);
  } else if (mode == "packet") {    // 產生一個 EMG 封包與一個 STATUS 封包（二進位）
    proto::Writer w;
    w.begin(proto::PT_EMG, 0xC3D0BEEF, 42, 123456789ULL);
    proto::EmgHead h{1000, 3, 2, 1, 0};
    w.putT(h);
    int16_t d[6] = {1, -2, 300, -400, 32767, -32768};
    w.put(d, sizeof d);
    w.finish();
    fwrite(&w.len, 2, 1, out); fwrite(w.buf, 1, w.len, out);
    proto::StatusBody s{}; s.fwMajor = 1; s.fwMinor = 0; s.state = 1; s.rssi = -55; s.batteryMv = 3987;
    s.emgFs = 1000; s.imuFs = 100; s.emgCh = 2; s.imuOk = 1; s.dropped = 7; s.uptimeS = 99; s.emgOverruns = 3; s.reps = 4;
    w.begin(proto::PT_STATUS, 0xC3D0BEEF, 43, 5ULL); w.putT(s); w.finish();
    fwrite(&w.len, 2, 1, out); fwrite(w.buf, 1, w.len, out);
    fprintf(stderr, "sizeof Status=%zu Cal=%zu ImuSample=%zu Header=%zu\n", sizeof(proto::StatusBody),
            sizeof(proto::CalBody), sizeof(proto::ImuSample), sizeof(proto::Header));
  } else if (mode == "hmac") {      // 每行「金鑰hex 訊息hex」→ 印出 HMAC-SHA256
    std::ifstream f(argv[2]); std::string k, m;
    while (f >> k >> m) {
      const auto kb = unhex(k), mb = unhex(m);
      secure::Hmac h; h.setKey(kb.data(), kb.size());
      uint8_t t[32]; h.sign(mb.data(), mb.size(), t);
      printHex(out, t, 32);
    }
  } else if (mode == "auth") {      // 第一行「金鑰hex 裝置編號 開機次數」，之後每行一個電腦送來的封包
    std::ifstream f(argv[2]); std::string k, line; uint32_t dev, boot;
    f >> k >> dev >> boot;
    secure::DeviceLink link;
    if (!link.begin(k.c_str(), dev, boot, 0)) { fprintf(stderr, "bad key\n"); return 1; }
    uint32_t seq = 0;
    while (f >> line) {
      if (line == "status") {       // 簽一個 STATUS 封包
        proto::Writer w; proto::StatusBody s{}; s.reps = 4;
        w.begin(proto::PT_STATUS, dev, seq++, 5ULL); w.putT(s);
        link.seal(w); if (!w.finish()) return 1;
        printHex(out, w.buf, w.len);
      } else if (line == "emg") {   // 實機最大的封包
        proto::Writer w; proto::EmgHead h{1000, 112, 2, 0, 0}; int16_t d[224] = {0};
        w.begin(proto::PT_EMG, dev, seq++, 5ULL); w.putT(h); w.put(d, sizeof d);
        link.seal(w); if (!w.finish()) return 1;
        printHex(out, w.buf, w.len);
      } else if (line == "restart") { link.restart(); fprintf(out, "RESTART\n");
      } else {
        const auto b = unhex(line); char text[secure::CMD_TEXT_MAX + 1];
        if (link.open(b.data(), b.size(), text)) fprintf(out, "OK %s\n", text); else fprintf(out, "NO\n");
      }
    }
  }
  if (out != stdout) fclose(out);
  return 0;
}
