#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
语雀小记命令行入口（包内唯一 CLI 定义）
======================================

标准调用方式（pipx / pip 安装后）：
  notea <子命令>                 # 全局命令（推荐）
  python3 -m notea ...    # 模块方式运行（源码目录下）

交互模式：直接运行 notea（终端下）或 notea repl 进入
子命令：login / fetch / export / upload / sync / status(别名 stats) / fetch-js / repl / help
退出码：0 成功；1 参数错误；2 未登录或缺少 token；3 接口异常（含 429）或上传有失败。
"""

import argparse
import json
import shlex
import signal
import subprocess
import os
import sys
import time
from pathlib import Path

from . import __version__, api, export, fetch, upload
from .common import (
    API_BASE, DEFAULT_DB, DEFAULT_LIMIT, DEFAULT_OUT, build_page_js, db_snapshot,
    default_repo, describe_period, load_local_config, month_label, normalize_month, parse_ts,
)

NOTES_URL = "https://www.yuque.com/dashboard/notes"
LOGIN_URL = "https://www.yuque.com/login"
PROFILE_DIR = Path(os.environ.get("NOTEA_PROFILE") or os.environ.get(
    "YUQUE_PROFILE") or str(DEFAULT_DB.parent.parent / "profile"))
CHANNEL_NOTE = "内置 Chromium（Playwright），登录态仅存本机 profile，不上传任何服务器"

# ---------- 任务完成系统通知（macOS 原生通知中心） ----------

NOTIFY_COMMAND_LABELS = {
    "sync": "一键同步",
    "fetch": "抓取小记",
    "export": "导出文件",
    "upload": "上传到语雀",
}
_TASK_SUMMARY = {}
_CURRENT_ARGS = {}


def _send_system_notification(title, subtitle="", body="", sound="Glass"):
    """调用 macOS 原生 osascript 弹系统通知横幅；任何失败都静默忽略，不影响主命令结果。"""
    if sys.platform != "darwin":
        return False
    def _esc(value):
        return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    script = 'display notification "%s" with title "%s"' % (_esc(body), _esc(title))
    if subtitle:
        script += ' subtitle "%s"' % _esc(subtitle)
    if sound:
        script += ' sound name "%s"' % _esc(sound)
    try:
        subprocess.run(
            ["osascript", "-e", script],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=8,
        )
        return True
    except Exception:
        return False


def _notify_config_default():
    """config.json 中的 notify 开关，默认开启（True）。"""
    val = load_local_config().get("notify", True)
    return val if isinstance(val, bool) else True


def _notify_command_done(cmd, rc, elapsed):
    """任务结束统一发系统通知（终端直跑与菜单子进程都会经过这里，且只发一次）。"""
    label = NOTIFY_COMMAND_LABELS.get(cmd)
    if not label or sys.platform != "darwin":
        return
    if _CURRENT_ARGS.get("no_notify"):
        return
    if not _notify_config_default() and not _CURRENT_ARGS.get("notify_explicit"):
        return

    prefix = "预演" if _CURRENT_ARGS.get("dry_run") else ""
    if rc == 130:
        title = "⚠️ notea %s已中断" % prefix
        subtitle = "被用户取消（Ctrl+C）"
        sound = "Basso"
    elif rc == 0:
        title = "✅ notea %s完成" % prefix
        subtitle = "%s · 成功" % label
        sound = "Glass"
    else:
        title = "❌ notea %s未完成" % prefix
        subtitle = "%s · 退出码 %d" % (label, rc)
        sound = "Basso"

    parts = []
    if _CURRENT_ARGS.get("start") or _CURRENT_ARGS.get("end"):
        try:
            parts.append("范围 " + describe_period(_CURRENT_ARGS.get("start"), _CURRENT_ARGS.get("end")))
        except Exception:
            pass
    for key in (("fetch", "upload") if cmd == "sync" else (cmd,)):
        txt = _TASK_SUMMARY.get(key)
        if txt:
            parts.append(txt)
    parts.append("耗时 %.1f 秒" % elapsed)
    _send_system_notification(title, subtitle, "；".join(parts), sound=sound)

# 未登录时接口返回的状态码
AUTH_ERRORS = {"http_401", "http_403"}


# ---------- 浏览器会话 ----------

class PageSession:
    """把 Playwright 的 page 包成 fetch_notes 需要的会话对象（只要 .js）"""

    def __init__(self, page):
        self.page = page

    def js(self, code):
        return self.page.evaluate(code)


AUTH_STATE_FILE = PROFILE_DIR.parent / "auth.json"


def _save_storage_state(ctx):
    """登录/抓取有效时，把当前内存里的 cookie 显式导出为 JSON（权限 600）持久化。
    会话级 cookie（expires=-1）统一赋予 30 天有效期，避免关闭窗口即丢失。"""
    try:
        state = ctx.storage_state()
        cookies = state.get("cookies") or []
        future = time.time() + 30 * 86400
        for c in cookies:
            if c.get("expires", -1) in (-1, 0, None):
                c["expires"] = future
        state["cookies"] = cookies
        AUTH_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = str(AUTH_STATE_FILE) + ".tmp"
        Path(tmp).write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, str(AUTH_STATE_FILE))
    except Exception:
        pass


def _inject_storage_cookies(ctx):
    """启动浏览器后立即注入上次成功保存的 cookie（不依赖 Chromium sqlite cookie 的钥匙串解密）。"""
    try:
        if not AUTH_STATE_FILE.exists():
            return
        data = json.loads(AUTH_STATE_FILE.read_text(encoding="utf-8"))
        cookies = [c for c in (data.get("cookies") or []) if isinstance(c, dict) and "name" in c]
        if not cookies:
            return
        try:
            ctx.add_cookies(cookies)
        except Exception:
            # 个别字段不兼容时逐条容错注入
            for c in cookies:
                try:
                    ctx.add_cookies([c])
                except Exception:
                    pass
    except Exception:
        pass


def _clear_stale_profile_lock():
    """清理 ~/.notea/profile 的残留浏览器单实例锁：仅处理命令行 --user-data-dir 明确指向本 profile 的残留 Chromium。"""
    import signal
    lock_path = PROFILE_DIR / "SingletonLock"
    if not lock_path.exists() and not lock_path.is_symlink():
        return
    # 先尝试找到占用的 Chromium 主进程 PID（从 symlink 目标解析 hostname-<pid>）
    pids = []
    try:
        target = os.readlink(str(lock_path))
        tail = target.rsplit("-", 1)[-1]
        if tail.isdigit():
            pids.append(int(tail))
    except Exception:
        pass
    alive = []
    for pid in pids:
        try:
            os.kill(pid, 0)
        except OSError:
            continue  # 进程已死
        try:
            out = subprocess.run(["ps", "-p", str(pid), "-o", "args="], capture_output=True, text=True, timeout=3).stdout
            if ("--user-data-dir=" + str(PROFILE_DIR)) in out and "Chromium" in out or ("--user-data-dir=" + str(PROFILE_DIR)) in out and "chrome" in out.lower():
                alive.append(pid)
        except Exception:
            pass
    if alive:
        print("检测到上次残留的登录浏览器窗口仍在占用配置目录（PID %s），正在关闭旧窗口…" % ", ".join(map(str, alive)))
        for pid in alive:
            try:
                os.kill(pid, signal.SIGTERM)
            except Exception:
                pass
        time.sleep(2)
    # 清理遗留的单实例锁文件（死锁或旧进程刚退出的残留）
    for name in ("SingletonLock", "SingletonSocket", "SingletonCookie"):
        fp = PROFILE_DIR / name
        try:
            if fp.exists() or fp.is_symlink():
                fp.unlink()
        except Exception:
            pass


def launch_context(pw, headless):
    _clear_stale_profile_lock()
    try:
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=headless,
            viewport={"width": 1280, "height": 900},
            args=["--window-size=1280,900"],
        )
    except Exception:
        # 锁冲突导致启动失败时再清理一次后重试一次
        _clear_stale_profile_lock()
        ctx = pw.chromium.launch_persistent_context(
            user_data_dir=str(PROFILE_DIR),
            headless=headless,
            viewport={"width": 1280, "height": 900},
            args=["--window-size=1280,900"],
        )
    _inject_storage_cookies(ctx)
    return ctx


_PROBE_JS = r"""
(async () => {
  const timeoutMs = %(timeout)d;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs - 500);
  const guard = new Promise(resolve => setTimeout(() => resolve('__timeout__'), timeoutMs));
  const url = '%(api)s?offset=0&q=&filter_type=all&status=0&merge_dynamic_data=0&order=%(order)s&with_pinned_notes=true&limit=1';
  try {
    const work = (async () => {
      const r = await fetch(url, {credentials: 'include', signal: ctrl.signal});
      if (!r.ok) return JSON.stringify({error: 'http_' + r.status});
      const j = await r.json();
      return JSON.stringify({has_more: j.has_more === true, notes: (j.notes || []).slice(0, 1)});
    })();
    const res = await Promise.race([work, guard]);
    if (res === '__timeout__') return JSON.stringify({error: 'probe_timeout'});
    return res;
  } catch (e) {
    return JSON.stringify({error: 'probe_err:' + String((e && e.name) || e).slice(0, 40)});
  } finally {
    clearTimeout(timer);
  }
})()
"""


def probe_login(page, timeout_ms=9000):
    """
    在页面上下文里请求一页小记（带 AbortController + Promise.race 双重超时，防止 evaluate 无限挂起），判断登录态。

    返回 (state, status)：
      state = "ok" | "unauth" | "error"
    """
    from .common import DEFAULT_ORDER
    js = _PROBE_JS % {"timeout": int(timeout_ms), "api": API_BASE, "order": DEFAULT_ORDER}
    try:
        out = page.evaluate(js)
        data = json.loads(out)
    except Exception as exc:                       # 页面跳转/已关闭/执行上下文销毁等
        return "error", str(exc).splitlines()[0][:100]
    if data.get("error"):
        err = str(data["error"])
        if err in AUTH_ERRORS:
            return "unauth", err
        if "AbortError" in err or "timeout" in err:
            return "error", "probe_timeout"
        return "error", err
    return "ok", "200"


def probe_login_api(ctx, timeout_ms=8000):
    """
    用浏览器上下文自带的 HTTP 客户端（共享全部 cookie，含 httpOnly）直接请求小记接口：
    - 不受当前页面 URL 是否在 /login、是否 SPA 原地登录的限制，纯后台请求不改页面、不打断用户输入；
    - 不受 CORS 限制，原生支持 timeout。
    返回 (state, detail)：state = "ok" | "unauth" | "error"
    """
    url = (
        "%s?offset=0&q=&filter_type=all&status=0&merge_dynamic_data=0"
        "&order=%s&with_pinned_notes=true&limit=1"
    )
    from .common import DEFAULT_ORDER
    url = url % (API_BASE, DEFAULT_ORDER)
    try:
        resp = ctx.request.get(
            url,
            headers={"Referer": NOTES_URL},
            timeout=timeout_ms,
        )
        status = resp.status
        if status in (401, 403):
            return "unauth", "http_%d" % status
        if status == 200:
            try:
                data = resp.json()
                if isinstance(data, dict) and ("notes" in data or "data" in data or "has_more" in data):
                    return "ok", "200"
            except Exception:
                pass
            # 200 但返回了 HTML 登录页等异常内容
            return "unauth", "返回非预期内容"
        return "error", "http_%d" % status
    except Exception as exc:
        msg = str(exc).splitlines()[0][:80]
        if "Timeout" in msg or "timeout" in msg:
            return "error", "探测超时"
        return "error", msg


def safe_goto(page, url, tries=3):
    """
    打开页面。首次启动浏览器可能很慢，所以用 commit + 重试，
    并在超时后继续等待 DOM，避免冷启动把第一次登录挡在门外。
    """
    last = None
    for _ in range(tries):
        try:
            page.goto(url, wait_until="commit", timeout=30000)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=20000)
            except Exception:
                pass                       # 页面已在，DOM 慢一点不影响后续探测
            return True
        except Exception as exc:
            last = exc
            time.sleep(2)
    print("页面打开失败：%s" % str(last)[:120])
    return False


def goto_notes(page):
    ok = safe_goto(page, NOTES_URL)
    try:
        page.wait_for_timeout(1000)
    except Exception:
        pass
    return ok


# ---------- 子命令 ----------

# 这些路径属于登录/授权回调/二次验证流程，用户可能正在输入验证码或跳转，绝不强行导航打断
_LOGIN_FLOW_KEYWORDS = ("/login", "/oauth", "/passport", "/auth", "accounts.yuque", "dingtalk")


def _is_login_flow_url(url):
    u = (url or "").lower()
    return any(k in u for k in _LOGIN_FLOW_KEYWORDS)


def _active_page(ctx):
    """取浏览器里最后一个仍然打开的标签页（用户手动关旧标签/开新标签都能跟上）。"""
    try:
        pages = [pg for pg in ctx.pages if not pg.is_closed()]
        return pages[-1] if pages else None
    except Exception:
        return None


def _close_ctx_quietly(ctx):
    """关闭浏览器上下文，最多等 8 秒（daemon 线程超时即放行，绝不阻塞主流程退出）。"""
    if ctx is None:
        return
    import threading
    t = threading.Thread(target=_safe_close_call, args=(ctx,), daemon=True)
    try:
        t.start()
        t.join(timeout=8)
        if t.is_alive():
            print("关闭浏览器窗口较慢，已转为后台关闭，继续执行后续任务…")
    except Exception:
        pass


def _safe_close_call(ctx):
    try:
        ctx.close()
    except Exception:
        pass


def do_login(pw, wait_seconds=600, keep_open=False, out_ctx=None):
    """
    弹出浏览器让用户登录语雀，并可靠地等待登录生效：
    - 不强行打断 OAuth 回调 / 验证码 / 二次验证页面；
    - 自动跟随用户最新打开的标签页，手动关掉窗口立即感知退出；
    - 每步状态都有终端反馈，绝不静默卡死；
    - keep_open=True 时登录成功后保持浏览器窗口不关闭，并通过 out_ctx["ctx"] 交回调用方继续复用（避免关掉重开卡顿）。
    返回 True 表示登录成功。
    """
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    ctx = launch_context(pw, headless=False)
    page = _active_page(ctx)
    if page is None:
        page = ctx.new_page()
    safe_goto(page, LOGIN_URL)

    print("浏览器已打开，请在【notea 刚弹出的这个独立浏览器窗口】里扫码登录语雀。")
    print("（提示：你自己平时的 Chrome / Safari 已登录不共享到这个窗口，两边登录态独立；若你已在弹出的窗口登录但页面未跳转，程序也会自动识别）")
    print("登录成功后自动继续，无需手动关闭窗口；最长等 %d 秒（也可按 Ctrl+C 取消）。" % wait_seconds)
    deadline = time.time() + wait_seconds
    last_status = None
    last_report_ts = 0.0
    succeeded = False
    last_probe_ts = 0.0
    try:
        while time.time() < deadline:
            page = _active_page(ctx)
            if page is None:
                time.sleep(1.5)
                page = _active_page(ctx)
                if page is None:
                    print("检测到登录浏览器窗口已全部关闭，结束登录等待。")
                    break

            now_ts = time.time()
            # 核心修复：无论 URL 是否仍停在 /login（原地 SPA 登录/新窗口授权完原页局部刷新），都定期后台探测 cookie 是否已生效
            if now_ts - last_probe_ts >= 4.0:
                last_probe_ts = now_ts
                state, detail = probe_login_api(ctx, timeout_ms=8000)
                if state == "ok":
                    print("检测到登录态已生效！正在切换到小记页面…")
                    try:
                        if not page.is_closed():
                            page.goto(NOTES_URL, wait_until="domcontentloaded", timeout=15000)
                    except Exception as exc:
                        print("  跳转小记页提示（不影响登录结果）：%s" % str(exc).splitlines()[0][:60])
                    _save_storage_state(ctx)
                    print("登录成功，登录态已保存（Cookie 已持久化，下次运行免登录）")
                    succeeded = True
                    if out_ctx is not None:
                        out_ctx["ctx"] = ctx
                        out_ctx["page"] = _active_page(ctx) or page
                    return True

                url_now = ""
                try:
                    url_now = page.url or ""
                except Exception:
                    pass
                if state == "unauth":
                    status_msg = "窗口内尚未完成语雀登录（%s）" % detail
                else:
                    status_msg = "正在探测登录状态（%s）" % detail

                if status_msg != last_status or now_ts - last_report_ts >= 20:
                    print("  %s | 当前窗口页面：%s" % (status_msg, url_now[:65] or "about:blank"))
                    last_status = status_msg
                    last_report_ts = now_ts

            time.sleep(1.5)
    except KeyboardInterrupt:
        print("\n已取消登录等待。")
    finally:
        if succeeded and keep_open:
            pass  # 保留已登录的浏览器上下文交给调用方继续复用
        else:
            print("正在关闭登录浏览器窗口…")
            _close_ctx_quietly(ctx)

    if not succeeded:
        print("未获取到有效的小记登录态（已超时或取消）。")
    return False


def open_notes_session(pw, headless):
    """打开浏览器并落到小记页，返回 (ctx, page)；打不开返回 (None, None)"""
    ctx = launch_context(pw, headless=headless)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    if not goto_notes(page):
        _close_ctx_quietly(ctx)
        return None, None
    return ctx, page


def _popup_login_browser():
    """任务过程中遇到需要登录/授权时，直接弹出浏览器语雀登录页并等待完成（最长等 3 分钟）。"""
    from playwright.sync_api import sync_playwright
    try:
        with sync_playwright() as pw:
            return do_login(pw, wait_seconds=180)
    except Exception as exc:
        print("弹出登录授权页失败：%s" % exc, file=sys.stderr)
        return False


def cmd_login(args):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ok = do_login(pw, args.wait)
    return 0 if ok else 2


def _fetch_via_playwright(args, start, end):
    """兜底通道：通过 Playwright 浏览器会话抓小记（网页接口失效时自动弹登录授权）"""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        ctx, page = open_notes_session(pw, headless=not args.show)
        if ctx is None:
            print("打不开语雀小记页，检查网络后重试。")
            return 3

        state, detail = probe_login(page)
        if state == "unauth":
            print("登录态已失效（%s）。" % detail)
            if args.no_auto_login:
                print("已指定 --no-auto-login，跳过自动弹登录窗口。")
                _close_ctx_quietly(ctx)
                return 2
            print("自动进入登录流程，登录成功后接着同步……")
            _close_ctx_quietly(ctx)
            holder = {}
            if not do_login(pw, args.login_wait, keep_open=True, out_ctx=holder):
                return 2
            ctx = holder.get("ctx")
            page = holder.get("page") or _active_page(ctx)
            if ctx is None or page is None:
                ctx, page = open_notes_session(pw, headless=not args.show)
            if ctx is None or page is None:
                print("登录后仍打不开小记页，检查网络后重试。")
                return 3
            if "/dashboard/notes" not in (page.url or ""):
                goto_notes(page)
            state, detail = probe_login(page)
            if state != "ok":
                print("登录后探测仍失败（%s），可加 --show 观察页面。" % detail)
                _close_ctx_quietly(ctx)
                return 2
            print("已复用登录成功的浏览器会话，直接继续同步…")
        elif state == "error":
            print("接口调用异常：%s" % detail)
            print("如果是 http_429，说明被限流；等几分钟再试，或加 --show 观察页面。")
            _close_ctx_quietly(ctx)
            return 3

        interval = args.interval if args.interval is not None else 1.2
        bu = PageSession(page)
        try:
            res = fetch.fetch_all(
                bu,
                db_path=args.db,
                start=start,
                end=end,
                interval=interval,
                max_pages=args.max_pages,
                start_offset=args.offset,
                incremental=not args.full,
                backup=not getattr(args, "no_backup", False),
            )
        except Exception as exc:
            print("同步中断：%s" % exc)
            print("已入库的数据不受影响，重跑同一条命令会接着抓（幂等）。")
            _close_ctx_quietly(ctx)
            return 3
        _save_storage_state(ctx)
        _close_ctx_quietly(ctx)

    _print_fetch_summary(res, start, end, "Playwright")
    return 0


def _print_fetch_summary(res, start, end, channel_label, elapsed=None):
    scope = describe_period(start, end) if (start or end) else "全部小记"
    mode_text = {
        "incremental": "增量",
        "all": "全量",
        "range_updated_sorted": "时间段（提前停止）",
        "full_scan_filtered": "时间段（扫完整个历史）",
    }.get(res["mode"], res["mode"])
    print()
    extra = ("，耗时 %.1f 秒" % elapsed) if elapsed is not None else ""
    print("完成：%s · %s，扫描 %d 条，命中 %d 条，新增 %d 条，共 %d 页%s"
          % (scope, mode_text, res["scanned"], res["matched"], res["added"],
             res["pages"], extra))
    print("数据库现有 %d 条，最新更新时间 %s" % (res["db_total"], res["db_latest"]))
    print("本次抓取通道：%s" % channel_label)
    if res.get("stopped_early"):
        print("（已提前停止，后面的数据都是库里已同步过的）")
    _TASK_SUMMARY["fetch"] = "新增 %d 条（库内 %d 条）· %s" % (
        res["added"], res["db_total"], channel_label
    )


def _run_api_fetch_channel(session_cls, label, args, start, end, strict=False):
    """执行一个非浏览器抓取通道（CLI 或 MCP），返回 (退出码, 是否已完成)"""
    from .fetch_sources import SourceError

    interval = args.interval if args.interval is not None else getattr(session_cls, "page_interval", 1.2)
    min_iv = getattr(session_cls, "min_interval", 0)
    if min_iv and interval < min_iv:
        interval = min_iv
        print("[%s] 已启用防封 IP 节流：间隔不低于 %.1f 秒" % (label, min_iv))
    scope = describe_period(start, end) if (start or end) else "全部小记"
    print("[%s 通道] 预检连接与 Token 鉴权…" % label)
    session = session_cls()
    t0 = time.time()
    try:
        session.preflight()
    except SourceError as exc:
        session.close()
        print("[%s 通道] 预检未通过：%s%s" % (
            label, exc, "。" if strict else "，准备降级下一通道。"
        ))
        return (3, False) if strict else (0, False)

    print("[%s 通道] 开始抓取：%s（数据库 %s，单页 %d 条，间隔 %.2fs）"
          % (label, scope, args.db, session.page_size, interval))
    if args.full and (start or end):
        print("提示：已指定 --from/--to，按时间段处理，--full 不生效。")
    try:
        res = fetch.fetch_all(
            session,
            db_path=args.db,
            start=start,
            end=end,
            interval=interval,
            max_pages=args.max_pages,
            start_offset=args.offset,
            incremental=not args.full,
            backup=not getattr(args, "no_backup", False),
            page_size=session.page_size,
        )
    except Exception as exc:
        print("[%s 通道] 抓取中断：%s" % (label, exc))
        print("已入库的数据已保存（按 id 幂等），%s" % (
            "本次命令失败退出。" if strict else "接下来自动降级下一通道重新执行，不会重复计数已覆盖数据。"
        ))
        session.close()
        return (3, False) if strict else (3, False)

    session.close()
    _print_fetch_summary(res, start, end, label, elapsed=time.time() - t0)
    print("提示：需要按月文件就跑 notea export")
    return 0, True


def cmd_fetch(args):
    """抓取入口：默认按 CLI → MCP → Playwright 顺序自动降级；--engine 可指定单一通道"""
    start = normalize_month(args.start)
    end = normalize_month(args.end)
    if start and end and start > end:
        print("起始月份不能晚于结束月份：%s > %s" % (start, end))
        return 1

    from .fetch_sources import CliSession, McpSession

    engine = (getattr(args, "engine", None)
              or os.environ.get("NOTEA_FETCH_ENGINE", "").strip().lower()
              or "auto")

    if engine in ("auto", "cli"):
        strict = engine == "cli"
        rc, done = _run_api_fetch_channel(CliSession, "CLI(OpenAPI Token)", args, start, end, strict=strict)
        if done or strict:
            return rc
    if engine in ("auto", "mcp"):
        strict = engine == "mcp"
        rc, done = _run_api_fetch_channel(McpSession, "MCP(yuque-mcp)", args, start, end, strict=strict)
        if done or strict:
            return rc

    print("[Playwright 兜底通道] 使用浏览器会话抓取…")
    return _fetch_via_playwright(args, start, end)


def cmd_export(args):
    rc = export.export_notes(
        args.db, args.out, start=args.start, end=args.end,
        fmt=getattr(args, "format", "both"), full=args.full,
    )
    if rc == 0 or rc is None:
        _TASK_SUMMARY["export"] = "按月 HTML + Markdown 已更新"
        return 0
    return rc


UPLOAD_MODES = {
    "incremental": "增量：只传正文有变化的月份（按哈希判断）",
    "range": "时间段：范围内所有月份全部重传",
    "full": "全量：所有月份全部重传",
}


def _resolve_repo(args):
    repo = (getattr(args, "repo", None) or "").strip() or default_repo()
    if not repo:
        print("未指定目标知识库。任选一种方式配置：")
        print("  1. 命令行加参数：--repo 用户名/知识库")
        print("  2. 环境变量：export NOTEA_REPO=用户名/知识库")
        print("  3. 写入 ~/.notea/config.json：{\"repo\": \"用户名/知识库\"}")
        return None
    args.repo = repo
    return repo


def cmd_upload(args):
    """上传导出的 Markdown 到语雀知识库（增量 / 时间段 / 全量）"""
    if not _resolve_repo(args):
        return 2

    try:
        start = normalize_month(args.start)
        end = normalize_month(args.end)
    except ValueError as exc:
        print("参数有误：%s" % exc)
        return 1
    if start and end and start > end:
        print("起始月份不能晚于结束月份：%s > %s" % (start, end))
        return 1

    mode = args.mode
    if args.full:
        mode = "full"
    if mode == "range" and not (start or end):
        print("时间段模式要说明范围，例如：")
        print("  notea upload --mode range --from 2026-11 --to 2026-11")
        print("只想传某个月，也可以只写一头：--from 2026-11")
        return 1
    # 增量模式 + 时间段，等于「只在这个范围里找有变化的」；range/full 一律忽略哈希
    force = args.force or mode in ("range", "full")

    print("模式：%s" % UPLOAD_MODES[mode])
    if start or end:
        print("范围：%s" % describe_period(start, end))
    elif mode != "full":
        print("范围：全部月份")

    if not api.load_token():
        print("上传接口缺少访问凭证（API Token），正在弹出浏览器登录授权页面……")
        _popup_login_browser()
        print("网页登录流程结束。若上传仍提示 401，请将语雀 API Token 写入 ~/.notea/token（或设环境变量 YUQUE_TOKEN）。")
        print("Token 获取入口：语雀「设置 → Token」。")
        return 2

    try:
        stats = upload.upload_all(
            args.repo, args.out, args.db, start=start, end=end,
            dry_run=args.dry_run, force=force, interval=args.interval,
            place_toc=not args.no_toc,
        )
    except api.YuqueError as exc:
        print("上传中断：%s" % exc)
        if exc.status == 401:
            print("登录凭证已失效（401），正在弹出浏览器登录授权页面……")
            _popup_login_browser()
            print("若上传接口仍提示 401，说明是 API Token 过期，请在语雀「设置 → Token」重新生成后更新到 ~/.notea/token。")
        elif exc.status == 429:
            print("提示：被限流了，等几分钟重跑，已上传的部分不会重复处理。")
        return 3

    print()
    head = "预演结果" if args.dry_run else "完成"
    print("%s：共 %d 个月，新建 %d，更新 %d，跳过 %d（文件未动 %d），失败 %d"
          % (head, stats["total"], stats["created"], stats["updated"],
             stats["skipped"], stats.get("untouched", 0), stats["failed"]))
    if stats["placed"]:
        print("已归入年份目录：%d 篇" % stats["placed"])
    if stats["unplaced"]:
        print("以下月份没能自动归入目录，可在语雀里手动拖一下：%s"
              % "、".join(stats["unplaced"]))
    for err in stats["errors"][:5]:
        print("  失败明细：%s" % err)
    _TASK_SUMMARY["upload"] = "新建 %d，更新 %d，跳过 %d 个月%s" % (
        stats["created"], stats["updated"], stats["skipped"],
        ("，失败 %d" % stats["failed"]) if stats["failed"] else "",
    )
    if args.dry_run:
        print("（这是预演，语雀那边没有发生任何改动）")
    else:
        print("知识库：https://www.yuque.com/%s" % args.repo)
    return 0 if stats["failed"] == 0 else 3


def cmd_sync(args):
    """一键完成 fetch → export → upload（增量 / 时间段 / 全量）"""
    from types import SimpleNamespace
    if not _resolve_repo(args):
        return 2

    try:
        start = normalize_month(args.start)
        end = normalize_month(args.end)
    except ValueError as exc:
        print("参数有误：%s" % exc)
        return 1
    if start and end and start > end:
        print("起始月份不能晚于结束月份：%s > %s" % (start, end))
        return 1

    if args.full:
        label = "全量（抓全部 + 重写全部导出 + 重传全部）"
        up_start = up_end = None
        up_mode = "full"
    elif start or end:
        label = "时间段 %s" % describe_period(start, end)
        up_start, up_end = start, end
        up_mode = "incremental"
    else:
        label = "增量（只抓新的 + 只导变化的 + 只传变化的）"
        up_start = up_end = None
        up_mode = "incremental"

    print("=== 一键同步 · %s ===" % label)
    t0 = time.time()

    # 1/3 抓取
    print("\n[1/3] fetch 抓取小记")
    fetch_args = SimpleNamespace(
        start=args.start, end=args.end, db=args.db,
        show=args.show, no_auto_login=args.no_auto_login,
        login_wait=args.login_wait,
        full=bool(args.full and not (start or end)),
        interval=args.interval, max_pages=args.max_pages, offset=0,
        no_backup=getattr(args, "no_backup", False),
        engine=getattr(args, "engine", None),
    )
    rc = cmd_fetch(fetch_args)
    if rc != 0:
        print("\n抓取未成功（退出码 %d），已中止，不再导出和上传。" % rc)
        return rc

    # 2/3 导出：始终全量扫描本地库，按数据指纹只重写变化的月份。
    # 不传 --from/--to 给 export，避免把月页的「返回索引」改写成临时范围索引。
    print("\n[2/3] export 导出 HTML + Markdown")
    export_args = SimpleNamespace(
        db=args.db, out=args.out, start=None, end=None, full=args.full,
    )
    rc = cmd_export(export_args)
    if rc != 0:
        print("\n导出未成功（退出码 %d），已中止，不上传。" % rc)
        return rc

    # 3/3 上传
    print("\n[3/3] upload 上传到语雀知识库")
    upload_args = SimpleNamespace(
        repo=args.repo, out=args.out, db=args.db,
        start=up_start, end=up_end, mode=up_mode,
        full=args.full, force=args.force,
        dry_run=args.dry_run, no_toc=args.no_toc,
        interval=args.interval if args.interval is not None else 1.2,
    )
    rc = cmd_upload(upload_args)
    if rc != 0:
        print("\n上传存在失败（退出码 %d）。" % rc)
        return rc

    print("\n三步全部完成（%s），总耗时 %.1f 秒。" % (label, time.time() - t0))
    return 0


def _describe_login_state():
    """优先检查持久化的 auth.json 里 _yuque_session 是否存在且未过期（不启动浏览器，速度快且不被 sqlite 解密失败误导）。"""
    import time as _t
    now_ts = _t.time()
    if AUTH_STATE_FILE.exists():
        try:
            data = json.loads(AUTH_STATE_FILE.read_text(encoding="utf-8"))
            sess = [c for c in (data.get("cookies") or []) if c.get("name") == "_yuque_session"]
            if sess:
                exp = float(sess[0].get("expires") or 0)
                if exp > now_ts:
                    exp_str = _t.strftime("%Y-%m-%d", _t.localtime(exp))
                    return "已保存有效登录态（会话有效期至 %s，运行时会自动注入，失效会自动弹窗补登）" % exp_str
                return "登录态已过期（下次抓取会自动弹出登录窗口）"
        except Exception:
            pass
        return "已保存登录态文件（有效性将在下次抓取时自动校验）"
    return "未登录（下次抓取需要登录时会自动弹出登录授权窗口，登录一次后续免登）"


def cmd_status(args):
    """查看数据库统计、最近月份与登录态（合并原 stats 子命令）"""
    import sqlite3

    db = Path(args.db)
    if not db.exists():
        print("错误：数据库不存在：%s" % db, file=sys.stderr)
        return 1
    conn = sqlite3.connect(str(db))
    try:
        total, latest = db_snapshot(conn)
        with_tags = conn.execute("SELECT COUNT(*) FROM notes WHERE tags != '[]'").fetchone()[0]
        min_ts = conn.execute("SELECT MIN(created_at) FROM notes").fetchone()[0]
        rows = conn.execute(
            "SELECT substr(created_at,1,7) m, COUNT(*) c FROM notes "
            "GROUP BY m ORDER BY m DESC LIMIT 3").fetchall()
    except sqlite3.OperationalError as exc:
        print("错误：无法读取数据库（%s）" % exc, file=sys.stderr)
        return 1
    finally:
        conn.close()
    min_local = parse_ts(min_ts).strftime("%Y-%m-%d") if parse_ts(min_ts) else "-"
    print("数据库：%s" % db)
    print("总条数：%d（带标签 %d），最早日期 %s，最新更新 %s（北京时间）"
          % (total, with_tags, min_local, latest))
    if rows:
        print("最近月份：" + "，".join("%s %d 条" % (m, c) for m, c in rows))
    print("登录状态：%s" % _describe_login_state())
    token_ok = bool(api.load_token())
    print("API Token：%s（用于 CLI/MCP 小记抓取与上传知识库）"
          % ("已配置，无需浏览器登录即可抓取" if token_ok else "未配置，抓取将降级到 Playwright 浏览器"))
    print("抓取通道：CLI(OpenAPI Token) → MCP(yuque-mcp) → Playwright（默认 auto 自动降级）")
    return 0


def cmd_fetch_js(args):
    """fetch-js 子命令：输出可在浏览器控制台手动执行的抓取 JS"""
    print(build_page_js(args.offset, args.limit, order=args.order))
    print("# 用法：在已登录语雀的浏览器控制台执行上述 JS，返回 JSON；")
    print("# 日常自动同步请直接用 notea fetch 或 notea sync。")
    return 0


# ---------- 参数 ----------

SUB_HELP = {}


def cmd_help(args):
    topic = (args.topic or "").strip().lower()
    if not topic:
        build_parser().print_help()
        return 0
    sp = SUB_HELP.get(topic)
    if sp is None:
        print("没有这个命令：%s" % topic, file=sys.stderr)
        print("可用命令：%s" % "、".join(SUB_HELP), file=sys.stderr)
        return 1
    sp.print_help()
    return 0


def build_parser():
    p = argparse.ArgumentParser(
        prog="notea",
        description="语雀小记命令行工具：抓取小记到 sqlite → 按月导出 HTML/Markdown → 增量上传语雀知识库",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "常用示例：\n"
            "  notea login                   首次登录（弹出浏览器扫码）\n"
            "  notea sync                    一键增量：抓 → 导 → 传\n"
            "  notea sync --from 2026-11     一键同步指定月份至今\n"
            "  notea sync --full             一键全量兜底\n"
            "  notea fetch --from 2026-11    只抓某个月份至今\n"
            "  notea status                  查看库内条数与登录态\n"
            "\n"
            "退出码：0 成功 / 1 参数错误 / 2 未登录或缺少 token / 3 接口异常或部分上传失败"
        ),
    )
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    sub = p.add_subparsers(dest="command", metavar="<子命令>")

    p_login = sub.add_parser("login", help="首次登录（弹出浏览器，登录态存本地）",
                             description="登录语雀：弹出浏览器，登录成功后把登录态存到本地 profile")
    p_login.add_argument("--wait", type=int, default=600, metavar="秒", help="最长等待秒数（默认 600）")
    p_login.set_defaults(func=cmd_login)

    p_fetch = sub.add_parser("fetch", help="抓取小记写入 sqlite",
                             description="抓取小记写入 sqlite（默认 CLI → MCP → Playwright 自动降级）")
    p_fetch.add_argument("--from", "--start", dest="start", metavar="YYYY-MM",
                         help="起始月份（含边界月，可写 YYYY-MM-DD）")
    p_fetch.add_argument("--to", "--end", dest="end", metavar="YYYY-MM",
                         help="结束月份（含边界月，可写 YYYY-MM-DD）")
    p_fetch.add_argument("--db", default=str(DEFAULT_DB), metavar="路径", help="sqlite 路径（默认 ~/.notea/data/notea.db）")
    p_fetch.add_argument("--engine", default=None, choices=("auto", "cli", "mcp", "playwright"),
                         help="抓取通道：auto 按 CLI→MCP→Playwright 自动降级（默认），或指定单一通道；也可用环境变量 NOTEA_FETCH_ENGINE")
    p_fetch.add_argument("--interval", type=float, default=None,
                         metavar="秒", help="每页间隔秒数（默认：CLI 0.8s、MCP 1.5s 防封 IP、浏览器 1.2s；通道内另有最小发起间隔节流与 429 长退避）")
    p_fetch.add_argument("--max-pages", type=int, default=None, metavar="页", help="最多抓多少页（CLI/MCP 每页 50 条，浏览器每页 20 条）")
    p_fetch.add_argument("--offset", type=int, default=0, metavar="偏移", help="起始 offset（断点续跑用）")
    p_fetch.add_argument("--full", action="store_true",
                         help="全量模式：翻完所有页（默认是增量，遇到无变化即停）")
    p_fetch.add_argument("--show", action="store_true", help="显示浏览器窗口，便于排查")
    p_fetch.add_argument("--no-auto-login", action="store_true",
                         help="登录失效时只提示，不自动弹出登录窗口")
    p_fetch.add_argument("--login-wait", type=int, default=300,
                         metavar="秒", help="自动登录最长等待秒数（默认 300）")
    p_fetch.add_argument("--no-backup", action="store_true",
                         help="本次抓取不备份本地数据库（默认写入前备份到 data/backups/，滚动保留 3 份）")
    p_fetch.add_argument("--no-notify", action="store_true", dest="no_notify",
                          help="完成后不发送 macOS 系统通知（默认会发）")
    p_fetch.add_argument("--notify", action="store_true", dest="notify_explicit",
                          help="即使全局默认关闭通知，本次仍发送完成通知")
    p_fetch.set_defaults(func=cmd_fetch)

    p_export = sub.add_parser("export", help="从 sqlite 生成按月 HTML + Markdown",
                              description="从 sqlite 生成按月 HTML + Markdown（默认全量导出）")
    p_export.add_argument("--from", "--start", dest="start", metavar="YYYY-MM", help="起始月份")
    p_export.add_argument("--to", "--end", dest="end", metavar="YYYY-MM", help="结束月份")
    p_export.add_argument("--db", default=str(DEFAULT_DB), metavar="路径", help="sqlite 路径")
    p_export.add_argument("--out", default=str(DEFAULT_OUT), metavar="目录", help="输出目录（默认 ~/.notea/exports/）")
    p_export.add_argument("--format", default="both", choices=("both", "html", "md"),
                          help="导出格式（默认 both：HTML + Markdown）")
    p_export.add_argument("--full", action="store_true",
                          help="忽略导出状态，所有月份全部重写（默认只写数据有变化的月份）")
    p_export.add_argument("--no-notify", action="store_true", dest="no_notify",
                          help="完成后不发送 macOS 系统通知（默认会发）")
    p_export.add_argument("--notify", action="store_true", dest="notify_explicit",
                          help="即使全局默认关闭通知，本次仍发送完成通知")
    p_export.set_defaults(func=cmd_export)

    p_upload = sub.add_parser("upload", help="把导出的 Markdown 上传到语雀知识库（增量/时间段/全量）",
                               description="把 exports/ 里的按月 Markdown 上传到语雀知识库：默认增量，也可指定时间段或全量")
    p_upload.add_argument("--repo", default=None, metavar="用户/知识库",
                          help="目标知识库（默认取环境变量 NOTEA_REPO 或 ~/.notea/config.json 中的 repo）")
    p_upload.add_argument("--out", default=str(DEFAULT_OUT), metavar="目录",
                          help="导出目录（默认 exports/）")
    p_upload.add_argument("--db", default=str(DEFAULT_DB), metavar="路径",
                          help="记录增量状态的 sqlite（默认 ~/.notea/data/notea.db）")
    p_upload.add_argument("-m", "--mode", choices=("incremental", "range", "full"),
                          default="incremental", metavar="模式",
                          help="incremental 增量（默认）/ range 时间段内全部重传 / full 全部重传")
    p_upload.add_argument("--from", "--start", dest="start", metavar="YYYY-MM",
                          help="起始月份（含），可写 YYYY-MM-DD")
    p_upload.add_argument("--to", "--end", dest="end", metavar="YYYY-MM",
                          help="结束月份（含），可写 YYYY-MM-DD")
    p_upload.add_argument("--full", action="store_true",
                          help="等同 --mode full：忽略哈希，所有月份重传")
    p_upload.add_argument("--force", action="store_true",
                          help="忽略哈希：配合 --from/--to 可只重传某几段")
    p_upload.add_argument("--dry-run", action="store_true", help="只对比差异，不改动语雀")
    p_upload.add_argument("--no-toc", action="store_true", help="不处理目录归类（只同步正文）")
    p_upload.add_argument("--interval", type=float, default=1.2, metavar="秒",
                          help="请求间隔秒数，勿低于 1（默认 1.2）")
    p_upload.add_argument("--no-notify", action="store_true", dest="no_notify",
                          help="完成后不发送 macOS 系统通知（默认会发）")
    p_upload.add_argument("--notify", action="store_true", dest="notify_explicit",
                          help="即使全局默认关闭通知，本次仍发送完成通知")
    p_upload.set_defaults(func=cmd_upload)


    p_sync = sub.add_parser(
        "sync", help="一键跑完 fetch → export → upload（增量/时间段/全量）",
        description="一键同步：依次执行 fetch → export → upload。默认增量；--from/--to 限定时间段；--full 全量",
    )
    p_sync.add_argument("--from", "--start", dest="start", metavar="YYYY-MM",
                        help="起始月份（含），只抓/只传这段时间，可写 YYYY-MM-DD")
    p_sync.add_argument("--to", "--end", dest="end", metavar="YYYY-MM",
                        help="结束月份（含），只抓/只传这段时间，可写 YYYY-MM-DD")
    p_sync.add_argument("--full", action="store_true",
                        help="全量一条龙：全量抓取 + 全部重写导出 + 全部重传")
    p_sync.add_argument("--repo", default=None, metavar="用户/知识库",
                        help="目标知识库（默认取环境变量 NOTEA_REPO 或 ~/.notea/config.json 中的 repo）")
    p_sync.add_argument("--out", default=str(DEFAULT_OUT), metavar="目录",
                        help="导出目录（默认 exports/）")
    p_sync.add_argument("--db", default=str(DEFAULT_DB), metavar="路径",
                        help="sqlite 路径（默认 ~/.notea/~/.notea/data/notea.db）")
    p_sync.add_argument("--interval", type=float, default=None, metavar="秒",
                        help="请求间隔秒数（默认：抓取按通道取 CLI 0.8s / MCP 1.5s / 浏览器 1.2s，上传 1.2 秒）")
    p_sync.add_argument("--engine", default=None, choices=("auto", "cli", "mcp", "playwright"),
                        help="抓取步骤使用的通道（默认 auto：CLI → MCP → Playwright 自动降级）")
    p_sync.add_argument("--max-pages", type=int, default=None, metavar="页",
                        help="抓取最多翻多少页（调试用）")
    p_sync.add_argument("--force", action="store_true",
                        help="上传时忽略哈希：增量/时间段模式下把范围内的月份全部重传")
    p_sync.add_argument("--dry-run", action="store_true",
                        help="抓取和导出照常执行，只有最后上传改为预演（不改动语雀）")
    p_sync.add_argument("--no-toc", action="store_true",
                        help="上传时不处理目录归类")
    p_sync.add_argument("--show", action="store_true",
                        help="抓取时显示浏览器窗口，便于排查")
    p_sync.add_argument("--no-auto-login", action="store_true",
                        help="抓取登录失效时只提示，不自动弹出登录窗口")
    p_sync.add_argument("--login-wait", type=int, default=300, metavar="秒",
                        help="自动登录最长等待秒数（默认 300）")
    p_sync.add_argument("--no-backup", action="store_true",
                         help="抓取步骤前不备份本地数据库（默认备份到 data/backups/）")
    p_sync.add_argument("--no-notify", action="store_true", dest="no_notify",
                          help="完成后不发送 macOS 系统通知（默认会发）")
    p_sync.add_argument("--notify", action="store_true", dest="notify_explicit",
                          help="即使全局默认关闭通知，本次仍发送完成通知")
    p_sync.set_defaults(func=cmd_sync)

    p_status = sub.add_parser("status", aliases=["stats"], help="查看数据库统计与登录态（同 stats）",
                              description="查看本地库条数、带标签数、最近月份与登录态")
    p_status.add_argument("--db", default=str(DEFAULT_DB), metavar="路径",
                          help="sqlite 路径（默认 ~/.notea/~/.notea/data/notea.db）")
    p_status.set_defaults(func=cmd_status)

    p_fjs = sub.add_parser("fetch-js", help="输出浏览器控制台手动抓取用的 JS（应急备用）",
                           description="输出单页抓取 JS，供在已登录语雀页面的控制台手动执行")
    p_fjs.add_argument("--offset", type=int, default=0, metavar="偏移", help="起始偏移（默认 0）")
    p_fjs.add_argument("--limit", type=int, default=DEFAULT_LIMIT, metavar="条数",
                       help="单页条数（默认 %d，上限 %d）" % (DEFAULT_LIMIT, DEFAULT_LIMIT))
    p_fjs.add_argument("--order", default="content_updated_at",
                       choices=("content_updated_at", "created_at"),
                       help="排序字段（默认 content_updated_at）")
    p_fjs.set_defaults(func=cmd_fetch_js)

    p_help = sub.add_parser("help", help="查看帮助（help fetch 看某命令参数）",
                            description="查看帮助：不带参数看总览，带命令名看该命令的全部参数")
    p_help.add_argument("topic", nargs="?", metavar="命令", help="命令名，如 fetch")
    p_help.set_defaults(func=cmd_help)

    p_repl = sub.add_parser("repl", help="进入交互模式（REPL），连续输入子命令执行",
                            description="进入交互式会话：支持历史记录（↑/↓）、Tab 补全、Ctrl+C 中断当前命令")
    p_repl.set_defaults(func=cmd_repl)

    SUB_HELP.clear()
    for name in ("login", "fetch", "export", "upload", "sync", "status", "stats", "fetch-js", "help", "repl"):
        SUB_HELP[name] = sub.choices[name]
    return p


# ---------- 交互模式（REPL） ----------

REPL_BANNER = """notea 交互模式（v%(version)s）
↑/↓ 方向键选择子命令，回车执行，或直接按编号前的数字键快捷执行；q / Esc / 0 退出。"""

REPL_EXIT_WORDS = {"exit", "quit", "q", ":q", "bye"}


def _repl_completer_options():
    """构建 Tab 补全映射：子命令名 -> 该子命令支持的选项列表"""
    try:
        parser = build_parser()
    except Exception:
        return {}
    mapping = {}
    for name, sp in parser._subparsers._group_actions[0].choices.items():
        opts = sorted(k for k in sp._option_string_actions if k.startswith("--"))
        mapping.setdefault(name, opts)
    return mapping


def _run_subprocess_command(tokens):
    """在独立进程组的子进程中运行子命令；Ctrl+C 由主进程转发整组信号，超时整组强杀。"""
    import signal
    cmdline = [sys.executable, "-m", "notea"] + tokens
    try:
        proc = subprocess.Popen(cmdline, stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception as exc:
        print("启动子命令失败：%s" % exc, file=sys.stderr)
        return 3
    try:
        return proc.wait()
    except KeyboardInterrupt:
        # 通知子进程组（含 node driver / Chromium）优雅中断，3 秒未退则整组强杀
        try:
            os.killpg(proc.pid, signal.SIGINT)
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except Exception:
                proc.kill()
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
        except Exception:
            pass
        print("\n已中断当前命令（已写入的数据保留），回到交互提示符。")
        return 130


def _run_inline_command(tokens):
    """在 REPL 进程内直接执行轻量子命令（status/export/help 等）。"""
    try:
        return main(tokens)
    except SystemExit as exc:
        # argparse 的 -h / --help（code 0）或参数错误（code 2）只结束本条命令，不结束会话
        code = exc.code or 0
        if code:
            print("[命令退出码 %d]" % code)
        return 0
    except KeyboardInterrupt:
        print("\n已中断当前命令，回到交互提示符。")
        return 130
    except Exception as exc:
        print("执行出错：%s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


# ---- 菜单选择组件 ----

MAIN_MENU_ITEMS = [
    ("sync",   "同步 sync",       "依次完成 抓取 → 导出 → 上传"),
    ("fetch",  "抓取 fetch",      "把语雀小记抓到本地 sqlite 数据库"),
    ("export", "导出 export",     "从本地 sqlite 数据库导出生成 HTML + Markdown 文件"),
    ("upload", "上传 upload",     "把导出的 Markdown 增量上传到语雀"),
    ("status", "状态 status",     "查看库内条数、最近月份与登录状态"),
    ("manual", "手动",             "进入提示符直接敲子命令（输 menu 返回菜单）"),
    ("help",   "帮助 help",       "查看全部子命令说明"),
    ("exit",   "退出",            "退出交互模式（也可按 q / Esc / Ctrl+D）"),
]


def _read_menu_key(fd):
    """读取一个方向键/单键输入，返回 'up'/'down'/'enter'/'esc' 或普通字符。"""
    import select
    ch = os.read(fd, 1)
    if not ch:
        return "esc"
    if ch in (b"\r", b"\n"):
        return "enter"
    if ch == b"\x1b":
        r, _, _ = select.select([fd], [], [], 0.05)
        if r:
            seq = b""
            while len(seq) < 2:
                part = os.read(fd, 2 - len(seq))
                if not part:
                    break
                seq += part
            if seq in (b"[A", b"OA"):
                return "up"
            if seq in (b"[B", b"OB"):
                return "down"
        return "esc"
    try:
        return ch.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _display_width(text):
    """计算字符串在终端中的显示列宽：中文/全角算 2 列，组合字符算 0 列，其余算 1 列。"""
    import unicodedata
    w = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        w += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return w


def _pad_display(text, width):
    """按终端显示列宽用空格补齐到 width 列（解决中英文混排左对齐错位）。"""
    return text + " " * max(0, width - _display_width(text))


def _select_menu(title, items):
    """显示可选菜单并返回选中的 items 索引；取消/退出请求返回 None。

    items: [(key, label, desc), ...]
    TTY 下支持 ↑/↓ 方向键高亮 + 回车选中 + 数字键直选；非 TTY（管道/重定向）降级为输入序号或名称。
    """
    import termios
    import tty

    is_tty = sys.stdin.isatty() and sys.stdout.isatty()
    if not is_tty:
        print("\n" + title)
        def _num(i):
            return 0 if items[i][0] == "back" else i + 1 - sum(1 for j in range(i) if items[j][0] == "back")
        col_w = max(_display_width("%d. %s" % (_num(i), items[i][1])) for i in range(len(items))) + 3
        for i, (key, label, desc) in enumerate(items):
            line = "  %s" % _pad_display("%d. %s" % (_num(i), label), col_w)
            print(line + (desc or ""))
        while True:
            try:
                raw = input("请选择编号或名称（0 或 q 返回/退出）: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return None
            if raw == "0" or raw.lower() in ("q", "quit", "exit"):
                return None
            if raw.isdigit() and 1 <= int(raw) <= len(items):
                return int(raw) - 1
            matched = [i for i, (k, l, _) in enumerate(items) if k == raw.lower()]
            if matched:
                return matched[0]
            print("无效选择：%s（请输入 1-%d 的编号）" % (raw, len(items)))

    fd = sys.stdin.fileno()
    out = sys.stdout
    pos = 0
    n = len(items)
    # 进入新菜单前清空当前屏幕（保留向上滚动历史），不残留上一屏菜单或旧命令输出
    out.write("\x1b[2J\x1b[H")
    out.write(title + "\n")
    out.flush()

    def _num(i):
        return 0 if items[i][0] == "back" else i + 1 - sum(1 for j in range(i) if items[j][0] == "back")

    label_col_w = max(_display_width("%d. %s" % (_num(i), items[i][1])) for i in range(n)) + 3

    def draw_line(i):
        key, label, desc = items[i]
        prefix = "  ❯ " if i == pos else "    "
        num_label = _pad_display("%d. %s" % (_num(i), label), label_col_w)
        text = "%s%s%s" % (prefix, num_label, desc or "")
        if i == pos:
            return "\r\x1b[2K\x1b[36m\x1b[1m" + text + "\x1b[0m\n"
        return "\r\x1b[2K" + text + "\n"

    for i in range(n):
        out.write(draw_line(i))
    out.write("\x1b[?25l")  # 隐藏光标
    out.flush()

    try:
        old = termios.tcgetattr(fd)
        tty.setcbreak(fd)  # 用 cbreak 而非 raw，保留输出换行映射 OPOST
        try:
            while True:
                k = _read_menu_key(fd)
                if k in ("up", "k"):
                    pos = (pos - 1) % n
                elif k in ("down", "j"):
                    pos = (pos + 1) % n
                elif k == "enter":
                    return pos
                elif k in ("esc", "q", "0"):
                    return None
                elif k.isdigit():
                    num = int(k)
                    if 1 <= num <= n:
                        return num - 1
                    continue
                else:
                    continue
                # 重绘整个列表：当前光标在菜单最后一行之下，先上移 n 行逐行覆盖重绘
                out.write("\x1b[%dA" % n)
                for i in range(n):
                    out.write(draw_line(i))
                out.flush()
        except KeyboardInterrupt:
            return None
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
            # 光标此时位于菜单最后一行之下，恢复光标显示即可，后续输出自然接续
            out.write("\x1b[?25h\r")
            out.flush()
    finally:
        out.write("\x1b[?25h")
        out.flush()


def _ask_month(prompt, default=""):
    """在普通 input 模式下询问月份（YYYY-MM），返回规范化后的 YYYY-MM 或 None（取消）。"""
    suffix = "（回车默认 %s，输入 q 返回）: " % default if default else "（格式如 2026-11，输入 q 返回）: "
    while True:
        try:
            raw = input(prompt + suffix).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if raw.lower() in ("q", "quit"):
            return None
        if not raw and default:
            return default
        if raw:
            try:
                return normalize_month(raw)
            except ValueError as exc:
                print("月份格式不正确：%s，请重试。" % exc)
                continue
        print("请输入月份，或输入 q 返回。")


def _ask_optional_end():
    while True:
        try:
            raw = input("结束月份（直接回车 = 至今；输入 q 返回）: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return None
        if raw.lower() in ("q", "quit"):
            return None
        if not raw:
            return ""  # 空字符串表示不限结束月
        try:
            return normalize_month(raw)
        except ValueError as exc:
            print("月份格式不正确：%s，请重试。" % exc)


def _ask_range():
    """时间段向导：返回 (start, end) 或 None（用户取消）。"""
    from datetime import datetime
    cur = datetime.now().strftime("%Y-%m")
    start = _ask_month("起始月份", default=cur)
    if start is None:
        return None
    end = _ask_optional_end()
    if end is None:
        return None
    return start, end
def _wizard_args(choice_key):
    """根据主菜单选项生成最终子命令参数列表；返回 None 表示用户取消/返回主菜单。"""
    if choice_key in ("status", "help"):
        return [choice_key]

    if choice_key == "sync":
        items = [
            ("inc",   "增量同步",     "只抓新的，只导和传有变化的月份（日常推荐）"),
            ("range", "时间段同步",   "指定起止月份，只同步该时间段内的数据"),
            ("full",  "全量同步",     "全量抓取 + 全部重写导出 + 全部重传（兜底用）"),
            ("back",  "返回主菜单",   "按数字键 0 返回"),
        ]
        i = _select_menu("【同步】请选择同步方式：", items)
        if i is None or items[i][0] == "back":
            return None
        kind = items[i][0]
        if kind == "inc":
            return ["sync"]
        if kind == "full":
            return ["sync", "--full"]
        rng = _ask_range()
        if not rng:
            return None
        start, end = rng
        args = ["sync", "--from", start]
        if end:
            args += ["--to", end]
        return args

    if choice_key == "fetch":
        items = [
            ("inc",   "增量抓取",     "遇到整页无变化即停（日常推荐）"),
            ("range", "时间段抓取",   "只抓指定起止月份的小记"),
            ("full",  "全量抓取",     "翻完所有历史页，补回漏抓数据（--full）"),
            ("back",  "返回主菜单",   "按数字键 0 返回"),
        ]
        i = _select_menu("【抓取小记】请选择抓取范围：", items)
        if i is None or items[i][0] == "back":
            return None
        kind = items[i][0]
        if kind == "inc":
            return ["fetch"]
        if kind == "full":
            return ["fetch", "--full"]
        rng = _ask_range()
        if not rng:
            return None
        start, end = rng
        args = ["fetch", "--from", start]
        if end:
            args += ["--to", end]
        return args

    if choice_key == "export":
        items = [
            ("inc",   "增量导出",     "按内容指纹只重写有变化的月份（默认）"),
            ("range", "时间段导出",   "只导出指定起止月份的小记并生成对应索引"),
            ("full",  "全量重写导出", "强制重写全部月份文件（--full）"),
            ("back",  "返回主菜单",   "按数字键 0 返回"),
        ]
        i = _select_menu("【导出文件】请选择导出方式：", items)
        if i is None or items[i][0] == "back":
            return None
        kind = items[i][0]
        if kind == "inc":
            return ["export"]
        if kind == "full":
            return ["export", "--full"]
        rng = _ask_range()
        if not rng:
            return None
        start, end = rng
        args = ["export", "--from", start]
        if end:
            args += ["--to", end]
        return args

    if choice_key == "upload":
        items = [
            ("inc",   "增量上传",     "只上传正文有变化的月份（默认）"),
            ("range", "指定范围重传", "强制重传指定月份区间的文档"),
            ("full",  "全量重传",     "全部月份强制重新上传（--full）"),
            ("back",  "返回主菜单",   "按数字键 0 返回"),
        ]
        i = _select_menu("【上传到语雀】请选择上传方式：", items)
        if i is None or items[i][0] == "back":
            return None
        kind = items[i][0]
        if kind == "inc":
            return ["upload"]
        if kind == "full":
            return ["upload", "--full"]
        rng = _ask_range()
        if not rng:
            return None
        start, end = rng
        args = ["upload", "-m", "range", "--from", start]
        if end:
            args += ["--to", end]
        return args

    return None


def _wait_return_key(prompt="按任意键返回菜单…"):
    """status / help 等查看类命令执行完后停留在结果页，等用户按键后再返回菜单。"""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return
    import termios
    import tty
    out = sys.stdout
    out.write("\n\x1b[2m" + prompt + "\x1b[0m")
    out.flush()
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        try:
            while True:
                if _read_menu_key(fd):
                    break
        except KeyboardInterrupt:
            pass
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _exec_tokens(tokens):
    """执行一条子命令（浏览器/上传类走隔离子进程）。"""
    if sys.stdout.isatty():
        sys.stdout.write("\x1b[2J\x1b[H")  # 清掉旧菜单，让执行过程/结果独占当前屏幕
    print(">>> 执行：notea %s" % " ".join(tokens))
    if tokens[0] in ("fetch", "sync", "upload", "login"):
        rc = _run_subprocess_command(tokens)
    else:
        rc = _run_inline_command(tokens)
    if rc:
        print("[命令退出码 %d]" % rc)


def _manual_loop():
    """手动命令输入子模式：保留连续输入体验，输入 menu / m 返回选择菜单。"""
    try:
        import readline
    except ImportError:
        readline = None

    data_home = DEFAULT_DB.parent.parent
    hist_file = data_home / "history"
    option_map = _repl_completer_options()
    sub_names = sorted(set(list(option_map.keys()) + ["menu", "help", "exit"]))

    if readline:
        try:
            data_home.mkdir(parents=True, exist_ok=True)
            if hist_file.exists():
                readline.read_history_file(str(hist_file))
            readline.set_completer_delims(" \t\n")
            def _complete(text, state):
                buf = readline.get_line_buffer()
                parts = buf.lstrip().split()
                first = (not parts) or (len(parts) == 1 and not buf.endswith(" "))
                cand = sub_names if first else option_map.get(parts[0], [])
                opts = [c for c in cand if c.startswith(text)] if text else cand
                return opts[state] if state < len(opts) else None
            readline.set_completer(_complete)
            readline.parse_and_bind("tab: complete")
        except Exception:
            pass

    print("已进入手动输入模式（输入 menu 返回选择菜单，输入 exit 退出）。")
    while True:
        try:
            raw = input("\nnotea> ").strip()
        except KeyboardInterrupt:
            print("\n（输入 menu 返回菜单，exit 退出）")
            continue
        except EOFError:
            print()
            return "exit"

        if not raw:
            continue
        if raw.lower() in ("m", "menu"):
            return "menu"
        if raw.startswith("!"):
            import subprocess as _sp
            _sp.call(raw[1:].strip(), shell=True)
            continue
        try:
            tokens = shlex.split(raw, posix=True)
        except ValueError as exc:
            print("输入解析失败：%s" % exc, file=sys.stderr)
            continue
        if tokens and tokens[0] == "notea":
            tokens = tokens[1:]
        if not tokens:
            continue
        if tokens[0].lower() in REPL_EXIT_WORDS and len(tokens) == 1:
            return "exit"
        if tokens[0] == "?":
            tokens = ["help"] + tokens[1:]
        if tokens[0] == "repl":
            print("当前已在交互模式中。")
            continue
        _exec_tokens(tokens)

    if readline:
        try:
            readline.write_history_file(str(hist_file))
        except Exception:
            pass


def run_repl():
    """菜单驱动的交互主循环：方向键选择子命令与执行模式，也支持切换手动输入。"""
    print(REPL_BANNER % {"version": __version__})
    while True:
        idx = _select_menu("请选择要执行的操作（↑/↓ 移动，回车确认，按数字键直选，q / 0 退出）：", MAIN_MENU_ITEMS)
        if idx is None:
            print("再见。")
            break
        key = MAIN_MENU_ITEMS[idx][0]
        if key == "exit":
            print("再见。")
            break
        if key == "manual":
            r = _manual_loop()
            if r == "exit":
                print("再见。")
                break
            continue
        args_list = _wizard_args(key)
        if args_list:
            _exec_tokens(args_list)
            if args_list[0] in ("status", "help"):
                _wait_return_key()


def cmd_repl(args):
    return run_repl()


def main(argv=None):
    """公共入口：统一处理 Ctrl+C（返回退出码 130，不打印 traceback）、信号解屏蔽与任务完成通知。"""
    try:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})
    except Exception:
        pass
    t0 = time.time()
    _TASK_SUMMARY.clear()
    _CURRENT_ARGS.clear()
    rc = 1
    try:
        rc = _main(argv)
        return rc
    except KeyboardInterrupt:
        rc = 130
        print("\n已中断（用户取消）。", file=sys.stderr)
        return rc
    finally:
        cmd = _CURRENT_ARGS.get("command")
        if cmd in NOTIFY_COMMAND_LABELS:
            try:
                _notify_command_done(cmd, rc, time.time() - t0)
            except Exception:
                pass


def _main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    _CURRENT_ARGS.update(vars(args))
    if not getattr(args, "command", None):
        if sys.stdin.isatty() and sys.stdout.isatty():
            return run_repl()
        parser.print_help()
        return 0
    try:
        return args.func(args) or 0
    except ValueError as exc:
        print("错误：%s" % exc, file=sys.stderr)
        return 1
    except BrokenPipeError:
        # 输出被 `| head` 之类的管道提前关掉，安静退出即可
        try:
            sys.stdout.close()
        except Exception:
            pass
        return 0


if __name__ == "__main__":
    sys.exit(main())
