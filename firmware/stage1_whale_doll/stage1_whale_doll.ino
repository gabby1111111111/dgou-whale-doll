/*
 * 阶段 1/3 外置试装固件骨架 — ESP32-S3 SuperMini
 * 对应文档：00D-给Agent的项目交接.md / 02-硬件方案-22cm.md / 04-软件架构-事件接口.md / docs/PROTOCOL-v2.md
 *
 * 引脚映射（与 00D 第 4 节一致）：
 *   - cheek_l  : GPIO2  (三点必接)
 *   - cheek_r  : GPIO4  (三点必接)
 *   - back     : GPIO5  (三点必接)
 *   - head_top : GPIO1  (五点扩展)
 *   - belly    : GPIO6  (五点扩展)
 *   - MPU6050  : SDA=GPIO8, SCL=GPIO9（预留 I2C 读取）
 *
 * 串口命令（115200 baud，换行结尾）：
 *   MODE EVENT  -> 输出协议 v2 JSONL（默认）
 *   MODE RAW    -> 输出 200Hz 原始 CSV（t_ms,ch0,ch1,... 用于采波形与标定）
 *   RECAL       -> 重新执行 3 秒空载基线标定
 *   STATUS      -> 打印当前基线与模式
 */

#include <Arduino.h>

// 阶段 1 三点外置设 0；阶段 3 五点外置改为 1
#define ENABLE_FIVE_POINTS 0

static const char* DEVICE_ID = "doll-whale-01";
static const uint32_t SAMPLE_PERIOD_US = 5000;  // 200 Hz
static const uint32_t CAL_DURATION_MS = 3000;   // 上电空载标定 3s
static const uint32_t QUIET_RECAL_MS = 1800000; // 静置 30 分钟自动微调基线（R1）
static const uint32_t COOLDOWN_MS = 300;
static const uint32_t SQUEEZE_MS = 600;
static const uint32_t HOLD_MS = 2000;
static const uint32_t PINCH_START_DELTA_MS = 200;
static const uint32_t PINCH_OVERLAP_MS = 100;

// 相对基线的默认增量阈值（12-bit ADC: 0-4095，需实物标定后按点位微调）
static const int DELTA_LIGHT = 180;
static const int DELTA_MID = 650;
static const int DELTA_HARD = 1600;

struct Channel {
  const char* name;
  uint8_t pin;
  bool enabled;
  uint16_t baseline;
  bool active;
  uint32_t pressStartMs;
  uint32_t lastReleaseMs;
  int peakDelta;
  bool squeezeEmitted;
  bool holdEmitted;
};

static Channel g_channels[5] = {
    {"head_top", 1, ENABLE_FIVE_POINTS == 1, 0, false, 0, 0, 0, false, false},
    {"cheek_l",  2, true,                    0, false, 0, 0, 0, false, false},
    {"cheek_r",  4, true,                    0, false, 0, 0, 0, false, false},
    {"back",     5, true,                    0, false, 0, 0, 0, false, false},
    {"belly",    6, ENABLE_FIVE_POINTS == 1, 0, false, 0, 0, 0, false, false},
};

static const int IDX_CHEEK_L = 1;
static const int IDX_CHEEK_R = 2;

static char g_boot_id[17] = {0};
static uint32_t g_seq = 0;
static uint32_t g_action_counter = 0;
static bool g_raw_mode = false;
static uint32_t g_last_activity_ms = 0;

// 双颊捏脸状态机（满足 R1 排除判据：双颊 >= mid、起始差 <= 200ms、重叠 >= 100ms、比值 >= 0.35）
static bool g_pinch_active = false;
static uint32_t g_pinch_start_ms = 0;
static char g_pinch_action_id[16] = {0};

static uint16_t readMedian4(uint8_t pin) {
  uint16_t v[4];
  for (int i = 0; i < 4; ++i) {
    v[i] = (uint16_t)analogRead(pin);
  }
  for (int i = 1; i < 4; ++i) {
    uint16_t key = v[i];
    int j = i - 1;
    while (j >= 0 && v[j] > key) {
      v[j + 1] = v[j];
      --j;
    }
    v[j + 1] = key;
  }
  return (uint16_t)((v[1] + v[2]) / 2);
}

static const char* classifyForce(int delta) {
  if (delta >= DELTA_HARD) return "hard";
  if (delta >= DELTA_MID) return "mid";
  return "light";
}

static void nextActionId(char* buf, size_t len) {
  ++g_action_counter;
  snprintf(buf, len, "a%lu", (unsigned long)g_action_counter);
}

static void emitEvent(const char* event,
                      const char* phase,
                      const char* actionId,
                      const char* part1,
                      const char* part2,
                      const char* force,
                      uint32_t durationMs,
                      const char* combo,
                      float confidence) {
  ++g_seq;
  Serial.print("{\"v\":2,\"device\":\"");
  Serial.print(DEVICE_ID);
  Serial.print("\",\"boot_id\":\"");
  Serial.print(g_boot_id);
  Serial.print("\",\"seq\":");
  Serial.print(g_seq);
  if (actionId && actionId[0] != '\0') {
    Serial.print(",\"action_id\":\"");
    Serial.print(actionId);
    Serial.print("\"");
  }
  Serial.print(",\"phase\":\"");
  Serial.print(phase);
  Serial.print("\",\"t_ms\":");
  Serial.print(millis());
  Serial.print(",\"event\":\"");
  Serial.print(event);
  Serial.print("\",\"parts\":[");
  if (part1 && part1[0] != '\0') {
    Serial.print("\"");
    Serial.print(part1);
    Serial.print("\"");
    if (part2 && part2[0] != '\0') {
      Serial.print(",\"");
      Serial.print(part2);
      Serial.print("\"");
    }
  }
  Serial.print("],\"force\":");
  if (force && force[0] != '\0') {
    Serial.print("\"");
    Serial.print(force);
    Serial.print("\"");
  } else {
    Serial.print("null");
  }
  Serial.print(",\"duration_ms\":");
  Serial.print(durationMs);
  Serial.print(",\"combo\":[");
  if (combo && combo[0] != '\0') {
    Serial.print("\"");
    Serial.print(combo);
    Serial.print("\"");
  }
  Serial.print("],\"imu\":null,\"confidence\":");
  Serial.print(confidence, 2);
  Serial.println("}");
}

static void calibrateBaselines() {
  uint32_t sum[5] = {0};
  uint32_t count = 0;
  uint32_t t0 = millis();
  while (millis() - t0 < CAL_DURATION_MS) {
    for (int i = 0; i < 5; ++i) {
      if (g_channels[i].enabled) {
        sum[i] += readMedian4(g_channels[i].pin);
      }
    }
    ++count;
    delay(5);
  }
  if (count == 0) count = 1;
  for (int i = 0; i < 5; ++i) {
    if (g_channels[i].enabled) {
      g_channels[i].baseline = (uint16_t)(sum[i] / count);
    }
  }
  g_last_activity_ms = millis();
  Serial.print("# Calibrated baselines:");
  for (int i = 0; i < 5; ++i) {
    if (g_channels[i].enabled) {
      Serial.print(' ');
      Serial.print(g_channels[i].name);
      Serial.print('=');
      Serial.print(g_channels[i].baseline);
    }
  }
  Serial.println();
}

static void handleSerialCommand() {
  if (!Serial.available()) return;
  String cmd = Serial.readStringUntil('\n');
  cmd.trim();
  if (cmd == "MODE RAW") {
    g_raw_mode = true;
    Serial.println("# Switched to RAW CSV mode");
  } else if (cmd == "MODE EVENT") {
    g_raw_mode = false;
    Serial.println("# Switched to EVENT v2 JSONL mode");
  } else if (cmd == "RECAL") {
    calibrateBaselines();
  } else if (cmd == "STATUS") {
    Serial.print("# mode=");
    Serial.print(g_raw_mode ? "RAW" : "EVENT");
    Serial.print(" boot_id=");
    Serial.print(g_boot_id);
    Serial.print(" seq=");
    Serial.println(g_seq);
  }
}

void setup() {
  Serial.begin(115200);
  uint32_t start = millis();
  while (!Serial && (millis() - start < 4000)) {
    delay(10);
  }
  analogReadResolution(12);
  snprintf(g_boot_id, sizeof(g_boot_id), "%08lx%08lx",
           (unsigned long)(ESP.getEfuseMac() & 0xFFFFFFFFUL),
           (unsigned long)esp_random());

  calibrateBaselines();
  emitEvent("heartbeat", "heartbeat", "", "", "", "", 0, "", 1.0f);
}

void loop() {
  static uint32_t nextTick = micros();
  handleSerialCommand();

  uint32_t nowMs = millis();
  int deltas[5] = {0};
  bool anyActive = false;

  for (int i = 0; i < 5; ++i) {
    if (!g_channels[i].enabled) continue;
    uint16_t raw = readMedian4(g_channels[i].pin);
    int d = (int)raw - (int)g_channels[i].baseline;
    if (d < 0) d = 0;
    deltas[i] = d;
    if (d >= DELTA_LIGHT) anyActive = true;
  }

  if (g_raw_mode) {
    Serial.print(nowMs);
    for (int i = 0; i < 5; ++i) {
      if (g_channels[i].enabled) {
        Serial.print(',');
        Serial.print(deltas[i]);
      }
    }
    Serial.println();
  } else {
    if (anyActive) {
      g_last_activity_ms = nowMs;
    } else if (nowMs - g_last_activity_ms >= QUIET_RECAL_MS) {
      // 静置 30 分钟无触发时缓慢刷新基线，抵抗棉絮蠕变（R1）
      calibrateBaselines();
    }

    // 1. 单通道状态机
    for (int i = 0; i < 5; ++i) {
      Channel& ch = g_channels[i];
      if (!ch.enabled) continue;
      int d = deltas[i];

      if (!ch.active) {
        if (d >= DELTA_LIGHT && (nowMs - ch.lastReleaseMs >= COOLDOWN_MS)) {
          ch.active = true;
          ch.pressStartMs = nowMs;
          ch.peakDelta = d;
          ch.squeezeEmitted = false;
          ch.holdEmitted = false;
        }
      } else {
        if (d > ch.peakDelta) ch.peakDelta = d;
        uint32_t dur = nowMs - ch.pressStartMs;

        if (d < DELTA_LIGHT / 2) {
          // 松手：若不是被双颊捏脸接管，且持续时间短则判 tap / slap
          if (!g_pinch_active && !ch.squeezeEmitted && !ch.holdEmitted && dur >= 25) {
            char aid[16];
            nextActionId(aid, sizeof(aid));
            const char* evt = (ch.peakDelta >= DELTA_MID) ? "slap" : "tap";
            emitEvent(evt, "final", aid, ch.name, "", classifyForce(ch.peakDelta),
                      dur, "", 0.85f);
          }
          ch.active = false;
          ch.lastReleaseMs = nowMs;
        } else if (!g_pinch_active) {
          if (!ch.holdEmitted && dur >= HOLD_MS) {
            char aid[16];
            nextActionId(aid, sizeof(aid));
            emitEvent("hold", "final", aid, ch.name, "", classifyForce(ch.peakDelta),
                      dur, "", 0.88f);
            ch.holdEmitted = true;
          } else if (!ch.squeezeEmitted && dur >= SQUEEZE_MS && ch.peakDelta >= DELTA_MID) {
            char aid[16];
            nextActionId(aid, sizeof(aid));
            emitEvent("squeeze", "final", aid, ch.name, "", classifyForce(ch.peakDelta),
                      dur, "", 0.86f);
            ch.squeezeEmitted = true;
          }
        }
      }
    }

    // 2. 双颊捏脸组合判定（R1 排除判据：双侧 >= mid、起始差 <= 200ms、重叠 >= 100ms、比值 >= 0.35）
    Channel& cl = g_channels[IDX_CHEEK_L];
    Channel& cr = g_channels[IDX_CHEEK_R];
    if (cl.active && cr.active) {
      int dl = deltas[IDX_CHEEK_L];
      int dr = deltas[IDX_CHEEK_R];
      int hi = (dl > dr) ? dl : dr;
      int lo = (dl < dr) ? dl : dr;
      float ratio = (hi > 0) ? ((float)lo / (float)hi) : 0.0f;
      uint32_t startDiff = (cl.pressStartMs > cr.pressStartMs)
                               ? (cl.pressStartMs - cr.pressStartMs)
                               : (cr.pressStartMs - cl.pressStartMs);
      uint32_t overlapStart = (cl.pressStartMs > cr.pressStartMs) ? cl.pressStartMs : cr.pressStartMs;
      uint32_t overlapMs = (nowMs >= overlapStart) ? (nowMs - overlapStart) : 0;

      if (!g_pinch_active && dl >= DELTA_MID && dr >= DELTA_MID &&
          startDiff <= PINCH_START_DELTA_MS && overlapMs >= PINCH_OVERLAP_MS &&
          ratio >= 0.35f) {
        g_pinch_active = true;
        g_pinch_start_ms = overlapStart;
        nextActionId(g_pinch_action_id, sizeof(g_pinch_action_id));
        emitEvent("squeeze", "onset", g_pinch_action_id, "cheek_l", "cheek_r",
                  classifyForce(hi), overlapMs, "pinch_face", 0.90f);
      }
    } else if (g_pinch_active) {
      uint32_t totalDur = nowMs - g_pinch_start_ms;
      int peak = (cl.peakDelta > cr.peakDelta) ? cl.peakDelta : cr.peakDelta;
      emitEvent("squeeze", "final", g_pinch_action_id, "cheek_l", "cheek_r",
                classifyForce(peak), totalDur, "pinch_face", 0.93f);
      g_pinch_active = false;
      cl.squeezeEmitted = true;
      cr.squeezeEmitted = true;
    }
  }

  nextTick += SAMPLE_PERIOD_US;
  int32_t remain = (int32_t)(nextTick - micros());
  if (remain > 0) {
    delayMicroseconds((uint32_t)remain);
  } else {
    nextTick = micros();
  }
}
