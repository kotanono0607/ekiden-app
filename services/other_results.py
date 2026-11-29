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


def ranking(season, event, team=''):
    """その年度・その種目の、1人1行（いちばん良い記録）。速い順。"""
    roster = _ROSTER.get()
    best = {}
    n_runs = defaultdict(int)
    for d in _RES.get().values():
        if str(d.get('season')) != season or d.get('event') != event:
            continue
        if team and d.get('team') != team:
            continue
        s = _f(d.get('mark_sec'))
        if s is None or s <= 0:
            continue
        no = d.get('no')
        n_runs[no] += 1
        if no not in best or s < best[no][0]:
            best[no] = (s, d)
    out = []
    for no, (s, d) in best.items():
        p = roster.get(no) or {}
        out.append({'no': no, 'name': p.get('name') or no, 'team': d.get('team') or p.get('team', ''),
                    'affil': d.get('affil_res') or p.get('affil', ''), 'mark': d.get('mark'), 'sec': s,
                    'date': d.get('date', ''), 'meet': d.get('meet', ''), 'runs': n_runs[no]})
    out.sort(key=lambda x: x['sec'])
    for i, r in enumerate(out, 1):
        r['pos'] = i
    return out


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
