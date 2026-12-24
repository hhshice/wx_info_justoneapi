#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微信公众号信息获取：JustOneAPI 发现文章，crawl-kit 免费读取公开正文。

两条路线：
  account  指定公众号，取最新文章（默认尝试免费抓取正文）
  search   按关键词搜索文章（默认只返回搜索列表，可选用 --with-content 抓正文）

每次调用实时请求；不建数据库、不保存游标、不跨调用缓存。
"""
from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import os
import re
import subprocess
import sys
import time
import warnings
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse, urlunparse

warnings.filterwarnings("ignore", message=r"urllib3 .* doesn't match a supported version")
import requests  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402


SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_DIR = SCRIPT_DIR.parent
VENDOR_DIR = SCRIPT_DIR / "vendor"
if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))

import wechat_album as crawl_album  # noqa: E402  (随仓库内置的 wechat-crawl-kit 部分)


BASE_URL = "https://api.justoneapi.com"
EP_ACCOUNT_SEARCH = "/api/weixin/search-account/v3"
EP_ACCOUNT_HISTORY = "/api/weixin/get-account-history-articles/v3"
EP_ARTICLE_SEARCH = "/api/weixin/search-article/v3"

# 2026-12-11 本地价目表快照，仅用于请求前预算和结果估算，不是实时账单。
REQUEST_PRICES = {
    "account_search": 0.25,
    "account_history": 0.15,
    "keyword_search": 0.25,
}

PUBLIC_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)
BLOCK_MARKERS = ("环境异常", "请在微信客户端打开", "访问过于频繁")
DEFAULT_TIMEOUT = 40
DEFAULT_API_DELAY = 0.35
DEFAULT_FETCH_DELAY = 0.5


def now_local() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class CliError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class PublicFetchError(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class PaidLedger:
    calls: list[dict[str, Any]]
    counts: Counter

    def __init__(self) -> None:
        self.calls = []
        self.counts = Counter()

    def record(
        self,
        kind: str,
        endpoint: str,
        *,
        http_status: int | None,
        api_code: Any,
        elapsed_ms: int,
        error: str = "",
    ) -> None:
        self.counts[kind] += 1
        self.calls.append(
            {
                "kind": kind,
                "endpoint": endpoint,
                "http_status": http_status,
                "api_code": api_code,
                "elapsed_ms": elapsed_ms,
                "error": error,
            }
        )

    def summary(self) -> dict[str, Any]:
        estimate = sum(REQUEST_PRICES.get(c["kind"], 0.0) for c in self.calls)
        return {
            "pricing_snapshot": "2026-12-11",
            "currency": "CNY",
            "counts": dict(self.counts),
            "requests_sent": len(self.calls),
            "cost_estimate_cny": round(estimate, 2),
            "note": "按本地价目表估算，不等于实际扣费；已发出的失败请求也计入估算。",
            "calls": self.calls,
        }


def strip_html(value: Any) -> str:
    if value is None:
        return ""
    text = re.sub(r"<[^>]+>", "", str(value))
    return re.sub(r"\s+", " ", html_lib.unescape(text)).strip()


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().upper()
        value = value.strip().strip('"').strip("'")
        if key and value:
            values[key] = value
    return values


def find_token(explicit_file: str | None) -> tuple[str, str]:
    """从环境变量或本地 .env 读取 token；不打印、不回传值。"""
    env_value = os.environ.get("JUSTONEAPI_TOKEN", "").strip()
    if env_value:
        return env_value, "environment:JUSTONEAPI_TOKEN"

    candidates: list[Path] = []
    if explicit_file:
        candidates.append(Path(explicit_file).expanduser())
    candidates.extend(
        [
            SKILL_DIR / ".env",
            SKILL_DIR.parent.parent / ".env",
            Path.cwd() / ".env",
            Path.cwd() / "wxrss" / ".env",
            Path.home() / ".dsh" / "skills" / SKILL_DIR.name / ".env",
        ]
    )
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            continue
        values = parse_env_file(resolved)
        for key in ("JUSTONEAPI_TOKEN", "JUSTONE_API_TOKEN", "JUSTONEAPI_KEY", "JUSTONE_KEY"):
            if values.get(key):
                return values[key], f"file:{resolved}"

    raise CliError(
        "missing_token",
        "未找到 JustOneAPI token。请设置环境变量 JUSTONEAPI_TOKEN，或把 token 写入技能目录的 .env（参考 .env.example）。",
    )


def paid_post(
    token: str,
    ledger: PaidLedger,
    *,
    kind: str,
    endpoint: str,
    form: dict[str, Any],
    timeout: int,
) -> dict[str, Any]:
    """发送一次付费 POST。故意不重试：网络异常时无法确认服务端是否已计费。"""
    started = time.monotonic()
    http_status: int | None = None
    try:
        response = requests.post(
            BASE_URL + endpoint,
            data={**{k: ("" if v is None else str(v)) for k, v in form.items()}, "token": token},
            headers={"Accept": "application/json"},
            timeout=timeout,
        )
        http_status = response.status_code
        elapsed_ms = int((time.monotonic() - started) * 1000)
        try:
            payload = response.json()
        except ValueError:
            ledger.record(
                kind, endpoint, http_status=http_status, api_code=None,
                elapsed_ms=elapsed_ms, error="response_not_json",
            )
            raise CliError(
                "api_invalid_response",
                f"JustOneAPI 返回的不是 JSON（HTTP {http_status}），为避免重复扣费未自动重试。",
            )
        api_code = payload.get("code")
        ok = response.ok and str(api_code) == "0"
        if not ok:
            message = str(payload.get("message") or payload.get("msg") or "接口返回失败")[:300]
            ledger.record(
                kind, endpoint, http_status=http_status, api_code=api_code,
                elapsed_ms=elapsed_ms, error=message,
            )
            raise CliError(
                "justoneapi_error",
                f"JustOneAPI 请求失败：HTTP {http_status}，code={api_code}，{message}",
                details={"endpoint": endpoint},
            )
        ledger.record(kind, endpoint, http_status=http_status, api_code=api_code, elapsed_ms=elapsed_ms)
        return payload
    except requests.RequestException as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        ledger.record(
            kind, endpoint, http_status=http_status, api_code=None,
            elapsed_ms=elapsed_ms, error=type(exc).__name__,
        )
        raise CliError(
            "api_network_error",
            f"JustOneAPI 网络请求异常（{type(exc).__name__}）；无法确认是否已扣费，因此未重试。",
            details={"endpoint": endpoint},
        ) from exc


def normalize_account(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": strip_html(raw.get("wx_name")),
        "wx_id": str(raw.get("wx_id") or ""),
        "wx_user": str(raw.get("wx_user") or ""),
        "wx_biz": str(raw.get("wx_biz") or ""),
        "description": strip_html(raw.get("description")),
    }


def account_history_id(account: dict[str, Any]) -> str:
    return account.get("wx_user") or account.get("wx_id") or ""


def canonical_article(url: str, sn_fallback: str = "") -> tuple[str, dict[str, str]]:
    """跨接口的文章身份：__biz + mid + idx + sn；不把易变的 chksm/scene 算进去。"""
    fixed_url = html_lib.unescape(str(url or "")).strip()
    parsed = urlparse(fixed_url)
    query = parse_qs(parsed.query)

    def first(name: str) -> str:
        return (query.get(name) or [""])[0]

    parts = {
        "__biz": first("__biz"),
        "mid": first("mid"),
        "idx": first("idx"),
        "sn": first("sn") or str(sn_fallback or ""),
    }
    if all(parts.values()):
        return "|".join(parts.values()), parts
    fallback = urlunparse(
        (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path, "", parsed.query, "")
    )
    return "urlsha1:" + hashlib.sha1(fallback.encode("utf-8")).hexdigest(), parts


class PublicFetcher:
    """公开页面读取器；只在当前进程内复用刚刚抓到的 HTML。"""

    def __init__(self, timeout: int, delay: float):
        self.timeout = timeout
        self.delay = max(0.0, delay)
        self.session = requests.Session()
        self.session.headers.update(
            {"User-Agent": PUBLIC_UA, "Referer": "https://mp.weixin.qq.com/"}
        )
        self.cache: dict[str, str] = {}
        self._last_request_at = 0.0
        self.requests_sent = 0

    def fetch(self, url: str) -> str:
        if url in self.cache:
            return self.cache[url]
        if self._last_request_at and self.delay:
            remaining = self.delay - (time.monotonic() - self._last_request_at)
            if remaining > 0:
                time.sleep(remaining)
        try:
            response = self.session.get(url, timeout=self.timeout)
            response.raise_for_status()
        except requests.RequestException as exc:
            raise PublicFetchError("fetch_failed", f"{type(exc).__name__}") from exc
        finally:
            self._last_request_at = time.monotonic()
            self.requests_sent += 1
        html = response.content.decode("utf-8", errors="replace")
        for marker in BLOCK_MARKERS:
            if marker in html:
                raise PublicFetchError("verification_required", f"微信返回拦截/验证页：{marker}")
        self.cache[url] = html
        return html


def extract_public_article(html: str) -> dict[str, Any]:
    """从微信公开文章页提取正文文字和基础身份信息。"""
    soup = BeautifulSoup(html, "lxml")
    node = soup.select_one("#js_content")
    if node is None:
        raise PublicFetchError("content_missing", "页面中没有找到正文区域 #js_content")
    for tag in node.select("script, style, noscript"):
        tag.decompose()
    lines: list[str] = []
    raw_text = node.get_text("\n", strip=True)
    for line in raw_text.splitlines():
        cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", line)
        cleaned = re.sub(r"[ \t\u00a0]+", " ", cleaned).strip()
        if cleaned:
            lines.append(cleaned)
    text = "\n".join(lines).strip()
    if not text:
        raise PublicFetchError("empty_content", "正文区域没有可读文字")

    page_title = ""
    h1 = soup.select_one("#activity-name, h1.rich_media_title")
    if h1 is not None:
        page_title = clean_inline(h1.get_text(" ", strip=True))
    if not page_title:
        meta = soup.select_one('meta[property="og:title"]')
        if meta is not None:
            page_title = clean_inline(meta.get("content") or "")

    nickname = (
        crawl_album.extract_var(html, "nickname")
        or crawl_album.extract_var(html, "nick_name")
        or ""
    )
    gh = crawl_album.extract_var(html, "user_name") or ""
    biz = ""
    match = re.search(r'[?&]__biz=([A-Za-z0-9+/=%]+)', html)
    if match:
        from urllib.parse import unquote

        biz = unquote(match.group(1))
    return {
        "title": page_title,
        "nickname": nickname,
        "gh": gh,
        "biz": biz,
        "album_ids": crawl_album.extract_album_ids(html),
        "text": text,
    }


def clean_inline(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00a0", " ")).strip()


def read_public_content(
    article: dict[str, Any],
    fetcher: PublicFetcher,
    *,
    want_text: bool,
) -> dict[str, Any]:
    try:
        html = fetcher.fetch(article["url"])
        parsed = extract_public_article(html)
        article.setdefault("_page", {})
        article["_page"] = {
            "nickname": parsed["nickname"],
            "gh": parsed["gh"],
            "biz": parsed["biz"],
            "album_ids": parsed["album_ids"],
        }
        if not want_text:
            return {"status": "not_requested"}
        return {
            "status": "ok",
            "text": parsed["text"],
            "chars": len(parsed["text"]),
            "extractor": "wechat-public-html#js_content",
        }
    except PublicFetchError as exc:
        return {"status": exc.status, "error": exc.message, "chars": 0}


def resolve_account(
    account_input: str,
    *,
    token: str,
    ledger: PaidLedger,
    fetcher: PublicFetcher,
    timeout: int,
) -> tuple[dict[str, Any], str]:
    value = account_input.strip()
    if not value:
        raise CliError("empty_account", "请提供公众号名称、gh_ 原始ID、wxid:微信号，或一篇文章链接。")

    if value.startswith(("http://", "https://")):
        try:
            html = fetcher.fetch(value)
            parsed = extract_public_article(html)
        except PublicFetchError as exc:
            raise CliError("seed_article_unavailable", f"无法从文章链接免费识别公众号：{exc.message}") from exc
        if not parsed.get("gh"):
            raise CliError("seed_identity_missing", "文章页中未找到公众号原始ID gh_，请改用公众号名称。")
        return (
            {
                "name": parsed.get("nickname") or "",
                "wx_id": "",
                "wx_user": parsed["gh"],
                "wx_biz": parsed.get("biz") or "",
                "description": "",
                "identity_source": "free_article_page",
            },
            parsed["gh"],
        )

    if value.startswith("gh_"):
        return (
            {
                "name": "",
                "wx_id": "",
                "wx_user": value,
                "wx_biz": "",
                "description": "",
                "identity_source": "input_gh",
            },
            value,
        )

    if value.lower().startswith("wxid:"):
        wxid = value.split(":", 1)[1].strip()
        if not wxid:
            raise CliError("empty_wxid", "wxid: 后面需要填写微信号或原始ID。")
        is_gh = wxid.startswith("gh_")
        return (
            {
                "name": "",
                "wx_id": "" if is_gh else wxid,
                "wx_user": wxid if is_gh else "",
                "wx_biz": "",
                "description": "",
                "identity_source": "input_wxid",
            },
            wxid,
        )

    payload = paid_post(
        token,
        ledger,
        kind="account_search",
        endpoint=EP_ACCOUNT_SEARCH,
        form={"keyword": value, "page": 1},
        timeout=timeout,
    )
    raw_accounts = payload.get("data")
    if not isinstance(raw_accounts, list):
        raise CliError("api_invalid_response", "账号搜索响应的 data 不是列表。")
    candidates = [normalize_account(a) for a in raw_accounts if isinstance(a, dict)]
    exact = [a for a in candidates if a["name"] == value]
    if len(exact) == 1:
        account = exact[0]
        account["identity_source"] = "justoneapi_account_search"
        return account, account_history_id(account)
    if len(exact) > 1:
        brief = [{"name": a["name"], "wx_id": a["wx_id"], "wx_user": a["wx_user"]} for a in exact[:10]]
        raise CliError(
            "ambiguous_account",
            "找到多个完全同名的公众号，请改用 gh_ 或 wxid:微信号指定。",
            details={"candidates": brief},
        )
    brief = [
        {"name": a["name"], "wx_id": a["wx_id"], "wx_user": a["wx_user"]}
        for a in candidates[:10]
    ]
    raise CliError(
        "account_not_found",
        "账号搜索第一页没有完全同名的公众号；不会猜测近似账号。可改用 gh_ 或 wxid:微信号。",
        details={"candidates": brief},
    )


def normalize_history_item(
    raw: dict[str, Any], account_name: str, page: int
) -> dict[str, Any]:
    url = html_lib.unescape(str(raw.get("art_url") or "")).strip()
    article_id, parts = canonical_article(url, str(raw.get("sn") or ""))
    return {
        "id": article_id,
        "title": strip_html(raw.get("title")),
        "published_at": str(raw.get("pub_time") or ""),
        "account_name": account_name,
        "url": url,
        "source": "justoneapi_account_history",
        "paid_page": page,
        "_ids": parts,
    }


def normalize_search_item(raw: dict[str, Any], page: int) -> dict[str, Any]:
    url = html_lib.unescape(str(raw.get("art_url") or "")).strip()
    article_id, parts = canonical_article(url)
    return {
        "id": article_id,
        "title": strip_html(raw.get("title")),
        "summary": strip_html(raw.get("desc")),
        "published_at": str(raw.get("pub_time") or ""),
        "account_name": strip_html(raw.get("wx_name")),
        "url": url,
        "source": "justoneapi_keyword_search",
        "paid_page": page,
        "_ids": parts,
    }


def paginate_paid(
    *,
    mode: str,
    token: str,
    ledger: PaidLedger,
    timeout: int,
    api_delay: float,
    max_pages: int,
    limit: int | None,
    account: dict[str, Any] | None,
    wxid: str | None,
    keyword: str | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    articles: list[dict[str, Any]] = []
    seen: set[str] = set()
    cursor = ""
    pages_fetched = 0
    stop_reason = "max_pages"
    has_more = False
    seen_cursors: set[str] = set()
    page_stats: list[dict[str, Any]] = []

    for page in range(1, max_pages + 1):
        if limit is not None and len(articles) >= limit:
            stop_reason = "limit_reached"
            has_more = True
            break
        if mode == "account":
            assert account is not None and wxid is not None
            payload = paid_post(
                token,
                ledger,
                kind="account_history",
                endpoint=EP_ACCOUNT_HISTORY,
                form={"wxid": wxid, "cursor": cursor},
                timeout=timeout,
            )
        else:
            assert keyword is not None
            payload = paid_post(
                token,
                ledger,
                kind="keyword_search",
                endpoint=EP_ARTICLE_SEARCH,
                form={"keyword": keyword, "sortType": "LATEST", "cursor": cursor},
                timeout=timeout,
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            raise CliError("api_invalid_response", "列表接口响应的 data 不是对象。")
        raw_items = data.get("list")
        if not isinstance(raw_items, list):
            raise CliError("api_invalid_response", "列表接口响应的 data.list 不是数组。")
        next_cursor = data.get("cursor") or ""
        pages_fetched += 1
        added_on_page = 0
        for raw in raw_items:
            if not isinstance(raw, dict):
                continue
            if mode == "account":
                article = normalize_history_item(raw, (account or {}).get("name") or "", page)
            else:
                article = normalize_search_item(raw, page)
            if not article["url"] or not article["title"]:
                continue
            if article["id"] in seen:
                continue
            seen.add(article["id"])
            articles.append(article)
            added_on_page += 1
            if limit is not None and len(articles) >= limit:
                break
        page_stats.append(
            {"page": page, "returned": len(raw_items), "new_unique": added_on_page, "has_next": bool(next_cursor)}
        )
        has_more = bool(next_cursor)
        if limit is not None and len(articles) >= limit:
            stop_reason = "limit_reached"
            break
        if not next_cursor:
            stop_reason = "no_cursor"
            break
        if not raw_items:
            stop_reason = "empty_page"
            break
        if next_cursor in seen_cursors or next_cursor == cursor:
            stop_reason = "repeated_cursor"
            has_more = False
            break
        seen_cursors.add(cursor)
        cursor = next_cursor
        if page < max_pages:
            # 即使这一页已经全是重复，仍按 max_pages 获取；这里只防止固定节流。
            if api_delay > 0:
                time.sleep(api_delay)

    if limit is not None:
        articles = articles[:limit]
    pagination = {
        "pages_fetched": pages_fetched,
        "page_size_unfixed": True,
        "stop_reason": stop_reason,
        "has_more": has_more,
        "pages": page_stats,
    }
    return articles, pagination


def strip_internal_fields(article: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in article.items() if not k.startswith("_") and k != "content"}


def expand_from_albums(
    seed_articles: list[dict[str, Any]],
    *,
    account: dict[str, Any],
    fetcher: PublicFetcher,
    delay: float,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """可选：沿文章页里出现的合集，免费补该合集内文章。不会调用付费接口。"""
    discovered: dict[tuple[str, str], dict[str, Any]] = {}
    for article in seed_articles:
        page = article.get("_page") or {}
        if not page or not page.get("album_ids"):
            try:
                html = fetcher.fetch(article["url"])
                parsed = extract_public_article(html)
                page = {
                    "nickname": parsed["nickname"],
                    "gh": parsed["gh"],
                    "biz": parsed["biz"],
                    "album_ids": parsed["album_ids"],
                }
                article["_page"] = page
            except PublicFetchError:
                continue
        biz = page.get("biz") or (article.get("_ids") or {}).get("__biz") or account.get("wx_biz") or ""
        if not biz:
            continue
        for album_id in page.get("album_ids") or []:
            discovered.setdefault(
                (biz, str(album_id)),
                {"biz": biz, "album_id": str(album_id), "seed_title": article["title"]},
            )

    added: list[dict[str, Any]] = []
    seen_ids = {a["id"] for a in seed_articles}
    album_results: list[dict[str, Any]] = []
    for (biz, album_id), info in discovered.items():
        try:
            meta, items = crawl_album.list_album(biz, album_id, delay)
            count_before = len(added)
            nickname = strip_html(meta.get("nickname") or account.get("name") or "")
            album_title = strip_html(meta.get("title") or "")
            for row in items:
                url = html_lib.unescape(str(row.get("url") or "")).strip()
                if not url:
                    continue
                article_id, parts = canonical_article(url)
                if article_id in seen_ids:
                    continue
                seen_ids.add(article_id)
                added.append(
                    {
                        "id": article_id,
                        "title": strip_html(row.get("title")),
                        "published_at": str(row.get("date") or ""),
                        "published_date_only": True,
                        "account_name": nickname,
                        "url": url,
                        "source": "wechat_free_album",
                        "album": album_title or strip_html(row.get("album")),
                        "content": {"status": "not_requested"},
                        "_ids": parts,
                    }
                )
            album_results.append(
                {
                    "status": "ok",
                    "album_id": album_id,
                    "title": album_title,
                    "account_name": nickname,
                    "reported_count": meta.get("article_count"),
                    "fetched_count": len(items),
                    "new_unique_added": len(added) - count_before,
                }
            )
        except Exception as exc:  # 免费接口失败只标记该合集，不影响主结果
            album_results.append(
                {
                    "status": "failed",
                    "album_id": album_id,
                    "title": "",
                    "error": f"{type(exc).__name__}: {str(exc)[:240]}",
                }
            )
    summary = {
        "enabled": True,
        "albums_found": len(discovered),
        "albums": album_results,
        "added_articles": len(added),
        "note": "合集是免费补充，只覆盖被微信暴露的合集，不代表公众号全部历史。",
    }
    return added, summary


def export_pdfs(urls: list[str], pdf_dir: str, timeout: int) -> dict[str, Any]:
    pdf_script = VENDOR_DIR / "wechat_to_pdf.py"
    output_dir = Path(pdf_dir).expanduser().resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    list_file = output_dir / ".wechat_info_urls.txt"
    list_file.write_text("\n".join(urls) + "\n", encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        proc = subprocess.run(
            [sys.executable, str(pdf_script), "--file", str(list_file), "--out", str(output_dir)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=max(600, timeout * max(1, len(urls))),
        )
        exit_code = proc.returncode
        tail = (proc.stderr or proc.stdout or "")[-1200:]
    except Exception as exc:
        exit_code = -1
        tail = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            list_file.unlink()
        except OSError:
            pass
    manifest_path = output_dir / "manifest.json"
    result: dict[str, Any] = {
        "status": "ok" if exit_code == 0 else "failed",
        "exit_code": exit_code,
        "out_dir": str(output_dir),
        "manifest": str(manifest_path) if manifest_path.exists() else None,
    }
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            result["total"] = manifest.get("total")
            result["ok"] = manifest.get("ok")
            result["failed"] = manifest.get("failed")
            result["files"] = [
                {"file": a.get("file"), "status": a.get("status"), "reason": a.get("reason")}
                for a in manifest.get("articles", [])
            ]
        except Exception as exc:
            result["manifest_error"] = str(exc)
    if exit_code != 0:
        result["output_tail"] = tail
    return result


def enrich_contents(
    articles: list[dict[str, Any]],
    *,
    fetcher: PublicFetcher,
    with_content: bool,
    content_limit: int | None,
) -> dict[str, Any]:
    attempted = 0
    for article in articles:
        if not with_content:
            article["content"] = {"status": "not_requested"}
            continue
        if content_limit is not None and attempted >= content_limit:
            article["content"] = {"status": "not_requested", "reason": "content_limit"}
            continue
        attempted += 1
        article["content"] = read_public_content(article, fetcher, want_text=True)

    counts = Counter(a.get("content", {}).get("status", "unknown") for a in articles)
    return {
        "attempted": attempted,
        "status_counts": dict(counts),
        "method": "wechat-crawl-kit free public page",
        "paid_detail_requests": 0,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="微信公众号信息获取：JustOneAPI 发现文章 + wechat-crawl-kit 免费正文"
    )
    sub = parser.add_subparsers(dest="mode", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--pages", type=int, default=1, help="最多购买的历史/搜索列表页数，默认 1")
    common.add_argument("--limit", type=int, default=None, help="最多返回的文章篇数，达到后停止继续买页")
    common.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT, help="单次 HTTP 超时秒数")
    common.add_argument("--api-delay", type=float, default=DEFAULT_API_DELAY, help="付费翻页间隔；默认 0.35 秒")
    common.add_argument("--fetch-delay", type=float, default=DEFAULT_FETCH_DELAY, help="免费抓正文的间隔；默认 0.5 秒")
    common.add_argument("--env-file", default=None, help="可选：JustOneAPI token 的 .env 文件路径")
    common.add_argument("--pdf-dir", default=None, help="可选：导出 PDF 的目录（使用内置 crawl-kit 脚本）")

    account = sub.add_parser("account", parents=[common], help="路线1：按指定公众号查最新文章/正文")
    account.add_argument("account", help="公众号名、gh_ 原始ID、wxid:微信号，或一篇文章链接")
    account.add_argument("--no-content", action="store_true", help="只返回列表，不免费抓正文")
    account.add_argument("--content-limit", type=int, default=None, help="最多尝试免费抓取多少篇正文；默认全部")
    account.add_argument("--expand-albums", action="store_true", help="可选：顺着文章页免费扩展到同合集文章（可能增加许多请求）")

    search = sub.add_parser("search", parents=[common], help="路线2：按关键词搜索文章")
    search.add_argument("keyword", help="搜索关键词")
    search.add_argument("--with-content", action="store_true", help="同时免费抓正文；默认只返回搜索结果")
    search.add_argument("--content-limit", type=int, default=None, help="开启 --with-content 时，默认最多抓前 10 篇")
    return parser


def validate_args(args: argparse.Namespace) -> None:
    if args.pages < 1:
        raise CliError("invalid_argument", "--pages 必须至少为 1")
    if args.limit is not None and args.limit < 1:
        raise CliError("invalid_argument", "--limit 必须至少为 1")
    if args.content_limit is not None and args.content_limit < 0:
        raise CliError("invalid_argument", "--content-limit 不能小于 0")
    if args.timeout < 1:
        raise CliError("invalid_argument", "--timeout 必须至少为 1")
    if args.mode == "account":
        with_content = not args.no_content
        if args.expand_albums and args.content_limit == 0:
            raise CliError("invalid_argument", "--expand-albums 需要读取文章页，不能与 --content-limit 0 同时使用")
    else:
        with_content = args.with_content
        if with_content and args.content_limit is None:
            args.content_limit = 10
    args._with_content = with_content


def run(args: argparse.Namespace, ledger: PaidLedger | None = None) -> dict[str, Any]:
    validate_args(args)
    token, token_source = find_token(args.env_file)
    started_at = now_local()
    if ledger is None:
        ledger = PaidLedger()
    fetcher = PublicFetcher(args.timeout, args.fetch_delay)
    base_output: dict[str, Any] = {
        "ok": True,
        "mode": args.mode,
        "generated_at": started_at,
    }

    if args.mode == "account":
        account, wxid = resolve_account(
            args.account,
            token=token,
            ledger=ledger,
            fetcher=fetcher,
            timeout=args.timeout,
        )
        base_output["account"] = account
        base_output["query"] = {"input": args.account, "pages_requested": args.pages, "limit": args.limit}
        articles, pagination = paginate_paid(
            mode="account",
            token=token,
            ledger=ledger,
            timeout=args.timeout,
            api_delay=args.api_delay,
            max_pages=args.pages,
            limit=args.limit,
            account=account,
            wxid=wxid,
            keyword=None,
        )
        content_stats = enrich_contents(
            articles,
            fetcher=fetcher,
            with_content=args._with_content,
            content_limit=args.content_limit,
        )
        # 用免费页面补全通过 gh_ 直接查询时缺少的账号名称/标识。
        for article in articles:
            page = article.get("_page") or {}
            if page.get("gh") and not account.get("wx_user"):
                account["wx_user"] = page["gh"]
            if page.get("nickname") and not account.get("name"):
                account["name"] = page["nickname"]
            if page.get("biz") and not account.get("wx_biz"):
                account["wx_biz"] = page["biz"]
            if account.get("name") and not article.get("account_name"):
                article["account_name"] = account["name"]
        album_added: list[dict[str, Any]] = []
        album_summary: dict[str, Any] = {"enabled": False}
        if args.expand_albums:
            album_added, album_summary = expand_from_albums(
                articles, account=account, fetcher=fetcher, delay=args.fetch_delay
            )
        all_articles = articles + album_added
        base_output["pagination"] = pagination
        base_output["album_expansion"] = album_summary
    else:
        keyword = args.keyword.strip()
        if not keyword:
            raise CliError("empty_keyword", "关键词不能为空。")
        base_output["query"] = {"keyword": keyword, "pages_requested": args.pages, "limit": args.limit}
        articles, pagination = paginate_paid(
            mode="search",
            token=token,
            ledger=ledger,
            timeout=args.timeout,
            api_delay=args.api_delay,
            max_pages=args.pages,
            limit=args.limit,
            account=None,
            wxid=None,
            keyword=keyword,
        )
        content_stats = enrich_contents(
            articles,
            fetcher=fetcher,
            with_content=args._with_content,
            content_limit=args.content_limit,
        )
        all_articles = articles
        base_output["pagination"] = pagination
        base_output["content_note"] = (
            "关键词结果的来源公众号仅来自搜索返回值；需要精确实时跟踪某号请用 account 路线。"
        )

    base_output["articles"] = [strip_internal_fields(a) for a in all_articles]
    base_output["count"] = len(all_articles)
    base_output["content"] = content_stats
    # 把 content 字段放回每篇文章，便于 agent 直接消费。
    for output_article, source_article in zip(base_output["articles"], all_articles):
        output_article["content"] = source_article.get("content", {"status": "not_requested"})
    base_output["crawl"] = {
        "public_requests_sent": fetcher.requests_sent,
        "free_article_success": sum(
            1 for a in all_articles if a.get("content", {}).get("status") == "ok"
        ),
    }
    if args.pdf_dir:
        pdf_urls = [a["url"] for a in all_articles if a.get("url")]
        if not pdf_urls:
            base_output["pdf"] = {"status": "skipped", "reason": "没有可导出的文章链接"}
        else:
            base_output["pdf"] = export_pdfs(pdf_urls, args.pdf_dir, args.timeout)
    base_output["paid"] = ledger.summary()
    # token 来源只保留文件名/变量名，不包含 token 值。
    base_output["token_source"] = token_source
    return base_output


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = build_parser()
    args = parser.parse_args(argv)
    ledger = PaidLedger()
    try:
        output = run(args, ledger)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except CliError as exc:
        error_output: dict[str, Any] = {
            "ok": False,
            "mode": getattr(args, "mode", None),
            "error": {"code": exc.code, "message": exc.message, **exc.details},
            "paid": ledger.summary(),
        }
        print(json.dumps(error_output, ensure_ascii=False, indent=2))
        return 1
    except Exception as exc:  # 给 agent 稳定 JSON，而不是裸 traceback
        error_output = {
            "ok": False,
            "mode": getattr(args, "mode", None),
            "error": {"code": "unexpected_error", "message": f"{type(exc).__name__}: {exc}"},
            "paid": ledger.summary(),
        }
        print(json.dumps(error_output, ensure_ascii=False, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
