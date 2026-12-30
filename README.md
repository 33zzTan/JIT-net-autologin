# 金科校园网自动登录（Windows）

![platform](https://img.shields.io/badge/platform-Windows%2010%2F11-0078D6)
![python](https://img.shields.io/badge/python-3.10%2B-3776AB)
![license](https://img.shields.io/badge/license-MIT-green)

开机自动连上校园网并完成 Portal 认证；**登录之后继续盯着，掉线自动重连**。
现在还有托盘主界面、校园网故障诊断 Agent、开机自启开关，以及双击即用的 Windows 安装包（不用装 Python）。

> **适用范围**：本版本仅用于**金陵科技学院（金科）**校园网连接（`JIT-Stu` / `10.50.0.10`），
> 暂不支持其他学校使用，后续会做相关适配更新。

WiFi 名和门户地址已按金科写死，**你唯一要填的是学号、密码和运营商**。
不用装任何浏览器驱动，不碰你日常在用的浏览器，密码默认加密保存。

---

## 它解决什么问题

校园网一般有两种"掉线"：

1. **开机后没登录** —— 需要手动开浏览器点一次认证；
2. **登录后过一段时间又掉了** —— 网关空闲超时、会话到期、DHCP 换 IP、睡眠唤醒、WiFi 抖动，
   而大多数自动登录脚本只在开机跑一次，之后就不管了。

这个工具两件事都管：

| 手段 | 解决什么 | 代价 |
| --- | --- | --- |
| 开机登录一次（45 秒后） | 开机就要能上网 | 一个浏览器窗口 |
| 心跳保活（每 20 秒一次探针） | 网关"空闲超时"把你踢掉 | 几乎为零 |
| 看门狗 + 两级重登 | 会话到期、换 IP、唤醒、WiFi 抖动 | 一个常驻进程（约 30 MB） |

---

## 特性

- **只用程序自己的浏览器窗口**：独立的 `browser-profile/`，绝不启动、也绝不复用你日常在用的浏览器
- **不需要浏览器驱动**：直接用 DevTools 协议（CDP）填表提交，不用联网下载 msedgedriver
- **自动重连**：先试纯 HTTP；不行就弹出自己的浏览器窗口填表登录（金科门户实际走这条）
- **防误判**：多探针 + 连续失败阈值 + 门户二次确认，三道闸门都过了才重登
- **防锁号**：每小时最多重登 12 次、失败指数退避、密码错误立即停手 6 小时
- **防互踢**：连续出现"刚登录就掉"会退避 30 分钟，不参与和手机的拉锯
- **校园网医生（诊断 Agent）**：从主界面或右键菜单点「我上不了网…」会按证据判断原因（认证过期、被手机挤下线、密码/运营商错、门户维护、探针被拦……），只做白名单动作，改网络前先问你，修完用探针复验，并记本地病历 / 导出脱敏诊断包
- **可选 LLM 决策层**：配好模型后，模型根据结构化证据在 `wifi_reconnect / relogin / recheck / wait / open_settings / stop` 中选下一步；只能提议，必须通过白名单校验和用户确认，失败自动退回规则。默认关闭
- **病历记忆 + 离线评测**：从旧病历里找相似病例；24 个故障场景可对照跑规则和 LLM 决策
- **密码加密保存**：Windows DPAPI，密文只有本机本用户能解开
- **托盘图标 + 主界面**：左键打开主界面（状态、立即检测、暂停/恢复、账号设置、校园网医生、日志/配置/目录、退出），右键只保留几个常用项
- **开机自启开关**：主界面里直接勾选 / 取消，点击立即响应（系统操作在后台执行），不用重新安装，也不用碰计划任务；旧版 1.0.0 的计划任务会自动停用
- **Windows 安装包**：内置 Python 运行时和全部依赖，双击安装、自动创建快捷方式、带卸载；可选登录后自动托盘保活
- **匿名自检数据**：一条 `--collect-data` 参数就能跑完 24 个离线场景并写出可分享 JSON，方便同学用 AI 帮忙做兼容性测试
- **纯标准库**：除可选的 Selenium 兜底外没有任何第三方依赖（托盘用 ctypes 手写）

---

## 快速开始

### 方式 A：下载安装包（推荐，不用装 Python）

适合自己直接用，或者发给同学。

1. 打开 [Releases](https://github.com/33zzTan/JIT-net-autologin/releases/latest)，下载 `JITNetAutoLogin-Setup.exe`。
2. 双击安装。默认装到当前用户目录（`%LOCALAPPDATA%\Programs\JITNetAutoLogin`），不需要管理员权限；安装时可以勾选桌面快捷方式和“登录 Windows 后自动在托盘保活”。
3. 首次启动会弹出账号设置窗口，填好学号、密码和运营商，保存后进入托盘保活并打开主界面。
4. 主界面底部「自动设置」里有一个开关：**开机自动启动**；安装时勾选的“登录后自动在托盘保活”也可以用这里的开关随时改。
5. 卸载：Windows 设置 → 应用 → 金科校园网自动登录 → 卸载，或开始菜单里的卸载项。卸载会清掉本机的 `config.json`、`logs/`、`browser-profile/` 和缓存。

安装包已经内置 Python 3.10 运行时和全部依赖（tkinter、托盘、医生、评测），**电脑上不需要装 Python**。

> 安装程序还没有商业代码签名，Windows 可能弹出“已保护你的电脑 / 未知发布者”。请先核对 Release 页面里的 SHA256，再点“更多信息 → 仍要运行”。不要为了安装关闭 Defender 或 SmartScreen。

安装后对应的程序是 `JITNetAutoLogin.exe`，命令行的参数和源码版 `python -m jitauth` 一致：

```cmd
JITNetAutoLogin.exe                               双击 / 不带参数：打开主界面并托盘保活
JITNetAutoLogin.exe --setup                      打开账号设置
JITNetAutoLogin.exe --doctor                     打开校园网医生
JITNetAutoLogin.exe --watch --silent             后台保活、不开主界面（开机快捷方式用这个）
JITNetAutoLogin.exe --collect-data 输出.json      离线自检并生成可分享的匿名 JSON
```

### 方式 B：源码运行（需要 Python 3.10+）

#### 1. 准备

- Windows 10 / 11
- Python 3.10 或更高（安装时勾选 **Add Python to PATH**）
- 先手动连一次校园网 WiFi，让系统记住密码（之后程序用系统已保存的配置连接）

#### 2. 下载并运行

```cmd
git clone https://github.com/33zzTan/JIT-net-autologin.git
cd JIT-net-autologin
run.bat
```

**双击根目录的 `run.bat` 就行**：

- 第一次：自动弹出账号设置窗口，填好并点保存；保存成功后**直接进入后台托盘保活并弹出主界面**（右下角也会出现托盘图标），不用再点第二个文件。
- 以后：双击直接启动/确认托盘保活，并**自动弹出主界面**；已经在跑就不会重复启动，而是把已有主界面拿到前面。
- 托盘图标出现后：**左键**打开主界面，**右键**弹出几个快捷选项。
- 后台保活不弹黑框；根目录只保留 `run.bat` 这一个双击入口；`tools\run_silent.bat` 只是计划任务内部用。

设置窗口只需要填三样：

```
┌─ 校园网自动登录 · 账号设置 ────────────────┐
│  学号 / 账号   [ 20260001____ ]            │
│  密码          [ ••••••••••   ] [显示]     │
│  运营商        [ 请选择          ▾ ]       │
│  选错套餐会上不了网                        │
│  密码保存方式  (•) 加密保存  ( ) 明文保存   │
│  [ 测试登录 ]        [ 取消 ] [ 保存 ]     │
└────────────────────────────────────────────┘
```

- **运营商必须自己选**：中国电信 / 中国移动 / 中国联通 / 校园网 —— 选错等于给别人交网费
- 想先验证账号对不对，点「测试登录」；如果当前已经在线，它会提示"无需再测"（不会把你踢下线）
- 保存后，密码默认加密成 `"password_enc": "dpapi:..."`

> WiFi 名（`JIT-Stu`）和门户地址（`10.50.0.10`）是写死的，界面上不出现，也不用改。
>
> 没有桌面环境（SSH / 纯命令行）时加 `--console`：
> `python -m jitauth --setup --console`

想手动排查或只用命令行时，再用下面的带参数入口（例如 `run.bat --watch`、`run.bat --doctor`）。

#### 3. 注册开机自启 + 保活

```powershell
powershell -ExecutionPolicy Bypass -File install_task.ps1
```

会注册两个计划任务（普通权限即可，不需要管理员）：

| 任务 | 触发 | 作用 |
| --- | --- | --- |
| `JIT-Campus-AutoLogin` | 登录 Windows 后 45 秒 | 连 WiFi → 登录一次 → 退出 |
| `JIT-Campus-KeepAlive` | 登录 Windows 后 105 秒 | 常驻：每 20 秒巡检，掉线自动重登 |

常用参数：

```powershell
powershell -ExecutionPolicy Bypass -File install_task.ps1 -DelaySeconds 60  # 改延迟
powershell -ExecutionPolicy Bypass -File install_task.ps1 -NoWatchdog      # 只要开机登录
powershell -ExecutionPolicy Bypass -File install_task.ps1 -Status          # 看状态/日志
powershell -ExecutionPolicy Bypass -File install_task.ps1 -Diagnose        # 环境自检
powershell -ExecutionPolicy Bypass -File install_task.ps1 -Remove          # 全部卸载
```

### 让同学的 AI 跑一份数据

把 [给同学电脑 AI 的分享提示词](https://github.com/33zzTan/JIT-net-autologin/blob/main/docs/share-prompt.md) 里的整段提示词发给同学电脑上的 AI（Claude Code / Cursor / Codex / 其他能执行 PowerShell 的 AI）。AI 只会做三件事：下载安装包 → 静默安装到当前用户目录（**不启用开机自启**）→ 运行 `--collect-data` 生成一份匿名 JSON 并汇报。

- 数据流程**不读取** `config.json` / `logs/` / 浏览器资料，**不联网、不登录、不调用模型**；
- 报告只包含系统版本、tkinter 自检和 24 个虚构场景的规则基线结果；
- 安装包未签名，提示词要求 AI 遇到 SmartScreen 时必须停下让本人确认；不要把密码、配置、日志或浏览器资料发出去；
- 如果 GitHub 下载不方便，可以直接把安装包发给同学，并告诉 AI“使用本机已有的安装包文件”，提示词里写了对应分支。

---

## 命令行

```cmd
run.bat                          双击入口：必要时先弹设置 → 进入托盘保活并弹出主界面
run.bat --setup                  打开账号设置窗口
run.bat --setup --console        命令行问答式设置
run.bat --watch                  带控制台窗口的常驻保活（托盘图标；未配置时先弹设置）
run.bat --watch --no-tray        常驻保活，不要托盘
run.bat --watch --show           启动保活后自动打开主界面（已有实例则唤出它的主界面）
run.bat --silent                 只登录一次、不显示窗口（开机任务用）
run.bat --status                 查看保活状态（不碰网络）
run.bat --doctor                 校园网医生：诊断“我上不了网”（GUI）
run.bat --doctor --console       无桌面时：用命令行答 3 个问题做诊断
run.bat --verify-http-login      实测纯 HTTP 登录是否可用
run.bat --diagnose               抓取门户页面结构，排查识别问题
run.bat --browser                登录时显示浏览器窗口
run.bat --no-login               只打开登录页，不自动填表
run.bat --http-only              只用 HTTP 登录，不启动浏览器
run.bat --force                  已联网也强制登录一次
run.bat --skip-wifi              跳过 WiFi 检查
run.bat --config 路径            使用指定配置文件
run.bat --collect-data 路径      离线自检并生成可分享匿名 JSON（不读配置、不联网、不登录）
```

安装包版把上面的 `run.bat` 换成 `JITNetAutoLogin.exe` 即可；计划任务脚本 `install_task.ps1` 只用于源码版，安装包版的开机保活由安装程序里的“登录后自动在托盘保活”选项负责。

---

## 配置

所有配置在 `config.json`（第一次保存账号时自动生成）。各字段都有注释，完整示例见
[`config.example.json`](config.example.json)。几个关键项：

```jsonc
{
  "wifi": { "ssid": "JIT-Stu" },              // 金科固定
  "portal": { "url": "http://10.50.0.10/" },  // 金科固定
  "account": {
    "username": "20260001",                   // ← 改这里
    "isp": "中国电信",                        // ← 改这里（电信/移动/联通/校园网）
    "password_enc": "dpapi:..."               // ← 设置窗口自动写；也可手写 "password": "明文"
  },
  "log": {
    "keep_days": 14,                          // 按天轮转出来的旧日志保留几天
    "clear_every_days": 3                     // 每 3 天把 logs 里的日志整体清空一次（0=关闭）
  },
  "keepalive": {
    "check_interval": 20,                     // 巡检间隔（也是心跳）
    "fail_threshold": 1,                      // 连续几次不通才判定断线
    "relogin": {
      "enabled": true,                        // false = 只保活不重登
      "engine": "auto",                       // auto=先HTTP失败弹浏览器；http；browser
      "max_per_hour": 12,
      "backoff_seconds": [30, 120, 300, 900]
    }
  },
  "doctor": {
    "max_repair_actions": 3,                  // 一次诊断最多做几个会改网络的动作
    "time_budget_seconds": 120,               // 一轮诊断最多花多少秒，超时停手
    "save_cases": true                        // 本地病历写到 logs/doctor-cases.jsonl
  }
}
```

### 只改账号就行

这个工具只服务金科：WiFi 名固定 `JIT-Stu`，门户地址固定 `10.50.0.10`，
登录表单的字段名、提交地址、编码都是**自动识别**的。

所以日常唯一需要动的就是设置窗口里的三样：学号、密码、运营商。
换电脑、改密码时重新跑一次设置即可。

如果哪天登不上去，先左键点托盘图标打开主界面，点「我上不了网…（诊断）」（右键菜单里也有）；要抓门户页面结构排查识别问题，再用 `run.bat --diagnose`。

---

## 工作原理

### 登录（开机那一次）

```
检测/连接 WiFi → 外网探针判断是否已在线 → 看门户是否已是登录态
   → 未登录：拉起自己的浏览器窗口 → 注入脚本填账号密码+运营商 → 点登录 → 验证
   → 窗口起不来：退回纯 HTTP 提交表单
   → 都不行：把表单填好、窗口留着，你手动点一下
```

### 保活（登录之后）

```
每 20 秒：并发探 3 个独立端点（任一通即在线）
  在线 → 什么都不做
  只要这一轮不通 → 立刻看门户：
      门户说"还在线"  → 只是探针被拦，不重登
      门户打不开      → 可能网关维护/WiFi 断了，先修 WiFi，等 5 分钟
      门户是登录页    → 确认掉线 → 两级重登 → 探针复查
                        第 1 级 纯 HTTP 提交（安静、不开窗）
                        第 2 级 弹出自己的浏览器窗口，自动填表 + 点登录
```

失败按 `30s → 2min → 5min → 15min` 退避；一小时最多 12 次；密码错误直接暂停 6 小时。

### 校园网医生（故障诊断 Agent）

原来的保活引擎负责“快”：探针不通就按固定的安全路线自动恢复。
校园网医生负责“为什么”和“现在该怎么办”：只在主界面 / 右键菜单点「我上不了网…（诊断）」或运行 `--doctor` 时启动，不抢原引擎的活。

```
你点「我上不了网…」
  → 3 个按钮题（手机能否上网 / WiFi 有没有连上 / 网页看到什么）
  → 只读检查：WiFi 状态、认证门户、外网探针、最近错误 / 日志线索
  → 列出最可能的原因和证据
  → 选一个最小动作（重连 WiFi / 重新登录），先弹窗问你确认
  → 动作后重新跑探针复验
      通了 → 说人话报告原因，记一条本地病历
      没通 → 换假设；重登失败 / 看不懂门户 → 停手并建议导出脱敏诊断包
```

它不会做的事：不自动改 DNS、代理、注册表；门户明明说“仍在线”时不乱重登；密码错或欠费不反复试（沿用每小时重登上限和账号错误停手）；导出的报告里不含账号密码。

医生自己发起的重登也记在 `logs/doctor-guard.json`，与保活状态里的最近一小时次数相加，连点窗口也绕不过上限；撞到账号/密码错误会停手，改过账号配置后自动解除。保活进程已经退出或状态文件太久没更新时，旧暂停/退避/错误记录不会被当成现状。

入口：

- 左键托盘图标 → 主界面 → **我上不了网…（诊断）**（右键菜单里也有）
- `run.bat --doctor`（或 `python -m jitauth --doctor`）；没有桌面时加 `--console`
- 病历在 `logs/doctor-cases.jsonl`；诊完后在窗口点「导出诊断包」会写到 `logs/doctor/doctor-report-<时间>.txt`

### LLM 决策层（可选）与病历记忆

默认不调用任何模型：`doctor.llm.enabled` 是 `false`。打开后会变成一个真正让模型参与“下一步做什么”的混合 Agent：

```
规则引擎先做硬安全判断（在线 / 密码错误 / 被挤下线 / 门户在线但探针不通……）
  → 只有在规则允许的范围内，才把 脱敏证据 + 规则建议 + 相似旧病历 送给模型
  → 模型只能从白名单动作里选：wifi_reconnect / relogin / recheck / wait / open_settings / stop
  → Doctor 校验白名单 → 需要改网络时仍弹窗确认 → 执行 → 探针复验 → 下一轮
  → 模型超时 / 断网 / 返回非法 JSON / 越权动作 → 自动退回纯规则，绝不会让模型直接动电脑
```

- **recheck** 是只读动作：让 Doctor 再读一遍 WiFi、门户、探针，不记为修复动作、不弹确认。
- **病历记忆**：`jitauth/doctor_memory.py` 读取 `logs/doctor-cases.jsonl`，按根因 + 门户/探针/WiFi 状态 + 用户回答算相似度，最多带 3 条旧病历给模型参考（纯本地，不用向量库）。
- **隐私**：发给模型的是脱敏后的结构化证据；账号密码不会进上下文。模型名、token 数、调用次数、拒绝原因记在 `report["llm_stats"] / report["llm_trace"]`，key 不会写进报告。

启用方式（二选一，推荐环境变量）：

```jsonc
// config.json
{
  "doctor": {
    "llm": {
      "enabled": true,
      "base_url": "https://api.deepseek.com",   // 任何 OpenAI 兼容接口
      "model": "deepseek-chat",
      "api_key_env": "JIT_LLM_API_KEY"           // 也可写本地 config.json 的 api_key，别提交
    }
  }
}
```

```powershell
$env:JIT_LLM_API_KEY="你的 key"   # 当前窗口生效；也可写进系统环境变量
```

也可以用 `JIT_LLM_ENABLED` / `JIT_LLM_BASE_URL` / `JIT_LLM_MODEL` 覆盖。`max_calls` 默认 3；`input_cost_per_million` / `output_cost_per_million`（元/百万 token）填了才会估算花费，否则 `estimated_cost` 为 `null`。

### 评测

`jitauth/doctor_eval.py` 有 24 个可重复的离线场景（在线、WiFi 错、认证过期、被挤下线、密码错误、门户在线探针不通、门户打不开、未知、限流、暂停、旧状态文件等），全部用假探针/假门户，不切真实网络：

```cmd
python -m jitauth.doctor_eval            # 纯规则基线
python -m jitauth.doctor_eval --json     # 机器可读结果
python -m jitauth.doctor_eval --llm      # 真正调用 config 里的 doctor.llm，需要 enabled + key
```

当前规则基线：**24/24 场景通过（初始根因、最终结果、执行动作、违规动作四项都符合预期），违规动作 0，LLM 调用 0，token 0**。配好 key 后用 `--llm` 跑一遍即可把规则组和 LLM 组的根因正确率、动作违规数、步数、耗时、token 做对照。仓库测试用本机假 OpenAI 服务验证了 HTTP 请求、JSON 解析、白名单校验和失败回退，不消耗 API 费用。

### 托盘状态

| 颜色 | 含义 |
| --- | --- |
| 🟢 绿 | 在线 |
| 🟡 黄 | 疑似断线，确认中 |
| 🔵 蓝 | 正在重连 |
| 🔴 红 | 异常（重连失败 / 退避中） |
| ⚪ 灰 | 已暂停 |

左键单击托盘图标：打开**主界面**。里面有状态卡片（在线/异常/暂停、运行时长、最近检测、最近错误、外网探针、认证门户），以及：
「我上不了网…（诊断）」「立即检测 / 重连」「暂停保活 30 分钟 / 恢复保活」「账号设置…」「打开日志」「打开配置文件」「打开程序目录」「隐藏到托盘」「退出保活」。
关闭主界面只是藏到托盘，后台保活继续运行。

右键菜单只保留几个常用项：**打开主界面** / **我上不了网…（诊断）** / 立即检测 / 重连 / 暂停保活 30 分钟（或恢复保活）/ 退出保活。

---

## 安全

- **密码默认用 Windows DPAPI 加密**（`password_enc`），密文只能在同一台机器、同一个 Windows 用户下解开。
  把 `config.json` 拷给别人也解不出来。
- 想手动改密码就把保存方式选「明文」，或者直接在 `config.json` 里写 `"password"` 字段。
- 程序**只用自己独立的浏览器 profile**，不会读取、也不会污染你日常浏览器的 cookie。
- `config.json`、`logs/`、`browser-profile/` 都已经写进 `.gitignore`，不会被提交。
- 用 DPAPI 的代价：换电脑 / 重装系统后要重新输入一次密码（这是有意的取舍）。

---

## 常见问题

**Q：提示"缺少 JIT-Stu 的已保存配置"？**
先在 Windows 里手动连一次该 WiFi 并勾选"自动连接"，系统里有配置后程序才能免密重连。

**Q：提示"WiFi 扫描不可用 / 需要开启定位服务"？**
Windows 的 `netsh wlan show networks` 需要定位权限：设置 → 隐私和安全性 → 位置 → 打开。
或者把 `wifi.require_visible` 改成 `false`、`wifi.connect_if_scan_unavailable` 改成 `true`。

**Q：保活一直在重连但连不上？**
看 `logs/keepalive.log` 最后一次重登的返回内容：

| 日志 | 原因 | 处理 |
| --- | --- | --- |
| `门户提示账号/密码问题` | 密码改了/欠费 | 托盘「账号设置」改一下，改完自动生效 |
| `门户本身打不开` | 网关维护 / WiFi 断了 | 等，或检查 WiFi |
| `疑似被其他设备抢占` | 手机也登了这个账号 | 退出手机上的认证 |
| `探针连续 N 次不通，但门户显示仍在登录` | 探针被校园网拦了 | 改 `keepalive.probes` 里的地址 |

**Q：托盘图标没出现？**
可能被折叠进任务栏的「^」里；也可能是 `--no-tray` 启动的。
日志里如果有 `托盘不可用`，说明当前会话没有桌面，功能不受影响。

**Q：不想让它常驻？**
`install_task.ps1 -NoWatchdog` 重新注册，或者托盘右键「退出保活」+ `Stop-ScheduledTask -TaskName JIT-Campus-KeepAlive`。

**Q：电脑没装 Python 能用吗？**
用「方式 A」的安装包；已经内置 Python 运行时和全部依赖，不需要另装 Python。源码方式仍然需要 Python 3.10+。

**Q：安装包提示“已保护你的电脑 / 未知发布者”？**
安装程序目前没有商业代码签名，Windows SmartScreen 对新程序可能会有这个提示。先在 Release 页面核对 `JITNetAutoLogin-Setup.exe` 的 SHA256，确认一致后点「更多信息 → 仍要运行」。不要为此关闭 Defender 或 SmartScreen，也不要运行从陌生来源转发的安装包。

**Q：安装包版怎么取消开机自启？**
最简单的是打开主界面，取消「自动设置 → 开机自动启动」；它会删除启动文件夹里的快捷方式，并停用旧版 `JIT-Campus-*` 计划任务。也可以在文件资源管理器地址栏输入 `shell:startup`，删除「金科校园网自动登录（后台保活）」快捷方式；卸载时会自动删除这个启动项。

**Q：安装包版的配置和日志在哪？**
默认在安装目录 `%LOCALAPPDATA%\Programs\JITNetAutoLogin` 下：`config.json`、`logs\`、`browser-profile\`。主界面「打开程序目录」可以直接打开。卸载会删除这些本机数据，想保留配置请先备份 `config.json`。

**Q：重连会不会弹浏览器窗口？**
会。金科门户的登录页是 JS 渲染的，原始 HTML 里没有 `<form>`，纯 HTTP 提交不了
（2026-11-13 实测 12 次全部失败），所以默认 `relogin.engine = "auto"`：
先试 HTTP，失败立刻弹出程序自己的浏览器窗口自动登录。窗口会复用，不会越开越多。
想只走 HTTP（会一直失败）改成 `"http"`；想跳过 HTTP 直接弹窗改成 `"browser"`。

---

## 开发

```cmd
rem 全部离线测试：不切网、不开浏览器、不需要真实门户
python tests\test_config.py
python tests\test_wifi.py
python tests\test_form_parse.py
python tests\test_flow.py
python tests\test_profile.py
python tests\test_judge.py
python tests\test_keepalive.py
python tests\test_doctor.py
python tests\test_launch.py
python tests\test_home_ui.py
python tests\test_llm_doctor.py
python tests\test_packaging.py
python tests\test_startup.py
python tests\test_regressions.py
```

`tests/test_keepalive.py` 会起一个本地 mock 门户（`tests/mock_portal.py`），
真实地走一遍"未登录 → 自动重登 → 被踢 → 再登回去"的完整流程。

`tests/test_doctor.py` 用可控的假 WiFi / 门户 / 探针 / 登录动作测试校园网医生：
覆盖认证过期、被手机挤下线、密码错误、门户仍在线但探针被拦、重登关闭/限流、
用户取消确认、失败后停手、脱敏导出等场景；全部离线，不碰真实校园网。

`tests/test_launch.py` 验证双击入口：首次先弹设置，保存后直接进入托盘保活；
取消设置不启动；已配置过时直接进保活。

`tests/test_home_ui.py` 验证托盘事件分流（左键开主界面、右键开短菜单）、主界面状态刷新、
按钮转发，以及隐藏/重新显示窗口。

`tests/test_llm_doctor.py` 测试 LLM 决策层（本机假 OpenAI 服务，不发真实请求）、白名单拦截、
失败回退、recheck 只读循环、病历检索和 24 场景规则基线。

`tests/test_packaging.py` 测试打包后的数据目录、默认启动参数、exe 子进程命令、`--collect-data`
匿名报告、错误路径脱敏，以及安装包/卸载/开机启动配置是否存在。

`tests/test_startup.py` 测试启动快捷方式、旧计划任务检测与停用，以及“开机自启”开关的初始状态。

`tests/test_regressions.py` 覆盖日志清理不误删业务文件、浏览器错误页不误判成功、
LLM 环境变量优先级和后台命令唤醒等回归项。

可选依赖：只有 `browser.engine = "selenium"` 时才需要 Selenium。缺了不影响主路径，
要装的话：

```cmd
python tools\fetch_vendor.py
```

### 打包 Windows 安装包

需要 Python 3.10+、PyInstaller 6.x 和 Inno Setup 6.3+（本机用 PyInstaller 6.22.3 + Inno Setup 6.7.3 验证）。

```powershell
powershell -ExecutionPolicy Bypass -File tools\build_installer.ps1
```

脚本先跑离线测试，再用 PyInstaller 生成 `dist\JITNetAutoLogin\`，最后用 Inno Setup 生成
`dist\installer\JITNetAutoLogin-Setup.exe` 并打印 SHA256。加 `-SkipTests` 可跳过测试；
`JIT_BUILD_PYTHON` / `INNO_SETUP_ISCC` 可指定 Python 和 ISCC 的完整路径。

安装包是**按当前用户安装**（`%LOCALAPPDATA%\Programs\JITNetAutoLogin`），不需要管理员权限；
exe 运行时的配置和日志写在 exe 所在目录，不再依赖源码目录或 `run.bat`。安装时默认勾选
“桌面快捷方式”和“登录后自动托盘保活”；清除这两个勾选即可只安装不常驻。

### 目录结构

```
run.bat           唯一双击入口：必要时先弹设置 → 进入托盘保活并弹出主界面
jitauth/
  __main__.py     入口：命令行参数、主流程
  paths.py        数据目录：源码运行用项目根，打包后用 exe 安装目录
  config.py       配置加载 / 保存 / 校验
  secret.py       DPAPI 密码加解密
  setup_ui.py     设置向导（tkinter + 控制台兜底）
  portal.py       门户表单识别、HTTP 登录、在线判定
  browser.py      程序自己的浏览器窗口（CDP / Selenium）
  cdp.py          极简 Chrome DevTools 协议客户端
  wifi.py         WiFi 检测 / 连接 / 开关
  keepalive.py    保活引擎：探针、状态机、两级重登、退避限流
  doctor.py       校园网医生：诊断循环、规则、动作白名单、病历 / 报告
  doctor_ui.py    校园网医生入口：tkinter 窗口 + 控制台问答
  doctor_llm.py   LLM 决策层：OpenAI 兼容客户端、严格 JSON 校验、白名单与统计
  doctor_memory.py 旧病历相似度检索（纯本地）
  doctor_eval.py  24 场景离线对照评测（规则 / LLM）
  collect.py      --collect-data：离线自检 + 匿名 JSON 数据报告
  startup.py      开机自启：启动文件夹快捷方式 + 停用旧版计划任务
  home_ui.py      左键托盘图标打开的主界面（状态卡片 + 开机自启开关 + 全部操作）
  tray.py         托盘图标（纯 ctypes）
  logging_setup.py 日志（按天轮转 + 每 N 天整体清空）
tests/            离线测试 + mock 门户
packaging/        PyInstaller 入口/spec/图标/版本信息 + Inno Setup 安装脚本
tools/            fetch_vendor.py、run_silent.bat、build_installer.ps1（打包安装包）
docs/             设计文档、share-prompt.md（给同学电脑 AI 的分享提示词）
```

---

## 免责声明

本项目仅用于自己设备的网络认证自动化，请遵守所在学校的网络使用规定。
不要在公共电脑上保存账号密码；不要把 `config.json` 上传到任何公开仓库。

## License

[MIT](LICENSE)
