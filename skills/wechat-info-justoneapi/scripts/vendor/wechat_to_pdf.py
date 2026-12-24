# -*- coding: utf-8 -*-
"""微信公众号文章批量转 PDF（Playwright 无头 Chromium 打印）。

跑法：
  python wechat_to_pdf.py --file urls.txt --out pdf_out
  python wechat_to_pdf.py <链接1> <链接2> --out 目录
  python wechat_to_pdf.py --file urls.txt --headed      # 无头被微信拦时用

依赖：pip install playwright && playwright install chromium
产出：<out>/NNN_<标题>.pdf + <out>/manifest.json（逐篇标题、页数、字节、成功/失败原因）
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

# ── 参数区：会变的东西全在这 ─────────────────────────────
DEFAULT_OUT = "pdf_out"                  # 默认落点（相对 cwd，按运行日期自动加子目录）
PAGE_LOAD_TIMEOUT = 30_000               # 页面加载超时（毫秒）
WAIT_AFTER_LOAD = 3                      # 加载后额外等待秒数（让图片渲染完）
SCROLL_PAGES = True                      # 滚动触发懒加载图片
VERIFY_MARKERS = ("环境异常", "请在微信客户端打开", "访问过于频繁")  # 撞上这些判定被拦
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
      "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
VIEWPORT = {"width": 390, "height": 844}
# ────────────────────────────────────────────────────────


def sanitize_filename(text: str, max_len: int = 60) -> str:
    text = re.sub(r'[\\/*?:"<>|]', '', text)
    text = text.strip().replace(' ', '_')
    return text[:max_len] if text else "untitled"


def get_article_title(page) -> str:
    for sel in ("h1#activity-name", "h1.rich_media_title",
                "meta[property='og:title']", "title"):
        try:
            el = page.query_selector(sel)
            if el:
                val = (el.get_attribute("content") or el.inner_text()).strip()
                if val:
                    return val
        except Exception:
            continue
    return ""


def scroll_to_bottom(page):
    page.evaluate("""
        () => new Promise(resolve => {
            let pos = 0;
            const step = () => {
                pos += window.innerHeight * 0.8;
                window.scrollTo(0, pos);
                if (pos < document.body.scrollHeight) setTimeout(step, 300);
                else setTimeout(resolve, 500);
            };
            step();
        })
    """)


def inject_print_styles(page):
    page.add_style_tag(content="""
        #js_pc_qr_code, #js_profile_qrcode, .qr_code_pc,
        #js_sponsor_ad_area, .reward_area, .discuss_container,
        #content_bottom_area, .rich_media_tool, #js_article_comment,
        .weui-panel, #js_read_bar, .wx_tap_to_translate {
            display: none !important;
        }
        body { margin: 0 !important; }
        #js_content img { max-width: 100% !important; }
        .rich_media_content { padding: 0 20px !important; }
    """)


def pdf_pages(path: Path) -> int | None:
    try:
        out = subprocess.run(["pdfinfo", str(path)], capture_output=True,
                             text=True, encoding="utf-8", errors="replace", timeout=30).stdout
        m = re.search(r"^Pages:\s+(\d+)", out, re.M)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def blocked_reason(page) -> str:
    try:
        text = page.inner_text("body")[:2000]
    except Exception:
        return ""
    for marker in VERIFY_MARKERS:
        if marker in text:
            return marker
    return ""


def unique_path(out_dir: Path, filename: str) -> Path:
    path = out_dir / filename
    n = 2
    while path.exists():
        path = out_dir / f"{Path(filename).stem}-{n}.pdf"
        n += 1
    return path


def convert(page, url: str, output_path: Path, timeout: int) -> tuple[bool, str]:
    """访问单个 URL 并导出 PDF，返回 (是否成功, 失败原因)。"""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        reason = blocked_reason(page)
        if reason:
            return False, f"被微信拦截：{reason}"

        try:
            page.wait_for_selector("#js_content, .rich_media_content", timeout=10_000)
        except PlaywrightTimeout:
            print("  ⚠ 未检测到正文区域，继续尝试导出…")

        if SCROLL_PAGES:
            scroll_to_bottom(page)
            page.evaluate("window.scrollTo(0, 0)")

        inject_print_styles(page)
        time.sleep(WAIT_AFTER_LOAD)

        page.pdf(path=str(output_path), format="A4",
                 margin={"top": "15mm", "bottom": "15mm", "left": "15mm", "right": "15mm"},
                 print_background=True)
        return True, ""
    except PlaywrightTimeout:
        return False, "页面加载超时"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def main() -> int:
    ap = argparse.ArgumentParser(description="微信公众号文章批量转 PDF")
    ap.add_argument("urls", nargs="*", help="公众号文章链接（可多个）")
    ap.add_argument("--file", "-f", help="从文件读取链接（每行一个，# 开头忽略）")
    ap.add_argument("--out", default=DEFAULT_OUT, help="输出目录（默认按日期建子目录）")
    ap.add_argument("--headed", action="store_true", help="有头模式（无头被拦时用）")
    ap.add_argument("--timeout", type=int, default=PAGE_LOAD_TIMEOUT, help="页面加载超时毫秒")
    args = ap.parse_args()

    urls: list[str] = []
    if args.file:
        with open(args.file, encoding="utf-8") as f:
            urls = [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    elif args.urls:
        urls = list(args.urls)
    if not urls:
        print("没有有效的链接。")
        return 2

    out_base = Path(args.out)
    if args.out == DEFAULT_OUT:
        out_base = out_base / time.strftime("%Y-%m-%d")
    out_base.mkdir(parents=True, exist_ok=True)
    print(f"\n📁 PDF 保存到：{out_base.resolve()}\n")

    records = []
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=not args.headed,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(user_agent=UA, viewport=VIEWPORT, device_scale_factor=2)
        page = context.new_page()

        for idx, url in enumerate(urls, 1):
            print(f"[{idx}/{len(urls)}] {url}")
            rec = {"idx": idx, "url": url, "title": "", "file": "",
                   "pages": None, "bytes": 0, "status": "failed", "reason": ""}
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=args.timeout)
                rec["title"] = get_article_title(page)
            except Exception:
                pass

            name = f"{idx:03d}_{sanitize_filename(rec['title'] or f'article_{idx}')}.pdf"
            target = unique_path(out_base, name)
            print(f"  📄 {target.name}")

            ok, reason = convert(page, url, target, args.timeout)
            if ok and target.exists() and target.stat().st_size > 0:
                if not rec["title"]:            # 首次抓空：正文加载后补抓一次再改名
                    late_title = get_article_title(page)
                    if late_title:
                        rec["title"] = late_title
                        renamed = unique_path(
                            out_base, f"{idx:03d}_{sanitize_filename(late_title)}.pdf")
                        target.rename(renamed)
                        target = renamed
                rec.update(file=target.name, bytes=target.stat().st_size,
                           pages=pdf_pages(target), status="ok")
                print(f"  ✓ {target.stat().st_size // 1024} KB · {rec['pages']} 页\n")
            else:
                rec["reason"] = reason or "未生成 PDF"
                if target.exists():
                    target.unlink()          # 失败不留空壳
                print(f"  ✗ {rec['reason']}\n")
            records.append(rec)

        context.close()
        browser.close()

    manifest = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "out_dir": str(out_base.resolve()),
        "total": len(records),
        "ok": sum(1 for r in records if r["status"] == "ok"),
        "failed": sum(1 for r in records if r["status"] != "ok"),
        "articles": records,
    }
    (out_base / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")

    print("=" * 50)
    print(f"✅ 成功 {manifest['ok']} 篇 / 共 {manifest['total']} 篇")
    for r in records:
        if r["status"] != "ok":
            print(f"   ✗ [{r['idx']}] {r['reason']}  {r['url']}")
    print(f"📁 {manifest['out_dir']}")
    return 0 if manifest["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
