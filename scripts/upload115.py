#!/usr/bin/env python3
"""Low-frequency upload javstrm to 115 via CD2 mount. Concurrency=1, interval, stop on 403/770004.
Usage: upload115.py test|full [--wait-sync]
test: /strm/test -> CD2 JavStrmTest115 (10 items verify)
full: /strm/full -> CD2 JavStrm
Resumable: skip dest file with same size. Log to upload115.log, state json.
"""
import os, sys, time, json, shutil, urllib.request
SRC_ROOT=os.environ.get("STRM_ROOT","/strm")
CD2=os.environ.get("CD2_ROOT","/cd2")
LOG=os.environ.get("UPLOAD_LOG","/app/upload115.log")
STATE=os.environ.get("UPLOAD_STATE","/app/upload115_state.json")
INTERVAL=float(os.environ.get("UPLOAD_INTERVAL","1.2"))
def log(m):
    line=f"{time.strftime('%F %T')} {m}"
    print(line, flush=True)
    with open(LOG,"a") as f: f.write(line+"\n")
def save_state(d):
    with open(STATE,"w") as f: json.dump(d,f)
def wait_sync():
    while True:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8901/health",timeout=5) as r:
                h=json.load(r)
            s=h.get("sync",{})
            log(f"wait sync running={s.get('running')} {s.get('done')}/{s.get('total')} err={s.get('errors')}")
            if not s.get("running"):
                if s.get("errors"): log("sync finished with errors, still upload existing")
                return h
        except Exception as e:
            log(f"health err {e}")
        time.sleep(60)
def main():
    import fcntl
    lock=open(os.environ.get("UPLOAD_LOCK","/tmp/upload115.lock"),"w")
    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError: print("another upload running, exit"); return 0
    mode=sys.argv[1] if len(sys.argv)>1 else "test"
    if "--wait-sync" in sys.argv: wait_sync()
    src=os.path.join(SRC_ROOT, "test" if mode=="test" else "full")
    dst=os.path.join(CD2, os.environ.get("UPLOAD_TEST_DIR","JavStrmTest") if mode=="test" else os.environ.get("UPLOAD_DIR","JavStrm"))
    files=[]
    for root,dirs,fs in os.walk(src):
        dirs.sort()
        for fn in sorted(fs):
            files.append(os.path.join(root,fn))
    log(f"START mode={mode} files={len(files)} src={src} dst={dst} interval={INTERVAL}s concurrency=1")
    done=skip=err=0
    for i,p in enumerate(files,1):
        rel=os.path.relpath(p,src); d=os.path.join(dst,rel)
        try:
            if os.path.exists(d) and os.path.getsize(d)==os.path.getsize(p):
                skip+=1; continue
            os.makedirs(os.path.dirname(d),exist_ok=True)
            tmp=d+".uploading"
            shutil.copyfile(p,tmp)
            os.rename(tmp,d)
            # verify size (CD2 visible)
            if os.path.getsize(d)!=os.path.getsize(p): raise IOError("size mismatch after upload")
            done+=1
            if done%20==0 or mode=="test":
                log(f"{i}/{len(files)} uploaded={done} skip={skip} {rel}")
            save_state({"mode":mode,"total":len(files),"pos":i,"uploaded":done,"skip":skip,"err":err,"last":rel,"ts":time.strftime('%F %T')})
        except Exception as e:
            err+=1; msg=str(e)
            log(f"ERROR {rel}: {msg}")
            save_state({"mode":mode,"total":len(files),"pos":i,"uploaded":done,"skip":skip,"err":err,"last":rel,"error":msg,"ts":time.strftime('%F %T')})
            if "403" in msg or "770004" in msg or "Forbidden" in msg:
                log("STOP risk-control 403/770004, no retry"); return 2
            if err>=5:
                log("STOP 5 errors"); return 3
            time.sleep(10)
        time.sleep(INTERVAL)
    log(f"DONE mode={mode} uploaded={done} skip={skip} err={err} total={len(files)}")
    save_state({"mode":mode,"total":len(files),"uploaded":done,"skip":skip,"err":err,"finished":time.strftime('%F %T')})
    return 0
if __name__=="__main__": sys.exit(main())
