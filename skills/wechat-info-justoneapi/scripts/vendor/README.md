# 内置的 wechat-crawl-kit 部分

为让技能仓库可独立运行，这里原样内置了原 `E:\实习\gyqk\wechat-crawl-kit` 的两个脚本：

- `wechat_album.py`：读取文章页里的公众号/合集 ID，调微信公开合集接口翻页；本技能只直接复用其中的 HTML/标识解析函数（`extract_var`、`extract_biz`、`extract_album_ids`）和 `list_album`。
- `wechat_to_pdf.py`：Playwright 无头浏览器打印 PDF；仅在显式传 `--pdf-dir` 时作为子进程调用。

主脚本 `../wechat_info.py` 另外用 `#js_content` 解析公开文章正文纯文本、组织两条 JustOneAPI 路线、记录付费请求与预算。原目录没有修改。
