# mist-research-radar (MVP v1.0)

独立、零常驻内存的量化投研信息视野雷达。每日定时拉起 `we-mp-rss` 抓取订阅源，经过**零成本规则预过滤 -> 跨厂商免费大模型粗筛（含历史证伪墓碑防重） -> 微信图片并发压缩内联 + Playwright 单文件 A4 PDF 归档 -> Google Drive / 本地目录投递 -> 飞书聚合卡片推送（0 PASS 绝对静默）**，并在完成后立即销毁全部容器。

## 核心架构特性

- **物理隔离**：零依赖外部数据库（MySQL/Redis）与其他项目代码；独立 Docker 网络 `mist-radar-network`；单文件原子写入状态机 `data/state.json`。
- **全栈零驻留（用完即毁）**：`we-mp-rss` 与 `mist-radar` 均配置 `restart: "no"`，由宿主定时任务按需拉起并在 `finally` / `trap` 中强制 `docker compose down`。
- **细粒度断点续跑**：每篇文章流转状态 `fetched -> prefilter_rejected / screen_rejected / screen_passed -> rendered -> uploaded -> notified`，中途断网或限流可安全重跑不重复消耗额度。
- **跨厂商 `:free` 回退链（不含 Meta）**：支持 OpenRouter 多厂商有序回退 + 三级 JSON 容错提取。
- **0 PASS 绝对静默**：当日无放行文章时不打扰飞书群；连续空跑达到哨兵阈值（如微信 Cookie 过期）时自动触发运维告警卡片。

---

## 快速开始

### 1. 初始化配置

```bash
cp .env.example .env
cp config/feeds.example.yaml config/feeds.yaml
cp config/models.example.yaml config/models.yaml
```

编辑 `.env`，至少填入 `OPENROUTER_API_KEY`（以及可选的 `FEISHU_WEBHOOK_URL`）。

### 2. 本地开发环境安装（uv）

```bash
uv sync
uv run playwright install chromium
```

常用 CLI 命令：

```bash
# 检查 OpenRouter 回退链模型可用性（加 --live 执行真实最小探测）
uv run mist-radar check-models
uv run mist-radar check-models --live

# 单次运行完整五段式管线
uv run mist-radar run-once
uv run mist-radar run-once --dry-run

# Google Drive OAuth2 桌面端授权（生成 token.json）
uv run mist-radar auth-gdrive

# 可选：本地进程内定时调度（非 Docker 零驻留模式调试用）
uv run mist-radar schedule --cron "0 8 * * *"
```

### 3. 微信扫码续期（we-mp-rss）

- **Windows (PowerShell)**：
  ```powershell
  .\scripts\login_rss.ps1
  ```
- **macOS / Linux**：
  ```bash
  ./scripts/login_rss.sh
  ```

浏览器访问 `http://127.0.0.1:8001` 扫码并配置订阅公众号，完成后回到终端按回车，容器自动销毁。

### 4. 单次全栈零驻留运行

- **Windows (PowerShell)**：
  ```powershell
  .\scripts\run_daily.ps1
  ```
- **macOS / Linux**：
  ```bash
  ./scripts/run_daily.sh
  ```

---

## Windows 任务计划程序配置指南

推荐在 Windows 上使用系统原生 **任务计划程序 (Task Scheduler)** 每日定时调用 `scripts\run_daily.ps1`，实现真正的全栈零驻留：

1. 打开「任务计划程序」-> 点击右侧「创建任务」。
2. **常规**：
   - 名称：`MistResearchRadarDaily`
   - 勾选「不管用户是否登录都要运行」（或仅登录时运行，视 Docker Desktop 启动方式而定）。
3. **触发器**：
   - 新建触发器：按计划 -> 每天 -> 例如 `08:30:00`。
4. **操作**：
   - 操作：启动程序
   - 程序或脚本：`pwsh.exe`（或 `powershell.exe`）
   - 添加参数：`-NoProfile -ExecutionPolicy Bypass -File "C:\path\to\mist-research-radar\scripts\run_daily.ps1"`
   - 起始于：`C:\path\to\mist-research-radar`
5. **设置**：
   - 勾选「如果任务运行时间超过以下时间，停止任务：`1 小时`」防止异常挂死。
   - 勾选「如果按请求运行，请不要启动新实例」。

---

## Windows `.wslconfig` 内存回收指南

Docker Desktop 在 Windows 下运行于 WSL2 虚拟机中。虽然 `run_daily.ps1` 会在结束时 `docker compose down` 销毁所有容器，但 Linux Page Cache 默认不会立刻归还给 Windows 宿主机。

建议在 `%UserProfile%\.wslconfig` 中配置自动内存回收：

```ini
[wsl2]
# 限制 WSL2 峰值内存占用（按宿主机总内存调整）
memory=4GB
processors=4
swap=2GB

[experimental]
# 空闲时自动逐步向 Windows 宿主机归还已释放内存（强烈推荐）
autoMemoryReclaim=gradual
# 自动回收虚拟磁盘稀疏空间
sparseVhd=true
```

修改完成后在 PowerShell 中执行一次 `wsl --shutdown` 生效。

---

## Google Drive OAuth2 归档配置

1. 在 Google Cloud Console 启用 **Google Drive API**，创建 **OAuth 客户端 ID（桌面应用 / Desktop App）**，下载为 `credentials.json` 放于项目根目录（已列入 `.gitignore`）。
2. 执行 `uv run mist-radar auth-gdrive`，浏览器完成授权后自动生成含 `refresh_token` 的 `token.json`（已列入 `.gitignore`）。
3. 在 `.env` 中设置 `STORAGE_BACKEND=gdrive`（Docker 模式下同时取消 `docker-compose.yaml` 中 `credentials.json` 与 `token.json` 的挂载注释）。
4. 放行文章的 PDF 会自动幂等归档至 `Quant_Inbox/YYYY-MM-DD/` 目录。

---

## 开发与质量校验

```bash
uv run ruff check .
uv run pyright
uv run pytest
```
