"""Local web server (127.0.0.1 only). The GUI in webui/ talks to these endpoints; nothing here is reachable from other PCs."""
import json
import re
import threading
import time
from contextlib import asynccontextmanager

from pathlib import Path
from urllib.parse import urlparse

from fastapi import Body, FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import claude_cli, envfile, firstcheck, mock_erp, paths, recipe, rules, settings, updater
from .engine import Engine

FILE_LIST = "id,batch_id,name,status,reason,format_id,cluster_id,source_type,match_score,pages,buyer,edited,first_seen,updated"


def inbox_problem(p):
    """Why this folder cannot be the inbox (None = fine). The inbox must be its own folder: every PDF found anywhere inside it is MOVED away."""
    r = p.resolve()
    root = paths.ROOT.resolve()
    home = Path.home().resolve()
    if r == Path(r.anchor):
        return "The inbox cannot be a whole drive: make a new folder for it."
    if r == home or r.parent == home and r.name.lower() in ("desktop", "documents", "downloads", "onedrive", "pictures", "music", "videos"):
        return "That folder is too broad (every PDF inside it would be moved). Make a new folder, e.g. 'ERP Inbox', and use that."
    if r == root or r in root.parents:
        return "The inbox cannot be the program folder or a folder that contains it."
    for name, d in (("queue", paths.QUEUE), ("data", paths.DATA), ("archive", paths.ARCHIVE), ("site", paths.SITE), ("config", paths.CONFIG)):
        d = d.resolve()
        if r == d or d in r.parents or r in d.parents:
            return f"The inbox cannot be inside, or contain, the {name} folder of the program."
    if root in r.parents and r != (root / "inbox").resolve():
        return "Inside the program folder only its own 'inbox' folder can be the inbox."
    return None


def create_app(engine=None, start_threads=True):
    eng = engine or Engine()

    @asynccontextmanager
    async def lifespan(app):
        if start_threads:
            eng.switch_to_live_once()
            eng.start_threads()
        yield
        eng.shutdown()

    ok_hosts = ("127.0.0.1", "localhost") + (("testserver",) if not start_threads else ())    # 'testserver' exists only in the test client
    app = FastAPI(title="ERP Autoflow", lifespan=lifespan)
    app.state.engine = eng
    db = eng.db

    @app.middleware("http")
    async def local_only(request, call_next):
        """Only this PC's own window may talk to the program. A web page from another site (or DNS rebinding) is refused:
        the Host header must be this PC, and a POST with an Origin from another site is never accepted."""
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]").lower()
        if host not in ok_hosts:
            return JSONResponse({"detail": "not allowed"}, status_code=403)
        origin = request.headers.get("origin")
        if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
            oh = (urlparse(origin).hostname or "").lower()
            if oh not in ok_hosts:
                return JSONResponse({"detail": "not allowed"}, status_code=403)
        return await call_next(request)

    def need(row, what="item"):
        if not row:
            raise HTTPException(404, f"{what} not found")
        return row

    def js(s, default=None):
        return json.loads(s) if s else default

    # ---------------------------------------------------------------- status and run control
    @app.get("/api/status")
    def status():
        eng.last_seen = time.time()          # the open window asks for the status every few seconds: this is its heartbeat
        return eng.status()

    @app.get("/api/desktop")
    def desktop():
        home = Path.home()
        for cand in (home / "OneDrive" / "Desktop", home / "Desktop"):
            if cand.is_dir():
                return {"desktop": str(cand), "suggested_inbox": str(cand / "ERP Inbox")}
        return {"desktop": "", "suggested_inbox": ""}

    @app.get("/api/batches")
    def batches():
        return eng.batch_list()

    @app.get("/api/batches/{bid}/export.csv")
    def batch_export(bid: str):
        need(db.one("SELECT id FROM batches WHERE id=?", (bid,)), "batch")
        return Response(eng.batch_csv(bid), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="batch_{bid}.csv"'})

    @app.get("/api/history.csv")
    def history_export():
        return Response(eng.batch_csv(None), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": 'attachment; filename="all_batches.csv"'})

    @app.get("/api/history")
    def history():
        return {"days": eng.history()}

    @app.post("/api/queue/cancel-waiting")
    def cancel_waiting():
        return {"cancelled": eng.batches_cancel_waiting()}

    @app.post("/api/queue/archive-finished")
    def archive_finished():
        return {"archived": eng.batches_archive_finished()}

    @app.post("/api/batches/{bid}/archive")
    def batch_archive(bid: str):
        try:
            return {"moved": eng.batch_archive(bid)}
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/batches/{bid}/{action}")
    def batch_action(bid: str, action: str):
        """start (a waiting batch) | pause | resume | stop (emergency) | continue (after a stop) | cancel"""
        try:
            if action == "start":
                eng.batch_start(bid)
            elif action == "pause":
                eng.batch_pause(bid)
            elif action == "resume":
                eng.batch_resume(bid)
            elif action == "stop":
                eng.batch_stop(bid)
            elif action == "continue":
                eng.batch_continue(bid)
            elif action == "cancel":
                eng.batch_cancel(bid)
            else:
                raise HTTPException(400, "unknown action")
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"batch": eng.db.one("SELECT id, status FROM batches WHERE id=?", (bid,))}

    @app.post("/api/open-folder/{which}")
    def open_folder(which: str):
        import os, subprocess, sys
        target = {"inbox": paths.INBOX, "queue": paths.QUEUE, "archive": paths.ARCHIVE}.get(which)
        if not target:
            raise HTTPException(404, "unknown folder")
        target.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(target))            # noqa: S606 - opens Explorer on a folder of ours
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(target)])
        else:
            subprocess.Popen(["xdg-open", str(target)])
        return {"ok": True}

    @app.post("/api/mode")
    def mode(body: dict = Body(...)):
        rehearsal = bool(body.get("rehearsal"))
        if not rehearsal and not body.get("confirm"):
            raise HTTPException(400, "going LIVE needs confirmation")
        if not rehearsal:
            why = eng.live_problem()
            if why:
                raise HTTPException(400, f"Cannot switch to LIVE: {why}.")
        eng.set_rehearsal(rehearsal)
        n = eng.requeue_rehearsed() if not rehearsal else 0          # practised orders are queued to be entered for real
        if n:
            db.event("info", f"{n} practised file(s) queued to be entered for real")
        return {"rehearsal": eng.rehearsal(), "requeued": n}

    @app.post("/api/rescan")
    def rescan():
        eng.ask_all_again()
        eng.reread_builtin()
        return {"new": eng.scan_inbox(), "reanalysed": eng.reanalyze_waiting()}

    # ---------------------------------------------------------------- updates
    def _restart():
        """After an update: restart.bat starts the new version, the same way the program was started (no black window from the shortcut)."""
        import os, subprocess, sys
        eng.shutdown()
        bat = paths.CODE_ROOT / "restart.bat"
        if os.name == "nt" and bat.exists():
            quiet = Path(sys.executable).name.lower() == "pythonw.exe"
            flags = (0x08000000 if quiet else 0x00000010) | 0x00000200          # hidden, or its own console; own process group
            subprocess.Popen(["cmd", "/c", str(bat), "quiet" if quiet else "window"], cwd=str(paths.CODE_ROOT), creationflags=flags)
        os._exit(0)
    app.state.restart = _restart
    eng.restart = _restart                                  # after a self-repair

    def _busy():
        if eng.run_state() == "running" or eng.current or db.one("SELECT 1 FROM files WHERE status='entering'"):
            return "A batch is running: press Pause and wait until the current order is finished, then try again."
        return None

    def _refuse_if_busy(verb):
        why = _busy() or ("An update or repair is being installed." if eng.updating else None)
        if why:
            raise HTTPException(400, why.replace("then try again.", f"then {verb}."))

    @app.post("/api/restart")
    def restart_program():
        """The Restart button: runs restart.bat (stops this program and starts it again with the newest code). Never while orders are being entered."""
        import os, subprocess
        bat = paths.CODE_ROOT / "restart.bat"
        if os.name != "nt" or not bat.exists():
            raise HTTPException(400, "Restart works only on the Windows PC")
        _refuse_if_busy("restart")
        subprocess.Popen(["cmd.exe", "/c", str(bat)], cwd=str(paths.CODE_ROOT), creationflags=0x00000010)   # new console: start.bat's window
        return {"ok": True, "restarting": True}

    @app.post("/api/dev-claude")
    def dev_claude():
        """Opens Claude Code as the developer, in its own window, on this PC's own login (docs/DEV_CLAUDE.md). It asks before it acts."""
        import os, subprocess
        bat = paths.CODE_ROOT / "dev_claude.bat"
        if os.name != "nt" or not bat.exists():
            raise HTTPException(400, "Dev Claude works only on the Windows PC")
        _refuse_if_busy("open Dev Claude")
        settings.save_local({"self_fix": False})                      # never two repairers on the same files
        subprocess.Popen(["cmd.exe", "/c", str(bat)], cwd=str(paths.CODE_ROOT), creationflags=0x00000010)     # its own window
        db.event("warn", "Dev Claude was opened; self-repair is switched off")
        return {"ok": True}

    @app.post("/api/quit")
    def quit_program():
        """The Quit button, and restart.bat: closes the ERP window and the program. Never while orders are being entered."""
        import os
        _refuse_if_busy("quit")
        eng.updating = True                                 # nothing may be started while the program is closing

        def stop():
            srv = getattr(app.state, "server", None)
            if srv is not None:
                srv.should_exit = True                      # clean: the engine and the ERP browser are closed on the way out
                threading.Timer(8, lambda: os._exit(0)).start()      # and if anything hangs, the process still ends
            else:
                eng.shutdown()
                os._exit(0)
        threading.Timer(0.8, stop).start()
        return {"ok": True, "quitting": True}

    @app.get("/api/update")
    def update_info():
        return updater.current()

    @app.post("/api/update/check")
    def update_check():
        try:
            return updater.check()
        except updater.UpdateError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/update/apply")
    def update_apply(body: dict = Body(default={})):
        if eng.updating:
            raise HTTPException(400, "an update is already running")
        eng.updating = True                  # set BEFORE looking whether a batch runs: nothing can start in between
        restarting = False
        try:
            res = updater.apply(busy=_busy, db=db, converge=bool(body.get("converge")))
            if res["updated"]:
                threading.Timer(1.5, app.state.restart).start()
                res["restarting"] = restarting = True
            return res
        except updater.UpdateError as e:
            return JSONResponse({"detail": str(e), "converge_needed": e.converge_needed}, status_code=400)
        finally:
            eng.updating = restarting

    # ---------------------------------------------------------------- settings
    def _settings_view():
        c = settings.load()
        return {
            "inbox_dir": c.get("inbox_dir", ""), "inbox_path": str(paths.INBOX),
            "delay_s": c["entry"]["delay_s"], "batch_gap_seconds": c["batch_gap_seconds"], "review_first_n": c["review_first_n"],
            "max_calls_per_hour": c["claude"]["max_calls_per_hour"],
            "local_draft": c["local_draft"], "learn_rules": c["learn_rules"],
            "headless": c["entry"]["headless"], "browser_channel": c["entry"]["browser_channel"],
            "adapter": c["entry"]["adapter"], "erp": envfile.summary(), "stop_popups": c.get("stop_popups", []),
            "harmless_popups": c.get("harmless_popups", []),
        }

    @app.post("/api/erp/open")
    def erp_open():
        eng.open_erp()
        return {"ok": True}

    @app.get("/api/choices")
    def get_choices():
        """Suggestions for the three optional boxes of the review form: the ERP's own spellings, plus what was typed before."""
        from . import mapping
        try:
            pack_map = (mapping.load().get("units", {}) or {}).get("pack_map") or {}
        except Exception:
            pack_map = {}
        units = ["PCS"] + [v for _, v in sorted(pack_map.items(), key=lambda kv: int(kv[0]) if str(kv[0]).isdigit() else 0)]
        past = lambda f: [r["value"] for r in db.all("SELECT value, COUNT(*) n FROM hand_values WHERE field=? AND value<>'' GROUP BY value ORDER BY n DESC LIMIT 30", (f,))]
        return {"unit_label": units, "certification": ["CMIA", "CMIA HIP", "GOTS", "OCS", "ECOVERO"], "description": past("description")}

    @app.get("/api/settings")
    def get_settings():
        return _settings_view()

    @app.post("/api/settings")
    def post_settings(body: dict = Body(...)):
        def num(key, lo, hi, cast=float):
            try:
                v = cast(body[key])
            except (TypeError, ValueError):
                raise HTTPException(400, f"{key} must be a number")
            if not lo <= v <= hi:
                raise HTTPException(400, f"{key} must be between {lo} and {hi}")
            return v
        ch = {}
        if "inbox_dir" in body:
            d = str(body["inbox_dir"] or "").strip().strip('"')
            if d:
                p = Path(d)
                if not p.is_absolute():
                    raise HTTPException(400, "The inbox folder must be a full path, e.g. C:\\Users\\Name\\Desktop\\ERP Inbox")
                bad = inbox_problem(p)
                if bad:
                    raise HTTPException(400, bad)
                try:
                    p.mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    raise HTTPException(400, f"Cannot use that folder: {e}")
            ch["inbox_dir"] = d
        ent, cl = {}, {}
        if "delay_s" in body:
            ent["delay_s"] = num("delay_s", 0, 60)
        if "headless" in body:
            ent["headless"] = bool(body["headless"])
        if "browser_channel" in body:
            if body["browser_channel"] not in ("", "chrome", "msedge"):
                raise HTTPException(400, "browser must be chrome, msedge or empty")
            ent["browser_channel"] = body["browser_channel"]
        if "batch_gap_seconds" in body:
            ch["batch_gap_seconds"] = int(num("batch_gap_seconds", 5, 3600))
        if "review_first_n" in body:
            ch["review_first_n"] = int(num("review_first_n", 0, 50))
        if "max_calls_per_hour" in body:
            cl["max_calls_per_hour"] = int(num("max_calls_per_hour", 1, 100))
        for key, shortest in (("stop_popups", 1), ("harmless_popups", 5)):     # one phrase per line, as typed on the Settings page
            if key in body:
                items = body[key]
                items = items.splitlines() if isinstance(items, str) else (items or [])
                items = [str(x).strip() for x in items if str(x).strip()]
                if len(items) > 50 or any(not shortest <= len(x) <= 120 for x in items):
                    raise HTTPException(400, f"up to 50 lines, each {shortest} to 120 characters")
                ch[key] = items
        for k in ("local_draft", "learn_rules"):
            if k in body:
                ch[k] = bool(body[k])
        if ent:
            ch["entry"] = ent
        if cl:
            ch["claude"] = cl
        erp = body.get("erp") or {}
        env = {}
        if "url" in erp:
            env["ERP_URL"] = envfile.clean_address(erp["url"])
        if "user" in erp:
            env["ERP_USER"] = str(erp["user"]).strip()
        if erp.get("password"):                      # blank = keep the saved password
            env["ERP_PASSWORD"] = str(erp["password"])
        try:
            if env:
                envfile.write(env)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if ch:
            settings.save_local(ch)
        settings.load()
        if eng.run_state() != "running":
            eng._drop_adapter()                      # the next batch signs in with the new login / browser
        return _settings_view()

    # ---------------------------------------------------------------- files
    @app.get("/api/files")
    def files(status: str = "", batch: str = "", limit: int = 500):
        q, a, w = f"SELECT {FILE_LIST} FROM files", [], []
        if status:
            w.append("status IN (%s)" % ",".join("?" * len(status.split(","))))
            a += status.split(",")
        if batch:
            w.append("batch_id=?")
            a.append(batch)
        if w:
            q += " WHERE " + " AND ".join(w)
        return db.all(q + " ORDER BY id DESC LIMIT ?", (*a, min(limit, 2000)))

    @app.get("/api/files/{fid}")
    def file_detail(fid: int):
        f = dict(need(db.one("SELECT * FROM files WHERE id=?", (fid,)), "file"))
        f["extracted"] = js(f.pop("extracted_json"))
        f["problems"] = js(f.pop("problems_json"), [])
        f["entries"] = db.all("SELECT id,mode,ok,erp_ref,message,screenshot,ts FROM entries WHERE file_id=? ORDER BY id DESC", (fid,))
        f["events"] = db.all("SELECT ts,level,msg FROM events WHERE file_id=? ORDER BY id DESC LIMIT 30", (fid,))
        f["stages"] = eng.stage_state(fid)
        return f

    @app.post("/api/files/{fid}/carry-on")
    def carry_on(fid: int):
        try:
            eng.carry_on(fid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.get("/api/files/{fid}/pdf")
    def file_pdf(fid: int):
        f = need(db.one("SELECT path FROM files WHERE id=?", (fid,)), "file")
        return FileResponse(f["path"], media_type="application/pdf")

    @app.post("/api/files/{fid}/review")
    def review(fid: int, body: dict = Body(...)):
        try:
            probs = eng.review_file(fid, body.get("action", "approve"), body.get("values"), bool(body.get("override")))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"problems": probs, "done": not probs}

    @app.post("/api/files/{fid}/retry")
    def retry(fid: int):
        try:
            eng.retry_file(fid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    # ---------------------------------------------------------------- format requests
    def proposal_view(p, full=False):
        p = dict(p)
        sample = db.one("SELECT id,name,source_type,pages FROM files WHERE id=?", (p["sample_file_id"],))
        waiting = db.one("SELECT COUNT(*) n FROM files WHERE cluster_id=? AND status='needs_format'", (p["cluster_id"],))["n"]
        out = {k: p[k] for k in ("id", "cluster_id", "kind", "base_format", "agents_needed", "status", "error", "retry_after", "attempts")}
        out.update(sample=sample and dict(sample), waiting_files=waiting, problems=js(p["problems_json"], []))
        if full:
            rep = js(p["report_json"], {})
            out.update(local=bool(rep.get("local")), report=rep, draft_a=js(p["draft_a"]), draft_b=js(p["draft_b"]), values_a=js(p["values_a"]), values_b=js(p["values_b"]),
                       has_a=bool(p["draft_a"]), has_b=bool(p["draft_b"]))
        return out

    @app.get("/api/proposals")
    def proposals():
        rows = db.all("SELECT * FROM proposals WHERE status IN ('waiting','running','needs_paste','awaiting_approval') ORDER BY id")
        return [proposal_view(p) for p in rows]

    @app.get("/api/proposals/{pid}")
    def proposal(pid: int):
        return proposal_view(need(db.one("SELECT * FROM proposals WHERE id=?", (pid,)), "request"), full=True)

    @app.post("/api/proposals/{pid}/approve")
    def approve(pid: int, body: dict = Body(...)):
        try:
            fid = eng.approve_proposal(pid, body.get("choice", "a"), body.get("buyer", ""), body.get("sizes"))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"format_id": fid}

    @app.post("/api/proposals/{pid}/reject")
    def reject(pid: int):
        eng.reject_proposal(pid)
        return {"ok": True}

    @app.post("/api/proposals/{pid}/again")
    def again(pid: int):
        try:
            eng.try_again(pid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/clusters/{cid}/ask-again")
    def ask_again(cid: int):
        try:
            eng.ask_again(cid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    # ---------------------------------------------------------------- formats, log, claude
    @app.get("/api/formats")
    def formats():
        out = []
        for r in recipe.load_formats(include_retired=True):
            st = db.one("SELECT * FROM format_stats WHERE format_id=?", (r.format_id,)) or {}
            n = db.one("SELECT COUNT(*) n FROM files WHERE format_id=?", (r.format_id,))["n"]
            out.append(dict(format_id=r.format_id, buyer=r.buyer, source_type=r.source_type, version=r.version, approved_at=r.approved_at,
                            retired=r.retired, files=n, review_remaining=st.get("review_remaining"), failed=st.get("failed"),
                            known_sizes=r.known_sizes, rules=rules.describe(db, r.format_id), check=firstcheck.record(db, r.format_id)))
        for row in db.all("SELECT k FROM kv WHERE k LIKE 'first_entry:builtin-po-sheet|%'"):      # the built-in sheet, one per brand
            k = row["k"].split(":", 1)[1]
            out.append(dict(format_id=k, buyer=k.split("|", 1)[1] or "Order sheet", source_type="text", version="built in", approved_at="",
                            retired=False, builtin=True, files="", known_sizes=[], rules=[], check=firstcheck.record(db, k)))
        return out

    @app.post("/api/formats/{fid}/retire")
    def retire(fid: str, body: dict = Body(default={})):
        try:
            eng.retire_format(fid, bool(body.get("retired", True)))
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/formats/{fid}/delete")
    def delete_format(fid: str):
        try:
            eng.delete_format(fid)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"ok": True}

    @app.post("/api/formats/{fid}/rules/reset")
    def reset_rules(fid: str, body: dict = Body(default={})):
        rules.reset(db, fid, body.get("field"))
        db.event("info", f"learned rules of {fid} cleared" + (f" ({body['field']})" if body.get("field") else ""))
        return {"ok": True}

    @app.get("/api/events")
    def events(limit: int = 200, level: str = ""):
        q, a = "SELECT id,ts,level,file_id,msg FROM events", []
        if level:
            q, a = q + " WHERE level IN (%s)" % ",".join("?" * len(level.split(","))), level.split(",")
        return db.all(q + " ORDER BY id DESC LIMIT ?", (*a, min(limit, 1000)))

    @app.get("/api/entries")
    def entries(limit: int = 200):
        return db.all("SELECT e.id,e.file_id,f.name,e.po_key,e.mode,e.ok,e.erp_ref,e.message,e.screenshot,e.ts FROM entries e "
                      "LEFT JOIN files f ON f.id=e.file_id ORDER BY e.id DESC LIMIT ?", (min(limit, 1000),))

    @app.get("/api/shots/{name}")
    def shot(name: str):
        if not re.fullmatch(r"[\w.\-]+", name) or not (paths.SHOTS / name).is_file():
            raise HTTPException(404, "no such screenshot")
        return FileResponse(paths.SHOTS / name)

    @app.post("/api/claude/selftest")
    def selftest():
        try:
            return claude_cli.selftest(db)
        except claude_cli.ClaudeError as e:
            return JSONResponse({"ok": False, "error": str(e)})

    @app.get("/api/claude/usage")
    def usage():
        return claude_cli.usage_summary(db)

    # ---------------------------------------------------------------- pages
    app.include_router(mock_erp.router)
    app.mount("/static", StaticFiles(directory=paths.WEB), name="static")

    @app.get("/")
    def index():
        # every start gets new file addresses, or the window keeps showing the screen from before an update
        page = (paths.WEB / "index.html").read_text(encoding="utf-8")
        page = re.sub(r'(/static/[\w.\-]+\.(?:js|css))', rf"\1?v={int(eng.boot * 1000)}", page)
        return Response(page, media_type="text/html", headers={"Cache-Control": "no-store"})

    return app
