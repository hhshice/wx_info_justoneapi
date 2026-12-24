# wx_info_justoneapi

给 agent 直接使用的微信公众号文章获取技能：用 **JustOneAPI 发现文章列表**，用 **wechat-crawl-kit 免费读取公众号公开正文**，尽量少买付费接口。

只有两条路线：

1. **指定公众号查最新内容**：JustOneAPI 历史文章 V3 → 免费抓取每篇正文（默认）。
2. **关键词搜索文章**：JustOneAPI 文章搜索 V3（最新排序）→ 返回跨公众号结果；需要文字时可选免费抓正文。

不做数据库、不保存游标、不做跨调用缓存；每次调用都实时请求。没有测试套件，以真实调用结果为准。

## 快速使用

环境：Python 3.10+。

```powershell
python -m pip install -r requirements.txt
```

### 让 agent 直接发现技能

将 [`skills/wechat-info-justoneapi`](skills/wechat-info-justoneapi) 整个目录复制到 DSH 的用户技能目录：

```powershell
New-Item -ItemType Directory -Force "$HOME\.dsh\skills" | Out-Null
Copy-Item -Recurse -Force ".\skills\wechat-info-justoneapi" "$HOME\.dsh\skills\"
```

重启或等技能目录监视器刷新后，agent 的可用技能里会出现 `wechat-info-justoneapi`。也可把技能放在项目根目录的 `.agents/skills/` 或 `.dsh/skills/` 下方（供该项目的 agent 发现）。模型会根据 [`SKILL.md`](skills/wechat-info-justoneapi/SKILL.md) 的说明调用脚本，不需要手工拼 API 请求。

### 凭据

脚本按以下顺序寻找 JustOneAPI token，值只保存在本地，不回显、不写入输出：

1. 环境变量 `JUSTONEAPI_TOKEN`；
2. `--env-file` 指定文件；
3. 技能目录的 `.env`；
4. 当前目录下的 `.env` 或 `wxrss/.env`（方便从原工作区直接调用）。

复制 [`.env.example`](.env.example) 为技能目录的 `.env` 并填写，或在 shell 中设置环境变量。`.env` 已被 git 忽略，切勿提交真实 token。

### 两条命令

```powershell
# 路线1：指定公众号，默认取最新一页并免费抓正文
python ".\skills\wechat-info-justoneapi\scripts\wechat_info.py" account "上海证券报" --pages 1

# 已知 gh_ 原始ID：省去账号搜索（约省 0.25 元）
python ".\skills\wechat-info-justoneapi\scripts\wechat_info.py" account "gh_222a507c7767" --pages 1

# 路线2：搜索关键词，默认只返回一页搜索结果（标题/来源/时间/链接/摘要）
python ".\skills\wechat-info-justoneapi\scripts\wechat_info.py" search "人工智能" --pages 1

# 搜索并免费抓前 10 篇正文
python ".\skills\wechat-info-justoneapi\scripts\wechat_info.py" search "人工智能" --with-content
```

脚本只把 JSON 打到 stdout；stderr 只用于解释器或异常警告。PowerShell 中若需再次消费 JSON：

```powershell
$result = python ".\skills\wechat-info-justoneapi\scripts\wechat_info.py" search "人工智能" | ConvertFrom-Json
$result.articles | Select-Object published_at, account_name, title, url
```

## 常用选项

| 选项 | 作用 |
|---|---|
| `--pages N` | 最多购买 N 页列表，默认 1。每页一次付费请求，返回条数不固定。 |
| `--limit N` | 最多返回 N 篇文章；达到后不再买后续页。 |
| `--no-content` | 仅账号路线；只返回列表，不访问公开文章页。 |
| `--with-content` | 仅搜索路线；开启免费正文抓取，默认抓前 10 篇。 |
| `--content-limit N` | 最多对 N 篇尝试免费抓正文；不影响列表返回。 |
| `--pdf-dir DIR` | 可选：用内置 crawl-kit 的 Playwright 脚本把返回文章导入 PDF。需另行安装 Playwright 和 Chromium。 |
| `--expand-albums` | 可选（账号路线）：对含合集的账号，免费翻同合集文章补充结果。可能增加很多微信公开页请求，不保证覆盖全号历史。 |
| `--api-delay` / `--fetch-delay` / `--timeout` | 调节请求节流与超时；默认 0.35s / 0.5s / 40s。 |

### 传入账号的几种方式

- 公众号显示名称：`"上海证券报"` → 花一次账号搜索请求（0.25 元）精确定位。
- `gh_...`：直接作为原始 ID 调历史文章接口，不再搜账号。
- `wxid:shzqbwx`：直接作为微信号/ID 传入，不再搜账号。
- `https://...` 公众号文章链接：先免费抓文章页提取 `gh_` 与名称，不再搜账号。

账号名搜索只接受**唯一完全同名**的结果；无匹配或多个同名会返回 `error.candidates`，不会猜。上次返回的 `account.wx_user`（`gh_...`）或 `account.wx_id` 可在下一次直接使用，但脚本自己不持久化。

## 返回结构

成功示例（省略正文长文本）：

```json
{
  "ok": true,
  "mode": "account",
  "account": {"name": "上海证券报", "wx_id": "shzqbwx", "wx_user": "gh_222a507c7767", "wx_biz": "MjM5MDIwNDEyMg=="},
  "pagination": {"pages_fetched": 1, "stop_reason": "max_pages", "has_more": true, "pages": []},
  "articles": [
    {
      "id": "MjM5MDIwNDEyMg==|2651284134|1|d662...",
      "title": "…",
      "account_name": "上海证券报",
      "published_at": "2026-12-14 14:07:24",
      "url": "http://mp.weixin.qq.com/s?...",
      "source": "justoneapi_account_history",
      "content": {"status": "ok", "text": "…", "chars": 1234, "extractor": "wechat-public-html#js_content"}
    }
  ],
  "content": {"attempted": 15, "status_counts": {"ok": 15}, "method": "wechat-crawl-kit free public page", "paid_detail_requests": 0},
  "paid": {"pricing_snapshot": "2026-12-11", "currency": "CNY", "counts": {"account_history": 1}, "requests_sent": 1, "cost_estimate_cny": 0.15, "calls": [], "note": "按本地价目表估算，不等于实际扣费；已发出的失败请求也计入估算。"}
}
```

- 账号路线 `source`：`justoneapi_account_history`；可选合集补充：`wechat_free_album`（`published_date_only: true`，只到日期精度）。
- 搜索路线 `source`：`justoneapi_keyword_search`，比账号路线多一个 `summary` 字段。
- 文章 `id` 用 `__biz|mid|idx|sn` 去重，不拿易变的 `chksm`、`scene` 等参数判重。
- `content.status`：`ok`；或 `not_requested`、`verification_required`（微信验证码/拦截页）、`fetch_failed`、`content_missing`、`empty_content`。某篇正文失败不影响其他文章。
- 失败：`ok: false`，`error.code` / `error.message`。付费相关错误不自动重试，避免重复扣费。

## 成本口径与边界

价格是本仓保存的 **2026-12-11 价目表快照**，仅对应“每发一次请求”的标价估算，不是实时账单，也不代表服务商当前价格。

| 动作 | 单次请求估算 |
|---|---:|
| 历史文章 V3（指定账号列表） | 0.15 元 |
| 文章搜索 V3（关键词列表） | 0.25 元 |
| 账号搜索 V3（仅名称定位时，一次调用内只搜一页） | 0.25 元 |
| 免费公开正文 / 合集 / PDF | 不经过 JustOneAPI，不产生付费请求 |

省钱做法已经固化在默认值里：

- 默认只买 1 页，关键词路线默认不抓正文，账号路线默认免费抓正文；
- 拿到 `gh_` 或文章链接就免费识别账号，不再重复买账号搜索；
- 默认完全不调用付费正文接口；正文只走公开文章页，失败就标状态；
- 同样结果按文章 ID 在本进程内去重；每页最多一次付费请求，不自动重试。

边界：

- **无数据库/无跨调用记忆**：下一次调用重新请求、重新买页。要在一次调用里取更早文章用 `--pages N`；`pagination.has_more` 只是提示还有更多页，脚本不保存游标。
- 关键词搜索是跨公众号发现，可能混入相关账号之外的来源，不保证搜全；固定跟号用 `account` 路线。
- 免费公开页会受验证码/限流影响；账号页实测也有部分链接被拦。被封只影响该篇正文，列表仍返回。
- 免费合集只覆盖文章页暴露的合集；它不能证明或替代全号历史。对《上海证券报》的抽样文章没有合集；对运营合集的账号才有补充价值。
- PDF 只适合阅读/打印；历史上公众号字体子集会让 PDF 抽取的中文文字层不可靠。需要可检索正文请用 `content.text`。
- 不绕过登录、验证码或访问限制。

## 目录

```text
skills/wechat-info-justoneapi/
  SKILL.md                         agent 使用说明（技能入口）
  scripts/wechat_info.py           两条路线、费用记录、正文抽取、JSON 输出
  scripts/vendor/wechat_album.py   原 wechat-crawl-kit 的合集抓取（未改动）
  scripts/vendor/wechat_to_pdf.py  原 wechat-crawl-kit 的 PDF 导出（未改动）
requirements.txt
.env.example
.gitignore
```

内置的 `scripts/vendor/` 使这个仓库可独立使用原 `wechat-crawl-kit` 的免费抓取能力；来源和改动说明见 [`scripts/vendor/README.md`](skills/wechat-info-justoneapi/scripts/vendor/README.md)。本仓库没有修改原 `wechat-crawl-kit` 目录，也没有把 API key 写进仓库。
