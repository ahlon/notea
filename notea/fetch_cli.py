#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
notea 小记 OpenAPI 本地 CLI
==========================

供 notea 抓取主流程作为第一优先级通道（CLI 子进程）调用，也可独立使用：

    python -m notea.fetch_cli --offset 0 --limit 50

底层调用语雀 OpenAPI v2 `GET /api/v2/notes`（X-Auth-Token 鉴权，无需浏览器 Cookie），
单页最多 50 条，默认按 content_updated_at 倒序。

标准输出固定为一行 JSON：
  成功：{"ok": true, "has_more": bool, "notes": [...], "count": N}
  失败：{"ok": false, "error": "http_401" | "no_token" | "timeout" | ..., "detail": "..."}
退出码：0 成功；2 无 Token / 401 / 403 鉴权失败；3 网络或其它接口错误；1 参数错误。
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

from .api import load_token

NOTES_API_URL = "https://www.yuque.com/api/v2/notes"
MAX_LIMIT = 50
DEFAULT_LIMIT = 50


def fetch_notes_page(offset=0, limit=DEFAULT_LIMIT, status=0, token=None,
                     timeout=20.0, max_retry=2):
    """拉取单页小记并规整为 notea 标准字段（tags 为 JSON 字符串，content 取 abstract）。"""
    token = token or load_token()
    if not token:
        return 2, {"ok": False, "error": "no_token", "detail": "未找到 API Token"}

    limit = max(1, min(MAX_LIMIT, int(limit)))
    params = urllib.parse.urlencode({
        "limit": limit,
        "offset": max(0, int(offset)),
        "status": int(status),
        "order": "content_updated_at",
    })
    url = NOTES_API_URL + "?" + params
    headers = {
        "X-Auth-Token": token,
        "Accept": "application/json",
        "User-Agent": "notea-fetch-cli/1.0",
    }

    last_err = None
    for attempt in range(max_retry + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            data = payload.get("data") or {}
            raw_notes = list(data.get("notes") or [])
            # pin_notes 仅在服务端单独下发时补充进来，按 id 去重
            existing = {n.get("id") for n in raw_notes}
            for p in data.get("pin_notes") or []:
                if p.get("id") not in existing:
                    raw_notes.append(p)
                    existing.add(p.get("id"))

            notes = []
            for n in raw_notes:
                notes.append({
                    "id": n.get("id"),
                    "created_at": n.get("created_at"),
                    "updated_at": n.get("updated_at"),
                    "published_at": n.get("published_at"),
                    "tags": json.dumps(n.get("tags") or [], ensure_ascii=False),
                    "word_count": n.get("word_count"),
                    "content": (n.get("content") or {}).get("abstract"),
                })
            return 0, {
                "ok": True,
                "has_more": data.get("has_more") is True,
                "notes": notes,
                "count": len(notes),
            }
        except urllib.error.HTTPError as exc:
            body = ""
            retry_after = None
            try:
                body = exc.read().decode("utf-8", errors="ignore")[:200]
            except Exception:
                pass
            try:
                retry_after = float(exc.headers.get("Retry-After", "") or 0) or None
            except Exception:
                retry_after = None
            code = exc.code
            if code in (401, 403):
                return 2, {"ok": False, "error": "http_%d" % code, "detail": body}
            last_err = "http_%d" % code
            if code not in (429, 500, 502, 503, 504):
                return 3, {"ok": False, "error": last_err, "detail": body}
            # 429 限流用长冷却退避（优先遵从 Retry-After），避免短间隔重试触发封 IP
            if code == 429 and attempt < max_retry:
                wait_s = min(max(retry_after or 20.0, 20.0), 90.0)
                time.sleep(wait_s)
                continue
        except Exception as exc:
            last_err = "%s: %s" % (type(exc).__name__, exc)

        if attempt < max_retry:
            time.sleep(2.0 * (attempt + 1))

    return 3, {"ok": False, "error": last_err or "unknown", "detail": "重试后仍失败"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="通过 OpenAPI v2 拉取单页语雀小记（JSON 输出）")
    parser.add_argument("--offset", type=int, default=0, help="分页偏移（默认 0）")
    parser.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="每页条数 1-50（默认 50）")
    parser.add_argument("--status", type=int, default=0, help="状态：0 正常（默认），9 归档")
    parser.add_argument("--timeout", type=float, default=20.0, help="单次请求超时秒数（默认 20）")
    args = parser.parse_args(argv)

    if args.offset < 0 or args.limit < 1 or args.limit > MAX_LIMIT:
        print(json.dumps({"ok": False, "error": "bad_args", "detail": "offset>=0 且 1<=limit<=50"}))
        return 1

    rc, payload = fetch_notes_page(
        offset=args.offset, limit=args.limit, status=args.status, timeout=args.timeout
    )
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return rc


if __name__ == "__main__":
    sys.exit(main())
