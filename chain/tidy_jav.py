#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jav 库整理（增量安全版）：目录改纯番号、视频改「番号 + 标题」、清理垃圾文件。

默认 dry-run，只输出计划；--apply 才动文件。
为降低 115 风控：默认只处理最近 N 天变动的目录、分批停歇、遇限流立即停止。

用法:
  python3 tidy_jav.py                 # 增量 dry-run（7 天）
  python3 tidy_jav.py --recent 30     # 30 天内
  python3 tidy_jav.py --all           # 全库（不建议）
  python3 tidy_jav.py --apply --recent 7
"""
import argparse, json, os, re, time
from pathlib import Path

ROOT = Path(os.environ.get('JAV_ROOT', '/jav'))
CATS = [chr(c) for c in range(65, 91)] + ['未识别']
VIDEO = ('.mp4', '.mkv', '.avi', '.wmv', '.ts', '.m2ts', '.mov')
DROP_EXT = ('.torrent', '.url', '.txt', '.html', '.htm')
DROP_NAME = ('-mediainfo.json', 'mediainfo.json')
CODE_RE = re.compile(r'(?:(\d{2,3}))?([A-Z]{2,6})[-_ ]?(\d{2,5})', re.I)
AD_RE = re.compile(r'(广告|二维码|qrcode|宣传|公众号)', re.I)
DOMAIN_RE = re.compile(r'(?<![a-z0-9-])(?:[a-z0-9][a-z0-9-]{1,}\.)+(?:com|net|org|cc|top|xyz|vip|me|tv|info|club|life|la|cn|pw)(?![a-z0-9])', re.I)
DUP_IMG_RE = re.compile(r'^(?:poster|fanart|thumb|folder)\s*\(\d+\)\.(?:jpe?g|png|webp)$', re.I)
KEEP_EXT = ('.mp4', '.mkv', '.avi', '.wmv', '.ts', '.m2ts', '.mov', '.srt', '.ass', '.ssa', '.sub', '.idx', '.nfo')
LIMIT_HINTS = ('770004', 'too many', 'rate limit', '限流', '频繁', 'EAGAIN', 'EDQUOT')
LOG = os.environ.get('CHAIN_LOG_DIR', '/app') + '/tidy_jav.log'


class RateLimited(Exception):
    pass


def log(msg):
    line = '[%s] %s' % (time.strftime('%F %T'), msg)
    print(line, flush=True)
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def guard(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except Exception as e:
        s = str(e).lower()
        if any(h.lower() in s for h in LIMIT_HINTS):
            raise RateLimited(str(e))
        raise


def code_of(name):
    m = CODE_RE.search(name.upper())
    if not m:
        return None
    return '%s%s-%s' % (m.group(1) or '', m.group(2), m.group(3))


def nfo_title(d):
    for p in guard(list, d.glob('*.nfo')):
        try:
            t = guard(p.read_text, encoding='utf-8', errors='replace')
            m = re.search(r'<title>(.*?)</title>', t, re.S)
            if m:
                return re.sub(r'\s+', ' ', m.group(1)).strip()
        except RateLimited:
            raise
        except Exception:
            pass
    return ''


def norm_code(s):
    return re.sub(r'[^A-Z0-9]', '', (s or '').upper())


def display_name(code, title):
    """标题里已经带番号就不再重复。"""
    if not title:
        return code
    if norm_code(title).startswith(norm_code(code)):
        return title
    return code + ' ' + title


def safe_title(t):
    t = re.sub(r'[\\/:*?"<>|]', ' ', t or '')
    t = re.sub(r'\s+', ' ', t).strip()
    return t[:60]


def iter_code_entries(cdir):
    """字母目录下的番号条目：兼容 Jav/A/ABF-005 和 Jav/A/ABF/ABF-005 两种层级"""
    for e in sorted(guard(os.scandir, str(cdir)), key=lambda e: e.name):
        if not e.is_dir() or e.name.startswith('.'):
            continue
        if code_of(e.name):
            yield e
        else:
            for e2 in sorted(guard(os.scandir, e.path), key=lambda e: e.name):
                if e2.is_dir() and code_of(e2.name):
                    yield e2


def folder_loose(apply, batch=50, sleep=15.0):
    """修复: 字母目录下散文件建番号夹 ROOT/<字母>/<番号>/<文件>。
    旧 classify 把散文件只移到字母目录, tidy/export/sync 只认番号目录,
    1193 个新视频因此进不了 catalog/Emby。重名不覆盖不删除, 改 (2) 后缀;
    计划先落盘备份, 分批停歇防 115 风控, 限流立即停, 可重跑续做。"""
    import shutil
    plan = []
    for cat in CATS:
        cdir = ROOT / cat
        if not guard(Path.is_dir, cdir):
            continue
        for e in sorted(guard(os.scandir, str(cdir)), key=lambda x: x.name):
            if not e.is_file() or e.name.startswith('.'):
                continue
            code = code_of(e.name)
            if not code:
                log('散文件无番号, 保留不动: %s/%s' % (cat, e.name[:60]))
                continue
            letters = re.sub(r'^\d+', '', code.split('-')[0])
            letter = letters[0] if letters else cat
            plan.append((Path(e.path), ROOT / letter / code / e.name))
        time.sleep(0.3)
    log('散文件建夹计划: %d 个文件, %d 个番号' % (len(plan), len(set(str(t.parent) for _, t in plan))))
    if not plan:
        return 0
    manifest = os.path.join(os.environ.get('CHAIN_LOG_DIR', '/app'), 'tidy_loose_plan-%s.log') % time.strftime('%Y%m%d-%H%M%S')
    with open(manifest, 'w', encoding='utf-8') as f:
        for s, t in plan:
            f.write('%s\t%s\n' % (s, t))
    log('计划备份: ' + manifest)
    if not apply:
        for s, t in plan[:12]:
            log('  LOOSE %s -> %s' % (s.name[:45], t.parent.name))
        log('dry-run 散文件未移动')
        return 0
    ok = err = 0
    try:
        for i, (s, t) in enumerate(plan, 1):
            try:
                guard(Path.mkdir, t.parent, parents=True, exist_ok=True)
                dst = t
                if guard(Path.exists, dst):
                    for n in range(2, 50):
                        cand = t.with_name('%s (%d)%s' % (t.stem, n, t.suffix))
                        if not guard(Path.exists, cand):
                            dst = cand
                            break
                    else:
                        log('目标重名过多, 跳过 %s' % s.name[:50]); err += 1; continue
                guard(shutil.move, str(s), str(dst))
                ok += 1
            except RateLimited:
                raise
            except Exception as ex:
                err += 1
                log('散文件移动失败 %s: %r' % (s.name[:40], ex))
            if i % batch == 0:
                log('散文件已处理 %d/%d, 停歇 %.0fs 防限流' % (i, len(plan), sleep))
                time.sleep(sleep)
    except RateLimited as e:
        log('散文件建夹触发限流, 已停止(可重跑续做): %s' % e)
    log('散文件建夹完成: 成功 %d, 失败 %d' % (ok, err))
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    ap.add_argument('--loose-only', action='store_true', help='只做散文件建夹')
    ap.add_argument('--recent', type=int, default=7)
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--batch', type=int, default=50)
    ap.add_argument('--sleep', type=float, default=25.0)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--show-all', action='store_true', help='dry-run 时把待删/待改清单全部写进日志')
    ap.add_argument('--rename-video', action='store_true',
                    help='同时把视频名改成「番号+标题」（默认不改，纯番号更安全）')
    a = ap.parse_args()

    try:
        folder_loose(a.apply, a.batch, min(a.sleep, 15.0))
    except RateLimited as e:
        log('触发 115 限流，已停止：%s' % e)
        return
    if a.loose_only:
        return

    cutoff = 0 if a.all else time.time() - a.recent * 86400
    dir_plan, file_plan, del_plan, junk_dirs = [], [], [], []
    scanned = 0
    try:
        for cat in CATS:
            cdir = ROOT / cat
            if not guard(Path.is_dir, cdir):
                continue
            for e in iter_code_entries(cdir):
                d = Path(e.path)
                try:
                    mt = guard(d.stat).st_mtime
                except RateLimited:
                    raise
                except Exception:
                    mt = 0
                if not a.all and mt < cutoff:
                    continue
                code = code_of(d.name)
                if not code:
                    continue
                scanned += 1
                if a.limit and scanned > a.limit:
                    raise StopIteration
                title = safe_title(nfo_title(d))
                if d.name.strip() != code:
                    dir_plan.append((d, d.parent / code))
                for f in guard(os.scandir, str(d)):
                    p = Path(f.path)
                    if not f.is_file():
                        continue
                    low = p.name.lower()
                    suf = p.suffix.lower()
                    if suf in DROP_EXT or any(x in low for x in DROP_NAME) or AD_RE.search(p.name):
                        del_plan.append(p)
                        continue
                    if DOMAIN_RE.search(p.name):
                        if suf in KEEP_EXT:
                            continue  # 视频/字幕/nfo 不删（站点前缀保持原样）
                        del_plan.append(p)
                        continue
                    if DUP_IMG_RE.match(p.name):
                        base = d / re.sub(r'\s*\(\d+\)(?=\.)', '', p.name)
                        if guard(Path.exists, base):
                            del_plan.append(p)
                            continue
                    if a.rename_video and suf in VIDEO and p.parent == d:
                        want = display_name(code, title) + suf
                        if want != p.name:
                            file_plan.append((p, p.with_name(want)))
                # 广告子目录：目录里没有任何视频/字幕/nfo 的（站点宣传图、教程、地址说明等）
                for se in guard(os.scandir, str(d)):
                    if not se.is_dir():
                        continue
                    sd = Path(se.path)
                    sfiles = [Path(x.path) for x in guard(os.scandir, str(sd)) if x.is_file()]
                    if sfiles and not any(x.suffix.lower() in KEEP_EXT for x in sfiles):
                        del_plan.extend(sfiles)
                        junk_dirs.append(sd)
                if scanned % a.batch == 0:
                    log('已扫描 %d 个目录，停歇 %.0fs 防限流' % (scanned, a.sleep))
                    time.sleep(a.sleep)
    except StopIteration:
        pass
    except RateLimited as e:
        log('触发 115 限流，已停止扫描：%s' % e)
        return
    except Exception as e:
        log('扫描中断：%r' % e)
        return

    log('增量预览（%s）：扫描 %d 个目录，目录改名 %d，文件改名 %d，待删 %d（含广告目录 %d）' % (
        '全库' if a.all else '%d 天内' % a.recent, scanned, len(dir_plan), len(file_plan), len(del_plan), len(junk_dirs)))
    lim = None if a.show_all else 12
    for s, t in dir_plan[:lim]:
        log('  DIR  %s -> %s' % (s.name[:45], t.name[:45]))
    for s, t in file_plan[:lim]:
        log('  FILE %s -> %s' % (s.name[:40], t.name[:50]))
    for f in del_plan[:lim]:
        log('  DEL  %s' % f.name[:80])

    if not a.apply:
        log('dry-run 结束，未修改任何文件')
        return

    okd = okf = okdel = err = 0
    try:
        for i, (s, t) in enumerate(dir_plan, 1):
            if t.exists():
                log('跳过（目标已存在）%s' % t.name); continue
            try:
                guard(s.rename, t); okd += 1
            except RateLimited:
                raise
            except Exception as ex:
                log('目录改名失败 %s: %r' % (s.name, ex)); err += 1
            if i % a.batch == 0:
                log('已处理 %d 个目录，停歇 %.0fs' % (i, a.sleep)); time.sleep(a.sleep)
        for s, t in file_plan:
            if not s.exists() or t.exists():
                continue
            try:
                guard(s.rename, t); okf += 1
            except RateLimited:
                raise
            except Exception as ex:
                log('文件改名失败 %s: %r' % (s.name, ex)); err += 1
        for di, f in enumerate(del_plan, 1):
            try:
                if f.exists():
                    guard(f.unlink); okdel += 1
            except RateLimited:
                raise
            except Exception as ex:
                log('删除失败 %s: %r' % (f.name, ex)); err += 1
            if di % 200 == 0:
                log('已删除 %d 个文件，停歇 10s' % di)
                time.sleep(10)
        for jd in junk_dirs:
            try:
                guard(os.rmdir, str(jd))
                log('已删空并移除广告目录 %s' % jd.name)
            except Exception:
                pass
    except RateLimited as e:
        log('执行中触发 115 限流，已停止：%s' % e)
    log('执行完成：目录 %d，文件 %d，删除 %d，错误 %d' % (okd, okf, okdel, err))


if __name__ == '__main__':
    main()
