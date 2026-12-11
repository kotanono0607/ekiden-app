"""県縦断11チームの今年の記録（2026-11-29）。

材料＝Firestore の kj_roster（第70回の登録）と other_results（陸連の結果を名簿に当てた「確定」の行）。
入れるのは tools/import_other_results.py。ここは読むだけ。
"""
from collections import Counter, defaultdict

from services import store

_ROSTER = store.Snapshot('kj_roster', store.collection_builder('kj_roster'))
_RES = store.Snapshot('other_results', store.collection_builder('other_results'))

TEAM_ORDER = ['南陽・東置賜', '山形', '上山', '天童・東村山', '寒河江・西村山', '北村山', '新庄・最上',
              '酒田・飽海', '鶴岡・田川', '米沢', '長井・西置賜']
MAIN_EVENTS = ['5000m', '10000m', '1500m', '3000m', 'ハーフ', '3000mSC', '800m']


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def seasons():
    return sorted({str(d.get('season')) for d in _RES.get().values() if d.get('season')}, reverse=True)


def events(season):
    c = Counter(d.get('event') for d in _RES.get().values() if str(d.get('season')) == season and d.get('event'))
    main = [e for e in MAIN_EVENTS if c.get(e)]
    rest = [e for e, n in c.most_common() if e not in main and n >= 3]
    return main + rest


def teams():
    have = {d.get('team') for d in _ROSTER.get().values()}
    return [t for t in TEAM_ORDER if t in have] + sorted(t for t in have if t and t not in TEAM_ORDER)


GRADES = ['一般', '高校', '中学']


def ranking(season, event, team='', grade=''):
    """その年度・その種目の、1人1行（いちばん良い記録）。速い順。grade＝名簿の区分（一般・高校・中学）で絞る"""
    roster = _ROSTER.get()
    best = {}
    n_runs = defaultdict(set)  # 同じ走りが2つの結果表に載って2行ある（日付が1日ずれる時も）＝タイムで1本に数える
    for d in _RES.get().values():
        if str(d.get('season')) != season or d.get('event') != event:
            continue
        if team and d.get('team') != team:
            continue
        if grade and (roster.get(d.get('no')) or {}).get('grade') != grade:
            continue
        s = _f(d.get('mark_sec'))
        if s is None or s <= 0:
            continue
        no = d.get('no')
        n_runs[no].add(s)
        if no not in best or s < best[no][0]:
            best[no] = (s, d)
    out = []
    for no, (s, d) in best.items():
        p = roster.get(no) or {}
        out.append({'no': no, 'name': p.get('name') or no, 'team': d.get('team') or p.get('team', ''),
                    'affil': d.get('affil_res') or p.get('affil', ''), 'mark': d.get('mark'), 'sec': s,
                    'grade': p.get('grade', ''),
                    'date': d.get('date', ''), 'meet': d.get('meet', ''), 'runs': len(n_runs[no])})
    out.sort(key=lambda x: x['sec'])
    for i, r in enumerate(out, 1):
        r['pos'] = i
    return out


def _fmt(sec):
    m, s = divmod(round(sec, 1), 60)  # 先に丸める（14:60.0 にしない）
    if m >= 60:
        return f"{int(m // 60)}:{int(m % 60):02d}:{s:04.1f}"
    return f"{int(m)}:{s:04.1f}"


def team_compare(rows):
    """チームの力の比べ＝その種目の上位5人・10人の平均（人が足りないチームは出せる所まで）。上位5人の平均の速い順（12-03 D19）"""
    by = defaultdict(list)
    for r in rows:
        by[r['team']].append(r['sec'])
    out = []
    for t, secs in by.items():
        secs.sort()
        out.append({'team': t, 'n': len(secs), 'best': _fmt(secs[0]),
                    'top5': _fmt(sum(secs[:5]) / 5) if len(secs) >= 5 else '',
                    'top10': _fmt(sum(secs[:10]) / 10) if len(secs) >= 10 else '',
                    'top5_s': round(sum(secs[:5]) / 5, 1) if len(secs) >= 5 else None,
                    'top10_s': round(sum(secs[:10]) / 10, 1) if len(secs) >= 10 else None,
                    '_k': (len(secs) < 5, sum(secs[:5]) / min(5, len(secs)))})
    out.sort(key=lambda x: x['_k'])
    return out


def team_top3(rows):
    """チームごとの速い3人（kota 12-12『そんなに複雑にしなくていい。しかし、区分はいる』）。3人の合計の速い順・3人に足りないチームは後ろ"""
    by = defaultdict(list)
    for r in rows:
        by[r['team']].append(r)
    out = []
    for t, rs in by.items():
        rs = sorted(rs, key=lambda r: r['sec'])[:3]
        out.append({'team': t, 'top': [{'name': r['name'], 'mark': r['mark']} for r in rs],
                    '_k': (len(rs) < 3, sum(r['sec'] for r in rs) / len(rs))})
    out.sort(key=lambda x: x['_k'])
    return out


def grade_events(season, grade):
    """その区分で記録の在る種目（並びは events と同じ）"""
    roster = _ROSTER.get()
    have = {d.get('event') for d in _RES.get().values()
            if str(d.get('season')) == season and (roster.get(d.get('no')) or {}).get('grade') == grade}
    return [e for e in events(season) if e in have]


DEFAULT_EVENT = {'一般': '5000m', '高校': '5000m', '中学': '3000m'}


def team_summary(season):
    """チームごと：記録の在る人数・本数"""
    ppl, runs = defaultdict(set), Counter()
    for d in _RES.get().values():
        if str(d.get('season')) == season:
            ppl[d.get('team')].add(d.get('no'))
            runs[d.get('team')] += 1
    return {t: {'people': len(ppl[t]), 'runs': runs[t]} for t in ppl}


def last_date():
    return max((d.get('date', '') for d in _RES.get().values()), default='')
