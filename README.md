# 挨打娃娃 · d狗

22cm 虎鲸毛绒玩偶 · d狗的物理输入设备

- 阶段 0 认货：FSR400 单片验读数（工具链、代码、采集脚本已备好，等板子接入）
- 文档：00-需求 / 00D-交接 / 00E-验收与试装顺序 / 02-硬件方案 / 07-阶段0-验证记录
- 参考：references/ESP32-AI-Touch-Doll

## 阶段 0 进度

- arduino-cli 1.6.1 + esp32 core 4.0.0 已装
- A_sensor1_test.ino 编译通过（esp32s3 CDCOnBoot）
- 采集脚本 stage0_capture.ps1 已写
- 待办：板子插电脑（设备管理器出现新 COMx）→ 跑脚本 → 轻按/重按/松手 两轮 → 判读数是否连续变大
