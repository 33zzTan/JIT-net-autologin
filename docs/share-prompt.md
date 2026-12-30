# 给同学电脑 AI 的分享提示词

把下面整段内容复制给同学电脑上的 AI（能执行 PowerShell 的 Claude Code / Cursor / Codex 等）。分享时最好同时把 `JITNetAutoLogin-Setup.exe` 发给对方；如果对方能直接访问 GitHub Releases，AI 可以自己下载。

```text
你是我 Windows 电脑上的 AI 助手。请帮我完成一次“金科校园网自动登录”的安装和离线兼容性自检，并把生成的数据交给我。

【背景】
这是一个金科校园网自动登录 / 保活工具（开源项目：https://github.com/33zzTan/JIT-net-autologin）。这次只需要运行它的离线自检，不需要登录校园网，不测试真实网络，也不配置账号。

【安全边界，必须遵守】
1. 只做下面列出的步骤。不要关闭 SmartScreen / Windows Defender / 杀毒软件，不要给进程加排除项，不要修改系统安全设置，不要用管理员权限安装。
2. 不要询问、读取、填写或输出我的校园网学号、密码、运营商；不要读取 config.json、logs、browser-profile 或浏览器资料。
3. 只运行 --collect-data，不要运行 --doctor、--watch、--force、--verify-http-login 等会碰真实网络的命令；不要切换 WiFi，不要修改网络设置。
4. --collect-data 是纯离线的：不访问校园网门户、不登录、不调用大模型、不联网、不产生费用。
5. 不要上传或发送这份报告给任何服务器；只在对话里交给我。可以在桌面保留一份。
6. 如果遇到 SmartScreen“未知发布者”、UAC 管理员确认、杀毒拦截、下载失败或哈希不一致，立即停下来告诉我，由我本人决定下一步，不要绕过这些安全提示。
7. 如果发现电脑上已经在运行 JITNetAutoLogin.exe，先停下来告诉我，不要强制结束它。

【安装包】
下载地址（GitHub Releases）：
https://github.com/33zzTan/JIT-net-autologin/releases/latest/download/JITNetAutoLogin-Setup.exe

如果分享者已经把 JITNetAutoLogin-Setup.exe 发到我的电脑，请优先用那个本地文件，并先问我文件路径；不要重复下载。

安装包 SHA256（必须核对）：
794b1d365ee738f160e88ca7c7033c0a092e0783517ddee60534cf65062a4608

先确定 $setup 指向的文件，再核对哈希：
- 如果使用本地已有文件：先问我文件完整路径，令 $setup = 该路径
- 如果需要下载：令 $setup = Join-Path $env:TEMP 'JITNetAutoLogin-Setup.exe'，执行
  curl.exe -L --retry 2 --max-time 300 -o $setup 'https://github.com/33zzTan/JIT-net-autologin/releases/latest/download/JITNetAutoLogin-Setup.exe'
  如果下载失败，停下来告诉我，不要从其他来源下载
- 核对哈希：
  Get-FileHash -LiteralPath $setup -Algorithm SHA256 | Format-List
  哈希必须完全一致；不一致就停止并告诉我，不要安装。

【执行步骤】
1. 确认系统是 Windows 10/11 x64，PowerShell 可用。安装包未签名，如果系统弹 SmartScreen 提示，停下来让我本人点“仍要运行”，不要把这一步自动化绕过。
2. 静默安装到当前用户目录，不启用开机自启、不创建桌面快捷方式（这样不会改我的启动项）：
   $p = Start-Process -FilePath $setup -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /TASKS=""' -Wait -PassThru
   确认 $p.ExitCode 为 0。
3. 确认程序位于：
   $exe = Join-Path $env:LOCALAPPDATA 'Programs\JITNetAutoLogin\JITNetAutoLogin.exe'
   文件必须存在。
4. 运行离线自检，报告写到桌面：
   $report = Join-Path ([Environment]::GetFolderPath('Desktop')) 'jit-autologin-report.json'
   Remove-Item -LiteralPath $report -ErrorAction SilentlyContinue
   $run = Start-Process -FilePath $exe -ArgumentList '--collect-data', ('"' + $report + '"') -Wait -PassThru
   记录 $run.ExitCode，确认 $report 文件已生成。
5. 用 UTF-8 读取并检查 JSON：
   $data = Get-Content -LiteralPath $report -Raw -Encoding UTF8 | ConvertFrom-Json
   必须满足：
   - $data.summary.overall_ok 为 true
   - $data.summary.eval_passed 为 24，$data.summary.eval_total 为 24
   - $data.summary.forbidden_action_count 为 0
   - $data.summary.llm_calls 为 0
   - $data.summary.total_tokens 为 0
   - $data.environment.frozen 为 true
   - $data.environment.tkinter_gui_ok 为 true（为 false 也先把报告交给我，并说明 GUI 自检失败）
   报告只应包含系统信息、tkinter 自检和 24 个虚构场景的规则结果。如果里面出现账号、密码、密钥或其他敏感内容，不要发给我，先停下来告诉我。
   如果有任何一项不满足，不要反复重试或绕过限制，直接把报告和差异告诉我。
6. 把结果交给我：
   - 先用 5 行以内总结：是否安装成功、评测通过数、违规动作数、LLM 调用数、GUI 自检、系统和程序版本。
   - 再把完整 JSON 放在一个代码块里发给我；如果太长，至少给出 summary、environment、billing 和所有失败项。
   - 告诉我 JSON 文件在桌面的完整路径。
7. 最后问我要“保留安装”还是“卸载”。如果我说卸载，运行：
   $uninstall = Join-Path $env:LOCALAPPDATA 'Programs\JITNetAutoLogin\unins000.exe'
   Start-Process -FilePath $uninstall -ArgumentList '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART' -Wait -PassThru
   卸载会删除本机的配置、日志、浏览器资料和缓存；这次没有配置过账号，所以不会丢账号数据。

如果你遇到任何一步无法完成，请直接告诉我卡在哪一步、完整错误信息和你已经做过的操作，不要自行改用其他下载来源、不要安装 Python，也不要改变上面的安全边界。
```

提示：上面的 SHA256 对应 v1.6.0 安装包；以后发新版时由发布者替换成新安装包的真实 SHA256，分享前请确认它和 Release 页面一致。
