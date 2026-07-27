# 腾讯云部署验收报告

验收时间：2026-07-27（Asia/Shanghai）

## 部署结果

- 服务器：腾讯云轻量应用服务器，Ubuntu 24.04 LTS
- 项目目录：`/opt/midea-mcp`
- Python：3.12
- midea-mcp：0.2.0
- 传输：stdio
- Cyberboss 服务：`cyberboss.service`，active / enabled
- MCP 配置：`/opt/cyberboss/cyberboss/.mcp.json`
- MCP 配置备份：
  `/opt/cyberboss/cyberboss/.mcp.json.bak.midea-20260727T134032Z`
- 云端环境文件：`/etc/midea-mcp.env`，root:root、0600
- 数据目录：`/opt/midea-mcp/data`，root:root、0700

云端同步发现一台立柜式空调（KFR-51L/K1-1A）。服务器只登记 Cloud
binding，未获取或保存 LAN Token/Key。

## MCP 工具面

stdio 初始化和 `tools/list` 已通过，严格暴露 6 个工具：

1. `list_devices`
2. `get_device`
3. `refresh_device`
4. `set_device_state`
5. `discover_lan_devices`
6. `diagnose_device`

## 云端写入实测

所有操作均由 Cloud Provider 执行，并经过写后读取验证：

| 操作 | 写状态 | 验证 |
|---|---|---|
| 开机 | `verified` | `matched` |
| 切换制冷模式 | `verified` | `matched` |
| 设置 26°C | `verified` | `matched` |
| 恢复 25°C | `verified` | `matched` |
| 恢复关机 | `verified` | `matched` |

最终状态：设备在线、关机、模式为 off、目标温度 25°C，已恢复到验收前状态。
服务器上的完整验收记录位于：
`/opt/midea-mcp/data/cloud-write-acceptance.json`。

## 安全语义

- 有可用 LAN binding 时优先 LAN；没有可用 LAN 时才选择 Cloud。
- Provider 一旦选定，单次写操作不会切换 Provider 重发。
- 写结果保持五态：
  `rejected / not_delivered / delivery_unknown / accepted / verified`。
- `delivery_unknown` 只进行同 Provider 状态读取，不自动换 Provider 重发。
- 云端控制响应后必须通过状态回读匹配，才升级为 `verified`。
- 凭据未写入 `.mcp.json`，由 systemd 环境文件注入。

## 验证记录

- 本地自动化测试：35 项通过。
- 服务器 stdio MCP 握手：通过。
- 云端设备同步：通过。
- 云端只读诊断：通过。
- 云端开关、模式、温度写入：全部通过。
- Cyberboss 重启及运行状态：通过。
- 部署临时文件：已从服务器清除。
