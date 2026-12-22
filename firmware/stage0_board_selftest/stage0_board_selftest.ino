/*
 * 阶段 0（免焊接）裸板自检固件 — ESP32-S3 SuperMini
 * 用途：在电烙铁到货前，只插 USB 线验证：
 *   1. USB CDC 串口枚举与数据线正常（115200 baud）
 *   2. 芯片型号 / Flash / PSRAM / 规划引脚映射（风险 A9）
 *   3. 5 路 ADC × 200Hz × 4 次中位数过采样定时抖动与空载底噪（风险 R8 / A3）
 *   4. I2C 总线扫描（GPIO8=SDA, GPIO9=SCL，后续接上 MPU6050 自动检出 0x68/0x69）
 *   5. 按协议 v2 输出 heartbeat JSONL，可直接喂给 bridge 联调
 *
 * 编译参数（与 07-阶段0-验证记录一致）：
 *   arduino-cli compile --fqbn esp32:esp32:esp32s3:CDCOnBoot=cdc firmware/stage0_board_selftest
 */

#include <Arduino.h>
#include <Wire.h>
#include <math.h>

static const char* DEVICE_ID = "doll-whale-01";
static const uint8_t FSR_PINS[5] = {1, 2, 4, 5, 6};  // head_top, cheek_l, cheek_r, back, belly
static const char* FSR_NAMES[5] = {"head_top", "cheek_l", "cheek_r", "back", "belly"};
static const int PIN_I2C_SDA = 8;
static const int PIN_I2C_SCL = 9;

static char g_boot_id[17] = {0};
static uint32_t g_seq = 0;

static uint16_t readMedian4(uint8_t pin) {
  uint16_t v[4];
  for (int i = 0; i < 4; ++i) {
    v[i] = (uint16_t)analogRead(pin);
  }
  // 4 元素插入排序，取中间两数均值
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

static void scanI2C() {
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  Wire.setClock(400000);
  int found = 0;
  Serial.print("# I2C scan (SDA=GPIO");
  Serial.print(PIN_I2C_SDA);
  Serial.print(", SCL=GPIO");
  Serial.print(PIN_I2C_SCL);
  Serial.print("): ");
  for (uint8_t addr = 1; addr < 127; ++addr) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      Serial.print("0x");
      if (addr < 16) Serial.print('0');
      Serial.print(addr, HEX);
      Serial.print(' ');
      ++found;
    }
  }
  if (found == 0) {
    Serial.println("none (expected before MPU6050 is soldered)");
  } else {
    Serial.println();
  }
}

static void run200HzBenchmark() {
  // 连续跑 1 秒（200 帧），验证 R8（定时是否掉帧）与 A3（空载悬空/接地底噪）
  const int FRAMES = 200;
  const uint32_t PERIOD_US = 5000;  // 200 Hz
  uint32_t sum[5] = {0};
  uint64_t sumSq[5] = {0};
  uint32_t maxFrameUs = 0;
  uint32_t overrunCount = 0;

  uint32_t nextTick = micros();
  for (int f = 0; f < FRAMES; ++f) {
    uint32_t t0 = micros();
    for (int ch = 0; ch < 5; ++ch) {
      uint16_t s = readMedian4(FSR_PINS[ch]);
      sum[ch] += s;
      sumSq[ch] += (uint64_t)s * (uint64_t)s;
    }
    uint32_t elapsed = micros() - t0;
    if (elapsed > maxFrameUs) maxFrameUs = elapsed;

    nextTick += PERIOD_US;
    int32_t remain = (int32_t)(nextTick - micros());
    if (remain > 0) {
      delayMicroseconds((uint32_t)remain);
    } else {
      ++overrunCount;
      nextTick = micros();
    }
  }

  Serial.print("# 200Hz 5chx4-median benchmark: max_frame_us=");
  Serial.print(maxFrameUs);
  Serial.print(" (budget=5000us), overruns=");
  Serial.println(overrunCount);
  for (int ch = 0; ch < 5; ++ch) {
    double mean = (double)sum[ch] / FRAMES;
    double var = ((double)sumSq[ch] / FRAMES) - (mean * mean);
    if (var < 0.0) var = 0.0;
    Serial.print("#   ");
    Serial.print(FSR_NAMES[ch]);
    Serial.print(" (GPIO");
    Serial.print(FSR_PINS[ch]);
    Serial.print("): mean=");
    Serial.print(mean, 1);
    Serial.print(" std=");
    Serial.println(sqrt(var), 1);
  }
}

void setup() {
  Serial.begin(115200);
  uint32_t start = millis();
  while (!Serial && (millis() - start < 4000)) {
    delay(10);
  }

  analogReadResolution(12);
  uint64_t mac = ESP.getEfuseMac();
  uint32_t rnd = esp_random();
  snprintf(g_boot_id, sizeof(g_boot_id), "%08lx%08lx",
           (unsigned long)(mac & 0xFFFFFFFFUL), (unsigned long)rnd);

  Serial.println("# === dgou-whale-doll Stage 0 Bare-Board Self-Test ===");
  Serial.print("# Chip: ");
  Serial.print(ESP.getChipModel());
  Serial.print(" Rev ");
  Serial.print(ESP.getChipRevision());
  Serial.print(", CPU=");
  Serial.print(ESP.getCpuFreqMHz());
  Serial.print("MHz, Flash=");
  Serial.print(ESP.getFlashChipSize() / (1024 * 1024));
  Serial.print("MB, PSRAM=");
  Serial.print(ESP.getPsramSize() / (1024 * 1024));
  Serial.println("MB");
  Serial.print("# boot_id=");
  Serial.println(g_boot_id);

  scanI2C();
  run200HzBenchmark();
  Serial.println("# Entering v2 heartbeat mode (1 frame / 2s).");
}

void loop() {
  uint16_t baseline[5];
  for (int ch = 0; ch < 5; ++ch) {
    baseline[ch] = readMedian4(FSR_PINS[ch]);
  }
  ++g_seq;
  Serial.print("{\"v\":2,\"device\":\"");
  Serial.print(DEVICE_ID);
  Serial.print("\",\"boot_id\":\"");
  Serial.print(g_boot_id);
  Serial.print("\",\"seq\":");
  Serial.print(g_seq);
  Serial.print(",\"phase\":\"heartbeat\",\"t_ms\":");
  Serial.print(millis());
  Serial.print(",\"event\":\"heartbeat\",\"parts\":[],\"force\":null,\"duration_ms\":0,\"combo\":[],\"imu\":null,\"confidence\":1.0,\"baseline\":[");
  for (int ch = 0; ch < 5; ++ch) {
    if (ch > 0) Serial.print(',');
    Serial.print(baseline[ch]);
  }
  Serial.println("]}");

  delay(2000);
}
