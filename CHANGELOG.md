# Changelog

## [0.1.0] - 2026-12-13

首个可部署版本。

### Added

- Telegram Bot（aiogram 3）：管理员白名单、`/start`、`/help`、`/status`、`/health`、`/cancel`。
- 链接解析：公开频道消息、磁力（hex/base32 infohash）、匿名 HTTP(S) 直链；拒绝私有频道与邀请链接。
- AccountGuard：静养/试跑/正式三阶段、日读取/下载/流量配额、单文件上限、2 秒请求间隔、
  连续失败与 FloodWait 熔断、冷却持久化。
- qBittorrent Web API 客户端：磁力添加、元数据等待、进度、限速、停滞检测、删除。
- Telethon userbot：养号门控、代理（socks5/MTProxy）、频道文件解析与断点续传、会话失效停用。
- 匿名直链下载：Range 续传、限速、取消、进度。
- Organizer：标题清洗、季集识别、`名称 (年份)/Season NN/名称 SxxExx` 命名、硬链接/跨盘复制、`_未识别`。
- 刮削：Bangumi 优先，TMDB 可选兜底。
- SQLite 状态机与重启恢复；任务去重。
- Docker Compose：Bot + 内置 qBittorrent，共享下载卷，qB 健康检查。
- GitHub Actions：ruff、pytest、Compose 配置校验、镜像构建与 `--check` 冒烟。
- GHCR 多架构发布工作流（tag 触发）与 GitHub Release。
- README、运维手册、配置样例。

### Known limitations

- 频道文件受 Telegram 2GB 限制；仅支持公开频道。
- 不做网盘、多用户、Web 后台、字幕筛选、自动清理做种。
