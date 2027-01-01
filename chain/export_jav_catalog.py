#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""导出 Jav 库目录：番号 + 标题（直接扫 115 CD2 挂载目录，不经过 Emby）。

修复: 旧版只写 catalog-full.csv, 而 jav-strm302 sync 读的是
catalog.csv(字母,系列,番号,中文标题), 且 chain nightly 不跑 export,
新片永远进不了 sync/Emby。现同时写 catalog.csv, 合并旧中文标题,
按番号去重, 原子替换并保留 .bak-prev。"""
import csv, os, re, shutil, time
from pathlib import Path

ROOT = Path(os.environ.get('JAV_ROOT', '/jav'))
OUT = Path(os.environ.get('CATALOG_DIR', '/app'))
CODE_RE = re.compile(r'((?:\d{2,3})?[A-Z]{2,6}[-_ ]?\d{2,5})', re.I)


def nfo_title(d):
    try:
        for p in sorted(d.glob('*.nfo')):
            try:
                t = p.read_text(encoding='utf-8', errors='replace')
            except Exception:
                continue
            m = re.search(r'<title>(.*?)</title>', t, re.S)
            if m:
                s = re.sub(r'\s+', ' ', m.group(1)).strip()
                if s:
                    return s
    except Exception:
        pass
    return ''


def old_titles():
    titles = {}
    p = OUT / 'catalog.csv'
    try:
        with open(p, encoding='utf-8-sig') as f:
            for r in csv.DictReader(f):
                code = (r.get('番号') or '').strip()
                title = (r.get('中文标题') or '').strip()
                if code and title and title != code:
                    titles[code] = title
    except Exception:
        pass
    return titles


def series_of(code):
    return re.split(r'[-_]', code)[0]


def main():
    titles = old_titles()
    rows, seen, dup = [], set(), 0
    try:
        letters = sorted(os.listdir(ROOT))
    except OSError as e:
        print('读取 %s 失败: %r' % (ROOT, e))
        return
    for letter in letters:
        lp = ROOT / letter
        if letter.startswith('.') or not lp.is_dir():
            continue
        cat = letter if re.fullmatch(r'[A-Z]', letter) else '其他'
        try:
            entries = sorted(os.listdir(lp))
        except OSError:
            continue
        time.sleep(0.3)  # CD2 低频
        for name in entries:
            d = lp / name
            if name.startswith('.') or not d.is_dir():
                continue
            m = CODE_RE.search(name)
            code = (m.group(1).replace('_', '-').replace(' ', '-').upper() if m else name)
            if code in seen:
                dup += 1
                continue
            seen.add(code)
            title = titles.get(code)
            if not title:
                # 纯番号目录(新片)不读 nfo: 逐目录 listdir CD2 极慢且多无 nfo;
                # 目录名带标题的才读 nfo。老条目复用旧中文标题。
                title = (code if name == code else nfo_title(d) or name)
                title = re.sub(r'^\s*' + re.escape(code).replace(r'\-', r'[-_ ]?') + r'\s*',
                               '', title, flags=re.I).strip() or title
            rows.append((cat, code, title))
    rows.sort(key=lambda r: (r[0], r[1]))
    md = ['# Jav 影库目录', '', '共 %d 部' % len(rows), '']
    for cat in sorted(set(r[0] for r in rows)):
        sub = [r for r in rows if r[0] == cat]
        if not sub:
            continue
        md.append('## %s（%d）' % (cat, len(sub)))
        md.append('')
        prefs = {}
        for _, code, title in sub:
            prefs.setdefault(series_of(code), []).append((code, title))
        for pref in sorted(prefs):
            md.append('### %s（%d）' % (pref, len(prefs[pref])))
            md.append('')
            for code, title in prefs[pref]:
                md.append('- `%s` %s' % (code, title))
            md.append('')
    (OUT / 'Jav目录.md').write_text('\n'.join(md), encoding='utf-8')
    with open(OUT / 'catalog-full.csv', 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['分类', '番号', '中文标题'])
        w.writerows(rows)
    # sync/javvod 读的 catalog: 字母,系列,番号,中文标题
    cat_path = OUT / 'catalog.csv'
    if cat_path.exists():
        shutil.copyfile(cat_path, str(cat_path) + '.bak-prev')
    tmp = str(cat_path) + '.tmp'
    with open(tmp, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['字母', '系列', '番号', '中文标题'])
        for cat, code, title in rows:
            w.writerow([cat, series_of(code), code, title])
    os.replace(tmp, cat_path)
    print('导出', len(rows), '条(去重', dup, ') -> Jav目录.md/csv + catalog.csv')


if __name__ == '__main__':
    main()
