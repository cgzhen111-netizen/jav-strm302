#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Jav 库海报守护（不经过 Emby）：扫 /Jav/<字母>/<条目>，缺 poster.jpg 的补图
（先用目录里已有图，再用 ffmpeg 截帧），并同步 folder.jpg / <视频名>-poster.jpg。
宿主运行（需要 ffmpeg）。日志: /scripts/poster_auto.log
"""
import json, os, re, shutil, subprocess, time, urllib.request, urllib.error
from pathlib import Path

ROOT = Path(os.environ.get('JAV_ROOT', '/jav'))
VIDEO = ('.mp4', '.mkv', '.avi', '.wmv', '.ts', '.m2ts', '.mov')
IMGS = ('.jpg', '.jpeg', '.png', '.webp')
LOG = os.environ.get('CHAIN_LOG_DIR', '/app') + '/poster_auto.log'
# LTX 海报优先（可选）：配置你自己的元数据站根地址后启用，如 LTX_BASE_URL=https://example.com
# 详情页 {LTX_BASE_URL}/movie/<番号> 的 SSR 数据含 cover 字段；未配置则跳过、直接截帧。
LTX_BASE = os.environ.get('LTX_BASE_URL', '').rstrip('/')
LTX_INTERVAL = float(os.environ.get('LTX_INTERVAL', '2'))
LTX_ATTEMPTED = os.environ.get('CHAIN_LOG_DIR', '/app') + '/ltx_attempted.json'
_ltx_state = {'stopped': False, 'last': 0.0}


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



def _ltx_code(name):
    """番号归一化：去掉版本后缀再查详情页，避免匹配错版。"""
    code = name.strip().upper()
    code = re.sub(r'-(UC|C|UHD|4K|FHD|HD)$', '', code)
    m = re.match(r'^([A-Z]+-?\d+)', code)
    return m.group(1) if m else code


def _ltx_attempted_load():
    try:
        with open(LTX_ATTEMPTED, encoding='utf-8') as f:
            return set(json.load(f))
    except Exception:
        return set()


def _ltx_attempted_save(s):
    try:
        with open(LTX_ATTEMPTED, 'w', encoding='utf-8') as f:
            json.dump(sorted(s), f)
    except Exception:
        pass


def _ltx_fetch(url, timeout=20):
    wait = LTX_INTERVAL - (time.time() - _ltx_state['last'])
    if wait > 0:
        time.sleep(wait)
    _ltx_state['last'] = time.time()
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def make_from_ltx(hd, dst, attempted):
    """LTX cover 优先：整图 fanart.jpg，裁右侧竖版 poster.jpg。失败返回 False 走截帧兜底。"""
    if not LTX_BASE or _ltx_state['stopped']:
        return False
    code = _ltx_code(hd.name)
    if code in attempted:
        return False
    attempted.add(code)
    _ltx_attempted_save(attempted)
    try:
        html = _ltx_fetch('%s/movie/%s' % (LTX_BASE, code)).decode('utf-8', 'ignore')
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            _ltx_state['stopped'] = True
            log('LTX %d 立停，不再请求' % e.code)
        return False
    except Exception:
        return False
    # 校验详情页番号与请求一致，取 cover 字段
    if code not in html.upper():
        return False
    m = re.search(r'"cover"\s*:\s*"(https?://[^"]+)"', html)
    if not m:
        return False
    cover_url = m.group(1).replace('\\/', '/')
    try:
        img = _ltx_fetch(cover_url)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            _ltx_state['stopped'] = True
            log('LTX 图片 %d 立停' % e.code)
        return False
    except Exception:
        return False
    if len(img) < 5000:
        return False
    tmp = hd / '.ltx_cover.tmp.jpg'
    try:
        tmp.write_bytes(img)
        # 整图做 fanart（横版全封面）
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(tmp),
             '-q:v', '2', str(hd / 'fanart.jpg')])
        # 裁右侧竖版做 poster（封面右半是正面）
        r = run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(tmp),
                 '-vf', 'crop=ih*2/3:ih:iw-ih*2/3:0,scale=600:900',
                 '-frames:v', '1', '-q:v', '2', str(dst)])
        ok = r.returncode == 0 and dst.exists() and dst.stat().st_size > 3000
        if ok:
            log('LTX海报 %s' % code)
        return ok
    except Exception:
        return False
    finally:
        try:
            tmp.unlink()
        except Exception:
            pass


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
    ap.add_argument('--ltx-replace', action='store_true', help='已有海报也用 LTX cover 替换')
    a = ap.parse_args()
    total = miss = fixed = failed = 0
    attempted = _ltx_attempted_load()
    for hd in iter_code_dirs():
        total += 1
        dst = hd / 'poster.jpg'
        try:
            if dst.exists() and dst.stat().st_size > 3000 and not a.ltx_replace:
                continue
        except OSError:
            pass
        miss += 1
        if a.limit and (fixed + failed) >= a.limit:
            # 达限即停, 不再 stat 全库目录(CD2 慢); 下轮续补
            log('已达本轮上限 %d, 提前结束扫描(已扫 %d)' % (a.limit, total))
            break
        ok = make_from_ltx(hd, dst, attempted)
        img = None if ok else (pick_img(hd) if hd.exists() else None)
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
                if a.ltx_replace or (not fd.exists()) or fd.stat().st_size != dst.stat().st_size:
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
