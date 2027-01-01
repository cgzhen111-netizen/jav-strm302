# jav-strm302

一条龙媒体整理 + `.strm` 生成 + 302 播放代理，单容器运行。

把云盘里按番号组织的媒体库（`<字母>/<番号>/<视频>`）处理成 Emby / Kodi
可直接浏览播放的 `.strm` 库：分类建夹 → 海报 / folder 图 → 字幕 →
生成 `.strm` → 落回云盘 `JavStrm/` → 刷新 Emby。播放时 `.strm` 指向本服务，
服务用播放器自己的 User-Agent 现取 115 直链并 302 到 CDN，视频流不经过本机中转。

> **私人定制 · 娱乐版 · 不维护**
>
> 这是为个人家庭媒体库私人定制的娱乐项目，公开仅供参考学习。
> 不保证可用性、兼容性或安全性，不接受功能请求，不承诺修复问题，
> 不维护、不更新、不答疑。拿去用请自行评估风险并自担后果，
> 尤其是云盘账号风控、直链失效与数据误删风险。
>
> 仅用于整理你自己有权使用的媒体文件。本项目不提供任何媒体资源、账号或直链。

## 架构

```
115 离线下载 ──notify──▶ jav-strm302 (本项目)
                            │  chain batch: 分类/建夹/海报/字幕/目录
                            │  sync: 115 Open API 取 pick_code（低频限速）
                            ▼
                    JavStrm/<字母>/<番号>/
                      <番号>.strm  poster.jpg  folder.jpg  fanart.jpg
                      <番号>.nfo   <番号>.zh-CN.srt
                            │
              ┌─────────────┴─────────────┐
              ▼                           ▼
        Emby 扫 strm 库              Kodi 文件浏览
        (只本地海报,不刮削)          (认 folder.jpg)
              │ 播放
              ▼
        GET /play/<token>/<番号> ──302──▶ 115 CDN（播放器直连）
```

要点：

- **新片入库后直接处理，不靠定时**：推送下载后调用 `POST /notify-download`，
  等下载完成（默认延迟 1800 秒、多批合并）自动跑 batch chain，
  本批海报 / 字幕上限自动覆盖本批数量。每日定时默认关（`CHAIN_DAILY_ENABLED=0`），
  需要可打开做兜底。
- **海报三件套**：`poster.jpg`（Emby）、`folder.jpg`（Kodi 未刮削文件浏览只认它）、
  `fanart.jpg`（背景），跟 `.strm` 同目录。
- **LTX 海报优先**：配置 `LTX_BASE_URL` 后，海报步先取详情页
  `{LTX_BASE_URL}/movie/<番号>` 的 `cover` 图（番号后缀归一化、校验番号一致），
  整图做 `fanart.jpg`、裁右侧竖版做 `poster.jpg`/`folder.jpg`；
  取不到再已有图裁剪、最后 ffmpeg 截帧兜底。并发 1、间隔 `LTX_INTERVAL`
  秒（默认 2），403/429 立停不重试，attempted 记录防重复请求。
  全量替换已有海报：`poster_auto.py --ltx-replace`。
- **低频防风控**：115 API 列表 1 次/1.2 秒、取直链 1 次/3.5 秒、上传并发 1 间隔 1.2 秒；
  遇到 403 / 770004 立即停、不重试。不要调低间隔去冲量。
- **直链绑 UA**：115 直链强绑定请求时的 User-Agent，所以播放代理必须用
  调用方（播放器 / Emby）的 UA 现取直链，不能预生成裸直链 `.strm`。
- **Emby 只刷 strm 库**：定向刷新名字以 `JavStrm` 开头的库，绝不全库刷新。

## 前置条件

- Docker / Docker Compose
- 115 账号 + Open API 授权（`data/115_tokens.json`，见下）
- 云盘挂载工具（如 CloudDrive2）把 115 挂到本机目录：
  - 库根目录（只读即可）→ 容器 `/jav`，结构 `<字母>/<番号>/...`
  - 云盘根目录（读写，用于落 `JavStrm/`）→ 容器 `/cd2`
- Emby（可选）：一个指向 strm 目录的媒体库，关闭刮削、只用本地海报
- 反向代理（可选）：把本服务 8901 端口映射成 `PROXY_BASE` 的域名

## 快速开始

```bash
cp .env.example .env
# 编辑 .env：PROXY_BASE、JAV_CID、EMBY_HOST/EMBY_API_KEY、三个 *_HOST_DIR
mkdir -p data
# 把你的 115 Open API token 放到 data/115_tokens.json（格式见下，权限 600）
chmod 600 data/115_tokens.json
docker compose up -d --build
curl http://127.0.0.1:8901/health
```

`data/115_tokens.json` 格式（通过 115 Open 平台 device-code 扫码授权获得，
本项目不内置任何账号）：

```json
{"access_token": "...", "refresh_token": "..."}
```

注意：refresh_token 刷新会轮换，同一份授权只能由一个主人刷新；
多处共用同一份 token 会互相踢失效。用前先同步最新一份。

首次全量：

```bash
# 1) 导出目录 catalog.csv（扫 /jav）
docker compose exec jav-strm302 python3 /app/chain/export_jav_catalog.py
# 2) 先小批验证（test 模式生成 10 部到 /strm/test）
curl -X POST 'http://127.0.0.1:8901/sync?mode=test&limit=10'
# 3) 确认能播后全量
curl -X POST 'http://127.0.0.1:8901/sync?mode=full'
```

全量 sync 完成后自动把 `.strm` + 海报 / 字幕 / nfo 上传到云盘 `JavStrm/`
（`AUTO_UPLOAD=1`），校验通过后删本地副本并转增量直落云盘。

## 接口

管理接口仅私有 IP 可调用（隧道 / 反代来源不算私有）。

| 接口 | 说明 |
|---|---|
| `GET /health` | mapping 数、sync / upload / chain / pending 状态 |
| `GET /play/<token>/<番号>` | 用调用方 UA 现取直链，302 到 CDN；HEAD 本地应答供 Kodi 探测 |
| `POST /sync?mode=test\|full&limit=N` | 生成 `.strm` + 复制海报字幕，断点续跑 |
| `POST /upload115` | 手动把本地 strm 目录落云盘 `JavStrm/` |
| `POST /chain?mode=batch\|nightly\|full\|check&count=N` | 一条龙：分类 → 建夹 → 海报 → 字幕 → 目录 → sync |
| `POST /notify-download?source=X&count=N&delay=SEC` | 离线推送后通知，延迟合并后自动 batch 处理本批 |
| `POST /cleanup-local?confirm=1` | 校验云盘 strm 数 ≥ 本地后删本地副本 |

## 目录结构

```
app.py                  主服务（sync / upload / chain / play 代理 / notify）
chain/
  classify_jav.py       按番号首字母分类
  tidy_jav.py           散文件建番号夹、整理命名、清垃圾文件（默认只扫近几日）
  poster_auto.py        LTX cover 优先补图（失败已有图/截帧兜底）+ poster/folder/fanart
  export_jav_catalog.py 导出 catalog.csv
  bin/                  docker / ffmpeg shim（可选，调宿主机容器）
scripts/
  upload115.py          独立低频上传脚本
  backlog.sh            海报 / 字幕补漏多轮 runner
data/                   私有状态：token、mapping、catalog（已 gitignore，勿提交）
```

可选步骤：`chain/assrt_sub.py`（字幕站）、`chain/thunder_sub.py`、
`chain/translate_titles_zh.py`、外部刮削容器（`SCRAPER_CONTAINER`）
不在本仓库内——脚本不存在时 chain 自动跳过该步，不阻塞主流程。
把你自己的实现放进 `chain/` 即可被调用（参数见 `app.py` 的 `run_chain`）。

## 配置

见 `.env.example`，全部配置走环境变量，代码里没有写死的个人域名 / IP / 文件夹 ID。

## 安全

- `.strm` 里带 play token（首次启动自动生成到 `data/play_token.txt`），
  拿到 `.strm` 的人就能播——不要公开分享你的 `JavStrm` 目录或 strm 文件。
- 管理接口只认私有 IP；反代时不要把 `/sync`、`/chain`、`/notify-download`
  暴露到公网。
- `data/`、`.env` 已在 `.gitignore` 中；提交前再跑一遍密钥扫描。

## License

MIT，见 [LICENSE](LICENSE)。

## 常见问题

### strm 多久更新同步一次？

不定时，事件触发。推送离线下载后调用 `POST /notify-download`，
默认延迟 1800 秒等下载完成、多批合并，然后 batch chain 一次处理本批：
分类建夹 → 海报 / folder → 字幕 → 生成 strm 落回云盘 → 刷新 Emby。
没新片就不跑。每日定时默认关（`CHAIN_DAILY_ENABLED=0`），
需要兜底可打开，或手动 `POST /chain?mode=batch&count=N`。

### strm 失效了怎么办？

strm 本身不会过期：里面存的是播放代理地址 + 番号，不是 115 直链，
播放时服务用播放器 UA 现取直链并 302，所以没有直链过期问题。
播不了通常是这几种，分别处理，不用全量重做：

- 容器没跑 / 反代不通：重启容器，查 `GET /health`
- 115 授权过期：刷新 token（多处共用同一份会互相踢，见上）
- 文件被移动或删除：重新跑一次 sync 重新生成对应 strm
- 代理域名变了：改 `PROXY_BASE` 后重新 sync 生成 strm
