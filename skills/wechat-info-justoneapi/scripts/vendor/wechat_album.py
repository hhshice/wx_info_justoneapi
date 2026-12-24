# -*- coding: utf-8 -*-
"""给一条公众号文章链接，找出它所在「合集」里的全部文章链接。

原理：文章页 HTML 里有 __biz（公众号 ID）和 album_id（合集 ID），
再调微信公开的合集接口 appmsgalbum 逐页取回文章列表。不需要登录、不需要 Cookie。

跑法：
  python wechat_album.py <文章链接>
  python wechat_album.py <文章链接> --out urls.txt
  python wechat_album.py --biz MzA3MTg3MDcxOA== --album-id 3945832333374357512
  python wechat_album.py <文章链接> --json

退出码：0 成功；2 参数/链接有问题；3 文章不属于任何合集；4 被拦截或接口报错。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from html import unescape
from urllib.parse import parse_qs, unquote, urlparse

import requests

# ── 参数区：会变的东西全在这 ─────────────────────────────
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
API = "https://mp.weixin.qq.com/mp/appmsgalbum"
TIMEOUT = 30              # 单次请求超时（秒）
PAGE_SIZE = 20            # 合集接口每页条数，微信上限一般 20
MAX_PAGES = 100           # 防止死循环
REQUEST_DELAY = 0.5       # 翻页间隔（秒），别打太快
BLOCK_MARKERS = ("环境异常", "请在微信客户端打开", "访问过于频繁")
# ────────────────────────────────────────────────────────


def fetch_html(url: str) -> str:
    r = requests.get(url, headers={"User-Agent": UA, "Referer": "https://mp.weixin.qq.com/"},
                     timeout=TIMEOUT)
    r.raise_for_status()
    html = r.content.decode("utf-8", errors="replace")
    for marker in BLOCK_MARKERS:
        if marker in html:
            raise RuntimeError(f"被微信拦截：{marker}（换 --headed 的思路不适用于本脚本，"
                               f"可稍后重试或换网络）")
    return html


def extract_biz(url: str, html: str) -> str:
    """__biz 优先从 URL 取；短链 /s/xxx 的 URL 里没有，就从 HTML 的 __biz= 链接取。"""
    q = parse_qs(urlparse(url).query)
    if q.get("__biz"):
        return q["__biz"][0]
    m = re.search(r'[?&]__biz=([A-Za-z0-9+/=%]+)', html)
    if m:
        return unquote(m.group(1))
    m = re.search(r'(?:window\.|var\s+)biz\s*=\s*["\']([^"\']+)', html)
    if m:
        return m.group(1)
    return ""


def extract_album_ids(html: str) -> list[str]:
    """页面里出现的合集 ID。普通文章没有合集时返回空列表。"""
    ids: set[str] = set()
    for m in re.finditer(r'getalbum[^"\'\s<>]*?[?&]album_id=(\d+)', html):
        ids.add(m.group(1))
    for m in re.finditer(r'album_?[Ii]d\s*[:=]\s*["\']?(\d{5,})', html):
        ids.add(m.group(1))
    return sorted(ids)


def extract_var(html: str, name: str) -> str:
    m = re.search(r'var\s+%s\s*=\s*(?:htmlDecode\()?["\'](.*?)["\']' % name, html, re.S)
    return unescape(m.group(1)).strip() if m else ""


def list_album(biz: str, album_id: str, delay: float) -> tuple[dict, list[dict]]:
    """翻页取回一个合集的全部文章，返回 (合集信息, 文章列表)。"""
    params = {
        "action": "getalbum",
        "__biz": biz,
        "album_id": album_id,
        "count": str(PAGE_SIZE),
        "f": "json",
    }
    meta: dict = {}
    items: list[dict] = []
    seen: set[tuple[str, str]] = set()

    for page in range(1, MAX_PAGES + 1):
        r = requests.get(API, params=params, timeout=TIMEOUT,
                         headers={"User-Agent": UA, "Referer": "https://mp.weixin.qq.com/"})
        r.raise_for_status()
        try:
            data = r.json()
        except ValueError:
            raise RuntimeError("合集接口返回的不是 JSON（可能被拦截）：" + r.text[:120])

        base = data.get("base_resp") or {}
        if base.get("ret") != 0:
            raise RuntimeError(f"合集接口 ret={base.get('ret')}（{base.get('errmsg', '')}）")

        resp = data.get("getalbum_resp") or {}
        if not meta:
            meta = resp.get("base_info") or {}
        page_items = resp.get("article_list") or []

        for it in page_items:
            key = (str(it.get("msgid", "")), str(it.get("itemidx", "")))
            if key in seen:
                continue
            seen.add(key)
            items.append(it)

        if resp.get("continue_flag") != "1" or not page_items:
            break
        # 翻页游标 = 上一页最后一条
        params = {**params,
                  "begin_msgid": page_items[-1]["msgid"],
                  "begin_itemidx": page_items[-1]["itemidx"]}
        time.sleep(delay)
    else:
        print(f"⚠ 达到 MAX_PAGES={MAX_PAGES}，可能还有更多文章", file=sys.stderr)

    items.sort(key=lambda x: int(x.get("create_time") or 0))
    return meta, items


def date_of(item: dict) -> str:
    ts = int(item.get("create_time") or 0)
    return time.strftime("%Y-%m-%d", time.localtime(ts)) if ts else ""


def main() -> int:
    ap = argparse.ArgumentParser(description="找出一篇公众号文章所在合集的全部文章链接")
    ap.add_argument("url", nargs="?", help="任意一篇公众号文章链接（长链或 /s/ 短链）")
    ap.add_argument("--biz", help="公众号 __biz（已知时可直接给，跳过抓文章页）")
    ap.add_argument("--album-id", help="合集 album_id（已知时可直接给）")
    ap.add_argument("--out", help="把链接按行写入这个文件，可直接喂给 wechat_to_pdf.py")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    ap.add_argument("--delay", type=float, default=REQUEST_DELAY, help="翻页间隔秒数")
    args = ap.parse_args()

    biz = args.biz or ""
    album_ids: list[str] = [args.album_id] if args.album_id else []
    account = ""
    article_title = ""

    if args.url:
        try:
            html = fetch_html(args.url)
        except Exception as e:
            print(f"抓文章页失败：{e}", file=sys.stderr)
            return 4
        biz = biz or extract_biz(args.url, html)
        album_ids = album_ids or extract_album_ids(html)
        account = extract_var(html, "nickname") or extract_var(html, "nick_name")
        article_title = extract_var(html, "msg_title") or extract_var(html, "title")
    elif not (biz and album_ids):
        ap.print_help()
        return 2

    if not biz:
        print("找不到 __biz：链接可能不是公众号文章，或页面结构变了。", file=sys.stderr)
        return 2

    if not album_ids:
        print(f"这篇《{article_title or '（标题未取到）'}》（{account or '公众号未取到'}）不属于任何合集。\n"
              f"  __biz: {biz}\n"
              "合集接口拿不到它的同号其他文章。可换的路线：\n"
              "  1) 本机微信里该公众号的推送记录（需要 Windows + 登录微信 + 读库，见 README 路线二）\n"
              "  2) 按标题搜索 mp.weixin.qq.com 直链，再逐篇用本脚本\n"
              "  3) 换一篇同公众号、属于合集的文章再跑", file=sys.stderr)
        return 3

    all_rows: list[dict] = []
    for album_id in album_ids:
        try:
            meta, items = list_album(biz, album_id, args.delay)
        except Exception as e:
            print(f"合集 {album_id} 抓取失败：{e}", file=sys.stderr)
            return 4
        album_title = meta.get("title", "")
        nickname = meta.get("nickname") or account
        count = meta.get("article_count", len(items))
        print(f"《{nickname}》合集「{album_title}」：接口称 {count} 篇，实取 {len(items)} 篇"
              f"（album_id={album_id}）", file=sys.stderr)
        for it in items:
            all_rows.append({"date": date_of(it), "title": unescape(it.get("title", "")),
                             "url": it.get("url", ""), "album": album_title})

    # 多合集时按 URL 去重
    dedup: dict[str, dict] = {}
    for row in all_rows:
        dedup.setdefault(row["url"], row)
    rows = sorted(dedup.values(), key=lambda x: x["date"])

    if args.json:
        print(json.dumps({"biz": biz, "account": account or rows[0].get("album", ""),
                          "count": len(rows), "rows": rows}, ensure_ascii=False, indent=1))
    else:
        print(f"共 {len(rows)} 篇：")
        for row in rows:
            print(f"{row['date']} | {row['title']}\n           {row['url']}")

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(row["url"] + "\n")
        print(f"链接已写入：{args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
