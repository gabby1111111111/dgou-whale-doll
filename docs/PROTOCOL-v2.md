# 协议 v2 统一说明（USB 串口优先）

> 对齐 `00D-给Agent的项目交接.md`（协议 v2 / USB 串口 JSONL）与 `04-软件架构-事件接口.md`（事件定义、排除判据与通过线）。
> 第一版明确采用 **USB 供电（有线）**，因此将 **USB 串口逐行 UTF-8 JSON（v2）** 作为主传输链路；`bridge` 同时保留 v1 字段兼容，方便回放旧模拟数据。

## 1. 传输约定

- **物理层**：ESP32-S3 SuperMini 原生 USB CDC 串口（`115200` baud，UTF-8，`\n` 分隔，每行一条完整 JSON）。
- **本机落盘**：`bridge/bridge.py` 读取串口或标准输入，完成校验、去重、断线过期抑制和限流后，追加写入 `events.jsonl`（每条附加 `recv_ts`、`host_trigger`、`stale` 等宿主消费元数据）。

## 2. 协议 v2 帧格式（玩偶 -> Bridge）

```json
{
  "v": 2,
  "device": "doll-whale-01",
  "boot_id": "7f3c21a9d38f4b82",
  "seq": 42,
  "action_id": "a17",
  "phase": "final",
  "t_ms": 16350,
  "event": "squeeze",
  "parts": ["cheek_l", "cheek_r"],
  "force": "mid",
  "duration_ms": 870,
  "combo": ["pinch_face"],
  "imu": null,
  "confidence": 0.92
}
```

### 字段说明

| 字段 | 必填 | 类型 | 说明 |
|---|---|---|---|
| `v` | 是 | int | 协议版本，`2`（兼容 `1`） |
| `device` | 是 | string | 设备标识，如 `doll-whale-01` |
| `boot_id` | v2 必填 | string | 每次上电生成的随机/递增标识，用于区分重启后的 `seq` |
| `seq` | 是 | int | 本次上电内单调递增序号（≥ 0） |
| `action_id` | 选填 | string | 同一动作的 `onset` 与 `final` 共享同一 `action_id` |
| `phase` | 选填 | enum | `onset` / `final` / `heartbeat`（默认 `final`） |
| `t_ms` | v2 必填 | int | 设备端 `millis()` 毫秒时间戳（v1 对应 `ts`） |
| `event` | 是 | enum | `tap` / `slap` / `squeeze` / `rub` / `shake` / `flip` / `drop` / `hold` / `heartbeat` |
| `parts` | 是 | string[] | 元素取自 `head_top` / `cheek_l` / `cheek_r` / `back` / `belly`（允许自动归一化 `left_cheek`/`right_cheek`） |
| `force` | 选填 | enum/null | `light` / `mid` / `hard` / `null`（纯 IMU 或 heartbeat 可为 `null`） |
| `duration_ms` | 选填 | int | 持续毫秒数（≥ 0） |
| `combo` | 选填 | string[] | `pinch_face` / `hug` / `repeated_slap` / `shake_hit` |
| `imu` | 选填 | object/null | IMU 摘要（如 `g_peak` / `shake_hz` / `orientation`） |
| `confidence` | 选填 | float | `0.0 ~ 1.0`（默认 `1.0`）；`< 0.5` 时只落盘不触发宿主 |

## 3. 去重、重连与限流规则（Bridge 侧强制执行）

1. **传输去重**：以 `(device, boot_id, seq)` 为键；重复帧直接丢弃并计入 `dropped_duplicate_seq`。设备重启更换 `boot_id` 后，允许从 `seq=0` 重新计数。
2. **动作触发去重**：当存在 `action_id` 时，以 `(device, boot_id, action_id)` 为键；若 `onset` 已触发宿主（`host_trigger=true`），后续同 `action_id` 的 `final` 仍落盘补全完整时长与力度，但 `host_trigger=false`，确保一次捏脸只让宿主回应一次。
3. **三连拍保留**：连续拍打使用不同 `seq` 和不同 `action_id`，三次都会独立落盘；在 `≤ 5 条/秒` 限流内全部保留。
4. **断线重连不补响旧动作**：若某帧标记了 `replayed: true` 或其设备时间戳较同 `boot_id` 最近时间回退超过阈值（或超过重连过期窗口 `stale_after_ms`，默认 `5000 ms`），Bridge 仍写入历史日志，但标记 `stale: true` 且 `host_trigger: false`。
5. **事件风暴保护**：单设备默认 `≤ 5 条/秒`（滑动 1 秒窗口），超出部分标记 `rate_limited: true` 且 `host_trigger: false`（不刷爆宿主会话）。

## 4. 零焊接阶段快速验证

在电烙铁到货前，可直接运行：

```bash
# 1. 跑通全部协议、去重、脏数据与限流单元测试
python -m unittest discover -s tests -v

# 2. 用 mock 注入器生成全场景事件并经由 bridge 落盘
python -m bridge.mock_injector | python -m bridge --stdin --out stage0_logs/mock_events.jsonl
```
