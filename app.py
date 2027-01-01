#!/usr/bin/env python3
"""jav-strm302: 一条龙 strm 生成 + 302 播放代理 (single container).

- GET /health
- GET /play/<token>/<CODE>  -> fetch 115 direct url with caller UA -> 302 CDN
  (legacy /play/<CODE> only from private/tailscale IPs)
- POST /sync?mode=test|full&limit=N  (private IPs only) background sync:
  catalog csv -> mapping pick_code via 115 Open API (low freq, resumable)
  -> strm + poster/folder/fanart/nfo/subtitle copy from CD2 mount (ro)
  -> trigger Remote Jav Emby library scan (key read from mounted run_jav.sh)
  -> auto upload115: strm+poster/folder/fanart/nfo/subtitle -> 115 JavStrm via CD2 mount
     (cloud-drive style, concurrency=1, 1.2s interval, skip same-size, 403/770004 stop)
- POST /upload115 (private) manual trigger; GET /health includes upload state
- POST /notify-download?source=X&count=N&delay=SEC (private) 115离线推送后通知:
  合并多次通知, 延迟 NOTIFY_DELAY(默认1800s, 等离线下载完成)后自动 chain batch 增量（本批海报/字幕处理完）;
  chain/sync/upload 运行中则顺延, 不重复并发; pending 持久化重启不丢
Rate limits: 115 API list 1/1.2s, downurl 1/3.5s global. 403/770004 => stop sync.
Token/mapping/play-token are local files, never logged.
"""
import csv, json, os, re, secrets, shutil, subprocess, sys, threading, time
import urllib.request, urllib.parse, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP = os.environ.get("APP_DIR", "/app")
STRM_ROOT = os.environ.get("STRM_ROOT", "/strm")
JAV_ROOT = os.environ.get("JAV_ROOT", "/jav")
CATALOG = os.environ.get("CATALOG", "/app/catalog.csv")
RUN_JAV = os.environ.get("RUN_JAV", "")  # optional legacy file containing EMBY key; prefer EMBY_API_KEY / data/emby_key.txt
PROXY_BASE = os.environ.get("PROXY_BASE", "http://localhost:8901")
EMBY_HOST = os.environ.get("EMBY_HOST", "")  # e.g. emby.local:8096; empty disables Emby refresh
JAV_CID = os.environ.get("JAV_CID", "")  # 115 folder id of your library root (required for sync)
PORT = int(os.environ.get("PORT", "8901"))
LIST_INTERVAL = float(os.environ.get("LIST_INTERVAL", "1.2"))
CD2_ROOT = os.environ.get("CD2_ROOT", "/cd2")          # 115 via CD2 mount (rw)
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "JavStrm")   # 115 folder, cloud-drive style
UPLOAD_INTERVAL = float(os.environ.get("UPLOAD_INTERVAL", "1.2"))
AUTO_UPLOAD = os.environ.get("AUTO_UPLOAD", "1") == "1"
DIRECT_115 = os.environ.get("DIRECT_115", "0") == "1"  # 1=增量直落115 JavStrm, 不再写NAS本地strm (确认后开)
DOWNURL_INTERVAL = 3.5
VIDEO_EXT = (".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".m4v", ".iso")

MAPPING_FILE = os.path.join(APP, "mapping.json")
FOLDERS_FILE = os.path.join(APP, "folders.json")
TOKEN_FILE = os.path.join(APP, "115_tokens.json")
PLAY_TOKEN_FILE = os.path.join(APP, "play_token.txt")
STATE_FILE = os.path.join(APP, "sync_state.json")

lock = threading.Lock()          # downurl rate limit
api_lock = threading.Lock()      # list rate limit
last_down = [0.0]
last_list = [0.0]
cache = {}
sync_state = {"running": False, "mode": None, "done": 0, "total": 0,
              "errors": 0, "msg": "idle", "started": None, "finished": None}
upload_state = {"running": False, "total": 0, "pos": 0, "uploaded": 0,
                "skip": 0, "errors": 0, "msg": "idle", "started": None, "finished": None}
UPLOAD_STATE_FILE = os.path.join(APP, "upload115_state.json")
# ---------- 一条龙 chain (打包进容器, 宿主机脚本已删, 备份 /data-host/backup ----------
CHAIN_DIR = os.environ.get("CHAIN_DIR", "/app/chain")
CHAIN_LOG = os.path.join(APP, "chain.log")
CHAIN_TIME = os.environ.get("CHAIN_TIME", "03:30")  # 每日增量一条龙
CHAIN_ENABLED = os.environ.get("CHAIN_ENABLED", "1") == "1"
CHAIN_DAILY_ENABLED = os.environ.get("CHAIN_DAILY_ENABLED", "0") == "1"  # notify-driven by default
POSTER_LIMIT = int(os.environ.get("POSTER_LIMIT", "300"))
ASSRT_LIMIT = int(os.environ.get("ASSRT_LIMIT", "150"))
SCRAPER_CONTAINER = os.environ.get("SCRAPER_CONTAINER", "")  # optional external scraper container
REMOTE_SYNC_SCRIPT = os.environ.get("REMOTE_SYNC_SCRIPT", "")  # optional host script path inside container
chain_state = {"running": False, "mode": None, "step": None, "msg": "idle",
               "started": None, "finished": None, "next": CHAIN_TIME}
CHAIN_STATE_FILE = os.path.join(APP, "chain_state.json")
# 推送下载通知: 有115离线推送再触发一条龙增量 
NOTIFY_DELAY = int(os.environ.get("NOTIFY_DELAY", "1800"))  # 等离线下载完成再增量
PENDING_FILE = os.path.join(APP, "pending_chain.json")
pending_chain = {"pending": False, "due": None, "source": None, "count": 0,
                 "notified": None, "last_run": None}

def log(*a):
    print(time.strftime("%F %T"), *a, flush=True)

def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default

def save_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)

def play_token():
    os.makedirs(APP, exist_ok=True)
    if os.path.exists(PLAY_TOKEN_FILE):
        return open(PLAY_TOKEN_FILE).read().strip()
    t = secrets.token_urlsafe(24)
    with open(PLAY_TOKEN_FILE, "w") as f:
        f.write(t)
    os.chmod(PLAY_TOKEN_FILE, 0o600)
    return t

PLAY_TOKEN = play_token()

# ---------- 115 API ----------
def load_tok():
    return load_json(TOKEN_FILE, {})

def refresh(tok):
    data = urllib.parse.urlencode({"refresh_token": tok["refresh_token"]}).encode()
    req = urllib.request.Request("https://passportapi.115.com/open/refreshToken",
        data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    d = json.loads(urllib.request.urlopen(req, timeout=30).read()).get("data") or {}
    if d.get("access_token"):
        tok = {**tok, **d}
        save_json(TOKEN_FILE, tok)
        log("115 token refreshed")
        return tok
    return None

class RiskStop(Exception):
    pass

def api_get(path, params):
    """GET 115 open api, rate limited, one refresh retry. Raises RiskStop on 403/770004."""
    tok = load_tok()
    for attempt in range(2):
        with api_lock:
            wait = LIST_INTERVAL - (time.time() - last_list[0])
            if wait > 0:
                time.sleep(wait)
            last_list[0] = time.time()
        url = "https://proapi.115.com" + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + tok["access_token"]})
        try:
            resp = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except urllib.error.HTTPError as e:
            if e.code == 403:
                raise RiskStop("http 403")
            raise
        if resp.get("state"):
            return resp
        code = resp.get("code")
        if str(code) == "770004" or "770004" in str(resp.get("message", "")):
            raise RiskStop("770004")
        if attempt == 0:
            tok2 = refresh(tok)
            if tok2:
                tok = tok2
                continue
        raise RiskStop(f"api state false code={code}")
    raise RiskStop("api failed")

def downurl(pick, ua):
    tok = load_tok()
    for attempt in range(2):
        with lock:
            wait = DOWNURL_INTERVAL - (time.time() - last_down[0])
            if wait > 0:
                time.sleep(wait)
            last_down[0] = time.time()
        data = urllib.parse.urlencode({"pick_code": pick}).encode()
        req = urllib.request.Request("https://proapi.115.com/open/ufile/downurl",
            data=data, headers={"Authorization": "Bearer " + tok["access_token"],
                                "User-Agent": ua,
                                "Content-Type": "application/x-www-form-urlencoded"})
        try:
            resp = json.loads(urllib.request.urlopen(req, timeout=30).read())
        except Exception as e:
            return None, f"downurl error {e}"
        if resp.get("state"):
            for v in (resp.get("data") or {}).values():
                u = (v.get("url") or {}).get("url")
                if u:
                    return u, None
            return None, "no url"
        if str(resp.get("code")) == "770004":
            return None, "770004 stop"
        if attempt == 0:
            tok2 = refresh(tok)
            if tok2:
                tok = tok2
                continue
        return None, f"state false code={resp.get('code')}"
    return None, "failed"

# ---------- sync ----------
def read_catalog():
    rows = []
    with open(CATALOG, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            code = (r.get("番号") or "").strip()
            letter = (r.get("字母") or "").strip()
            if code and letter:
                rows.append((letter, code))
    return rows

def ensure_folders(refresh_letters=None):
    """letter -> {CODE: fid}; list Jav root + each letter once, cached.
    refresh_letters 强制重列(新番号所在字母), 旧 _refreshed_ 标记
    持久化后永不刷新, 新片 folder fid 查不到。"""
    folders = load_json(FOLDERS_FILE, {})
    if folders.get("_complete") and not refresh_letters:
        return folders
    root = api_get("/open/ufile/files", {"cid": JAV_CID, "limit": 100, "offset": 0, "show_dir": 1})
    letters = {it["fn"]: it["fid"] for it in root.get("data") or [] if it.get("fc") == "0"}
    log("letters", len(letters), "refresh", sorted(refresh_letters or []))
    for letter, fid in sorted(letters.items()):
        if letter in folders and letter not in (refresh_letters or set()):
            continue
        codes = {}
        offset = 0
        while True:
            r = api_get("/open/ufile/files",
                        {"cid": fid, "limit": 1000, "offset": offset, "show_dir": 1})
            data = r.get("data") or []
            for it in data:
                if it.get("fc") == "0":
                    codes[it["fn"]] = it["fid"]
            offset += len(data)
            if not data or offset >= (r.get("count") or 0):
                break
        folders[letter] = codes
        save_json(FOLDERS_FILE, folders)
        log("folder list", letter, len(codes))
    folders["_complete"] = True
    save_json(FOLDERS_FILE, folders)
    return folders

def copy_sidecars(letter, code, dest):
    src = os.path.join(JAV_ROOT, letter, code)
    copied = []
    try:
        names = os.listdir(src)
    except Exception:
        return copied
    for name in names:
        low = name.lower()
        if low in ("poster.jpg", "folder.jpg", "fanart.jpg") or low.endswith(".nfo"):  # 海报跟strm: poster=Emby, folder=Kodi文件浏览, fanart=背景
            target = os.path.join(dest, name)
        elif low.endswith(".srt"):
            target = os.path.join(dest, code + ".zh-CN.srt")
        else:
            continue
        sp = os.path.join(src, name)
        try:
            if os.path.exists(target) and os.path.getsize(target) == os.path.getsize(sp):
                continue
            shutil.copyfile(sp, target)
            copied.append(name)
        except Exception as e:
            log("sidecar copy fail", code, name, e)
    return copied

def emby_scan():
    try:
        if os.environ.get("EMBY_API_KEY"):
            class M:
                def group(self, i): return os.environ["EMBY_API_KEY"]
            m = M()
            key_file = None
        elif os.path.exists(os.path.join(APP, "emby_key.txt")):
            key_file = os.path.join(APP, "emby_key.txt")
            class M: 
                def group(self, i): return open(key_file).read().strip()
            m = M()
        elif RUN_JAV and os.path.exists(RUN_JAV):
            src = open(RUN_JAV).read()
            m = re.search(r"KEY = '([^']+)'", src)
        if not EMBY_HOST:
            return "emby refresh disabled (EMBY_HOST empty)"
        if 'm' not in locals() or not m or not m.group(1):
            return "no key"
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        key = m.group(1)
        libs = json.loads(op.open(
            f"http://{EMBY_HOST}/Library/VirtualFolders?api_key={key}", timeout=30).read())
        # only refresh strm libraries; never full Library/Refresh (slow NFS Jav)
        done = []
        for lib in libs:
            if lib.get("Name", "").startswith("JavStrm"):
                req = urllib.request.Request(
                    f"http://{EMBY_HOST}/Items/{lib['ItemId']}/Refresh"
                    f"?recursive=true&api_key={key}", method="POST")
                op.open(req, timeout=30)
                done.append(lib["Name"])
        return "scan triggered " + ",".join(done) if done else "no strm library"
    except Exception as e:
        return f"scan fail {e}"

def run_sync(mode, limit):
    global sync_state
    sync_state.update(running=True, mode=mode, done=0, errors=0,
                      msg="starting", started=time.strftime("%F %T"), finished=None)
    try:
        catalog = read_catalog()
        mapping = load_json(MAPPING_FILE, {})
        if mode == "test":
            codes = [c for c in mapping.keys()][:limit or 10]
            letter_of = {code: letter for letter, code in catalog}
            items = [(letter_of.get(c, c[0].upper()), c) for c in codes]
        else:
            items = catalog[:limit] if limit else catalog
        sync_state["total"] = len(items)
        direct115 = (DIRECT_115 or os.path.exists(os.path.join(APP, "direct115.flag"))) and mode == "full"
        if direct115:
            out_root = os.path.join(CD2_ROOT, UPLOAD_DIR)  # 直落115
            # 双写本地镜像, 可 rsync 到 Emby 主机本地扫描
            # (镜像在 /strm/mirror-full)
            mirror_root = os.path.join(STRM_ROOT, "mirror-full")
        else:
            out_root = os.path.join(STRM_ROOT, "test" if mode == "test" else "full")
            mirror_root = None
        folders = None
        refreshed_this_run = set()
        for i, (letter, code) in enumerate(items, 1):
            sync_state["done"] = i
            sync_state["msg"] = f"{i}/{len(items)} {code}"
            dest = os.path.join(out_root, letter, code)
            os.makedirs(dest, exist_ok=True)
            if code not in mapping:
                if folders is None:
                    missing_letters = {lt for lt, c in items if c not in mapping}
                    folders = ensure_folders(refresh_letters=missing_letters)
                fid = (folders.get(letter) or {}).get(code)
                if not fid:
                    # search other letters (catalog letter may differ)
                    for lt, codes in folders.items():
                        if isinstance(codes, dict) and code in codes:
                            fid, letter = codes[code], lt
                            break
                if not fid and letter not in refreshed_this_run:
                    refreshed_this_run.add(letter)
                    root = api_get("/open/ufile/files", {"cid": JAV_CID, "limit": 100, "offset": 0, "show_dir": 1})
                    lf = {it["fn"]: it["fid"] for it in root.get("data") or [] if it.get("fc") == "0"}
                    if letter in lf:
                        codes, offset = {}, 0
                        while True:
                            r = api_get("/open/ufile/files", {"cid": lf[letter], "limit": 1000, "offset": offset, "show_dir": 1})
                            data = r.get("data") or []
                            for it in data:
                                if it.get("fc") == "0":
                                    codes[it["fn"]] = it["fid"]
                            offset += len(data)
                            if not data or offset >= (r.get("count") or 0):
                                break
                        folders[letter] = codes
                        save_json(FOLDERS_FILE, folders)
                        fid = codes.get(code)
                if not fid:
                    sync_state["errors"] += 1
                    log("no folder fid", code)
                    continue
                r = api_get("/open/ufile/files",
                            {"cid": fid, "limit": 100, "offset": 0, "show_dir": 1})
                videos = [it for it in r.get("data") or []
                          if it.get("fc") == "1" and it.get("fn", "").lower().endswith(VIDEO_EXT)]
                if not videos:
                    sync_state["errors"] += 1
                    log("no video", code)
                    continue
                v = max(videos, key=lambda x: int(x.get("fs") or 0))
                mapping[code] = {"pick_code": v["pc"], "file_name": v["fn"],
                                 "size": int(v.get("fs") or 0), "letter": letter}
                if i % 20 == 0:
                    save_json(MAPPING_FILE, mapping)
            content = f"{PROXY_BASE}/play/{PLAY_TOKEN}/{code}\n"
            dests = [dest]
            if mirror_root:
                mdest = os.path.join(mirror_root, letter, code)
                os.makedirs(mdest, exist_ok=True)
                dests.append(mdest)
            def _complete(d):
                sp = os.path.join(d, code + ".strm")
                return (os.path.exists(sp) and open(sp).read() == content
                        and os.path.exists(os.path.join(d, "poster.jpg"))
                        and os.path.exists(os.path.join(d, "folder.jpg"))
                        and os.path.exists(os.path.join(d, code + ".zh-CN.srt")))
            # 增量快跳: 115+镜像都齐才跳
            if code in mapping and all(_complete(d) for d in dests):
                continue
            for d in dests:
                sp = os.path.join(d, code + ".strm")
                if not (os.path.exists(sp) and open(sp).read() == content):
                    with open(sp, "w") as f:
                        f.write(content)
            if mirror_root:
                copy_sidecars(letter, code, dests[1])
                # 镜像 -> 115 (本地文件复制, 不再读 Jav 本体)
                for name in os.listdir(dests[1]):
                    if name.endswith(".strm"):
                        continue
                    sp, tp = os.path.join(dests[1], name), os.path.join(dest, name)
                    try:
                        if os.path.exists(tp) and os.path.getsize(tp) == os.path.getsize(sp):
                            continue
                        shutil.copyfile(sp, tp)
                    except Exception as e:
                        log("mirror->115 copy fail", code, name, e)
                for root, dirs, files in os.walk(dests[1]):
                    os.chmod(root, 0o755)
                    for fn in files:
                        os.chmod(os.path.join(root, fn), 0o644)
            else:
                copy_sidecars(letter, code, dest)
            if i % 100 == 0:
                save_json(MAPPING_FILE, mapping)
                log("sync progress", i, "/", len(items), "errors", sync_state["errors"])
        save_json(MAPPING_FILE, mapping)
        sync_state["msg"] = "done; " + emby_scan()
        if AUTO_UPLOAD and mode == "full" and not (DIRECT_115 or os.path.exists(os.path.join(APP, "direct115.flag"))):
            threading.Thread(target=run_upload, daemon=True).start()
            sync_state["msg"] += "; upload115 auto started"
        log("sync done", mode, len(items), "errors", sync_state["errors"], sync_state["msg"])
    except RiskStop as e:
        sync_state["msg"] = f"STOPPED risk: {e}"
        log("sync risk stop", e)
        try:
            if "mapping" in locals():
                save_json(MAPPING_FILE, mapping)
        except Exception:
            pass
    except Exception as e:
        sync_state["msg"] = f"error: {e}"
        log("sync error", repr(e))
    finally:
        sync_state["running"] = False
        sync_state["finished"] = time.strftime("%F %T")
        save_json(STATE_FILE, sync_state)

# ---------- upload115: strm+海报字幕nfo 落115 (cloud-drive 方式) ----------
def run_upload():
    if upload_state["running"]:
        return
    src = os.path.join(STRM_ROOT, "full")
    dst = os.path.join(CD2_ROOT, UPLOAD_DIR)
    upload_state.update(running=True, pos=0, uploaded=0, skip=0, errors=0,
                        msg="starting", started=time.strftime("%F %T"), finished=None)
    try:
        files = []
        for root, dirs, fs in os.walk(src):
            dirs.sort()
            for fn in sorted(fs):
                files.append(os.path.join(root, fn))
        upload_state["total"] = len(files)
        log("upload115 start files", len(files), "->", dst,
            "interval", UPLOAD_INTERVAL, "concurrency 1")
        for i, p in enumerate(files, 1):
            rel = os.path.relpath(p, src)
            d = os.path.join(dst, rel)
            upload_state["pos"] = i
            upload_state["msg"] = f"{i}/{len(files)} {rel}"
            try:
                if os.path.exists(d) and os.path.getsize(d) == os.path.getsize(p):
                    upload_state["skip"] += 1
                    continue
                os.makedirs(os.path.dirname(d), exist_ok=True)
                tmp = d + ".uploading"
                shutil.copyfile(p, tmp)
                os.rename(tmp, d)
                if os.path.getsize(d) != os.path.getsize(p):
                    raise IOError("size mismatch after upload")
                upload_state["uploaded"] += 1
                if upload_state["uploaded"] % 100 == 0:
                    log("upload115 progress", i, "/", len(files),
                        "uploaded", upload_state["uploaded"], "skip", upload_state["skip"])
                    save_json(UPLOAD_STATE_FILE, upload_state)
            except Exception as e:
                upload_state["errors"] += 1
                msg = str(e)
                log("upload115 ERROR", rel, msg)
                if "403" in msg or "770004" in msg or "Forbidden" in msg:
                    upload_state["msg"] = f"STOPPED risk: {msg} at {rel}"
                    log("upload115 risk stop, no retry")
                    return
                if upload_state["errors"] >= 5:
                    upload_state["msg"] = f"STOPPED 5 errors at {rel}"
                    return
                time.sleep(10)
            time.sleep(UPLOAD_INTERVAL)
        upload_state["msg"] = "done; " + emby_scan()  # 落115后刷新Emby strm库
        # 用户已确认: 115落完后删NAS本地strm, 之后增量直落115
        def _count(root):
            return sum(1 for r, d, fs in os.walk(root) for f in fs if f.endswith(".strm"))
        local_n = _count(src)
        remote_n = _count(dst)
        if remote_n >= local_n and local_n > 0 and upload_state["errors"] == 0:
            for sub in ("full", "test"):
                shutil.rmtree(os.path.join(STRM_ROOT, sub), ignore_errors=True)
            open(os.path.join(APP, "direct115.flag"), "w").write(time.strftime("%F %T"))
            upload_state["msg"] += f"; local javstrm deleted ({local_n} strm, remote {remote_n}), direct115 on"
            log("cleanup-local auto deleted", local_n, "remote", remote_n)
        else:
            upload_state["msg"] += f"; local kept (local {local_n} remote {remote_n} err {upload_state['errors']})"
        log("upload115 done uploaded", upload_state["uploaded"],
            "skip", upload_state["skip"], "errors", upload_state["errors"])
    except Exception as e:
        upload_state["msg"] = f"error: {e}"
        log("upload115 error", repr(e))
    finally:
        upload_state["running"] = False
        upload_state["finished"] = time.strftime("%F %T")
        save_json(UPLOAD_STATE_FILE, upload_state)


# ---------- 一条龙: 分类->刮削->字幕->海报->整理->目录->strm sync->落115 ----------
def _chain_log(msg):
    line = "[%s] %s" % (time.strftime("%F %T"), msg)
    log("chain", msg)
    try:
        with open(CHAIN_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass

def _run_step(name, cmd, timeout=10800, env=None):
    chain_state["step"] = name
    chain_state["msg"] = "running " + name
    _chain_log("STEP " + name + ": " + " ".join(cmd))
    if env is None:
        env = dict(os.environ)
        env["PATH"] = CHAIN_DIR + "/bin:" + env.get("PATH", "")  # docker/ffmpeg shim
    try:
        with open(CHAIN_LOG, "a", encoding="utf-8") as lf:
            r = subprocess.run(cmd, stdout=lf, stderr=subprocess.STDOUT,
                               timeout=timeout, env=env)
        _chain_log("STEP %s exit %s" % (name, r.returncode))
        return r.returncode
    except Exception as e:
        _chain_log("STEP %s ERROR %r" % (name, e))
        return -1

def _optional_step(name, cmd, timeout=10800):
    script = cmd[1] if len(cmd) > 1 else ""
    if script.endswith(".py") and not os.path.exists(script):
        _chain_log("STEP %s skipped: %s not provided" % (name, script))
        return 0
    return _run_step(name, cmd, timeout)

def run_chain(mode="nightly", count=0):
    if chain_state["running"]:
        return
    chain_state.update(running=True, mode=mode, step=None, msg="starting",
                       started=time.strftime("%F %T"), finished=None)
    py = sys.executable
    C = CHAIN_DIR
    poster_limit = max(POSTER_LIMIT, count) if mode == "batch" else POSTER_LIMIT
    assrt_limit = max(ASSRT_LIMIT, count) if mode == "batch" else ASSRT_LIMIT
    try:
        if mode == "check":
            # 验证: 脚本齐全可编译 + ffmpeg/docker 可用, 不动数据
            for fn in sorted(os.listdir(C)):
                if fn.endswith(".py"):
                    _run_step("compile " + fn, [py, "-m", "py_compile", os.path.join(C, fn)], 60)
            _run_step("ffmpeg", ["ffmpeg", "-version"], 30)
            _run_step("docker", ["docker", "version", "--format", "{{.Server.Version}}"], 30)
            chain_state["msg"] = "check done"
            return
        recent = "2"  # tidy 只扫近2日新增, 不全扫全库
        _run_step("classify", [py, C + "/classify_jav.py", "--apply"])
        # 字母目录散文件先建番号夹, 否则字幕/海报/tidy/export 全看不见
        _run_step("tidy_loose", [py, C + "/tidy_jav.py", "--apply", "--loose-only",
                                 "--batch", "50", "--sleep", "15"])
        # 刮削容器 scraper (不存在则跳过, 不阻塞)
        rc = _run_step("scrape-start", ["docker", "start", SCRAPER_CONTAINER], 60) if SCRAPER_CONTAINER else -1
        if rc == 0:
            for _ in range(360):
                try:
                    _e = dict(os.environ); _e["PATH"] = CHAIN_DIR + "/bin:" + _e.get("PATH", "")
                    out = subprocess.check_output(
                        ["docker", "inspect", "-f", "{{.State.Running}}", SCRAPER_CONTAINER],
                        text=True, timeout=30, env=_e).strip()
                except Exception:
                    break
                if out != "true":
                    break
                time.sleep(30)
            _chain_log("scrape done")
        else:
            _chain_log("scrape skipped: SCRAPER_CONTAINER unset/unavailable")
        _optional_step("thunder_sub", [py, C + "/thunder_sub.py"])
        _optional_step("assrt_sub", [py, C + "/assrt_sub.py", "--emby", "--limit", str(assrt_limit)])
        _optional_step("poster_auto", [py, C + "/poster_auto.py", "--limit", str(poster_limit)])
        _run_step("tidy", [py, C + "/tidy_jav.py", "--apply", "--recent", recent,
                           "--batch", "100", "--sleep", "10"])
        # export 每轮都跑(nightly 增量也要新 catalog 才能 sync 新片)
        _run_step("export_catalog", [py, C + "/export_jav_catalog.py"])
        if mode == "full":
            _optional_step("translate", [py, C + "/translate_titles_zh.py"])
            _optional_step("gen_catalog_html", [py, C + "/gen_catalog_html.py"])
        # 处理完生成 strm302 落115 (sync full -> auto upload115)
        if sync_state["running"] or upload_state["running"]:
            chain_state["msg"] = "done; sync already running, skip trigger"
            _chain_log(chain_state["msg"])
        else:
            threading.Thread(target=run_sync, args=("full", 0), daemon=True).start()
            chain_state["msg"] = "done; strm sync full triggered"
            _chain_log(chain_state["msg"])
    except Exception as e:
        chain_state["msg"] = "error: %r" % e
        _chain_log(chain_state["msg"])
    finally:
        chain_state["running"] = False
        chain_state["step"] = None
        chain_state["finished"] = time.strftime("%F %T")
        save_json(CHAIN_STATE_FILE, chain_state)

def _save_pending():
    try:
        save_json(PENDING_FILE, pending_chain)
    except Exception as e:
        log("save pending fail", repr(e))

def notify_download(source="push", count=0, delay=None):
    """115离线推送后调用: 合并通知, 延迟后 chain nightly 增量。"""
    delay = NOTIFY_DELAY if delay is None else max(0, int(delay))
    due = time.time() + delay
    # 多次推送合并: due 取较晚者(等最后一批下载), count 累加
    if pending_chain["pending"] and pending_chain.get("due"):
        due = max(due, pending_chain["due"])
    pending_chain.update(pending=True, due=due, source=str(source)[:64],
                         count=int(pending_chain.get("count") or 0) + int(count or 0),
                         notified=time.strftime("%F %T"))
    _save_pending()
    _chain_log("notify-download source=%s count=%s due_in=%ss" %
               (pending_chain["source"], pending_chain["count"],
                int(due - time.time())))
    return dict(pending_chain)

def chain_scheduler():
    last_day = None
    # 恢复重启前未执行的推送通知
    saved = load_json(PENDING_FILE, {})
    if saved.get("pending"):
        pending_chain.update(saved)
        _chain_log("pending chain restored due=%s source=%s" %
                   (saved.get("due"), saved.get("source")))
    while True:
        time.sleep(30)
        if not CHAIN_ENABLED:
            continue
        # 推送下载触发: 到期且无 chain/sync/upload 在跑才增量, 否则顺延下轮
        if (pending_chain["pending"] and pending_chain.get("due")
                and time.time() >= pending_chain["due"]
                and not chain_state["running"] and not sync_state["running"]
                and not upload_state["running"]):
            src, cnt = pending_chain.get("source"), pending_chain.get("count")
            pending_chain.update(pending=False, due=None, count=0,
                                 last_run=time.strftime("%F %T"))
            _save_pending()
            _chain_log("notify trigger batch chain source=%s count=%s" % (src, cnt))
            threading.Thread(target=run_chain, args=("batch", int(cnt or 0)), daemon=True).start()
            continue
        now = time.strftime("%H:%M")
        today = time.strftime("%F")
        if CHAIN_DAILY_ENABLED and now == CHAIN_TIME and last_day != today and not chain_state["running"]:
            last_day = today
            _chain_log("scheduler trigger nightly chain " + today)
            threading.Thread(target=run_chain, args=("nightly",), daemon=True).start()

# ---------- http ----------
def is_private(ip):
    # NOT 100.64/10: cloudflared tunnel arrives from Remote tailscale IP,
    # public jav302 requests must not pass as private.
    return (ip.startswith(("127.", "10.", "192.168."))
            or re.match(r"172\.(1[6-9]|2\d|3[01])\.", ip) is not None)

class H(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        path = re.sub(r"/play/[^/]+/", "/play/***/", self.path.split("?")[0])
        print(time.strftime("%H:%M:%S"), self.client_address[0], self.command, path,
              self.headers.get("User-Agent", "")[:50], flush=True)

    def do_GET(self):
        self.handle_req()

    def do_HEAD(self):
        self.handle_req()

    def do_POST(self):
        self.handle_req()

    def reply(self, code, body=b"", ctype="text/plain"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def handle_req(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if path == "/health":
            mapping = load_json(MAPPING_FILE, {})
            body = json.dumps({"ok": True, "mapping": len(mapping),
                               "sync": sync_state, "upload": upload_state, "chain": chain_state,
                               "pending_chain": pending_chain},
                              ensure_ascii=False).encode()
            return self.reply(200, body, "application/json")
        if path == "/sync":
            if not is_private(self.client_address[0]):
                return self.reply(403, b"private only")
            if sync_state["running"]:
                return self.reply(409, json.dumps(sync_state).encode(), "application/json")
            mode = (qs.get("mode") or ["test"])[0]
            limit = int((qs.get("limit") or ["0"])[0] or 0)
            threading.Thread(target=run_sync, args=(mode, limit), daemon=True).start()
            return self.reply(202, b'{"started":true}', "application/json")
        if path == "/cleanup-local":
            # 确认后删NAS本地strm: 须 confirm=1 且115 JavStrm strm数>=本地数, 否则拒绝
            if not is_private(self.client_address[0]):
                return self.reply(403, b"private only")
            if (qs.get("confirm") or [""])[0] != "1":
                return self.reply(400, b"need confirm=1 after CD2 visible + box play OK")
            def count_strm(root):
                n = 0
                for r, d, fs in os.walk(root):
                    n += sum(1 for f in fs if f.endswith(".strm"))
                return n
            local_n = count_strm(os.path.join(STRM_ROOT, "full"))
            remote_n = count_strm(os.path.join(CD2_ROOT, UPLOAD_DIR))
            if remote_n < local_n or local_n == 0:
                return self.reply(409, json.dumps(
                    {"refused": True, "local_strm": local_n, "remote115_strm": remote_n}).encode(),
                    "application/json")
            for sub in ("full", "test"):
                shutil.rmtree(os.path.join(STRM_ROOT, sub), ignore_errors=True)
            log("cleanup-local deleted feiniu javstrm local", local_n, "remote", remote_n)
            return self.reply(200, json.dumps(
                {"deleted_local": True, "local_strm": local_n, "remote115_strm": remote_n}).encode(),
                "application/json")
        if path == "/chain":
            if not is_private(self.client_address[0]):
                return self.reply(403, b"private only")
            if chain_state["running"]:
                return self.reply(409, json.dumps(chain_state).encode(), "application/json")
            mode = (qs.get("mode") or ["nightly"])[0]
            if mode not in ("nightly", "full", "check", "batch"):
                return self.reply(400, b"mode nightly|full|check|batch")
            threading.Thread(target=run_chain, args=(mode, int((qs.get("count") or ["0"])[0] or 0)), daemon=True).start()
            return self.reply(202, b'{"started":true}', "application/json")
        if path == "/notify-download":
            # 115离线推送后通知一条龙增量 (仅私有IP, 隧道来源不算)
            if not is_private(self.client_address[0]):
                return self.reply(403, b"private only")
            if self.command != "POST":
                return self.reply(405, b"POST only")
            if (qs.get("clear") or [""])[0] == "1":
                pending_chain.update(pending=False, due=None, count=0)
                _save_pending()
                _chain_log("notify-download cleared")
                return self.reply(200, b'{"cleared":true}', "application/json")
            source = (qs.get("source") or ["push"])[0]
            try:
                count = int((qs.get("count") or ["0"])[0] or 0)
                delay = (qs.get("delay") or [None])[0]
                delay = None if delay is None else int(delay)
            except ValueError:
                return self.reply(400, b"count/delay must be int")
            st = notify_download(source, count, delay)
            return self.reply(202, json.dumps(
                {"accepted": True, "pending_chain": st}, ensure_ascii=False).encode(),
                "application/json")
        if path == "/upload115":
            if not is_private(self.client_address[0]):
                return self.reply(403, b"private only")
            if upload_state["running"]:
                return self.reply(409, json.dumps(upload_state).encode(), "application/json")
            threading.Thread(target=run_upload, daemon=True).start()
            return self.reply(202, b'{"started":true}', "application/json")
        if path.startswith("/play/"):
            parts = [urllib.parse.unquote(p) for p in path[6:].split("/") if p]
            if len(parts) == 2:
                token, code = parts
                if not secrets.compare_digest(token, PLAY_TOKEN):
                    return self.reply(403, b"bad token")
            elif len(parts) == 1:
                code = parts[0]
                if not is_private(self.client_address[0]):
                    return self.reply(403, b"token required")
            else:
                return self.reply(404, b"not found")
            for ext in (".mp4", ".mkv", ".strm"):
                if code.lower().endswith(ext):
                    code = code[:-len(ext)]
            mapping = load_json(MAPPING_FILE, {})
            item = mapping.get(code) or mapping.get(code.upper())
            if not item:
                return self.reply(404, b"not found")
            if self.command == "HEAD":
                # Kodi Stat probe: answer locally, no downurl/CDN HEAD (took ~13s).
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(item.get("size") or 0))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                return
            ua = self.headers.get("User-Agent") or ""  # Emby relay sends no UA; 115 binds empty UA, CDN fetch with empty UA matches
            key = (code.upper(), ua)
            now = time.time()
            if key in cache and cache[key][1] > now:
                url = cache[key][0]
            else:
                url, err = downurl(item["pick_code"], ua)
                if not url:
                    log("downurl ERR", code, err)
                    return self.reply(502, ("downurl failed: " + str(err)).encode())
                cache[key] = (url, now + 1800)
            self.send_response(302)
            self.send_header("Location", url)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        return self.reply(404, b"not found")

if __name__ == "__main__":
    os.makedirs(STRM_ROOT, exist_ok=True)
    log("jav-strm302 listening", PORT, "mapping", len(load_json(MAPPING_FILE, {})),
        "chain daily", CHAIN_TIME if CHAIN_DAILY_ENABLED else "disabled (notify-driven)")
    threading.Thread(target=chain_scheduler, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
