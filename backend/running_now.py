"""
running_now.py
The "Running now" screen: every Chimera process in one place, live.

  running      each process that is working right now — SFA report downloads
               (and building the reports), WhatsApp (reports, reminders, tests),
               distributor loadings / distributor list / add loading,
               itinerary reads, rep sheets — with its steps, progress, log and
               its own Stop.
  coming up    what the schedule will do in the next hours: report runs and
               other jobs, WhatsApp reminders, the 23:59 itinerary preparation.
  just ended   the last few things that finished (from the Activity Monitor).

Read only, except stop(pid), which stops one process immediately.
"""

import json
import os
import time
from datetime import datetime, timedelta

import automation_store as AS

PROCESSES = [
    # id, label, module
    ("reports", "SFA reports", "sfa_automation"),
    ("whatsapp", "WhatsApp", "whatsapp_sender"),
    ("loadings", "Distributor loadings", "loading_automation"),
    ("itinerary", "Itineraries", "itinerary_automation"),
    ("outlets", "Outlet updates (rep sheets)", "sequence_automation"),
    ("itupdate", "Itinerary update (planner sheets)", "itinerary_update"),
    ("billcancel", "Bill cancellation", "bill_cancel"),
    ("attendance", "Rep attendance", "rep_attendance_automation"),
    ("datasync", "Data Sync", "data_sync"),
]
KIND_WORDS = {
    "loadings": {"prepare": "Reading loadings for approval", "confirm": "Confirming loadings in SFA",
                 "sync": "Updating the distributor list", "add": "Adding a loading",
                 "auto_add": "Adding loadings automatically"},
    "itinerary": {"itinerary": "Reading itineraries", "detect": "Finding territories"},
    "outlets": {"routes": "Reading SFA's route list", "sequence": "Rep sheets — reading / saving in SFA"},
    "attendance": {"attendance": "Rep attendance — download, images, WhatsApp",
                   "backfill": "Rep attendance — reading earlier days from SFA"},
    "datasync": {"sync": "Syncing SFA data into Chimera"},
    "itupdate": {"update": "Entering planner sheets in SFA"},
    "billcancel": {"auto": "Bill cancellation — today's requests", "scan": "Bill cancellation — finding requests",
                   "process": "Bill cancellation — cancelling selected invoices", "options": "Reading SFA's return options",
                   "browse": "Bill cancellation — WhatsApp open for you",
                   "review": "Bill cancellation — you check photos in WhatsApp"},
    "whatsapp": {"send": "Sending reports", "finish": "Finishing uploads that were still going", "reminder": "Sending reminders", "attendance": "Sending rep attendance", "test": "Sending a test message",
                 "link": "Linking WhatsApp", "chats": "Loading your chats", "billcancel": "Bill cancellation — reading / reacting"},
}


def _mod(name):
    import importlib
    return importlib.import_module(name)


def _secs(since):
    try:
        return max(0, int((datetime.now() - datetime.fromisoformat(since)).total_seconds()))
    except (TypeError, ValueError):
        return None


def _snapshot(pid, label, modname):
    m = _mod(modname)
    if pid == "whatsapp":
        s = m.WA.snapshot()
        kind = s.get("action") or ""
        lanes = []
    else:
        s = m.LIVE.snapshot()
        kind = s.get("kind") or ""
        lanes = s.get("lanes") or []
    done = sum(1 for l in lanes if l.get("status") in ("done", "failed", "cancelled", "skipped", "empty"))
    title = KIND_WORDS.get(pid, {}).get(kind) or (label if pid != "reports" else
                                                 f"SFA reports{(' for ' + s['report_date']) if s.get('report_date') else ''}")
    return {"id": pid, "label": label, "title": title, "kind": kind, "active": bool(s.get("active")),
            "pause": (s.get("pause") or "") if s.get("active") else "",
            "phase": s.get("phase") or "", "trigger": s.get("trigger") or "", "slot": s.get("slot") or "",
            "started_at": s.get("started_at"), "elapsed": _secs(s.get("started_at")) if s.get("active") else None,
            "run_id": s.get("run_id"), "dry_run": bool(s.get("dry_run")),
            "lanes": [{"name": l.get("name"), "status": l.get("status"), "message": l.get("message") or "",
                       "steps": l.get("steps") or {}, "elapsed": l.get("elapsed")} for l in lanes],
            "progress": (round(100 * done / len(lanes)) if lanes else None), "done": done, "total": len(lanes),
            "log": (s.get("log") or [])[-120:], "result": s.get("result"),
            "step_labels": getattr(m, "STEP_LABELS", {}) if pid != "whatsapp" else {}}


def running():
    out = []
    for pid, label, mod in PROCESSES:
        try:
            out.append(_snapshot(pid, label, mod))
        except Exception as e:
            out.append({"id": pid, "label": label, "title": label, "active": False, "error": str(e), "lanes": [],
                        "log": [], "result": None})
    return out


def coming_up(hours=6, now=None):
    now = now or datetime.now()
    end = now + timedelta(hours=hours)
    s = AS.get_automation_settings()
    items = []
    try:
        import scheduler
        for o in scheduler.upcoming(now, days=1, settings=s):
            if o["at"] > end:
                break
            items.append({"at": o["at"].isoformat(timespec="minutes"), "what": o["job"]["name"],
                          "kind": "job", "detail": o["job"].get("type_label") or o["job"]["job_type"]})
    except Exception:
        pass
    try:
        import reminders
        for d in (now.date(), (now + timedelta(days=1)).date()):
            for it in reminders.plan_day(d, s):
                if now < it["at"] <= end and not it["done"]:
                    items.append({"at": it["at"].isoformat(timespec="minutes"), "kind": "reminder",
                                  "what": f"Reminder — {it['name']}",
                                  "detail": (f"before the {reminders.fmt_time(it['report_time'])} report · " if it["report_time"] else "")
                                            + ", ".join(it["chats"][:3]) + (" …" if len(it["chats"]) > 3 else ""),
                                  "skip": it["skip"]})
    except Exception:
        pass
    try:
        if s.get("auto_outlet_updates", "1") == "1":
            h, m = (int(x) for x in (s.get("ou_prepare_time") or "23:59").split(":"))
            prep = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if prep <= now:
                prep += timedelta(days=1)
            if prep <= end:
                items.append({"at": prep.isoformat(timespec="minutes"), "kind": "itinerary",
                              "what": "Itineraries — prepare tomorrow's routes", "detail": "Outlet Updates"})
    except Exception:
        pass
    items.sort(key=lambda x: x["at"])
    for x in items:
        x["in_seconds"] = int((datetime.fromisoformat(x["at"]) - now).total_seconds())
    return items[:25]


def just_ended(limit=8):
    try:
        import activity
        ev = [e for e in activity.events(datetime.now().date().isoformat(), datetime.now().date().isoformat())
              if e["status"] != "running"]
        return ev[:limit]
    except Exception:
        return []


def queued():
    """Scheduled jobs waiting for their kind of job to finish (this Chimera or the background one)."""
    import schedule_store as SS
    jobs = {j["id"]: j for j in SS.list_jobs()}
    out = []
    for f in SS.queued_fires():
        j = jobs.get(f["job_id"])
        why = f["outcome"].split(":", 1)[1].rsplit("[pid", 1)[0].strip(" —") if ":" in f["outcome"] else ""
        out.append({"job": j["name"] if j else f"Job {f['job_id']}", "slot": f["slot"], "day": f["day"],
                    "why": why.replace("waiting — ", "")})
    return out


# ---------------------------------------------------------------------------------------------------------------------
# Jobs running in the background Chimera (the scheduled runner that works while this window is closed — another
# process). This window can't reach their live state, but it can see their lock (which lane, what, since when, the
# process) and ask them to stop: a flag file the run checks at its next safe point. Force stop ends that process.
# ---------------------------------------------------------------------------------------------------------------------
def _sources(lane):
    import importlib
    import lanes
    out = []
    for m in lanes.LANE_MODULES.get(lane, ()):
        try:
            src = importlib.import_module(m).LIVE.source
            if src and src not in out:
                out.append(src)
        except Exception:
            pass
    return out


def _req_path(pid, lane):
    import sfa_automation as SA
    return os.path.join(SA.STOP_DIR, f"{pid}_lane_{lane}.json")


def background():
    import lanes
    out = []
    for info in AS.lock_holders():
        try:
            pid = int(info.get("pid") or 0)
        except (TypeError, ValueError):
            continue
        if not AS.pid_alive(pid):
            continue
        lane = info.get("lane") or "reports"
        here = pid == os.getpid()
        if here and (lanes.lane_active(lane) or time.time() - float(info.get("since") or time.time()) < 20):
            continue                      # shown as a normal running process (with its own Stop)
        asked = None
        try:
            with open(_req_path(pid, lane)) as f:
                asked = json.load(f).get("at")
        except Exception:
            pass
        since = info.get("since")
        out.append({"lane": lane, "label": lanes.LABELS.get(lane, lane).replace("a ", "", 1).replace("an ", "", 1),
                    "owner": info.get("owner") or "", "pid": pid, "where": "here" if here else "background",
                    "since": datetime.fromtimestamp(float(since)).isoformat(timespec="seconds") if since else "",
                    "elapsed": int(time.time() - float(since)) if since else None,
                    "stop_asked": datetime.fromtimestamp(asked).isoformat(timespec="seconds") if asked else "",
                    "stop_asked_ago": int(time.time() - asked) if asked else None})
    return out


def stop_background(lane, force=False):
    """Stop: asks the background Chimera's run in that lane to stop at its next safe point (between distributors,
    reports, invoices…). Force: ends that background Chimera process and frees the lane (for a run that doesn't stop)."""
    import sfa_automation as SA
    held = next((b for b in background() if b["lane"] == lane), None)
    if not held:
        return {"ok": False, "message": "That job isn't running in the background any more."}
    pid = held["pid"]
    if held["where"] == "here":           # a job in this window that Running now can't show (e.g. one Add loading)
        import importlib
        import lanes
        for m in lanes.LANE_MODULES.get(lane, ()):
            try:
                importlib.import_module(m).force_stop()
            except Exception:
                pass
        for _ in range(16):
            if not any(b["lane"] == lane for b in background()) or not AS.lock_holder(lane):
                break
            time.sleep(0.5)
        still = AS.lock_holder(lane)
        if still and int(still.get("pid") or 0) == pid:
            AS.release_lock(lane=lane)    # nothing answered: free the lane so other jobs can run
        return {"ok": True, "message": f"Stopped “{held['owner']}” and freed {held['label']}. If it was in the middle of "
                                       "saving in SFA, check it there."}
    if not force:
        os.makedirs(SA.STOP_DIR, exist_ok=True)
        for src in _sources(lane):
            with open(SA.stop_flag(pid, src), "w") as f:
                f.write(str(time.time()))
        with open(_req_path(pid, lane), "w") as f:
            json.dump({"at": time.time()}, f)
        return {"ok": True, "message": f"Asked the background Chimera to stop “{held['owner']}”. It stops at its next safe "
                                       "point (usually within a minute) — whatever it finished is kept."}
    ok = _kill(pid)
    for src in _sources(lane):
        try:
            os.remove(SA.stop_flag(pid, src))
        except OSError:
            pass
    try:
        os.remove(_req_path(pid, lane))
    except OSError:
        pass
    if ok or not AS.pid_alive(pid):
        AS.release_lock(lane=lane)
        return {"ok": True, "message": f"Ended the background Chimera (process {pid}) and freed {held['label']}. Anything it "
                                       "was doing at that moment didn't finish — check it in SFA."}
    return {"ok": False, "message": f"Windows didn't let Chimera end process {pid}. Open Task Manager › Details, find "
                                    f"python / pythonw with PID {pid} and end it."}


def _kill(pid):
    try:
        if os.name == "nt":
            import ctypes
            k32 = ctypes.windll.kernel32
            h = k32.OpenProcess(0x0001, False, pid)            # PROCESS_TERMINATE
            if not h:
                return False
            try:
                return bool(k32.TerminateProcess(h, 1))
            finally:
                k32.CloseHandle(h)
        import signal
        os.kill(pid, signal.SIGTERM)
        return True
    except Exception:
        return False


def overview():
    s = AS.get_automation_settings()
    procs = running()
    try:
        bg = background()
    except Exception:
        bg = []
    return {"now": datetime.now().isoformat(timespec="seconds"), "paused": s.get("paused") == "1",
            "running": procs, "active_count": sum(1 for p in procs if p["active"]) + len(bg),
            "background": bg,
            "queued": queued(),
            "coming_up": coming_up(), "just_ended": just_ended()}


def _state_of(pid):
    for p, label, mod in PROCESSES:
        if p == pid:
            m = _mod(mod)
            return label, (m.WA if pid == "whatsapp" else m.LIVE)
    return None, None


def pause(pid):
    """Pauses a process at its next safe point (between reports, distributors, chats…)."""
    label, st = _state_of(pid)
    if st is None:
        return {"ok": False, "message": "Unknown process."}
    if not st.pause():
        return {"ok": False, "message": f"{label} isn't running (or is already pausing)."}
    return {"ok": True, "message": f"{label}: pausing after the current step."}


def resume(pid):
    label, st = _state_of(pid)
    if st is None:
        return {"ok": False, "message": "Unknown process."}
    return {"ok": True, "message": f"{label}: resumed."} if st.resume() else \
        {"ok": False, "message": f"{label} isn't paused."}


def stop(pid):
    for p, label, mod in PROCESSES:
        if p == pid:
            m = _mod(mod)
            try:
                was = m.force_stop()
            except Exception as e:
                return {"ok": False, "message": f"Couldn't stop {label}: {e}"}
            if pid == "reports":
                try:
                    m.LIVE.cancel()
                except Exception:
                    pass
            return {"ok": True, "message": f"{label}: stopped." if was else f"{label} wasn't running."}
    return {"ok": False, "message": "Unknown process."}
