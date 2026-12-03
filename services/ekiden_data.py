"""県縦断駅伝のペース分析（Firestore 版・2026-11-28）。

元は Google スプレッドシートの「個人」「区間距離」「区間気温」を読んでいた（services/sheet_api.py の旧版）。
今は Firestore の写しだけを読む。★Firestore に触るのは services/store.py だけ。

- 区間記録＝ `ekiden_sections`（回×区×チーム＝1件）。写し key='ekiden_sections'。
  選手名・所属は第70回（src='ekiden70_区間_完全.csv'）だけに在る。他の回は空で返す。
  区間順位は（回, 区）の中で区間タイムから数える（第70回の ku_rank 263件と全件一致を確認済み）。
- 区間距離＝ `records` の src='ekiden_csv' の note 'dist_km=7.4'。写し key='ekiden_distance'
  ＝{'60_4': {'km': '7.4'}}。無い回×区は 'N/A'（元のシートに無い時と同じ）。
- 気温＝データが無い＝''（画面は「-」か空になる）。

★sheet_api を import しない（sheet_api がこのファイルを import する＝循環になる）。
"""
import re

from services import store

__all__ = [
    'get_ekiden_legs', 'filter_ekiden_pace_data', 'get_ekiden_teams', 'get_ekiden_editions',
    'get_ekiden_section_results', 'get_team_edition_sections', 'get_team_section_all_editions',
]

_LEGS = [
    '第１区遊佐～酒田',
    '第２区酒田～黒森',
    '第３区黒森～湯野浜',
    '第４区湯野浜～大山',
    '第５区大山～鶴岡',
    '第６区鶴岡～藤島',
    '第７区藤島～狩川',
    '第８区狩川～古口',
    '第９区古口～升形',
    '第１０区升形～鮭川',
    '第１１区鮭川～新庄',
    '第１２区新庄～舟形',
    '第１３区舟形～尾花沢',
    '第１４区尾花沢～村山',
    '第１５区村山～東根',
    '第１６区東根～天童',
    '第１７区天童～寒河江',
    '第１８区寒河江～大江',
    '第１９区大江～朝日',
    '第２０区朝日～白鷹',
    '第２１区白鷹～長井',
    '第２２区長井～川西',
    '第２３区川西～米沢',
    '第２４区米沢～上郷',
    '第２５区上郷～亀岡',
    '第２６区亀岡～高畠',
    '第２７区高畠～南陽',
    '第２８区南陽～上山',
    '第２９区上山～山形',
]

_TEAMS = [
    '南陽東置賜',
    '北村山',
    '天童東村山',
    '新庄最上',
    '山形',
    '酒田飽海',
    '鶴岡田川',
    '米沢',
    '寒河江西村山',
    '長井西置賜',
    '上山',
]

_ZEN = str.maketrans('０１２３４５６７８９', '0123456789')
_NO_DATA = '区間記録（ekiden_sections）が読めません'


# ============ 写し（読むのは builder の中だけ）============

def _s(v):
    return '' if v is None else str(v).strip()


def _build_sections():
    out = {}
    for doc_id, d in store.backend().all_docs('ekiden_sections'):
        if d.get('is_deleted'):
            continue
        out[doc_id] = {k: _s(d.get(k)) for k in
                       ('kai', 'kukan', 'team', 'ku_time', 'ku_rank', 'runner', 'affil', 'day')}
    return out


def _build_distance():
    out = {}
    for _, d in store.backend().where_eq('records', 'src', 'ekiden_csv'):
        if d.get('is_deleted'):
            continue
        kai = re.search(r'第(\d+)回', _s(d.get('meet')))
        km = re.search(r'dist_km=([\d.]+)', _s(d.get('note')))
        sec = _s(d.get('section'))
        if kai and sec.isdigit():
            e = out.setdefault(f'{kai.group(1)}_{int(sec)}', {})
            if km and not e.get('km'):
                e['km'] = km.group(1)
            ev = _s(d.get('event')).replace('〜', '~').replace('～', '~')
            if '~' in ev and not e.get('route'):
                e['route'] = ev  # 区間名（例：亀岡~高畠）＝同じ回の公式の区間記録から
    # 区間記録の km（第70回＝YBC のコース表から入れた）。自チームの記録に距離が無い回を埋める
    for _, d in store.backend().all_docs('ekiden_sections'):
        km, kai, sec = _s(d.get('km')), _s(d.get('kai')), _s(d.get('kukan'))
        if km and kai and sec.isdigit() and not d.get('is_deleted'):
            e = out.setdefault(f'{kai}_{int(sec)}', {})
            e.setdefault('km', km)
    return out


_SECTIONS = store.Snapshot('ekiden_sections', _build_sections, version='3')  # 3＝日（day）を足した（チーム記録の詳細）  # 2＝第60〜69回に選手名（runner）を足した
_DISTANCE = store.Snapshot('ekiden_distance', _build_distance, version='3')  # 3＝区間名（route）も持つ  # 2＝ekiden_sections の km も読む（第70回）

# 写しから作る索引（プロセスの中だけ。写しが作り直されたら作り直す）
_index_cache = {'stamp': None, 'rows': []}


def _rows():
    """区間タイムの在る行（順位付き）。[{kai, kukan(int), team, time, rank, name, affiliation}]"""
    data = _SECTIONS.get()
    stamp = (id(data), _SECTIONS.built_at, len(data))
    if _index_cache['stamp'] == stamp:
        return _index_cache['rows']

    groups = {}
    for d in data.values():
        if not d.get('kukan', '').isdigit() or not d.get('kai'):
            continue
        sec = _convert_time_to_seconds(d.get('ku_time', ''))
        if sec <= 0:  # タイムが無い行（「★紙に無い」等）は順位にも結果にも入れない
            continue
        groups.setdefault((d['kai'], int(d['kukan'])), []).append((sec, d))

    # 自チームの走者は名簿の書き方に揃える（公式の表の「下条乃将」→ 名簿の「下條 乃將」・1人に決まる時だけ・12-03 穴A3）
    own_name = {}
    try:
        from services import sheet_api
        from services.ekiden_history import name_key, OWN_TEAMS_KJ
        hit = {}
        for p in sheet_api.get_all_players():
            hit.setdefault(name_key(p.get('name')), []).append(p.get('name'))
        own_name = {k: v[0] for k, v in hit.items() if len(v) == 1 and k}
    except Exception:
        OWN_TEAMS_KJ = ()

    rows = []
    for (kai, kukan), lst in groups.items():
        for sec, d in lst:
            rank = d.get('ku_rank') or str(1 + sum(1 for s2, _ in lst if s2 < sec))
            name = d.get('runner', '')
            if d.get('team') in OWN_TEAMS_KJ and name:
                name = own_name.get(name_key(name), name)
            rows.append({
                'kai': kai, 'kukan': kukan, 'team': d.get('team', ''), 'time': d['ku_time'],
                'sec': sec, 'rank': rank, 'name': name, 'affiliation': d.get('affil', ''), 'day': d.get('day', ''),
            })
    _index_cache.update(stamp=stamp, rows=rows)
    return rows


def _distance(edition, kukan):
    d = _DISTANCE.get().get(f'{edition}_{kukan}')
    return d['km'] if d and d.get('km') else 'N/A'


def leg_info(edition, kukan):
    """県縦断の第edition回・kukan区の {'km', 'route'}（無い物は欠ける）。選手の記録で区間名・距離が空の時に補う"""
    try:
        return dict(_DISTANCE.get().get(f'{int(edition)}_{int(kukan)}') or {})
    except (TypeError, ValueError):
        return {}


def _temperature(edition, kukan):
    return ''  # 気温のデータはどこにも無い


def _leg_num(leg, loose=False):
    """区のラベル → 番号（1〜29）。loose=True なら「1区」「第１区」なども番号で拾う。"""
    if leg in _LEGS:
        return _LEGS.index(leg) + 1
    if not loose:
        return None
    m = re.search(r'\d+', str(leg).translate(_ZEN))
    if m and 1 <= int(m.group()) <= len(_LEGS):
        return int(m.group())
    return None


def _int_or(v, default):
    try:
        return int(v)
    except (ValueError, TypeError):
        return default


# ============ 元のコードから写した計算 ============

def _convert_time_to_seconds(time_str):
    """時間（hh:mm:ssまたはmm:ss）を秒に変換"""
    if not time_str:
        return 0

    parts = time_str.split(':')
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        elif len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
    except (ValueError, TypeError):
        return 0
    return 0


def _calculate_avg_time(time_str, distance):
    """平均ペース（分:秒/km）を計算"""
    total_seconds = _convert_time_to_seconds(time_str)

    try:
        distance_float = float(distance)
        if distance_float <= 0:
            return 'N/A'
    except (ValueError, TypeError):
        return 'N/A'

    avg_time_per_km = total_seconds / distance_float

    avg_minutes = int(avg_time_per_km // 60)
    avg_seconds = avg_time_per_km % 60

    # 秒が60に近い場合、分を繰り上げ
    if avg_seconds >= 59.95:
        avg_minutes += 1
        avg_seconds = 0.0

    # 小数点第1位まで表示
    avg_seconds_str = f"{avg_seconds:.1f}"
    if avg_seconds < 10:
        avg_seconds_str = '0' + avg_seconds_str

    return f"{avg_minutes}:{avg_seconds_str}"


# ============ 公開関数（旧 sheet_api と同じ名前・引数・返す形）============

def get_ekiden_legs():
    """区間リストを取得"""
    return list(_LEGS)


def get_ekiden_teams():
    """チーム一覧を取得"""
    return list(_TEAMS)


def get_ekiden_editions():
    """大会回数一覧（新しい回が先）"""
    editions = {_int_or(r['kai'], None) for r in _rows()}
    editions.discard(None)
    if not editions:
        return list(range(60, 69))  # フォールバック
    return sorted(editions, reverse=True)


def filter_ekiden_pace_data(leg, position):
    """県縦断駅伝のペースデータ（指定区間・指定順位の全大会分）"""
    rows = _rows()
    if not rows:
        return {'error': _NO_DATA}
    kukan = _leg_num(leg)
    if kukan is None:
        return {'error': f'指定された区間が見つかりません: {leg}'}

    hits = [r for r in rows if r['kukan'] == kukan and str(r['rank']) == str(position)]
    hits.sort(key=lambda r: (-_int_or(r['kai'], 0), r['team']))

    results = []
    for r in hits:
        distance = _distance(r['kai'], kukan)
        results.append({
            'team': r['team'],
            'edition': r['kai'],
            'name': r['name'],
            'year_of_birth': '',
            'name_alphabet': '',
            'affiliation': r['affiliation'],
            'rank': r['rank'],
            'time': r['time'],
            'distance': distance,
            'temperature': _temperature(r['kai'], kukan),
            'avg_time': _calculate_avg_time(r['time'], distance),
        })
    return results


def get_ekiden_section_results(edition, leg):
    """縦断駅伝の特定大会・区間の全チーム結果を取得"""
    rows = _rows()
    if not rows:
        return {'error': _NO_DATA, 'records': []}
    kukan = _leg_num(leg, loose=True)
    if kukan is None:
        return {'error': f'指定された区間が見つかりません: {leg}', 'records': []}
    actual_leg = _LEGS[kukan - 1]

    distance = _distance(edition, kukan)
    results = []
    for r in rows:
        if r['kukan'] != kukan or str(r['kai']) != str(edition):
            continue
        results.append({
            'team': r['team'],
            'name': r['name'],
            'year_of_birth': '',
            'name_alphabet': '',
            'affiliation': r['affiliation'],
            'rank': r['rank'],
            'rank_int': int(r['rank']) if r['rank'].isdigit() else 999,
            'time': r['time'],
            'avg_time': '' if distance == 'N/A' else _calculate_avg_time(r['time'], distance),
        })
    results.sort(key=lambda x: x['rank_int'])

    return {
        'edition': edition,
        'kukan': kukan,
        'leg': actual_leg,
        'distance': '' if distance == 'N/A' else distance,  # 画面は空なら出さない
        'temperature': _temperature(edition, kukan),
        'records': results,
        'record_count': len(results),
    }


def own_team_legs(edition, day=None):
    """自チーム（南陽東置賜）の第edition回の区間の記録（day＝1〜3 の日だけ・None＝全部）。区の順。
    チーム記録の詳細の頁が、区間の記録を公式の表から出す（穴のまとめ4回目 1・2）"""
    from services.ekiden_history import OWN_TEAMS_KJ
    hits = [r for r in _rows() if r['team'] in OWN_TEAMS_KJ and str(r['kai']) == str(edition)
            and (day is None or str(r.get('day')) == str(day))]
    return sorted(hits, key=lambda r: r['kukan'])


def get_team_edition_sections(team_name, edition):
    """チーム大会別区間一覧を取得"""
    rows = _rows()
    if not rows:
        return {'error': _NO_DATA}
    hits = [r for r in rows if r['team'] == team_name and str(r['kai']) == str(edition)]
    hits.sort(key=lambda r: r['kukan'])
    return [{
        'section': _LEGS[r['kukan'] - 1] if r['kukan'] <= len(_LEGS) else '',
        'name': r['name'],
        'year_of_birth': '',
        'name_alphabet': '',
        'affiliation': r['affiliation'],
        'rank': r['rank'],
        'time': r['time'],
    } for r in hits]


def get_team_section_all_editions(team_name, leg):
    """チーム区間全大会一覧を取得（距離・気温・平均タイム付き）"""
    rows = _rows()
    if not rows:
        return {'error': _NO_DATA}
    kukan = _leg_num(leg)
    if kukan is None:
        return {'error': f'区間が見つかりません: {leg}'}

    hits = [r for r in rows if r['team'] == team_name and r['kukan'] == kukan]
    hits.sort(key=lambda r: -_int_or(r['kai'], 0))

    results = []
    for r in hits:
        distance = _distance(r['kai'], kukan)
        results.append({
            'edition': r['kai'],
            'section': leg,
            'name': r['name'],
            'year_of_birth': '',
            'affiliation': r['affiliation'],
            'rank': r['rank'],
            'time': r['time'],
            'distance': distance,
            'temperature': _temperature(r['kai'], kukan),
            'avg_time': _calculate_avg_time(r['time'], distance) if distance != 'N/A' else 'N/A',
        })

    if not results:
        return {'error': '該当データがありません'}
    return results


def get_section_history(kukan, own='南陽東置賜'):
    """区間別の歴代（県縦断）：回ごとに 区間1位 と 自チーム の走者・タイム・順位。新しい回から。"""
    rows = _rows()
    if not rows:
        return {'error': _NO_DATA, 'editions': []}
    if not (1 <= int(kukan) <= len(_LEGS)):
        return {'error': f'区間が見つかりません: {kukan}', 'editions': []}
    by = {}
    for r in rows:
        if r['kukan'] == int(kukan):
            by.setdefault(r['kai'], []).append(r)
    eds = []
    for kai in sorted(by, key=lambda k: -_int_or(k, 0)):
        lst = sorted(by[kai], key=lambda r: r['sec'])
        top = lst[0]
        mine = next((r for r in lst if r['team'] == own), None)
        km = _distance(kai, kukan)
        eds.append({
            'kai': kai, 'km': '' if km == 'N/A' else km, 'teams': len(lst),
            'top': {'team': top['team'], 'name': top['name'], 'time': top['time']},
            'own': mine and {'name': mine['name'], 'time': mine['time'], 'rank': mine['rank'],
                             'gap': int(mine['sec'] - top['sec'])},
        })
    best = min((r for lst in by.values() for r in lst), key=lambda r: r['sec'], default=None)
    return {'kukan': int(kukan), 'leg': _LEGS[int(kukan) - 1], 'editions': eds, 'own': own,
            'legs': [(i + 1, l) for i, l in enumerate(_LEGS)],
            'best': best and {'kai': best['kai'], 'team': best['team'], 'name': best['name'], 'time': best['time']}}
