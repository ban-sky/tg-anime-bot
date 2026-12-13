# tg-anime-bot

个人自用的 Telegram 番剧下载 Bot：公开频道消息 → 磁力 / 匿名直链 / 频道文件 →
qBittorrent 或 MTProto → 识别改名 → 硬链接进 Jellyfin 媒体库。

> 仅用于个人学习与备份。下载源、频道与版权由使用者自行负责。
> 项目未指定开源许可证，默认保留所有权利。

## 功能状态

已实现（v0.1.0）：

- Telegram Bot 仅服务单一管理员：`/start`、`/help`、`/status`、`/health`、`/cancel <id>`、`/retry <id>`。
- 三种来源：
  - 磁力链接 → 内置 qBittorrent → 校验元数据 / 限速 / 进度 / 停滞检测；
  - 匿名 HTTP(S) 直链 → 支持 `Range` 断点续传、限速、取消；
  - 公开频道文件 `t.me/<频道>/<消息ID>` → Telethon 下载、断点续传、2GB 账号上限。
- 账号养号门控：静养期 userbot 完全不启动；试跑期/正式期按日限额与最小请求间隔放行。
- 账号熔断：连续失败 3 次或 FloodWait > 1 小时 → 24 小时冷却；会话失效立即停用 userbot 并提示重登。
- 刮削：Bangumi 优先，TMDB 可选兜底；识别不到进 `_未识别/`。
- 命名与整理：`名称 (年份)/Season 01/名称 S01E01.mkv`，硬链接优先，跨盘自动复制。
- 状态持久化：SQLite 记录任务、配额、冷却、流量；进程重启自动恢复未完成任务。
- Docker Compose 一键栈：Bot + 内置 qBittorrent；Jellyfin 外置。
- GitHub Actions：lint、单测、镜像构建冒烟；打 tag 自动发布 GHCR 多架构镜像。

暂不支持：

- `t.me/c/...` 私有频道内部链接与 `t.me/+...` 邀请链接（按需求直接拒绝）。
- 夸克/阿里/百度等网盘链接；只接受匿名 HTTP(S) 直链。
- 多用户、Web 管理后台、自动删除做种、字幕筛选。
- 自动触发 Jellyfin 扫描（依赖 Jellyfin 自身的定时扫描或手动刷新）。

## 工作方式

```text
Telegram 消息
   │  Bot（aiogram，仅管理员）
   ▼
链接解析 / 去重 ──► SQLite 任务队列（QUEUED）
   │
   ▼  Worker
   ├─ 磁力 ──────► qBittorrent ─┐
   ├─ 直链 ──────► aiohttp ─────┤
   └─ 频道文件 ──► Telethon ────┤（先过 AccountGuard）
                                ▼
                         Organizer（识别/命名/硬链接）
                                ▼
                    ${MEDIA_DIR}/名称 (年份)/Season 01/...
```

任务状态：`QUEUED → FETCHING → DOWNLOADING → ORGANIZING → DONE`，失败可重试，
`FAILED` / `CANCELLED` 为终态。同一频道消息、同一磁力 infohash、同一 URL 会去重。

## 快速开始

### 1. 前置条件

- 一台长期在线的 Linux 主机（fnOS、Debian/Ubuntu 均可），已安装 Docker 与 Compose v2。
- 一个 Telegram Bot Token（@BotFather）与自己的 Telegram 数字 ID（@userinfobot）。
- 一个**新注册**的 Telegram 小号，用于 MTProto；注册当天记下来。
- 磁盘规划：下载目录与媒体目录**在同一文件系统**才能硬链接；否则会自动复制，占用双份空间。

### 2. 配置

```bash
git clone https://github.com/ban-sky/tg-anime-bot.git
cd tg-anime-bot
cp .env.example .env
```

至少填写：

| 变量 | 说明 |
| --- | --- |
| `BOT_TOKEN` | BotFather 给的 token |
| `ADMIN_USER_ID` | 你的数字 ID；其他人的消息会被忽略 |
| `ACCOUNT_CREATED_AT` | 小号注册日期 `YYYY-MM-DD`；留空视为静养期，userbot 不启动 |
| `TELEGRAM_API_ID` / `TELEGRAM_API_HASH` | my.telegram.org 创建应用后获得；静养期可留空 |
| `QBIT_PASSWORD` | 与 qBittorrent WebUI 实际密码一致 |
| `DOWNLOADS_DIR` / `MEDIA_DIR` | 宿主机下载目录与 Jellyfin 媒体库目录 |

完整变量见 `.env.example` 与下方「配置」。

### 3. 启动

```bash
# 先做一次无网络自检：打印脱敏配置、阶段与目录是否可写
docker compose run --rm animebot python -m animebot --check

docker compose up -d --build
docker compose logs -f animebot
```

内置 qBittorrent 首次启动的临时密码在日志里：

```bash
docker compose logs qbittorrent | grep -i "temporary password"
```

用该密码登录 `http://127.0.0.1:8081`（仅本机），在「选项 → Web UI」改成 `.env` 里的
`QBIT_PASSWORD`，或直接把 `.env` 改成日志中的密码后 `docker compose restart animebot`。

在 Telegram 里给 Bot 发送 `/start`，确认能收到回复。

### 4. 登录 userbot（静养期结束后）

静养期（注册后 14 天）内不要登录小号。第 15 天起：

```bash
docker compose run --rm animebot animebot-login --phone +8613800000000
```

按提示输入验证码；如开启了两步验证，再输入密码。会话写入 `./session/animebot.session`，
之后 `docker compose restart animebot` 生效。`/health` 会显示当前阶段、今日用量与冷却状态。

### 5. 接入 Jellyfin

把 Jellyfin 的媒体库指向 `${MEDIA_DIR}`（容器内为 `/media/动漫`）。建议开启「实时监控」，
或在下载完成后手动扫描。目录结构示例：

```text
媒体库/
└── 葬送的芙莉莲 (2023)/
    └── Season 01/
        └── 葬送的芙莉莲 S01E01.mkv
```

## 使用

直接给 Bot 发消息：

- 磁力：`magnet:?xt=urn:btih:...`
- 直链：`https://example.com/file.mkv`（仅 http/https）
- 频道消息：`https://t.me/channel_name/123` 或 `@channel_name/123`

Bot 会回复任务 ID 与状态消息；`/status` 查看进行中的任务，`/cancel <id>` 取消，
`/retry <id>` 重新排队失败/已取消的任务，`/health` 查看账号状态。

### 账号配额（硬编码，代码优先取最严格阶段）

| 阶段 | 时间 | 读取/天 | 下载/天 | 单文件上限 |
| --- | --- | --- | --- | --- |
| 静养 `quiet` | D0–D14 | 0 | 0 | —（userbot 不启动） |
| 试跑 `trial` | D15–D28 | 3 | 1 | 200 MB |
| 正式 `normal` | D29+ | 5 | 5 | 2048 MB |

其他限制：请求最小间隔 2 秒、并发 1、下载限速 5 MB/s、userbot 日流量 15 GB。
磁力与直链不经过 Telegram 账号，因此不消耗上述配额，静养期也可用；频道文件才受限。
单文件超过 2GB 的频道文件只能改用磁力/直链。

## 配置

除上表外，常用项：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `BOT_PROXY_URL` | 空 | Bot API 代理，支持 `http(s)://`、`socks5://`；MTProxy 不能用于 Bot API |
| `MT_PROXY_TYPE` | `none` | Telethon 代理：`socks5` 或 `mtproxy` |
| `MT_PROXY_HOST/PORT/SECRET` | 空 | MTProxy 参数；socks5 用 `MT_PROXY_USER/PASS` |
| `QBIT_URL` | `http://qbittorrent:8080` | compose 内固定；改用外部 qB 时填其地址 |
| `QBIT_SAVE_PATH` | `/downloads/anime` | qB 容器内保存路径，必须落在共享下载卷 |
| `SPEED_LIMIT_MBPS` | `5` | qB 与两种直下共用的限速 |
| `QUOTA_TZ` | `UTC` | 每日配额的分界时区；可改 `Asia/Shanghai` |
| `BANGUMI_ENABLED` | `true` | Bangumi 搜索开关 |
| `TMDB_API_KEY` | 空 | 填了才启用 TMDB 兜底 |
| `IMAGE_TAG` | `latest` | compose 使用的 GHCR 镜像 tag |

`PUID`/`PGID` 必须与宿主机目录属主一致，否则容器写 `data/`、`session/`、`downloads/` 会失败。

## 构建 / 运行 / 打包

### 构建

```bash
# 源码构建
docker compose build

# 或直接构建镜像
docker build -t ghcr.io/ban-sky/tg-anime-bot:local .
```

### 运行

```bash
docker compose up -d
docker compose ps
docker compose logs -f animebot
```

单次命令（不常驻）：

```bash
docker compose run --rm animebot python -m animebot --check
docker compose run --rm animebot python -m animebot --version
```

### 打包 / 发布

发布镜像由 GitHub Actions 完成，见 `.github/workflows/release.yml`：

```bash
git tag v0.1.0
git push origin v0.1.0
```

推送 tag 后会构建 `linux/amd64` + `linux/arm64` 镜像并推送到
`ghcr.io/ban-sky/tg-anime-bot`，同时创建 GitHub Release。首次发布后，需要到
GitHub 仓库 → Packages 把该容器包可见性设为 public（或在服务器上 `docker login ghcr.io`）。
不想用 GHCR 时，直接在服务器 `docker compose up -d --build` 即可。

## 开发与测试

```bash
python -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest -q
```

CI 在 `.github/workflows/ci.yml`：ruff、pytest、`docker compose config`、镜像构建与
`--check` 冒烟。测试不访问真实 Telegram / qBittorrent / Bangumi，全部使用本地假服务。

## 运维

详细步骤见 [`docs/OPERATIONS.md`](docs/OPERATIONS.md)：养号日历、冷却恢复、会话失效、
qB 排障、磁盘与权限、备份/升级/回滚。

## 安全

- 不要把 `.env`、`session/`、`data/` 提交到 Git；`.gitignore` 已覆盖。
- qB WebUI 默认只绑定 `127.0.0.1`；不要直接暴露到公网。
- Bot 只响应 `ADMIN_USER_ID`；换人使用需同时更换 token 与管理员 ID。
- 会话文件等同于账号登录态，泄露后立即在 Telegram「设备」里踢掉并重新登录。
- 日志中的 Bot token 会被 `redact()` 替换；仍建议限制日志访问权限。

## 已知限制

- 频道文件 >2GB 无法通过 MTProto 下载（Telegram 账号级限制），请用磁力/直链。
- 刮削只补标题/年份/季集，不做逐集匹配；识别不到会落到 `_未识别/`。
- 下载完成后种子保留在 qB 中继续做种，不会自动删除；磁盘清理需手动或自行加计划任务。
- qBittorrent 的下载与媒体目录跨文件系统时，Organizer 会复制而不是硬链接。
- 未实现 `t.me/c`、邀请链接、网盘、字幕选择、多用户。
- “只下动漫”是使用约定，代码不做内容判定。

## 变更记录

见 [`CHANGELOG.md`](CHANGELOG.md)。
