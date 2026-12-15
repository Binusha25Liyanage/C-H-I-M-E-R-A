"""
browser_timeouts.py
How long Chimera's browsers wait — one place for every process (SFA downloads, loadings,
rep attendance, itineraries, outlet updates, distributor list, WhatsApp).

Settings (Settings › Network & Data › Wait times):
  wait_factor          every browser wait is multiplied by this (1 = normal, 2 = twice as long …)
  page_timeout_seconds the shortest wait for a page to load (opening a URL, reloading, navigation)
  timeout_retries      when a PAGE LOAD runs out (opening a URL, reloading), try it again this many times,
                       each time twice as long, before giving up
  wa_upload_wait_s     WhatsApp: how long to wait for images to upload before closing (whatsapp_sender)

install() patches Playwright's Page / Frame / Locator / BrowserContext / ElementHandle methods once:
  * a timeout given in the code (or the browser's default) is scaled by wait_factor;
  * page loads never wait less than page_timeout_seconds;
  * only PAGE LOADS are retried (goto, reload, wait_for_url) — never a click, a fill or anything that changes
    SFA, so nothing can happen twice. Other waits (wait_for, wait_for_selector, wait_for_load_state) are only
    made longer: Chimera often uses a short one to check whether something is there ("is the login form
    showing?", "has the page gone quiet?") and expects it to run out — retrying those would only slow runs.
timeout=0 (wait forever) is left alone. wait_for_timeout (a plain pause) is not scaled.
"""

import functools
import inspect
import threading
import time

DEFAULTS = {"wait_factor": 1.0, "page_timeout_seconds": 60, "timeout_retries": 1, "wa_upload_wait_s": 300}
_PW_DEFAULT_MS = 30000                    # Playwright's own default wait
_NAV = {"goto", "reload", "go_back", "go_forward", "wait_for_url", "wait_for_navigation", "expect_navigation",
        "set_default_navigation_timeout"}
_RETRY = {"goto", "reload", "wait_for_url"}
_SKIP = {"wait_for_timeout"}

_cache = {"at": 0.0, "v": dict(DEFAULTS)}
_local = threading.local()
_installed = {"done": False}
RECENT = []                               # last timeout retries (for the logs), newest last


def settings(fresh=False):
    """Current wait settings (read from Chimera's settings at most every 20 seconds)."""
    if fresh or time.time() - _cache["at"] > 20:
        v = dict(DEFAULTS)
        try:
            import automation_store as AS
            s = AS.get_automation_settings()
            v["wait_factor"] = min(4.0, max(1.0, float(s.get("wait_factor") or 1)))
            v["page_timeout_seconds"] = min(600, max(15, int(float(s.get("page_timeout_seconds") or 60))))
            v["timeout_retries"] = min(3, max(0, int(float(s.get("timeout_retries") or 0))))
            v["wa_upload_wait_s"] = min(1800, max(60, int(float(s.get("wa_upload_wait_s") or 300))))
        except Exception:
            pass
        _cache.update(at=time.time(), v=v)
    return _cache["v"]


def factor():
    return settings()["wait_factor"]


def seconds(s):
    """Chimera's own waits (its loops), scaled the same way."""
    return s * factor()


def ms(m):
    return int(m * factor())


def describe():
    v = settings()
    return (f"wait ×{v['wait_factor']:g}, page load at least {v['page_timeout_seconds']} s, "
            f"{v['timeout_retries']} retr{'y' if v['timeout_retries'] == 1 else 'ies'} when a page load runs out")


def set_logger(fn):
    """fn(message, level) gets 'waited longer' notes for waits in this thread (each process's own log)."""
    _local.log = fn


def _note(msg):
    RECENT.append({"t": time.strftime("%H:%M:%S"), "msg": msg})
    del RECENT[:-50]
    fn = getattr(_local, "log", None)
    if fn:
        try:
            fn(msg, "warn")
        except Exception:
            pass


def scaled(name, timeout):
    """The timeout to use for method `name` when the code asked for `timeout` ms (None = browser default)."""
    if timeout == 0:
        return 0
    v = settings()
    base = _PW_DEFAULT_MS if timeout is None else float(timeout)
    t = base * v["wait_factor"]
    if name in _NAV:
        t = max(t, v["page_timeout_seconds"] * 1000)
    return int(t)


def _is_timeout(e):
    n = type(e).__name__
    return n == "TimeoutError" or ("Timeout" in str(e)[:200] and "exceeded" in str(e)[:200])


def _wrap(cls, name, fn):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return None
    if "timeout" not in sig.parameters:
        return None

    def bound_timeout(args, kwargs):
        try:
            b = sig.bind_partial(*args, **kwargs)
        except TypeError:
            return args, kwargs, None
        return args, kwargs, b

    def with_timeout(args, kwargs, value):
        a, kw, b = bound_timeout(args, kwargs)
        if b is None:
            kw = dict(kw)
            kw["timeout"] = value
            return a, kw
        b.arguments["timeout"] = value
        return b.args, b.kwargs

    def asked(args, kwargs):
        _a, _kw, b = bound_timeout(args, kwargs)
        return (b.arguments.get("timeout") if b is not None else kwargs.get("timeout"))

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def awrap(*args, **kwargs):
            want = asked(args, kwargs)
            if want is None and name not in _NAV and name not in _RETRY:
                return await fn(*args, **kwargs)      # the page's own default (already scaled when it was set)
            t = scaled(name, want)
            tries = 1 + (settings()["timeout_retries"] if name in _RETRY and t else 0)
            for k in range(tries):
                a, kw = with_timeout(args, kwargs, t)
                try:
                    return await fn(*a, **kw)
                except Exception as e:
                    if k + 1 >= tries or not _is_timeout(e):
                        raise
                    _note(f"A page took longer than {t / 1000:.0f} s to load ({name}) — trying again, waiting up to "
                          f"{2 * t / 1000:.0f} s (Settings › Network & Data › Wait times).")
                    t *= 2
        awrap.__chimera_wrapped__ = True
        return awrap

    @functools.wraps(fn)
    def swrap(*args, **kwargs):
        want = asked(args, kwargs)
        if want is None and name not in _NAV:
            return fn(*args, **kwargs)
        a, kw = with_timeout(args, kwargs, scaled(name, want))
        return fn(*a, **kw)
    swrap.__chimera_wrapped__ = True
    return swrap


def install():
    """Patch Playwright once (safe to call from every module)."""
    if _installed["done"]:
        return True
    try:
        from playwright.async_api import BrowserContext, ElementHandle, Frame, Locator, Page
    except Exception:
        return False
    classes = [Page, Frame, Locator, BrowserContext, ElementHandle]
    try:
        from playwright.async_api import FrameLocator  # noqa: F401  (no waits of its own)
    except Exception:
        pass
    for cls in classes:
        for name, fn in list(vars(cls).items()):
            if name.startswith("_") or name in _SKIP or not callable(fn) or getattr(fn, "__chimera_wrapped__", False):
                continue
            w = _wrap(cls, name, fn)
            if w is not None:
                setattr(cls, name, w)
    _patch_defaults()
    _installed["done"] = True
    return True


def _patch_defaults():
    """New pages and contexts start with the scaled default wait (for calls that give no timeout)."""
    from playwright.async_api import Browser, BrowserType

    def tune(obj):
        try:
            obj.set_default_timeout(_PW_DEFAULT_MS)                          # scaled by the wrapper
            obj.set_default_navigation_timeout(settings()["page_timeout_seconds"] * 1000)
        except Exception:
            pass
        return obj

    for cls, names in ((Browser, ("new_context", "new_page")), (BrowserType, ("launch_persistent_context",))):
        for name in names:
            fn = vars(cls).get(name)
            if fn is None or getattr(fn, "__chimera_wrapped__", False):
                continue

            def make(fn):
                @functools.wraps(fn)
                async def w(*a, **kw):
                    return tune(await fn(*a, **kw))
                w.__chimera_wrapped__ = True
                return w
            setattr(cls, name, make(fn))
