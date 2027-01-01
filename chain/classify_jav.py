#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jav 分类：按番号首字母建目录（A-Z）。

规则：
- 从目录/文件名提取番号（如 IPX-744 / 259LUXU-1141）
- 取番号里的字母部分首字母 → ROOT/<字母>/<条目>
  例：IPX-744 → I/IPX-744；259LUXU-1141 → L/259LUXU-1141
- 提取不到番号 → ROOT/未识别/
- 目录内文件没番号时，再看目录里的文件名

默认 dry-run；--apply 才移动。
"""
import argparse, os, re, shutil, time
from pathlib import Path

ROOT = Path(os.environ.get('JAV_ROOT', '/jav'))
KEEP = {'未识别'}
CODE_RE = re.compile(r'(?:(\d{2,3}))?([A-Z]{2,6})[-_ ]?(\d{2,5})', re.I)
CAT_RE = re.compile(r'^[A-Z]$')
OLD_CATS = {'有码', '无码', 'LTX破解'}
PREFIX_RE = re.compile(r'^\d{0,3}[A-Z]{2,8}$')
LOG = os.environ.get('CHAIN_LOG_DIR', '/app') + '/classify_jav.log'
LIMIT_HINTS = ('770004', 'too many', 'rate limit', '限流', '频繁', 'EAGAIN', 'EDQUOT')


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


def find_code(p):
    c = code_of(p.name)
    if c:
        return c
    if p.is_dir():
        try:
            for ch in guard(sorted, p.iterdir(), key=lambda x: x.name):
                if ch.is_file():
                    c = code_of(ch.name)
                    if c:
                        return c
        except RateLimited:
            raise
        except Exception:
            pass
    return None


def classify(p):
    c = find_code(p)
    if not c:
        return '未识别'
    letters = re.sub(r'^\d+', '', c.split('-')[0])
    return letters[0] if letters else '未识别'


def move(src, cat, pref='', code=''):
    # 修复: 散文件必须建番号夹 ROOT/<字母>/<番号>/<文件>,
    # 旧版只移到字母目录, tidy/export/sync 只认番号目录 -> 新片进不了库
    if src.is_file() and code and cat != '未识别':
        base = ROOT / cat / code
    else:
        base = ROOT / cat / pref if pref else ROOT / cat
    guard(Path.mkdir, base, parents=True, exist_ok=True)
    dst = base / src.name
    if guard(Path.exists, dst):
        stem, suf = src.stem, src.suffix
        for i in range(2, 50):
            cand = base / ('%s (%d)%s' % (stem, i, suf))
            if not guard(Path.exists, cand):
                dst = cand
                break
        else:
            return None
    guard(shutil.move, str(src), str(dst))
    return dst


def is_cat_dir(e):
    if not e.is_dir():
        return False
    return e.name in KEEP or bool(CAT_RE.match(e.name)) or e.name in OLD_CATS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--apply', action='store_true')
    a = ap.parse_args()

    entries = []
    for e in sorted(os.scandir(str(ROOT)), key=lambda x: x.name):
        if e.name.startswith('.'):
            continue
        if is_cat_dir(e):
            continue
        entries.append(Path(e.path))
    if not entries:
        log('Jav 根目录没有待分类的新片')
        return

    plan = []
    for p in entries:
        cat = classify(p)
        c = find_code(p) or ''
        pref = ''  # 取消字头层：直接放 ROOT/<字母>/<番号>
        plan.append((p, cat, pref, c))
        log('%s -> %s/%s' % (p.name[:50], cat, c if p.is_file() else pref))

    if not a.apply:
        log('dry-run：共 %d 个待分类' % len(plan))
        return

    ok = err = 0
    for i, (p, cat, pref, c) in enumerate(plan, 1):
        try:
            dst = move(p, cat, pref, c)
            if i % 50 == 0:
                log('已移动 %d 个，停歇 15s 防限流' % i)
                time.sleep(15)
            if dst:
                ok += 1
                log('已移动 %s -> %s/%s' % (p.name[:40], cat, pref))
            else:
                err += 1
                log('目标重名，跳过 %s' % p.name[:50])
        except RateLimited as e:
            log('限流，停止：%s' % e)
            break
        except Exception as ex:
            err += 1
            log('移动失败 %s: %r' % (p.name[:40], ex))
    log('完成：移动 %d，失败 %d' % (ok, err))


if __name__ == '__main__':
    main()
