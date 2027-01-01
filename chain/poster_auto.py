#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jav 库海报守护（不经过 Emby）：扫 /Jav/<字母>/<条目>，缺 poster.jpg 的补图
（先用目录里已有图，再用 ffmpeg 截帧），并同步 folder.jpg / <视频名>-poster.jpg。
宿主运行（需要 ffmpeg）。日志: /scripts/poster_auto.log
"""
import os, shutil, subprocess, time
from pathlib import Path

ROOT = Path(os.environ.get('JAV_ROOT', '/jav'))
VIDEO = ('.mp4', '.mkv', '.avi', '.wmv', '.ts', '.m2ts', '.mov')
IMGS = ('.jpg', '.jpeg', '.png', '.webp')
LOG = os.environ.get('CHAIN_LOG_DIR', '/app') + '/poster_auto.log'


def log(msg):
    line = '[%s] %s' % (time.strftime('%F %T'), msg)
    print(line, flush=True)
    with open(LOG, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


def run(cmd, timeout=300):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def make_from_image(src, dst):
    r = run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(src),
             '-vf', 'scale=600:900:force_original_aspect_ratio=increase,crop=600:900',
             '-frames:v', '1', '-q:v', '2', str(dst)])
    return r.returncode == 0 and Path(dst).exists()


def make_from_video(video, dst):
    for ss in ('300', '60', '10'):
        try:
            r = run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-ss', ss,
                     '-i', str(video), '-frames:v', '1',
                     '-vf', 'scale=600:900:force_original_aspect_ratio=increase,crop=600:900',
                     '-q:v', '2', str(dst)], timeout=90)
        except Exception:
            continue
        if r.returncode == 0 and Path(dst).exists() and Path(dst).stat().st_size > 3000:
            return True
    return False


def pick_img(d):
    cands = [p for p in d.iterdir() if p.suffix.lower() in IMGS and p.name.lower() != 'poster.jpg']
    def score(p):
        n = p.name.lower()
        if 'pl' in n: return 0
        if 'thumb' in n: return 1
        if 'fanart' in n: return 2
        return 3
    cands.sort(key=score)
    return cands[0] if cands else None


def iter_code_dirs():
    """遍历 /Jav/<字母>/<条目> 目录（跳过 未识别）。"""
    try:
        letters = sorted(os.listdir(ROOT))
    except OSError as e:
        log('读目录失败 %r' % e)
        return
    for letter in letters:
        lp = ROOT / letter
        if letter.startswith('.') or letter == '未识别' or not lp.is_dir():
            continue
        try:
            entries = sorted(os.listdir(lp))
        except OSError:
            continue
        for name in entries:
            d = lp / name
            if name.startswith('.') or not d.is_dir():
                continue
            yield d


def main():
    # --limit 每轮最多补 N 张(截帧读 CD2 慢, 大批新片分轮补, 防风控/超时)
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--limit', type=int, default=0)
    a = ap.parse_args()
    total = miss = fixed = failed = 0
    for hd in iter_code_dirs():
        total += 1
        dst = hd / 'poster.jpg'
        try:
            if dst.exists() and dst.stat().st_size > 3000:
                continue
        except OSError:
            pass
        miss += 1
        if a.limit and (fixed + failed) >= a.limit:
            # 达限即停, 不再 stat 全库目录(CD2 慢); 下轮续补
            log('已达本轮上限 %d, 提前结束扫描(已扫 %d)' % (a.limit, total))
            break
        ok = False
        img = pick_img(hd) if hd.exists() else None
        if img:
            ok = make_from_image(img, dst)
            log('图片生成 %s <- %s' % (hd.name[:30], img.name[:30]))
        else:
            try:
                vids = sorted([p for p in hd.iterdir() if p.suffix.lower() in VIDEO],
                              key=lambda p: p.stat().st_size, reverse=True)
            except OSError:
                vids = []
            if vids:
                ok = make_from_video(vids[0], dst)
                log('截帧生成 %s <- %s' % (hd.name[:30], vids[0].name[:30]))
        if ok:
            # Kodi 文件浏览（不刮削入库）：文件夹海报认 folder.jpg，文件海报认 <视频名>-poster.jpg
            try:
                fd = hd / 'folder.jpg'
                if (not fd.exists()) or fd.stat().st_size != dst.stat().st_size:
                    shutil.copyfile(dst, fd)
            except Exception as e:
                log('folder.jpg 复制失败 %s: %r' % (hd.name[:40], e))
            try:
                vids = [v for v in hd.iterdir() if v.is_file() and v.suffix.lower() in VIDEO]
                if len(vids) == 1:
                    sp = hd / (vids[0].stem + '-poster.jpg')
                    if (not sp.exists()) or sp.stat().st_size != dst.stat().st_size:
                        shutil.copyfile(dst, sp)
            except Exception as e:
                log('-poster.jpg 复制失败 %s: %r' % (hd.name[:40], e))
            fixed += 1
        else:
            log('补图失败: %s' % hd.name[:50])
            failed += 1
    log('Jav 条目 %d，缺海报 %d，本轮补图 %d，失败 %d' % (total, miss, fixed, failed))


if __name__ == '__main__':
    main()
