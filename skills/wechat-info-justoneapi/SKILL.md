---
name: wechat-info-justoneapi
description: 实时获取微信公众号文章：按指定公众号查最新文章和正文，或按关键词搜索跨公众号文章。用户要查公众号最新推文、微信公众号文章、微信文章正文或关键词相关微信文章时使用。JustOneAPI 只负责付费发现列表，wechat-crawl-kit 负责免费读取公开正文、可选 PDF 和合集补充。
---

# 微信公众号文章获取

使用本技能目录中的 `scripts/wechat_info.py`，不要自己拼 JustOneAPI 请求。脚本向 stdout 输出一个 JSON 对象；agent 读取其中的 `articles`、`content`、`paid` 和 `error`。

下文 `<skill-dir>` 指加载技能时给出的技能目录。命令示例用 `python`，shell 为 PowerShell 时可直接运行；路径有空格时保留引号。

## 选择路线

### 路线 1：指定公众号查最新内容

用户给出公众号名称、微信号、`gh_` 原始 ID、账号资料链接或文章链接，并且想看该号最新文章/最新文章文字时：

```powershell
python "<skill-dir>/scripts/wechat_info.py" account "上海证券报" --pages 1
```

默认行为：买 1 页历史文章（实测约 13–19 篇），并逐篇尝试从微信公开页免费取正文。正文在每篇的 `content`：

- `status: ok`：`text` 是正文纯文本；
- `status: verification_required` / `fetch_failed` / `content_missing` / `empty_content`：只有该篇免费正文失败，文章列表仍然有效；如实告诉用户失败状态，不自动调用付费正文接口。

常用变化：

- 用户只要标题、时间、链接：加 `--no-content`。
- 用户说“最新 5 篇”：加 `--limit 5`。页面按请求计费，一页可能有十几篇，取前 5 篇仍花 1 次列表请求。
- 用户要更多/更早文章：加 `--pages N`（N 为最大购买页数）。每多一页会多一次付费请求。
- 只想先看一部分正文：`--content-limit N`（免费抓取篇数上限，不影响返回的列表篇数）。
- 用户明确要 PDF：加 `--pdf-dir "输出目录"`。
- 用户明确要看同账号合集里的更多历史文章：加 `--expand-albums`。这会额外访问许多微信公开页面；只有账号确实运营合集才有收益，不代表全量历史。

账号参数优先用标识，节省账号搜索费：

- `gh_...`：作为原始 ID 直接查，不再调用账号搜索；
- `wxid:微信号`：直接使用已知微信号；
- 一篇文章链接：先免费读文章页提取 `gh_`，也不再调用账号搜索；
- 普通文本：当作公众号名称，会花一次账号搜索请求（约 0.25 元）；只在名称完全匹配且唯一时继续，找不到或同名歧义会返回候选，不要猜。

结果里的 `account.wx_user`（`gh_...`）或 `account.wx_id`（账号结果里带 `wxid:` 前缀使用）可直接用于下一次调用。这是普通结果交接，不是数据库。

### 路线 2：搜索关键词返回文章

用户给关键词、想发现相关公众号文章时：

```powershell
python "<skill-dir>/scripts/wechat_info.py" search "人工智能" --pages 1
```

默认行为：调用文章搜索 V3、按最新排序买 1 页，返回跨公众号结果，每篇有 `title`、`account_name`、`published_at`、`url`、`summary`、`id`。默认不抓正文，避免为一个关键词立刻访问几十个公开页面。

- 用户明确也要正文文字：加 `--with-content`，默认只免费抓前 10 篇；可用 `--limit N` 限定总结果数，或 `--content-limit N` 单独限定正文篇数。
- 搜索结果可能混入其他公众号，也不保证搜全；适合按主题发现。用户要可靠跟一个指定账号，用 `account` 路线，不要把关键词搜索冒充该号全量列表。
- `--pages N` 可买更多搜索页，每页约 0.25 元；没有明确要求不要自行增加。

## 付费与实时约束

- 每次调用实时请求 JustOneAPI，进程结束即忘；无数据库、无跨调用缓存、无保存游标。
- 默认 `--pages 1`。不要在用户没要求更多时加页、反复查询或加 `--expand-albums`。
- 付费请求只发一次，超时/网络错误不自动重试。输出 `paid.counts`、`paid.requests_sent` 和 `paid.cost_estimate_cny` 是本次估算；可以简明告诉用户本次用了几次付费请求。
- 价格快照为 2026-12-11 的本地表：账号搜索 V3 约 0.25 元/次、历史文章 V3 约 0.15 元/页、关键词搜索 V3 约 0.25 元/页。正文免费优先，不使用付费正文接口。
- token 从环境变量 `JUSTONEAPI_TOKEN` 或本地 `.env` 读取。不要打印、复述或保存 token，不要把 `.env` 提交到 git。

## 输出与失败处理

- 成功时 `ok: true`。`articles` 是最终文章数组，`account`（仅账号路线）、`pagination`、`content`、`paid` 给出上下文。
- 每条文章 `id` 为跨接口去重用的 `__biz|mid|idx|sn`（无法解析时用 `urlsha1:` 前缀）。
- `pagination.has_more` 只表示本次是否还有更早页可买；脚本不保存游标，要继续只能下一次调用用更大的 `--pages`（会重新从最新页开始，实时请求）。
- 整体失败时 `ok: false`，读取 `error.code`、`error.message`；`account_not_found` / `ambiguous_account` 的 `error.candidates` 是候选账号，不要自行猜一个。
- 正文失败是单篇的局部状态，不影响整体 `ok: true`。免费公开页遇到验证码是上游限制，报出失败即可，不要尝试绕过。
