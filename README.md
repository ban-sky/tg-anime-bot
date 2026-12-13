# tg-anime-bot

个人自用的 Telegram 番剧下载 Bot：公开频道链接 → 磁力 / 直链 / 频道文件 →
qBittorrent 或 MTProto → 识别改名 → 硬链接进 Jellyfin 库。

> 仅用于个人学习与备份。下载源与频道由使用者自行负责。

## 状态

M0：项目骨架与 CI。功能按 M1–M4 逐步落地，详见 `docs/design.md`。

## 快速开始

```bash
cp .env.example .env      # 至少填 BOT_TOKEN、ADMIN_USER_ID
docker compose up -d --build
docker compose logs -f animebot
```

## 开发

```bash
pip install -e ".[dev]"
ruff check .
pytest -q
```

完整部署、养号时间线与运维说明见 `README` 后续章节与 `docs/`。
