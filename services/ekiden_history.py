"""駅伝の歴史（2026-11-29）：大会 → 回 → チームのタイム・順位・だれが何区を何分で。

材料
- 区間の人＝records のうち section が数字の物（前のシート src=sheet と、県縦断の公式 CSV src=ekiden_csv の
  南陽東置賜で走った人＝note の team_then）。meet「第64回男鹿駅伝競走大会」から 回 と 大会 を読む。
- チームのタイム・順位＝team_records（回ごと）。県縦断は ekiden_sections（全チームの公式の区間記録）から
  区の順位・日ごとの順位・総合の順位を計算する。
"""
import re
import unicodedata

# 名前の突き合わせ用：旧字と新字・半角カナ・空白と中黒を揃える（公式の表の「下条乃将」と名簿の「下條 乃將」を同じ人に・12-03 穴A3）
_VARIANT = str.maketrans({'條': '条', '將': '将', '髙': '高', '﨑': '崎', '邊': '辺', '邉': '辺', '澤': '沢', '齋': '斎', '齊': '斉',
                          '濱': '浜', '廣': '広', '櫻': '桜', '嶋': '島', '德': '徳', '惠': '恵', '藏': '蔵', '實': '実', '淺': '浅'})


# 県縦断の回ごとの注（公式のコース表に在る事実だけ・12-03 穴A5・A7）
KJ_NOTES = {69: '第8区が無く28区の回。1日目と3日間の合計はほかの回と比べられない'}


def kj_note(kai, n_legs):
    if kai in KJ_NOTES:
        return KJ_NOTES[kai]
    if kai < 60 and n_legs == 28:
        return '28区の時代の回（第60回から29区）'
    return ''


def name_key(s):
    s = unicodedata.normalize('NFKC', str(s or '')).translate(_VARIANT)
    return re.sub(r'[\s・･.]', '', s)
from collections import defaultdict

from services import store

OWN_TEAMS_KJ = ('南陽東置賜', '南陽・東置賜')
KENJUDAN = '山形県縦断駅伝競走大会'
_DAY = {'１': 1, '２': 2, '３': 3, '1': 1, '2': 2, '3': 3}


def _team_then(d):
    m = re.search(r'team_then=(\S+)', str(d.get('note') or ''))
    return m.group(1) if m else ''


def _build_legs():
    """区間の人の写し。県縦断の公式 CSV は南陽東置賜で走った人だけ（全チーム分は読まない＝写しに入れない）。"""
    out = {}
    for rid, d in store.backend().where_eq('records', 'src', 'ekiden_csv'):
        if _team_then(d) in OWN_TEAMS_KJ:
            out[rid] = store._clean(d)
    for rid, d in store.backend().where_eq('records', 'src', 'sheet'):
        if str(d.get('section') or '').strip().isdigit():
            out[rid] = store._clean(d)
    # インスタ・写真・アプリ・Facebook で足した記録は、チーム記録の番号が付いた物だけ（ほかのチームで走った人の記録も在る）
    # ★facebook＝12-04 東日本実業団2026 NDソフトウェア（TR089）の区の記録
    # ★web＝12-11 NDソフトウェアの抜けた東日本・ニューイヤー（公開の結果から・名簿に居ない人は名前だけ）
    for src in ('instagram', 'photo', 'app', 'facebook', 'web'):
        for rid, d in store.backend().where_eq('records', 'src', src):
            if d.get('team_record_id') and str(d.get('section') or '').strip().isdigit():
                out[rid] = store._clean(d)
    return out


_LEGS = store.Snapshot('ekiden_legs', _build_legs, version='4')  # 2＝チーム記録の番号が付いた記録（インスタ・写真も）を読む
# 県縦断の公式の区間記録（全チーム・日・通算・走った人も持つ。ekiden_data の写しは欄を絞っているので別に持つ）
_KJ = store.Snapshot('kj_sections_full', store.collection_builder('ekiden_sections'))


def _parse_meet(meet):
    """'第64回男鹿駅伝競走大会' → (64, '男鹿駅伝競走大会', None)／'… ２日目' → 日"""
    s = str(meet or '').strip()
    m = re.match(r'^第\s*(\d+)\s*回\s*(.+?)\s*(?:([１２３123])日目)?$', s)
    if not m:
        return None
    return int(m.group(1)), m.group(2).replace(' ', ''), _DAY.get(m.group(3) or '')


def _is_kj(name):
    return '県縦断' in str(name or '')


def _same_race(base, race_name):
    a, b = base.replace(' ', ''), str(race_name or '').replace(' ', '')
    if _is_kj(a) or _is_kj(b):
        return _is_kj(a) and _is_kj(b)
    return a == b or a in b or b in a


def _short(t):
    from services.sheet_api import _short_time
    return _short_time(t)


def _rank(v):
    s = str(v or '').strip()
    s = s[:-2] if s.endswith('.0') else s
    return s


def _sec(t):
    from services.sheet_api import time_to_sec
    v = time_to_sec(t)
    return v if v != '' else None


def _same_leg(a, b):
    """同じ走りの重複か（同じタイムで、選手IDか空白を除いた名前が同じ＝名簿の二重登録も同じと見る）"""
    if a['time'] != b['time']:
        return False
    nm = lambda x: name_key(x['player_name'])
    return (a['player_id'] and a['player_id'] == b['player_id']) or nm(a) == nm(b)


def get_ekiden_history(race):
    """[{kai, year, date, total_time, rank, total_teams, days:[{day,time,rank}], legs:[{leg,day,player_id,player_name,time,rank}]}]（新しい回が先）"""
    from services import sheet_api
    race_name = race.get('race_name', '')
    kj = _is_kj(race_name)
    players = sheet_api._players_snap.get()
    names = {i: sheet_api._player_out(i, d)['name'] for i, d in players.items()}

    eds = defaultdict(lambda: {'legs': {}, 'extra': defaultdict(list), 'days': {}, 'date': '', 'year': '', 'total_time': '', 'rank': '',
                               'total_teams': '', 'memo': ''})

    # 区間の人
    for rid, d in _LEGS.get().items():
        if d.get('dup_of') or sheet_api._is_true(d.get('is_deleted')):
            continue
        p = _parse_meet(d.get('meet'))
        if not p or not _same_race(p[1], race_name):
            continue
        kai, _, day = p
        sec = int(str(d.get('section')).strip())
        e = eds[kai]
        pid = str(d.get('pid') or '')
        tr = '' if kj else str(d.get('team_record_id') or '')
        leg = {'leg': sec, 'day': day, 'player_id': pid if pid in players else '',
               'player_name': names.get(pid) or d.get('player_name') or '（名前不明）',
               'time': sheet_api.no_mark(d) or _short(d.get('mark')), 'rank': _rank(d.get('rank')), 'tr': tr}
        key = (tr, sec) if tr else sec  # チーム記録の番号が付いた記録＝そのチームの区（A・B が同じ区に居ても重ならない）
        old = e['legs'].get(key)
        if old is None or (old['player_name'] == '（名前不明）' and leg['player_name'] != '（名前不明）'
                           and old['time'] == leg['time']):
            e['legs'][key] = leg
        elif not _same_leg(old, leg):
            # 同じ回の同じ区に別の人＝2チーム出場か記録の誤り（元の記録にチームの区別が無い）
            if not any(_same_leg(x, leg) for x in e['extra'][sec]):
                e['extra'][sec].append(leg)
        if d.get('date') and not e['date']:
            e['date'] = d.get('date')
        if d.get('year') and not e['year']:
            e['year'] = str(d.get('year'))

    # チーム記録（回ごと）
    for t in sheet_api.get_all_team_records():
        rid = t.get('race_id')
        r = sheet_api.get_race_by_id(rid) or {}
        tname = r.get('race_name') or t.get('見出しなし') or ''
        if not _same_race(tname, race_name) and rid != race.get('race_id'):
            continue
        try:
            kai = int(str(t.get('edition') or '').strip())
        except ValueError:
            continue
        e = eds[kai]
        e['date'] = e['date'] or t.get('date') or ''
        if not kj:
            e['total_time'] = _short(t.get('total_time')) or e['total_time']
            e['rank'] = _rank(t.get('rank')) or e['rank']
            e['total_teams'] = _rank(t.get('total_teams')) or e['total_teams']
        e['team_record_id'] = t.get('team_record_id')
        e.setdefault('cats', set()).add(str(t.get('category') or '').strip())  # どのチームとして出たか（南陽市役所・NDソフトウェアなど）
        if kj:
            continue  # 県縦断のチーム記録は日ごと（1〜3日目）の行＝チームの数ではない（数えると総合が隠れる・12-03）
        # 名＝A・B などのチーム名。無ければ どのチームとして出たか（同じ回に南陽市役所と NDソフトウェアが出た東日本 2015・2017＝12-11 kota）
        e.setdefault('trs', []).append({'id': str(t.get('team_record_id') or ''), 'name': str(t.get('team_name') or '').strip() or str(t.get('category') or '').strip(), 'total_time': _short(t.get('total_time')),
                                        'rank': _rank(t.get('rank')), 'sec': _sec(t.get('total_time'))})

    if kj:
        _fill_kenjudan(eds, players, names)

    try:
        n_sec = int(str(race.get('section_count') or '').strip())
    except ValueError:
        n_sec = -1  # 区の数が分からない大会は区の和を出さない
    out = []
    for kai, e in eds.items():
        legs = sorted(e['legs'].values(), key=lambda x: x['leg'])
        n_extra = sum(len(v) for v in e['extra'].values())
        if n_extra:
            legs = sorted(legs + [x for v in e['extra'].values() for x in v], key=lambda x: (x['leg'], _sec(x['time']) or 1e9))
        # 2チーム以上の回＝区間の記録に付いたチーム記録の番号で分ける（合計タイムで推し量らない・12-03）
        split = None
        trs = e.get('trs') or []
        lab = lambda t: (t['name'] + 'チーム' if len(t['name']) == 1 else t['name']) or t['id']
        linked = {x['tr'] for x in legs if x.get('tr')}
        if len(linked) >= 2:  # 番号の付いた区間の記録が2チーム以上に在る回だけ（日付の無いチーム記録 TR072〜074 は数えない）
            order = {t['id']: i for i, t in enumerate(sorted(trs, key=lambda t: t['name']))}
            name_of = {t['id']: lab(t) for t in trs}
            for x in legs:
                x['team'] = name_of.get(x.get('tr'), '') or 'チーム不明'
            legs = sorted(legs, key=lambda x: (order.get(x.get('tr'), 99), x['leg'], _sec(x['time']) or 1e9))
            split = [{'name': lab(t), 'id': t['id'], 'total_time': t['total_time'], 'rank': t['rank']} for t in sorted(trs, key=lambda t: t['name']) if t['id'] in linked]
            n_extra = sum(1 for x in legs if not x.get('tr'))
        year = e['year'] or (e['date'][:4] if e['date'] else '')
        days = [dict(day=k, **v) for k, v in sorted(e['days'].items())]
        # 総合が無い回：区が欠けなく揃っていれば区の和を出す（順位は出せない）
        secs = [_sec(x.get('time')) for x in legs]
        leg_sum = ''
        if not e['total_time'] and not n_extra and len(legs) == n_sec and all(secs) and [x['leg'] for x in legs] == list(range(1, n_sec + 1)):
            s = sum(secs)
            leg_sum = '%d:%02d:%02d' % (s // 3600, s % 3600 // 60, s % 60)
        out.append({'kai': kai, 'year': year, 'date': e['date'], 'total_time': e['total_time'], 'rank': e['rank'],
                    'total_teams': e['total_teams'], 'days': days, 'legs': legs, 'team_record_id': e.get('team_record_id', ''), 'leg_sum': leg_sum, 'multi': bool(n_extra), 'split': split or [], 'n_team_totals': len([t for t in e.get('trs') or [] if t.get('sec')]),
                    'team_totals': [{'name': (t['name'] + 'チーム' if len(t['name']) == 1 else t['name']), 'total_time': t['total_time'], 'rank': t['rank']}
                                    for t in e.get('trs') or [] if t.get('sec')],
                    'named': sum(1 for x in legs if x['player_name'] != '（名前不明）'),
                    'note': kj_note(kai, len(legs)) if kj else ''})
    # 回ごとに出たチームの名（南陽市役所・NDソフトウェアなど）を日付の横に出す＝『◯◯として出場』の言い方はやめた（kota 12-11）
    for h, (kai, e) in zip(out, eds.items()):
        h['entry'] = '・'.join(sorted(c for c in e.get('cats') or () if c and c not in ('南陽・東置賜', '南陽東置賜')))
    return sorted(out, key=lambda x: x['kai'], reverse=True)


def _split_teams(legs, trs):
    """同じ区に2人以上いる回を、チーム記録（2〜3チーム）の合計タイムでチームに分ける（2026-11-29）。
    各区の人をどのチームに入れるかを全部試し、各チームの区の和と合計タイムのずれ（最大のチーム）が一番小さい組み合わせを採る。
    採るのは：ずれが SPLIT_TOL 秒以内で、2番目の組み合わせのずれがそれより はっきり大きい時だけ（紛れたら分けない）。
    元の表の区のタイムと合計タイムは数秒ずれる回がある（中継の記録の差）＝ぴったりは求めない。"""
    from itertools import permutations
    trs = [t for t in trs if t.get('sec')]
    n = len(trs)
    if n not in (2, 3) or len(legs) > 18:
        return None
    by_leg = defaultdict(list)
    for x in legs:
        by_leg[x['leg']].append(x)
    if any(len(v) > n for v in by_leg.values()) or not all(_sec(x.get('time')) for x in legs):
        return None
    groups = list(by_leg.values())
    opts = [list(permutations(range(n), len(g))) for g in groups]
    total = 1
    for o in opts:
        total *= len(o)
    if total > 200000:
        return None
    scored = []

    def walk(i, side, assign):
        if i == len(groups):
            err = max(abs(side[k] - trs[k]['sec']) for k in range(n))
            scored.append((err, list(assign)))
            return
        for perm in opts[i]:
            for x, t in zip(groups[i], perm):
                side[t] += _sec(x['time'])
                assign.append((x, t))
            walk(i + 1, side, assign)
            for x, t in zip(groups[i], perm):
                side[t] -= _sec(x['time'])
                assign.pop()
    walk(0, [0.0] * n, [])
    scored.sort(key=lambda z: z[0])
    best = scored[0][0]
    second = scored[1][0] if len(scored) > 1 else 1e9
    exact = best <= 1 and second > 1                      # ぴったり合うのが1通りだけ
    clear = best <= SPLIT_TOL and second >= best + SPLIT_MARGIN  # 少しずれるが2番目とははっきり違う
    if not (exact or clear):
        return None
    names = []
    for k, t in enumerate(trs):
        nm = t['name'] or 'ABC'[k]
        names.append(nm + 'チーム' if len(nm) == 1 else nm)
    for x, t in scored[0][1]:
        x['team'] = names[t]
    return [{'name': names[k], 'total_time': trs[k]['total_time'], 'rank': trs[k]['rank'], 'gap': int(round(best))} for k in range(n)]


SPLIT_TOL = 12     # 秒：区の和と合計タイムのずれをここまで許す
SPLIT_MARGIN = 10  # 秒：2番目の組み合わせがこれ以上ずれている時だけ採る


def _fill_kenjudan(eds, players=None, names=None):
    """県縦断：公式の区間記録（全チーム）から、区の時間・区の順位・日ごと・総合の順位を入れる"""
    rows = [d for d in _KJ.get().values() if not d.get('is_deleted')]
    by_kai = defaultdict(list)
    for d in rows:
        try:
            by_kai[int(d.get('kai'))].append(d)
        except (TypeError, ValueError):
            continue
    players, names = players or {}, names or {}
    # 公式の記録の走者 → 選手：no が選手IDならそれ、無ければ空白を除いた名前が1人だけ合う時
    by_name = defaultdict(list)
    for i, n in names.items():
        by_name[name_key(n)].append(i)
    for kai, rs in by_kai.items():
        own = [d for d in rs if d.get('team') in OWN_TEAMS_KJ]
        if not own:
            continue
        e = eds[kai]
        e['year'] = e['year'] or str(own[0].get('year') or '')
        teams = {d.get('team') for d in rs}
        e['total_teams'] = str(len(teams))
        # 区の順位
        per_k = defaultdict(list)
        for d in rs:
            if _sec(d.get('ku_time')):
                per_k[int(d['kukan'])].append(_sec(d.get('ku_time')))
        for d in own:
            k = int(d['kukan'])
            t = _sec(d.get('ku_time'))
            leg = e['legs'].get(k) or {'leg': k, 'player_id': '', 'player_name': '（名前不明）', 'rank': ''}
            if leg['player_name'] == '（名前不明）' and d.get('runner'):
                leg['player_name'] = str(d.get('runner'))
            if not leg.get('player_id'):
                no = str(d.get('no') or '')
                hit = by_name.get(name_key(d.get('runner')), [])
                pid = no if no in players else (hit[0] if len(hit) == 1 else '')
                if pid:
                    leg['player_id'], leg['player_name'] = pid, names.get(pid) or leg['player_name']
            leg['day'] = int(d.get('day') or 0) or leg.get('day')
            leg['time'] = d.get('ku_time') or leg.get('time', '')
            if t:
                leg['rank'] = str(1 + sum(1 for x in per_k[k] if x < t))
            e['legs'][k] = leg
        # 日ごと・総合（その日の最後の区の通算で比べる）
        last_by_day = defaultdict(int)
        for d in rs:
            last_by_day[int(d.get('day') or 0)] = max(last_by_day[int(d.get('day') or 0)], int(d['kukan']))
        # 通算（cum_time）は日ごとに0から＝総合は3日の和で比べる
        totals = defaultdict(float)
        full = defaultdict(int)
        for day, last in sorted(last_by_day.items()):
            at = {d.get('team'): _sec(d.get('cum_time')) for d in rs if int(d['kukan']) == last and _sec(d.get('cum_time'))}
            for tm, v in at.items():
                totals[tm] += v
                full[tm] += 1
            mine = next((v for k, v in at.items() if k in OWN_TEAMS_KJ), None)
            if mine is None:
                continue
            mine_d = next(d for d in own if int(d['kukan']) == last)
            e['days'][day] = {'time': mine_d.get('cum_time'), 'rank': str(1 + sum(1 for v in at.values() if v < mine))}
        mine_team = next((t for t in totals if t in OWN_TEAMS_KJ), None)
        ndays = len(last_by_day)
        if mine_team and full[mine_team] == ndays:
            tot = totals[mine_team]
            h, rem = divmod(int(round(tot)), 3600)
            e['total_time'] = f"{h}:{rem // 60:02d}:{rem % 60:02d}"
            e['rank'] = str(1 + sum(1 for t, v in totals.items() if full[t] == ndays and v < tot))


def _skipped_leg(h):
    """行われなかった区（県縦断 第69回＝第8区・注に『第n区（…）が無かった』と書いた回）。無ければ None"""
    import re as _re
    m = _re.search(r'第(\d+)区（[^）]*）が無かった', str(h.get('note') or ''))
    return int(m.group(1)) if m else None


def _legs_full(h):
    """その回の区が1区から最後の区まで揃っていれば区の数・欠けていれば None（行われなかった区は欠けに数えない）"""
    nums = set()
    for x in h.get('legs') or []:
        try:
            nums.add(int(x.get('leg')))
        except (TypeError, ValueError):
            return None
    sk = _skipped_leg(h)
    want = set(range(1, max(nums) + 1)) - ({sk} if sk else set()) if nums else set()
    return len(want) if nums and nums == want else None


def latest_leg_count(history):
    """区が1区から最後の区まで揃っている一番新しい回の (回, 区の数)。無ければ (None, None)。
    駅伝のメニューと大会の頁で同じ数を出す（12-03・大会の登録の数は全部 7 のままだった／欠けた回＝しらかわ第24回の2区だけ、では数えない）。
    あわせて各回に leg_label（揃った回＝『n区間』・欠けた回＝『n区の記録』）を付ける"""
    out = (None, None)
    for h in history or []:
        full = _legs_full(h)
        nk = len({x.get('leg') for x in h.get('legs') or []})
        sk = _skipped_leg(h) if full else None
        h['leg_label'] = (f'全{full}区間・第{sk}区なし' if sk else f'{full}区間') if full else (f'区の記録 {nk}区ぶん' if nk else '')  # 12-04『5区の記録』が5区のタイムに見えた
        if full and out == (None, None):
            out = (h.get('kai'), full)
    if out[1]:  # 欠けた回は『5/7区』＝何区のうちか（12-04 ChatGPT 14回目 軽い・区の数は揃った一番新しい回か、その回の最後の区の大きい方）
        for h in history or []:
            lab = h.get('leg_label') or ''
            if lab.startswith('区の記録 '):
                nk = len({x.get('leg') for x in h.get('legs') or []})
                try:
                    mx = max(int(x.get('leg')) for x in h.get('legs') or [])
                except (TypeError, ValueError):
                    continue
                h['leg_label'] = f'区の記録 {nk}/{max(mx, out[1])}区'
    return out
