# 运维手册

面向单机、单管理员部署。所有命令默认在仓库根目录执行。

## 1. 日常检查

```bash
docker compose ps
docker compose logs --tail=100 animebot
```

Telegram 内：

- `/health`：账号阶段、今日读/下载次数与流量、连续失败数、冷却截止时间。
- `/status`：进行中的任务与进度。
- `/cancel <id>`：取消排队或下载中的任务；已下载的分片保留为 `.part`，可续传。

## 2. 养号日历

| 天 | 阶段 | userbot | 行为 |
| --- | --- | --- | --- |
| D0–D14 | 静养 | 不启动 | 只允许磁力/直链；频道文件会被拒绝 |
| D15–D28 | 试跑 | 启动 | 3 读/天、1 下载/天、单文件 ≤200MB |
| D29+ | 正式 | 启动 | 5 读/天、5 下载/天、单文件 ≤2048MB |

- 起点是 `.env` 的 `ACCOUNT_CREATED_AT`（UTC 日期）。
- 改日期会直接改变阶段；**不要把日期改早来提前试跑**。
- 阶段由代码硬编码，`.env` 没有“强制正式期”开关；这是故意的。
- 静养期内不要用手机/桌面客户端登录小号，也不要加频道、发言。
- 第 15 天首次登录后，先手动发一条频道链接观察 `/health`，不要一次塞多个任务。

## 3. 配额、冷却与恢复

常见报错：

| 报错 | 含义 | 处理 |
| --- | --- | --- |
| `养号期...` | 阶段未到 | 等日期，或核对 `ACCOUNT_CREATED_AT` |
| `今日读取次数已用完` | 达到 3/5 次 | 次日 `QUOTA_TZ` 零点重置 |
| `今日下载次数已用完` | 达到 1/5 次 | 次日重置；磁力/直链不受此限 |
| `文件 ...MB 超过当前阶段上限` | 频道文件过大 | 改用磁力/直链，或等正式期（≤2GB） |
| `账号冷却中（至 ...）` | 连续失败 3 次 / FloodWait >1h | 等冷却结束；先排查原因 |
| `今日流量已达 15GB` | userbot 日流量上限 | 次日重置；qB 流量不计入 |

冷却会写入 SQLite，重启不会丢；到期后自动失效，不需要手动清库。
若确认是误判（例如代理抖动导致连续失败），可以停 bot 后删掉冷却记录：

```bash
docker compose stop animebot
docker compose run --rm animebot python -c "import sqlite3; c = sqlite3.connect('/data/state.db'); c.execute('UPDATE cooldowns SET active = 0 WHERE active = 1'); c.commit(); c.close()"
docker compose start animebot
```

不推荐频繁手动清冷却；连续失败通常意味着代理/会话/频道有问题。

## 4. 会话失效（AuthKeyUnregistered / UserDeactivated）

表现：任务失败并提示“账号会话失效，请运行 animebot-login 重新登录”，
userbot 立即停用，后续频道任务直接失败。

处理：

```bash
docker compose run --rm animebot animebot-login --phone +8613800000000
docker compose restart animebot
```

若账号被限制/封禁，先停止一切自动化，按 Telegram 提示申诉；不要频繁重登。

## 5. qBittorrent

- WebUI：`http://127.0.0.1:8081`（可用 `QBIT_WEBUI_PORT` 改端口），只绑定本机。
- 首次密码：`docker compose logs qbittorrent | grep -i "temporary password"`。
- `.env` 的 `QBIT_PASSWORD` 必须与 WebUI 实际密码一致，否则 Bot 日志出现
  `qBittorrent 登录失败`，任务会重试 3 次后失败。
- qB 的保存路径必须是 `/downloads/anime`（容器内），对应宿主机 `${DOWNLOADS_DIR}/anime`。
- 种子的下载目录与 `MEDIA_DIR` 若不在同一文件系统，Organizer 会复制而不是硬链接。
- 下载完成后种子保留做种；磁盘紧张时在 qB 里手动删除种子/文件，或加清理脚本。

## 6. 目录、权限与磁盘

```bash
ls -ld data session downloads media
id
```

- `PUID`/`PGID` 与目录属主不一致会导致 `Permission denied`；改 `.env` 后
  `docker compose up -d` 重建。
- 硬链接检查：`stat -c '%d %i' downloads/anime/... media/动漫/...`，设备号与 inode 相同才是硬链接。
- 磁盘：`df -h`、`du -sh downloads/* media/*`。qB 下载与媒体库双份占用时优先检查是否跨盘。
- `_未识别/` 会持续增长，定期人工整理或删除。

## 7. 日志

```bash
docker compose logs -f animebot          # 全部
docker compose logs --tail=200 animebot
docker compose logs -f qbittorrent
```

日志级别默认 INFO，暂不支持通过环境变量调整。日志中的 Bot token 已做脱敏。

## 8. 备份

需要备份：

- `data/`（`state.db`：任务、配额、冷却）
- `session/`（Telegram 登录态，敏感）
- `.env`（token、代理、路径）
- `qbittorrent/`（qB 配置，可选）
- `media/`（媒体库，按需）

在线备份 SQLite 建议先停 Bot：

```bash
docker compose stop animebot
tar czf backup-$(date +%F).tar.gz data session .env qbittorrent
docker compose start animebot
```

## 9. 恢复

```bash
docker compose down
tar xzf backup-YYYY-MM-DD.tar.gz
docker compose up -d
```

恢复后 `/status` 应能看到旧任务；`FETCHING/DOWNLOADING` 的任务会自动回到
`QUEUED` 并重新开始（`.part` 文件存在时会续传）。

## 10. 升级与回滚

升级（GHCR 镜像）：

```bash
# .env 里 IMAGE_TAG 改成新版本，例如 v0.2.0
docker compose pull animebot
docker compose up -d
```

升级（源码）：

```bash
git pull
docker compose build
docker compose up -d
```

回滚：

```bash
# 镜像方式：把 IMAGE_TAG 改回旧版本
docker compose pull animebot && docker compose up -d

# 源码方式
git checkout v0.1.0
docker compose build && docker compose up -d
```

数据库使用 `CREATE TABLE IF NOT EXISTS`，升级不删数据；跨大版本前仍建议先备份。

## 11. 常见故障

| 现象 | 排查 |
| --- | --- |
| Bot 不回复 | `docker compose logs animebot`；`--check`；token/代理；`ADMIN_USER_ID` 是否正确 |
| `--check` 报目录不可写 | `PUID/PGID`、目录权限、`MEDIA_DIR` 挂载 |
| qB 登录失败 | `QBIT_PASSWORD` 与 WebUI 不一致；`QBIT_URL` 是否指向 `qbittorrent:8080` |
| 磁力一直“等待元数据” | 种子无做种/被墙；qB 里看 tracker；换源 |
| 下载停滞 | 默认 30 分钟无进度失败；检查磁盘、连接数、tracker |
| 硬链接变成复制 | 下载与媒体目录不在同一挂载/文件系统 |
| 频道任务提示未启动 | 静养期、未登录、`ACCOUNT_ENABLED=false`、API 凭证缺失；看 `/health` 与日志 |
| 中文名乱码/文件名奇怪 | Organizer 清洗规则；可手动改名后放入媒体库，或调整 `organizer.py` |
| 磁盘满 | qB 做种文件 + 媒体库双份；清 `downloads`/`_未识别`；确认硬链接 |

## 12. 安全事件

- 怀疑 token 泄露：BotFather `/revoke`，更新 `.env`，重启。
- 怀疑 session 泄露：Telegram 设置 → 设备 → 终止该会话；删除 `session/*.session`；
  重新 `animebot-login`。
- qB WebUI 泄露：改密码，确认端口只绑 `127.0.0.1`，不要做公网端口映射。
