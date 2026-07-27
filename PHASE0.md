# Phase 0 + MVP 验收报告

执行日期：2026-07-27

## 结果

Phase 0 在当前局域网发现并登记了一台美的 V3 空调：

- 设备类型：`0xAC`
- 协议版本：V3
- LAN 端点：`192.168.31.252:6444`
- 内部身份：由 midea-mcp 生成 UUID
- LAN ID、SN 指纹和 MAC 指纹：分别保存在 LAN binding 中
- 路由状态：`ready`

本机未找到旧 Home Assistant 的 `core.config_entries` 或
`.storage/midea_ac_lan/*.json`，也未配置美居账号环境变量。随后使用
`midea-local` 提供的旧 Token API 预置云入口取得 2 组候选，在局域网逐一
认证后确认 1 组有效，并立即以 AES-256-GCM 密文保存。Token、Key 和原始 SN
均未进入报告、日志或 Git。完整的本机私有探测结果保存在被 Git 忽略的
`phase0-report.json` 中。

## 验收矩阵

| 项目 | 结果 | 证据 |
|---|---|---|
| Python 3.12、MCP SDK `>=1.27,<2`、stdio | 通过 | 安装与导入成功 |
| MCP 公开工具恰好 6 个 | 通过 | 接口枚举测试 |
| 内部 UUID 与多 Provider bindings | 通过 | 注册表测试 |
| Cloud ID 与 LAN ID 不做相等假设 | 通过 | 跨 Provider 身份测试 |
| 五种写状态 | 通过 | 编排器状态机测试 |
| `delivery_unknown` 只读回查、不换 Provider 重发 | 通过 | 写一次、读一次回归测试 |
| Token/Key AES-256-GCM 加密落盘 | 通过 | 密文与解密测试 |
| 口令加密备份/恢复 | 通过 | 备份往返测试 |
| 旧 HA V3 凭证导入 | 通过 | 单文件与 config entries 测试 |
| 真实 LAN 设备发现 | 通过 | 发现一台 V3 空调 |
| 真实 LAN 状态读取 | 通过 | V3 认证后状态读回 |
| 真实电源控制 | 通过 | 开机、关机均为 `verified` |
| 真实模式控制 | 通过 | `auto` → `cool` 为 `verified` |
| 真实温度控制 | 通过 | 25°C → 26°C → 25°C 均为 `verified` |
| 验收后恢复初态 | 通过 | 最终关机、25°C |

自动化测试：`35 passed`（包含 Cloud Provider 与路由测试）。Python 字节码
编译、依赖一致性、Wheel 构建及真实 stdio MCP 握手均通过。

## v0.2 Cloud Provider

服务器无法访问家庭局域网时，可通过 `sync-cloud` 登记 Cloud binding。此后
读写路由遵循：

1. 有可用 LAN binding 时始终使用 LAN。
2. 没有可用 LAN binding、但 Cloud binding 和账号环境变量可用时使用 Cloud。
3. 写请求一旦选定 Provider，就不会在同一请求中切换 Provider。
4. Cloud 写入同样使用五种状态；响应不明确时返回 `delivery_unknown`，只通过
   Cloud 读回核验，不重发。

Cloud 温度控制会携带写前读取的电源、模式和完整状态上下文，并在写后检查未请求
字段是否发生变化。当前自动化测试已覆盖 Cloud-only、LAN 优先、云端响应不明和
读回核验；真实云账号写入将在服务器部署后进行。

## 实机过程中发现并修复的问题

第一次温度局部写入暴露出底层新建 AC 对象没有属性缓存：温度本身写入成功，
但未指定的电源字段被协议默认值改成关机。MVP 已修为：

1. 在发送局部写入前，通过同一 LAN 连接读取完整设备状态。
2. 写入仍只发送一次；写后核验允许最多三次只读重试。
3. `before` 与 `observed` 同时返回；未请求的电源、模式或温度发生副作用时，
   不允许返回 `verified`。
4. 任何 `delivery_unknown` 仍只会触发读回，不会切换 Cloud 或再次 LAN 写入。

该问题修复后重新执行开机、制冷模式和温度控制，所有步骤均为 `verified`。

## 在其他环境导入凭证

从旧 HA 主机复制以下任一来源到本机：

```text
<HA config>/.storage/midea_ac_lan/<device_id>.json
<HA config>/.storage/core.config_entries
```

然后执行：

```powershell
.\.venv\Scripts\midea-mcp.exe import-ha C:\path\to\credential-source
.\.venv\Scripts\midea-mcp.exe phase0 --output .\phase0-report.json
```

如果没有旧 HA 凭证，可临时设置 `MIDEA_ACCOUNT`、`MIDEA_PASSWORD` 和
`MIDEA_CLOUD_NAME=美的美居` 后运行 `sync-cloud`，尝试从正在退役的旧
Token API 获取候选凭证。此操作只同步库存和 LAN 凭证，不启用 Cloud 写入。
