#!/usr/bin/env python3
"""每天生成一份开窗内容：候选池 → 模型挑选 → 读原文写卡片 → 写早报 →（可选）配音 → 组装网站。

环境变量：
  LLM_API_KEY    必填。任何 OpenAI 兼容接口的 key（默认 DeepSeek）。
  LLM_BASE_URL   可选，默认 https://api.deepseek.com
  LLM_MODEL      可选，默认 deepseek-chat
  VOLC_API_KEY   可选。豆包语音（火山引擎）的 key，填了才生成配音。
  VOLC_VOICE     可选，音色 ID。
  SITE_URL       网站地址，GitHub Actions 里自动传入。
  FORCE=1        今天已经生成过也重新生成。

本地试跑：LLM_API_KEY=... python3 tools/generate.py
"""
import base64, hashlib, html, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.parse, uuid, wave
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')
SITE = os.path.join(ROOT, '_site')
TODAY = datetime.now().strftime('%Y%m%d')
WEEKDAY_FIELDS = ['生物', '经济', '历史', '物理与天文', '心理学', '哲学与文学', '医学与地球气候']
UA = 'Mozilla/5.0 (compatible; kaichuang-reader/1.0)'


def log(*a):
    print(*a, flush=True)


def rj(path, default=None):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def wj(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def curl(args, data=None, headers=None, timeout=120):
    """用 curl 发请求；密钥写进临时头文件，不出现在进程列表里。返回 (http 状态码, 正文 bytes)。"""
    with tempfile.TemporaryDirectory() as d:
        cmd = ['curl', '-sS', '-L', '--compressed', '--max-time', str(timeout), '-A', UA, '-w', '\n__HTTP__%{http_code}']
        if headers:
            hp = os.path.join(d, 'h')
            with open(hp, 'w') as f:
                f.write(''.join(f'{k}: {v}\n' for k, v in headers.items()))
            os.chmod(hp, 0o600)
            cmd += ['-H', '@' + hp]
        if data is not None:
            cmd += ['--data-binary', '@-']
        r = subprocess.run(cmd + args, input=data, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError('网络请求失败：' + r.stderr.decode('utf-8', 'replace')[:200])
        body, _, code = r.stdout.rpartition(b'\n__HTTP__')
        return int(code or 0), body


# ---------- 模型 ----------
def llm(messages, want_json=True, temperature=0.4):
    key = os.environ.get('LLM_API_KEY')
    if not key:
        sys.exit('缺少 LLM_API_KEY：在仓库 Settings → Secrets and variables → Actions 里添加。')
    base = os.environ.get('LLM_BASE_URL', 'https://api.deepseek.com').rstrip('/')
    body = {'model': os.environ.get('LLM_MODEL', 'deepseek-chat'), 'messages': messages, 'temperature': temperature}
    if want_json:
        body['response_format'] = {'type': 'json_object'}
    for attempt in range(3):
        code, out = curl([base + '/chat/completions'], json.dumps(body, ensure_ascii=False).encode(),
                         {'Content-Type': 'application/json', 'Authorization': 'Bearer ' + key}, timeout=300)
        if code == 200:
            text = json.loads(out)['choices'][0]['message']['content']
            if not want_json:
                return text
            m = re.search(r'\{.*\}', text, re.S)
            try:
                return json.loads(m.group(0) if m else text)
            except Exception:
                log('模型返回的不是合法 JSON，重试')
        elif code in (400, 401, 402, 403, 404):
            sys.exit(f'模型接口返回 HTTP {code}：{out[:300].decode("utf-8", "replace")}')
        else:
            log(f'模型接口 HTTP {code}，{5 * (attempt + 1)} 秒后重试')
        time.sleep(5 * (attempt + 1))
    raise RuntimeError('模型接口连续失败')


# ---------- 读原文 ----------
def page_text(url, n=9000):
    if 'huggingface.co/papers/' in url:
        url = 'https://arxiv.org/abs/' + url.rsplit('/', 1)[-1]
    try:
        code, raw = curl([url], timeout=40)
    except Exception as e:
        return ''
    if code != 200:
        return ''
    s = raw.decode('utf-8', 'replace')
    s = re.sub(r'(?is)<(script|style|nav|footer|header|svg|noscript)[^>]*>.*?</\1>', ' ', s)
    s = re.sub(r'(?s)<[^>]+>', ' ', s)
    s = re.sub(r'\s+', ' ', html.unescape(s)).strip()
    return s[:n]


# ---------- 步骤 ----------
def pick(cands, prefs, n):
    wd = WEEKDAY_FIELDS[datetime.now().weekday()]
    lines = [f'[{i}] ({c["src"]} | {c["k"]} | {c["date"][:10]}) {c["title"]} — {c["sum"][:220]}' for i, c in enumerate(cands)]
    sys_p = ('你是一个严谨的信息编辑，为一位读者每天挑选高质量内容。读者讨厌情绪化、吵架、标题党和商业推广，'
             '想要新、有深度、有信息量的东西，也想避免信息茧房。')
    user_p = f"""读者介绍：{prefs.get('about', '')}
关注方向和权重（0-100）：{json.dumps(prefs.get('tags', {}), ensure_ascii=False)}
内容类型偏好（news 时事 / paper 论文 / pod 播客单集 / read 长读 / book 书摘）：{json.dumps(prefs.get('kinds', {}), ensure_ascii=False)}
基础通识占比：{prefs.get('base', 25)}%
今天的「窗外」领域：{wd}

从下面的候选里挑 {n} 条，配额：
- 2 条时事，优先最近 48 小时的重要事件。
- 1–2 条论文，要有实质贡献（新方法、新数据、新发现），不要只看热度。
- 1–2 条今天窗外领域（{wd}）的内容。
- 其余按关注方向的权重分配，尽量有 1 期播客单集。书摘最多 1 条。
跳过：客户案例、促销、抽奖、招聘、征集活动、纯观点争吵、只有渲染图的概念设计、和已选内容讲同一件事的。

候选：
{chr(10).join(lines)}

只输出 JSON：{{"picks": [{{"i": 编号, "why": "一句话理由"}}]}}"""
    r = llm([{'role': 'system', 'content': sys_p}, {'role': 'user', 'content': user_p}])
    out, seen = [], set()
    for p in r.get('picks', []):
        i = p.get('i')
        if isinstance(i, int) and 0 <= i < len(cands) and i not in seen:
            seen.add(i); out.append(cands[i])
    return out


def write_card(c, prefs, h):
    text = page_text(c['url'])
    if len(text) < 400:
        text = (text + ' ' + c.get('sum', '')).strip()
    if len(text) < 200:
        log('  原文太短，跳过：', c['title']); return None
    tags = list(prefs.get('tags', {}).keys()) + ['人机交互'] + [x for f in WEEKDAY_FIELDS for x in re.split('与', f)]
    p = f"""根据下面这篇内容的原文，写一张中文信息卡片。只能使用原文里的事实，不要编造数字、引语或结论；原文没说的就不写。

来源：{c['src']}；类型提示：{c['k']}；日期：{c['date']}；链接：{c['url']}
标题：{c['title']}
原文（可能截断）：
{text}

输出 JSON，字段：
- k：news/paper/pod/read/book 之一。播客必须是单集。
- ti：中文标题，通顺、具体，不标题党。
- ot：原标题（原文是中文就留空）。
- src：作者或来源，简短。论文写第一作者等和机构或会议。
- y：日期，如 2026-12-18。
- t：标签数组 1–3 个，第一个是主标签，优先从这些里选：{'、'.join(dict.fromkeys(tags))}。
- s：中文简介 3–5 句。写清楚做了什么、怎么做的、关键数字或发现、局限或争议。时事只写事实并注明“据报道”。不要写“本文探讨了”这种空话。
- w：一句“为什么值得看”，平实，不煽情。
- skip：如果原文内容不足以写出具体的简介，设为 true。"""
    r = llm([{'role': 'user', 'content': p}], temperature=0.3)
    if r.get('skip') or not r.get('ti') or not r.get('s'):
        log('  信息不足，跳过：', c['title']); return None
    url = c['url']
    return {'id': 'c' + hashlib.sha1(url.encode()).hexdigest()[:10], 'k': r.get('k') if r.get('k') in ('news', 'paper', 'pod', 'read', 'book') else c['k'],
            't': [t for t in r.get('t', []) if isinstance(t, str)][:3] or c['t'], 'ti': r['ti'], 'ot': r.get('ot', ''),
            'src': r.get('src') or c['src'], 'y': r.get('y') or c['date'][:10], 'h': h, 's': r['s'], 'w': r.get('w', ''),
            'u': url, 'd': int(TODAY), **({'show': c['src']} if c['k'] == 'pod' else {})}


def write_brief(items):
    wd = WEEKDAY_FIELDS[datetime.now().weekday()]
    facts = '\n\n'.join(f'[{x["id"]}] {x["ti"]}（{x["src"]}，{x["y"]}，标签：{"、".join(x["t"])}）\n{x["s"]}\n为什么值得看：{x["w"]}' for x in items)
    p = f"""用下面今天的 {len(items)} 条内容，写一篇中文早报，全文约 1800–2400 字，5–8 分钟能听完。它会被语音朗读，所以：句子短，口语化但不随意；不用列表、表格、链接、emoji；英文名词第一次出现给中文说法。
结构：一句开场点出今天最值得记住的事；「今天值得知道的事」讲 2–3 条时事；「你关注的方向」展开 2–3 条；「窗外一角」讲今天窗外领域（{wd}）的一个知识点；一句收尾，可以留一个问题。
只能使用下面给出的事实，不要另外编造。

{facts}

输出 JSON：{{"title": "20 字以内的标题", "paras": [{{"h": "小标题或空字符串", "text": "一段正文，不超过 500 字"}}], "items": ["提到的条目 id"]}}，paras 共 6–12 段。"""
    r = llm([{'role': 'user', 'content': p}], temperature=0.5)
    paras = [{'h': str(x.get('h', ''))[:30], 'text': str(x.get('text', ''))} for x in r.get('paras', []) if x.get('text')]
    ids = {x['id'] for x in items}
    chars = sum(len(x['text']) for x in paras)
    return {'id': TODAY, 'title': str(r.get('title', '今日早报'))[:40], 'mins': max(1, round(chars / 280)), 'paras': paras,
            'items': [i for i in r.get('items', []) if i in ids] or [x['id'] for x in items],
            'sources': [{'t': x['src'], 'u': x['u']} for x in items]}


# ---------- 配音（可选） ----------
RATE, GAP = 24000, 0.6


def tts(text):
    key, voice = os.environ['VOLC_API_KEY'], os.environ.get('VOLC_VOICE') or 'multi_male_m191_v3_uranus_bigtts'
    body = {'text': text, 'model_id': 'doubao-seed-tts-3.0', 'output_format': {'format': 'pcm', 'sample_rate': RATE},
            'voice_settings': {'speed': float(os.environ.get('VOLC_SPEED') or 1.0)}}
    url = 'https://voice.cn-beijing.volces.com/api/v3/text-to-speech/' + urllib.parse.quote(voice, safe='') + '/streaming'
    for attempt in range(3):
        code, out = curl(['-N', url], json.dumps(body, ensure_ascii=False).encode(),
                         {'Content-Type': 'application/json', 'X-Api-Key': key, 'X-Request-Id': str(uuid.uuid4())}, timeout=180)
        if code == 200:
            pcm, done = bytearray(), False
            for line in out.decode('utf-8', 'replace').splitlines():
                if not line.strip():
                    continue
                ev = json.loads(line)
                if ev.get('event') == 'audio' and ev.get('audio'):
                    pcm += base64.b64decode(ev['audio'])
                elif ev.get('event') == 'final':
                    done = True
                elif ev.get('event') == 'error' or 'error' in ev:
                    raise RuntimeError('配音接口出错：' + json.dumps(ev, ensure_ascii=False)[:300])
            if pcm and done:
                return bytes(pcm)
        elif code in (400, 401, 403, 404):
            raise RuntimeError(f'配音接口 HTTP {code}：{out[:300].decode("utf-8", "replace")}')
        time.sleep(5)
    raise RuntimeError('配音接口连续失败')


def make_audio(brief):
    if not os.environ.get('VOLC_API_KEY'):
        log('没有 VOLC_API_KEY，跳过配音（页面会用手机自带声音朗读）')
        return
    if not shutil.which('ffmpeg'):
        log('没有 ffmpeg，跳过配音'); return
    gap = b'\0' * int(RATE * GAP) * 2
    pcm, marks = bytearray(), []
    try:
        for p in brief['paras']:
            marks.append(round(len(pcm) / 2 / RATE, 2))
            seg = (p['h'] + '。' if p['h'] else '') + p['text']
            pcm += tts(seg) + gap
    except Exception as e:
        log('配音失败，跳过：', e); return
    os.makedirs(os.path.join(SITE, 'audio'), exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        wav = os.path.join(d, 'a.wav')
        with wave.open(wav, 'wb') as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(RATE); w.writeframes(bytes(pcm))
        out = os.path.join(SITE, 'audio', brief['id'] + '.m4a')
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', wav, '-c:a', 'aac', '-b:a', '48k', out], check=True)
    site = os.environ.get('SITE_URL', '').rstrip('/')
    if site.startswith('https://'):
        brief.update({'audio': f'{site}/audio/{brief["id"]}.m4a?v={int(time.time())}', 'marks': marks,
                      'dur': round(len(pcm) / 2 / RATE, 1), 'voice': os.environ.get('VOLC_VOICE_NAME', '')})
        log(f'配音完成，{brief["dur"]:.0f} 秒')


# ---------- 组装网站 ----------
def build_site():
    os.makedirs(SITE, exist_ok=True)
    for f in ('feed.json', 'FEED.md'):
        shutil.copy(os.path.join(ROOT, f), SITE)
    shutil.copy(os.path.join(ROOT, 'site', 'index.html'), SITE)
    if os.path.exists(os.path.join(SITE, 'data')):
        shutil.rmtree(os.path.join(SITE, 'data'))
    shutil.copytree(DATA, os.path.join(SITE, 'data'))
    open(os.path.join(SITE, '.nojekyll'), 'w').close()


def main():
    prefs = rj(os.path.join(ROOT, 'prefs.json'), {})
    items = rj(os.path.join(DATA, 'items.json'), [])
    brief_path = os.path.join(DATA, 'briefs', TODAY + '.json')
    brief = rj(brief_path)
    if brief and not os.environ.get('FORCE'):
        log('今天已经生成过了，只重新组装网站。')
    else:
        n = int(prefs.get('count', 10))
        subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'fetch_candidates.py')], check=True)
        cands = rj(os.path.join(ROOT, '.cache', 'candidates.json'))['items']
        log(f'候选 {len(cands)} 条，开始挑选')
        picks = pick(cands, prefs, n + 3)  # 多挑几条，读原文时可能有不合格的
        new = []
        for i, c in enumerate(picks):
            if len(new) >= n:
                break
            log(f'写第 {len(new) + 1} 条：{c["title"][:60]}')
            card = write_card(c, prefs, [1, 2, 3][len(new) % 3])
            if card and card['id'] not in {x['id'] for x in items}:
                new.append(card)
        if not new:
            sys.exit('今天没有生成任何内容')
        items += new
        wj(os.path.join(DATA, 'items.json'), items)
        log(f'新增 {len(new)} 条，写早报')
        brief = write_brief(new)
    build_site()
    if not os.path.exists(os.path.join(SITE, 'audio', TODAY + '.m4a')):
        brief.pop('audio', None); brief.pop('marks', None)
        make_audio(brief)
    wj(brief_path, brief)
    wj(os.path.join(DATA, 'brief.json'), brief)
    build_site()
    log('完成')


if __name__ == '__main__':
    main()
