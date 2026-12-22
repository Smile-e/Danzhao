# WorkBuddy 辅助部署提示词（Windows 10/11 x64 · v1.3.2-win）

把本交付压缩包完整解压后（建议解压到 `D:\单招线索雷达` 或桌面目录，支持中文路径与空格），将下方虚线内的提示词**完整复制发送给 WorkBuddy**，即可协助完成环境校验、启动与排错。

---

## 一、首次部署与启动提示词（直接复制发给 WorkBuddy）

```text
请帮我在当前 Windows 10/11（64位）电脑上部署并启动本地工具「单招线索雷达」（版本 v1.3.2-win）。

项目已解压到本地目录（请先确认当前工作目录，或让我告诉你解压路径，例如 D:\单招线索雷达）。

重要约束（请严格遵守）：
1. 本交付包已内置 Windows x64 离线 Python 3.11.9 运行环境与 Playwright 1.55.0 依赖，路径为 `runtime\python\python.exe`。请优先直接使用内置 Python，不要随意重装系统 Python、不要修改 `runtime\python\python311._pth`，也不要运行 `pip install` 破坏离线环境。
2. 所有 Python 命令请统一带上 `-X utf8`（例如 `runtime\python\python.exe -X utf8 scripts\win_helper.py doctor`），避免中文路径与 GBK 控制台乱码。
3. 首次运行必须保持独立空数据库（0 条线索、不自动加载演示数据、默认评分基线为 `v3-legacy`），不要改动评分规则，也不要自动启动真实抖音采集任务。
4. 不要修改 `app/`、`collector/`、`web/` 中的业务逻辑代码；若遇到环境异常，请先诊断并参考 `常见错误排查.md`。

请按以下步骤执行并向我汇报每一步结果：
1. 检查当前目录是否完整包含：`app\`、`collector\`、`web\`、`scripts\win_helper.py`、`runtime\python\python.exe` 以及 4 个中文 `.bat` 脚本。
2. 执行首次初始化与严格环境校验：
   `runtime\python\python.exe -X utf8 scripts\win_helper.py setup`
   核对输出中全部必检项均为 `[OK]`：
   - Python 3.11.x 内置离线环境正常（控制台版本 v1.3.2-win）
   - Playwright、greenlet、node.exe、cli.js 实际可执行性校验通过
   - 本机已检测到 Google Chrome 或 Microsoft Edge（若均未检测到，请提示我安装 Google Chrome）
   - SQLite 数据库 `data\radar.db` 完整性为 `ok`，线索数为 `0`，默认评分为 `v3-legacy`
3. 启动本地服务（自动检测端口冲突并避免与其他目录实例串库，启动成功后自动打开浏览器）：
   `runtime\python\python.exe -X utf8 scripts\win_helper.py start`
4. 验证本机健康检查接口返回 `ok: true` 且 `data_dir` 指向当前目录（注意绕过系统代理访问 127.0.0.1），并把最终可访问的浏览器地址告诉我。
5. 如果任何一步报错，请读取 `data\logs\server.log` 和 `常见错误排查.md`，用通俗中文告诉我原因和解决办法。
```

---

## 二、遇到故障时的排错提示词（直接复制发给 WorkBuddy）

```text
我本地的「单招线索雷达」（Windows 版 v1.3.2-win）遇到问题，请先不要删除 `data\radar.db` 或 `data\chrome-profile\`，帮我按顺序排查：
1. 运行 `runtime\python\python.exe -X utf8 scripts\win_helper.py doctor` 查看全部环境检查项（重点关注 [FAIL] 项）。
2. 查看 `data\logs\server.log` 最后 50 行（如有任务报错，也查看最新的 `data\logs\task-*.log` 或 `data\logs\login.log`）。
3. 对照项目目录下的 `常见错误排查.md`，定位具体原因并给出安全的修复方案。
4. 切勿删除 `data\` 目录，切勿修改业务代码或启动真实采集；停止服务请仅使用 `runtime\python\python.exe -X utf8 scripts\win_helper.py stop`。
```

---

## 三、日常运维快捷命令（WorkBuddy 参考）

| 操作 | 命令（在项目根目录执行） | 对应双击脚本 |
| --- | --- | --- |
| 首次安装与空库初始化 | `runtime\python\python.exe -X utf8 scripts\win_helper.py setup` | `1_首次安装.bat` |
| 启动服务并打开控制台 | `runtime\python\python.exe -X utf8 scripts\win_helper.py start` | `2_启动系统.bat` |
| 严格环境体检 | `runtime\python\python.exe -X utf8 scripts\win_helper.py doctor` | `3_环境检查.bat` |
| 校验归属并优雅停止 | `runtime\python\python.exe -X utf8 scripts\win_helper.py stop` | `4_停止系统.bat` |
| 打开浏览器扫码登录抖音 | `runtime\python\python.exe -X utf8 scripts\win_helper.py login` | 也可在网页「系统设置」内点击按钮 |
| 指定自定义端口启动 | `runtime\python\python.exe -X utf8 scripts\win_helper.py start --port 8766` | 先设置 `RADAR_PORT=8766` 再启动 |
