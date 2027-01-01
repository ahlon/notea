#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
小记抓取通道适配层：CLI → MCP → Playwright 三级降级的前两级实现
==========================================================

- CliSession：通过子进程调用本地 CLI（python -m notea.fetch_cli）走 OpenAPI v2 Token 接口，
  单页 50 条，返回完整 content.abstract（与网页接口同源字段），不依赖浏览器 Cookie。
- McpSession：通过 stdio JSON-RPC 调用本地 yuque-mcp 服务的 yuque_list_notes 工具，
  单页 50 条；返回的 content_preview 为纯文本预览，打上 _preview_only 标记供入库层防覆盖保护。

两者都提供与 fetch.fetch_all 对接的接口：
  - page_size 属性（每页条数）
  - preflight() 预检通道可用性（失败抛 SourceError）
  - fetch_page(offset, limit) -> (has_more, notes_list)
  - close() 释放子进程资源（幂等）
"""
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

from .api import load_token

OPENAPI_PAGE_SIZE = 50


class SourceError(RuntimeError):
    """抓取通道不可用或调用失败"""


def _is_rate_limit_error(exc_or_msg):
    s = str(exc_or_msg).lower()
    return "429" in s or "too many" in s or "rate limit" in s or "限流" in s or "frequency" in s


class _IntervalThrottle:
    """硬节流：保证同一通道任意两次请求发起时间间隔不小于 min_interval 秒"""

    def __init__(self, min_interval):
        self.min_interval = float(min_interval)
        self._last_start = 0.0

    def wait(self):
        now = time.monotonic()
        delta = now - self._last_start
        if self._last_start > 0 and delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last_start = time.monotonic()


def _subprocess_env():
    env = dict(os.environ)
    # 确保子进程能找到当前这份 notea 包源码（兼容非 pipx 环境直接 python -m notea 运行）
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    prev_pp = env.get("PYTHONPATH", "")
    if pkg_parent not in prev_pp.split(os.pathsep):
        env["PYTHONPATH"] = pkg_parent + (os.pathsep + prev_pp if prev_pp else "")
    token = load_token()
    if token:
        env["YUQUE_TOKEN"] = token
    return env, token


# ---------- L1：本地 CLI 子进程 ----------


class CliSession:
    """通过子进程调用本地 fetch_cli 模块（OpenAPI Token 鉴权）"""

    name = "CLI"
    page_size = OPENAPI_PAGE_SIZE
    page_interval = 0.8          # 外层默认页间隔（秒）
    min_interval = 1.2           # 通道内硬节流：两次子进程发起间隔不小于 1.2s

    def __init__(self, timeout=35.0):
        self.timeout = timeout
        self._throttle = _IntervalThrottle(self.min_interval)

    def _call_cli(self, offset, limit):
        env, token = _subprocess_env()
        if not token:
            raise SourceError("未配置 API Token（~/.notea/token 或 YUQUE_TOKEN）")
        self._throttle.wait()
        cmd = [
            sys.executable, "-m", "notea.fetch_cli",
            "--offset", str(int(offset)),
            "--limit", str(int(limit)),
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                timeout=self.timeout, env=env, start_new_session=True,
            )
        except subprocess.TimeoutExpired:
            raise SourceError("CLI 子进程超时（%ds）" % int(self.timeout))
        except Exception as exc:
            raise SourceError("CLI 子进程启动失败：%s" % exc)

        out = (proc.stdout or "").strip()
        try:
            payload = json.loads(out.splitlines()[-1]) if out else {}
        except Exception:
            payload = {}
        if proc.returncode != 0 or not payload.get("ok"):
            err = payload.get("error") or ("rc_%d" % proc.returncode)
            detail = payload.get("detail") or (proc.stderr or "")[-160:]
            raise SourceError("CLI 抓取失败（%s）%s" % (err, detail))
        return payload["has_more"], payload["notes"]

    def preflight(self):
        self._call_cli(0, 1)

    def fetch_page(self, offset, limit=OPENAPI_PAGE_SIZE):
        return self._call_cli(offset, limit)

    def close(self):
        pass


# ---------- L2：本地 MCP（stdio JSON-RPC）服务 ----------


def resolve_mcp_command():
    """解析本地 yuque-mcp 启动命令列表，找不到返回 None"""
    custom = os.environ.get("NOTEA_MCP_BIN", "").strip()
    if custom:
        return shlex.split(custom)
    local_bin = Path.home() / ".local" / "bin" / "yuque-mcp"
    if local_bin.exists() and os.access(str(local_bin), os.X_OK):
        return [str(local_bin)]
    which_bin = shutil.which("yuque-mcp")
    if which_bin:
        return [which_bin]
    npx_bin = shutil.which("npx")
    if npx_bin:
        return [npx_bin, "-y", "yuque-mcp"]
    return None


class McpStdioClient:
    """最小可用的 stdio MCP JSON-RPC 客户端（字节缓冲按行切分，避免缓冲丢行）"""

    def __init__(self, command=None, timeout=25.0):
        self.command = command or resolve_mcp_command()
        self.timeout = timeout
        self.proc = None
        self._buf = b""
        self._next_id = 1
        self._closed = False

    def open(self):
        if not self.command:
            raise SourceError("未找到本地 yuque-mcp 可执行文件（可设 NOTEA_MCP_BIN）")
        _, token = _subprocess_env()
        if not token:
            raise SourceError("未配置 API Token，MCP 服务无法鉴权")
        env, _ = _subprocess_env()
        try:
            self.proc = subprocess.Popen(
                self.command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                start_new_session=True,
            )
        except Exception as exc:
            raise SourceError("MCP 进程启动失败：%s" % exc)

        try:
            init_resp = self._request(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "notea-fetch", "version": "1.0"},
                },
                timeout=max(20.0, self.timeout),
            )
            if not init_resp.get("result"):
                raise SourceError("MCP initialize 返回异常：%s" % str(init_resp)[:160])
            self._notify("notifications/initialized", {})
        except Exception as exc:
            self.close()
            if isinstance(exc, SourceError):
                raise
            raise SourceError("MCP 握手失败：%s" % exc)
        return self

    def _send_raw(self, obj):
        if self.proc is None or self.proc.poll() is not None:
            raise SourceError("MCP 子进程已退出（code=%s）" % (self.proc.returncode if self.proc else "?"))
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except Exception as exc:
            raise SourceError("MCP 写入失败：%s" % exc)

    def _notify(self, method, params):
        self._send_raw({"jsonrpc": "2.0", "method": method, "params": params})

    def _read_message(self, timeout):
        """读一条完整 JSON-RPC 消息（跳过非 JSON 行），超时抛 SourceError"""
        import select

        deadline = time.time() + timeout
        fd = self.proc.stdout.fileno()
        while True:
            while b"\n" in self._buf:
                line, self._buf = self._buf.split(b"\n", 1)
                line = line.strip()
                if not line:
                    continue
                try:
                    return json.loads(line.decode("utf-8"))
                except Exception:
                    continue  # 非 JSON 日志行忽略
            remain = deadline - time.time()
            if remain <= 0:
                raise SourceError("MCP 响应超时（%ds）" % int(timeout))
            r, _, _ = select.select([fd], [], [], min(remain, 1.0))
            if not r:
                if self.proc.poll() is not None:
                    raise SourceError("MCP 子进程提前退出（code=%s）" % self.proc.returncode)
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                raise SourceError("MCP stdout 已关闭")
            self._buf += chunk

    def _request(self, method, params, timeout=None):
        rid = self._next_id
        self._next_id += 1
        timeout = timeout or self.timeout
        self._send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        deadline = time.time() + timeout
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                raise SourceError("MCP 请求 %s 超时" % method)
            msg = self._read_message(remain)
            if msg.get("id") == rid:
                return msg

    def call_tool(self, name, arguments, timeout=None):
        resp = self._request("tools/call", {"name": name, "arguments": arguments}, timeout=timeout)
        if "error" in resp:
            raise SourceError("MCP 工具 %s 报错：%s" % (name, str(resp["error"])[:180]))
        result = resp.get("result") or {}
        contents = result.get("content") or []
        texts = [c.get("text", "") for c in contents if isinstance(c, dict) and c.get("type") == "text"]
        joined = "\n".join(texts).strip()
        if result.get("isError"):
            raise SourceError("MCP 工具 %s 返回 isError：%s" % (name, joined[:180]))
        try:
            return json.loads(joined)
        except Exception as exc:
            raise SourceError("MCP 工具 %s 返回非 JSON 内容：%s" % (name, exc))

    def close(self):
        if self._closed:
            return
        self._closed = True
        proc = self.proc
        if proc is None:
            return
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        try:
            proc.wait(timeout=2)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            try:
                proc.wait(timeout=3)
            except Exception:
                pass


class McpSession:
    """通过本地 yuque-mcp 的 yuque_list_notes 抓取小记（内置限流保护，防高频封 IP）"""

    name = "MCP"
    page_size = OPENAPI_PAGE_SIZE
    page_interval = 1.5          # 外层默认页间隔（秒），叠加请求耗时后约 2s 一发
    min_interval = 1.5           # 通道内硬节流：任意两次 MCP tools/call 发起间隔不小于 1.5s
    rate_limit_cooldown = 20.0   # 命中 429/限流时的冷却秒数，只冷却重试 1 次

    def __init__(self, timeout=25.0):
        self.timeout = timeout
        self.client = None
        self._throttle = _IntervalThrottle(self.min_interval)

    def _ensure_open(self):
        if self.client is None:
            self.client = McpStdioClient(timeout=self.timeout).open()

    def _call_list_notes(self, limit, page):
        """带节流与 429 长退避的 list_notes 调用"""
        last_exc = None
        for attempt in range(2):
            self._throttle.wait()
            try:
                return self.client.call_tool(
                    "yuque_list_notes",
                    {"limit": limit, "page": page, "status": 0},
                )
            except Exception as exc:
                last_exc = exc
                if _is_rate_limit_error(exc) and attempt == 0:
                    print("  [MCP] 命中接口限流（429），冷却 %.0f 秒后重试 1 次…" % self.rate_limit_cooldown)
                    time.sleep(self.rate_limit_cooldown)
                    continue
                break
        if isinstance(last_exc, SourceError):
            raise last_exc
        raise SourceError("MCP 调用异常：%s" % last_exc)

    def preflight(self):
        try:
            self._ensure_open()
            payload = self._call_list_notes(5, 1)
            if not isinstance(payload, dict) or "notes" not in payload:
                raise SourceError("MCP yuque_list_notes 返回结构异常")
        except SourceError:
            raise
        except Exception as exc:
            raise SourceError("MCP 预检失败：%s" % exc)

    def fetch_page(self, offset, limit=OPENAPI_PAGE_SIZE):
        limit = max(1, min(OPENAPI_PAGE_SIZE, int(limit)))
        page = int(offset) // limit + 1
        self._ensure_open()
        payload = self._call_list_notes(limit, page)

        if not isinstance(payload, dict) or "notes" not in payload:
            raise SourceError("MCP 返回缺少 notes 字段")
        notes = []
        for n in payload.get("notes") or []:
            notes.append({
                "id": n.get("id"),
                "created_at": n.get("created_at"),
                "updated_at": n.get("updated_at"),
                "published_at": n.get("published_at"),
                "tags": n.get("tags") or [],
                "word_count": n.get("word_count"),
                "content": n.get("content_preview") or "",
                "_preview_only": True,   # 提示 save_notes：不要用短预览覆盖库里更长的正文
            })
        has_more = payload.get("has_more") is True
        return has_more, notes

    def close(self):
        if self.client is not None:
            self.client.close()
            self.client = None
