#!/usr/bin/env python3
"""从 sources.json 里的信源拉取最近几天的候选内容，去掉已推荐过的，写成一个候选清单。

用法：
  python3 tools/fetch_candidates.py [--sources sources.json] [--items data/items.json] [--out .cache/candidates.json]

候选只是「最近发生了什么」的池子。挑哪几条、怎么写，由 AI 读原文后决定。
只用标准库；网络请求优先走系统 curl（有些网络环境下 Python 的证书校验会失败）。
"""
import argparse, json, os, re, shutil, subprocess, sys, html
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UA = 'Mozilla/5.0 (compatible; kaichuang-reader/1.0; +https://github.com/PileCarrot/kaichuang-template)'


def get(url, timeout=25):
    if shutil.which('curl'):
        r = subprocess.run(['curl', '-sS', '-L', '--compressed', '--max-time', str(timeout), '-A', UA, url],
                           capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode('utf-8', 'replace').strip()[:200])
        return r.stdout
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as f:
        data = f.read()
    if data[:2] == b'\x1f\x8b':
        import gzip
        data = gzip.decompress(data)
    return data


def tidy(u):
    """去掉链接里的追踪参数。"""
    u = u.strip().replace('http://', 'https://', 1)
    base, _, q = u.partition('?')
    keep = [p for p in q.split('&') if p and not re.match(r'(utm_|at_|ref=|source=)', p)]
    return base + ('?' + '&'.join(keep) if keep else '')


def clean(s, n=420):
    s = html.unescape(re.sub(r'<[^>]+>', ' ', s or ''))
    s = re.sub(r'\s+', ' ', s).strip()
    return s if len(s) <= n else s[:n].rsplit(' ', 1)[0] + '…'


def when(s):
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace('Z', '+00:00'))
        except Exception:
            m = re.match(r'(\d{4})-(\d{2})-(\d{2})', s)
            if not m:
                return None
            d = datetime(int(m[1]), int(m[2]), int(m[3]))
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def local(tag):
    return tag.rsplit('}', 1)[-1]


def kid(el, *names):
    for c in el:
        if local(c.tag) in names:
            return c
    return None


def text(el, *names):
    c = kid(el, *names)
    return (c.text or '').strip() if c is not None and c.text else ''


def parse_feed(raw):
    root = ET.fromstring(raw)
    out = []
    for el in root.iter():
        name = local(el.tag)
        if name not in ('item', 'entry'):
            continue
        title = text(el, 'title')
        link = ''
        if name == 'entry':
            for c in el:
                if local(c.tag) == 'link' and c.get('rel', 'alternate') == 'alternate' and c.get('href'):
                    link = c.get('href'); break
        else:
            link = text(el, 'link')
            if not link:
                g = kid(el, 'guid')
                if g is not None and (g.text or '').startswith('http'):
                    link = g.text.strip()
        date = text(el, 'pubDate', 'published', 'updated', 'date')
        desc = text(el, 'description', 'summary', 'content', 'encoded')
        audio = ''
        enc = kid(el, 'enclosure')
        if enc is not None and 'audio' in (enc.get('type') or ''):
            audio = enc.get('url', '')
        out.append({'title': clean(title, 200), 'url': link.strip(), 'date': date, 'sum': desc, 'audio': audio})
    return out


def parse_hf(raw):
    out = []
    for p in json.loads(raw):
        paper = p.get('paper') or {}
        pid = paper.get('id')
        if not pid:
            continue
        out.append({'title': clean(paper.get('title') or p.get('title'), 200),
                    'url': f'https://huggingface.co/papers/{pid}',
                    'arxiv': f'https://arxiv.org/abs/{pid}',
                    'date': p.get('publishedAt') or paper.get('publishedAt'),
                    'sum': paper.get('summary') or '',
                    'votes': paper.get('upvotes', 0)})
    out.sort(key=lambda x: -x.get('votes', 0))
    return out


def norm(u):
    u = (u or '').strip().split('#')[0]
    u = re.sub(r'^http://', 'https://', u)
    u = re.sub(r'[?&](utm_[a-z]+|ref|source)=[^&]*', '', u)
    return u.rstrip('/').lower()


def fetch(src, now, seen):
    try:
        raw = get(src['url'])
        rows = parse_hf(raw) if src.get('type') == 'hf' else parse_feed(raw)
    except Exception as e:
        return src['name'], [], str(e)[:160]
    cutoff = now - timedelta(days=src.get('days', 7))
    keep = []
    for r in rows:
        if not r['url'].startswith('http'):
            continue
        if norm(r['url']) in seen or norm(r.get('arxiv')) in seen:
            continue
        d = when(r['date'])
        if d and d < cutoff:
            continue
        if 'Announce Type: replace' in (r['sum'] or ''):
            continue  # arXiv 旧论文的修订版，不算新
        r['sum'] = clean(r['sum'])
        item = {'src': src['name'], 'k': src.get('k', 'read'), 't': src.get('t', []),
                'title': r['title'], 'url': tidy(r['url']),
                'date': d.astimezone().strftime('%Y-%m-%d %H:%M') if d else '', 'sum': r['sum']}
        for extra in ('arxiv', 'votes', 'audio'):
            if r.get(extra):
                item[extra] = r[extra]
        keep.append(item)
        if len(keep) >= src.get('max', 10):
            break
    return src['name'], keep, None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sources', default=os.path.join(ROOT, 'sources.json'))
    ap.add_argument('--items', default=os.path.join(ROOT, 'data', 'items.json'))
    ap.add_argument('--out', default=os.path.join(ROOT, '.cache', 'candidates.json'))
    a = ap.parse_args()

    sources = json.load(open(a.sources, encoding='utf-8'))['sources']
    seen = set()
    if os.path.exists(a.items):
        for it in json.load(open(a.items, encoding='utf-8')):
            seen.add(norm(it.get('u')))
    now = datetime.now(timezone.utc)

    with ThreadPoolExecutor(8) as ex:
        results = list(ex.map(lambda s: fetch(s, now, seen), sources))

    items, report = [], []
    for name, rows, err in results:
        items += rows
        report.append(f'{name}: ' + (f'失败（{err}）' if err else f'{len(rows)} 条'))

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump({'generated': datetime.now().strftime('%Y-%m-%d %H:%M'), 'count': len(items),
                   'items': items}, f, ensure_ascii=False, indent=1)
    print('\n'.join(report))
    print(f'共 {len(items)} 条候选 → {a.out}')


if __name__ == '__main__':
    main()
