"""データの口（2026-11-28 に Google スプレッドシート版から Firestore 版へ替えた）。

★関数の名前・引数・返す形は前のまま（main.py と画面を変えずに済ませる）。前の版は git の履歴に在る。
★元のスプレッドシートは 2026-05 に消えた。データは Firestore（judan-ekiden-team）に在る（チーム基盤が 11-06 に移した）。
★Firestore に触るのは services/store.py だけ。ここは「Firestore の欄 ⇔ アプリの欄」の読み替えだけをする。
★消さない（消す＝is_deleted）。読む量は store の「写し」で抑える。

Firestore の欄 → アプリの欄
- players: pid→id, name→name_sei/name_mei（空白で分ける）。★アプリの選手＝src が 'sheet'（前のシートの選手）か 'app'（アプリで足した）、
  または team_norm が 南陽・東置賜（第70回の登録）。ほかのチームの選手は一覧に出さない（詳細は開ける）。
- records: rid→record_id, pid→player_id, mark→time, mark_sec→time_sec, meet→race_name, note→memo, rank→rank_in_section。
  ★dup_of の付いた物（同じ記録の二つ目）は出さない。row_index には record_id を入れる（編集の URL 用）。
"""
import json
import re
import uuid
from datetime import datetime

from services import store

# ============ 設定 ============
OWN_SRC = ('sheet', 'app')           # アプリの選手の印
OWN_TEAM = '南陽東置賜'               # アプリで足した選手の team
OWN_TEAM_NORM = '南陽・東置賜'

PLAYER_EXPECTED_HEADERS = [
    'id', 'registration_number', 'name_sei', 'name_mei', 'birth_date',
    'grade', 'affiliation', 'category', 'status', 'role', 'race_count',
    'pb_1500m', 'pb_3000m', 'pb_5000m', 'pb_10000m', 'pb_half', 'pb_full',
    'comment', 'photo_url', 'is_deleted', 'created_at', 'updated_at'
]
RECORD_EXPECTED_HEADERS = [
    'record_id', 'player_id', 'race_id', 'date', 'event', 'section',
    'distance_m', 'time', 'time_sec', 'is_pb', 'is_section_record',
    'split_times_json', 'rank_in_section', 'memo', 'created_at', 'updated_at',
    'player_name', 'race_name', 'race_type', 'team_record_id'
]
RACES_EXPECTED_HEADERS = ['race_id', 'race_name', 'short_name', 'location', 'type', 'section_count',
                          'importance', 'memo', 'created_at', 'updated_at']
TEAM_RECORDS_EXPECTED_HEADERS = ['team_record_id', 'race_id', 'edition', 'date', 'total_time', 'total_time_sec',
                                 'rank', 'total_teams', 'category', 'team_name', 'memo', 'created_at', 'updated_at']
MASTERS_EXPECTED_HEADERS = ['type', 'code', 'name', 'sort_order', 'memo']
EVENTS_EXPECTED_HEADERS = ['event_id', 'date', 'event_type', 'title', 'start_time', 'end_time',
                           'location', 'memo', 'created_at', 'updated_at']
PRACTICE_LOGS_EXPECTED_HEADERS = ['log_id', 'date', 'title', 'content', 'menu_data', 'weather', 'temperature',
                                  'participants', 'memo', 'report', 'place', 'meeting', 'created_at', 'updated_at']
ATTENDANCE_EXPECTED_HEADERS = ['attendance_id', 'date', 'player_id', 'status', 'memo', 'created_at']

# マスタが Firestore に1件も無い種別は、この初めの値を出す（docs/table_definition.md より）
DEFAULT_MASTERS = {
    'status_list': ['現役', '休止', '引退'],
    'category_list': ['一般', '大学生', '高校生', '中学生'],
    'grade_list': [],
    'affiliation_list': [],
    'role_list': ['監督', 'コーチ', '主将', '選手', 'マネージャー'],
    'race_type_list': ['駅伝', 'トラック', 'ロード', 'クロカン', '記録会'],
    'importance_list': ['A', 'B', 'C'],
    'event_type_list': ['練習', '大会', '合宿', '休み'],
    'weather_list': ['晴れ', '曇り', '雨', '雪'],
    'attendance_status_list': ['出席', '欠席', '遅刻', '早退'],
}


def _now():
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _blank(headers):
    return {h: '' for h in headers}


def _is_true(v):
    return v is True or str(v).strip().upper() in ('TRUE', '1')


def time_to_sec(t):
    """'14:23.45' / '1:05:30' / '845.2' → 秒（読めなければ ''）"""
    s = str(t or '').strip()
    if not s:
        return ''
    try:
        parts = [float(p) for p in s.split(':')]
    except ValueError:
        return ''
    sec = 0.0
    for p in parts:
        sec = sec * 60 + p
    return round(sec, 2)


def _is_own(d):
    """アプリの選手か（前のシートの選手・アプリで足した選手・第70回に南陽東置賜で登録した選手）"""
    return d.get('src') in OWN_SRC or d.get('team_norm') == OWN_TEAM_NORM


def clear_cache():
    """前の版との互換（写しは書いた時に直すので、ここでは何もしない）"""
    return None


# ============ 写し ============

def _own_records_builder():
    """アプリの選手の記録だけを、選手ごとに読んで写しにする（全8千件は読まない）"""
    out = {}
    for pid, p in _players_snap.get().items():
        if _is_own(p):
            for rid, d in store.backend().where_eq('records', 'pid', pid):
                out[rid] = store._clean(d)
    return out


_players_snap = store.Snapshot('players', store.collection_builder('players'), version='2')  # 2＝読み（kana）を足した
_records_snap = store.Snapshot('own_records', _own_records_builder, version='2')  # 2＝第70回の登録選手を足した
_snaps = {name: store.Snapshot(name, store.collection_builder(name))
          for name in ('team_records', 'races', 'masters', 'events', 'practice_logs', 'attendance')}


def _live(snap):
    """消した印の無い物だけ"""
    return {i: d for i, d in snap.get().items() if not _is_true(d.get('is_deleted'))}


def _next_id(prefix, existing, width=3):
    n = 0
    for i in existing:
        m = re.fullmatch(re.escape(prefix) + r'(\d+)', str(i))
        if m:
            n = max(n, int(m.group(1)))
    return f"{prefix}{n + 1:0{width}d}"


def _write_new(snap, col, doc_id, doc):
    saved = store.create(col, doc_id, doc)
    snap.patch(doc_id, saved)
    return saved


def _write_update(snap, col, doc_id, fields):
    # ★前の値は写しではなく本物を読む（写しは最大24時間古い＝ほかの所の直しを消さないため）
    saved = store.update(col, doc_id, fields)
    snap.patch(doc_id, saved)
    return saved


# ============ Players ============

def _player_out(pid, d):
    p = _blank(PLAYER_EXPECTED_HEADERS)
    p.update({k: v for k, v in d.items() if not k.startswith('_')})
    name = str(d.get('name') or '').replace('　', ' ').strip()
    sei, _, mei = name.partition(' ')
    p['id'] = pid
    p['name_sei'] = d.get('name_sei') or sei
    p['name_mei'] = d.get('name_mei') or mei.strip()
    p['name'] = f"{p['name_sei']} {p['name_mei']}".strip()
    if not p['name']:
        p['name'] = f"（名前不明 {pid}）"  # 名前の無い選手（データの直しはチーム基盤）
    elif not p['name_mei'] and p['name'] in _dup_names():
        p['name'] = f"{p['name']}（姓だけ・{pid}）"  # 姓しか分からない人が2人＝見分けが付くように
    # 姓しか分からない人（下の名前を調べている途中）＝名簿と選手の頁に「下の名前 確認中」を出す（穴のまとめ3回目 3）
    p['name_unsure'] = bool(name) and not p['name_mei'] and '・' not in name
    p['status'] = d.get('status') or '現役'
    _birth_or_grade(p, d)
    # 所属：12-02 に記録から入れた物は「NDソフト（2026年の大会）」＝大会の時の所属。今の所属と分けて見せる
    # ★affiliation は書き換えない（編集の画面がそのまま保存するため）。見せる側は aff_now / aff_then を使う
    aff = str(p.get('affiliation') or '').strip()
    m = re.fullmatch(r'(.+?)（(\d{4})年の大会(?:・同じ名前から)?）', aff)
    p['aff_now'], p['aff_then'] = ('', f"{m.group(1)}（{m.group(2)}年の大会の時）") if m else (aff, '')
    if m and not _STUDENT_AFF.search(m.group(1).strip()):  # 『○年の大会の時』は学生だけ＝学年が変わるから（kota 12-11）
        p['aff_now'], p['aff_then'] = m.group(1).strip(), ''
    p['is_deleted'] = 'TRUE' if _is_true(d.get('is_deleted')) else 'FALSE'
    p['is_own'] = _is_own(d)
    return p


_dup_cache = {'key': None, 'names': set()}


def _dup_names():
    """同じ名前（空白を除いて）の選手が2人以上いる名前"""
    data = _players_snap.get()
    if _dup_cache['key'] != id(data):
        from collections import Counter
        c = Counter(str(d.get('name') or '').replace('　', ' ').strip() for d in data.values()
                    if not _is_true(d.get('is_deleted')))
        _dup_cache.update(key=id(data), names={n for n, k in c.items() if n and k > 1})
    return _dup_cache['names']


def _birth_or_grade(p, d):
    """名簿の「年」の欄（birth_or_grade）は3通りが混ざる＝生年月日（2003/11/01）・生まれ年の下2桁（92・00）・学年（1〜6）。
    ★下2桁を学年として出していた（社会人に「学年 00」）＝生まれ年（birth_year）として出す。"""
    v = str(d.get('birth_or_grade') or '').strip()
    if not v or p.get('grade') or p.get('birth_date'):
        return
    m = re.fullmatch(r'(\d{4})[/-](\d{1,2})[/-](\d{1,2})', v)
    if m:
        p['birth_date'] = '%s-%02d-%02d' % (m.group(1), int(m.group(2)), int(m.group(3)))
    elif re.fullmatch(r'\d{2}', v):
        n = int(v)
        p['birth_year'] = str(1900 + n if n >= 30 else 2000 + n)
    elif re.fullmatch(r'[1-6]', v):
        p['grade'] = v + '年（名簿の時点）'


def _pid_order(item):
    m = re.search(r'\d+', item[0])
    return (int(m.group()) if m else 10**9, item[0])


def get_all_players():
    """アプリの選手（消した印の無い物）。並び＝選手番号の数の順"""
    return [_player_out(i, d) for i, d in sorted(_players_snap.get().items(), key=_pid_order)
            if _is_own(d) and not _is_true(d.get('is_deleted'))]


def get_all_players_including_inactive():
    return [_player_out(i, d) for i, d in sorted(_players_snap.get().items(), key=_pid_order) if _is_own(d)]


RECENT_YEARS = 2  # 名簿・出欠で「最近の人」とみなす年数（最後の記録か出欠か登録がこの年数の内）

# チームの人＝LINE のグループ「R9県縦断駅伝南陽東置賜」の27人（kota 12-11「基本的に チームメンバーはこれを基準にするといい」）。
# 呼び名は名簿の読みで当て、がわお＝小川 智寛・ほり＝堀 宏和・いしかわ＝石川 晃 は kota さんに確かめた。
# 名簿・出欠で先に並べるのはこの人たち＋この日より後にアプリで登録した人。ほかの人は「ほかの人を出す」で開く（名簿からは消さない）
TEAM_MEMBERS = frozenset((
    'P002', 'P098', 'P008', 'P003', 'P006', 'P012', 'P020', 'P010', 'P009', 'P044', 'P0078', 'P001', 'P017', 'P095',
    'P023', 'P019', 'P007', 'P016', 'P039', 'P0284', 'P0285', 'P024', 'P011', 'P0058', 'P045', 'P089', 'P005',
    # 中学生・高校生（kota 12-12『入れるべき　しかし、学年は正確に』）＝第70回の登録の中学3人・高校5人＋前の中学生で今も高校で走っている2人
    'P0069', 'P0070', 'P0071', 'P096', 'P071', 'P0066', 'P093', 'P0068', 'P099', 'P077'))
TEAM_SINCE = '2026-12-11'


def mark_recent(players, years=RECENT_YEARS):
    """各選手に last_seen（最後の記録・出欠・登録の日）と recent（チームの人か＝TEAM_MEMBERS。無ければ years 年以内か）を付ける"""
    from datetime import date, timedelta
    cutoff = (date.today() - timedelta(days=365 * years)).isoformat()
    t = date.today()
    fy_start = date(t.year if t.month >= 4 else t.year - 1, 4, 1).isoformat()
    last = {}

    def see(pid, day):
        day = str(day or '')[:10]
        if len(day) == 10 and day > last.get(pid, ''):
            last[pid] = day
    for d in _records_snap.get().values():
        if _visible(d):
            see(str(d.get('pid') or ''), d.get('date'))
    for a in get_all_attendance():
        see(str(a.get('player_id') or ''), a.get('date'))
    for p in players:
        pid = str(p.get('id'))
        see(pid, p.get('created_at'))
        p['last_seen'] = last.get(pid, '')
        p['recent'] = pid in TEAM_MEMBERS or str(p.get('created_at') or '')[:10] > TEAM_SINCE if TEAM_MEMBERS else p['last_seen'] >= cutoff
        p['this_year'] = p['last_seen'] >= fy_start  # 今年度（4月から）に記録か出欠がある
    return players


def kana_key(p):
    """五十音の並びの鍵（読みの無い人は名前のまま後ろへ）"""
    k = str(p.get('kana') or '').strip()
    return (0, k) if k else (1, str(p.get('name') or ''))


def get_player_by_id(player_id):
    d = _players_snap.get().get(str(player_id))
    return _player_out(str(player_id), d) if d else None


def _player_fields(name_sei, name_mei, affiliation, category, status, role, grade, birth_date,
                   pb_1500m, pb_3000m, pb_5000m, pb_10000m, pb_half, pb_full, comment, registration_number):
    return {
        'name': f"{name_sei} {name_mei}".strip(), 'name_sei': name_sei, 'name_mei': name_mei,
        'affiliation': affiliation, 'category': category, 'status': status, 'role': role,
        'grade': grade, 'birth_date': birth_date,
        'pb_1500m': pb_1500m, 'pb_3000m': pb_3000m, 'pb_5000m': pb_5000m, 'pb_10000m': pb_10000m,
        'pb_half': pb_half, 'pb_full': pb_full, 'comment': comment, 'registration_number': registration_number,
    }


def add_player(name_sei, name_mei, affiliation='', category='', status='現役', role='', grade='', birth_date='',
               pb_1500m='', pb_3000m='', pb_5000m='', pb_10000m='', pb_half='', pb_full='',
               comment='', registration_number=''):
    new_id = _next_id('P', _players_snap.get().keys(), width=4)
    doc = _player_fields(name_sei, name_mei, affiliation, category, status, role, grade, birth_date,
                         pb_1500m, pb_3000m, pb_5000m, pb_10000m, pb_half, pb_full, comment, registration_number)
    doc.update({'pid': new_id, 'team': OWN_TEAM, 'team_norm': OWN_TEAM_NORM, 'src': 'app',
                'is_deleted': False, 'photo_url': '', 'note': ''})
    _write_new(_players_snap, 'players', new_id, doc)
    return new_id


def update_player_photo(player_id, photo_url):
    if str(player_id) not in _players_snap.get():
        return False
    _write_update(_players_snap, 'players', player_id, {'photo_url': photo_url})
    return True


def update_player(player_id, name_sei, name_mei, affiliation='', category='', status='現役', role='', grade='', birth_date='',
                  pb_1500m='', pb_3000m='', pb_5000m='', pb_10000m='', pb_half='', pb_full='',
                  comment='', registration_number='', photo_url='', is_deleted='FALSE'):
    if str(player_id) not in _players_snap.get():
        return False
    fields = _player_fields(name_sei, name_mei, affiliation, category, status, role, grade, birth_date,
                            pb_1500m, pb_3000m, pb_5000m, pb_10000m, pb_half, pb_full, comment, registration_number)
    if photo_url:
        fields['photo_url'] = photo_url
    fields['is_deleted'] = _is_true(is_deleted)
    _write_update(_players_snap, 'players', player_id, fields)
    return True


def delete_player(player_id):
    """論理削除（is_deleted を立てるだけ）"""
    if str(player_id) not in _players_snap.get():
        return False
    _write_update(_players_snap, 'players', player_id, {'is_deleted': True})
    return True


# ============ Records ============

def _dist_m(d):
    if d.get('distance_m') not in (None, ''):
        return d.get('distance_m')
    m = re.search(r'dist_km=([\d.]+)', str(d.get('note') or ''))
    if m:
        try:
            return str(int(round(float(m.group(1)) * 1000)))
        except ValueError:
            pass
    return ''


def no_mark(d):
    """時間が 0（00:00:00）の記録＝走っていない（棄権など）。頁には 0:00 でなく『棄権』等と出し、ベスト・平均・合計に入れない（12-03 ChatGPT 5回目）。
    返り値＝出す字（走った記録なら ''）"""
    m = str(d.get('mark') or '').strip()
    if not m or time_to_sec(m) != 0:
        return ''
    note = str(d.get('note') or '').strip()
    return note if note in ('棄権', '途中棄権', '欠場', 'DNF', 'DNS') else '記録なし'


def _record_out(rid, d, names=None):
    r = _blank(RECORD_EXPECTED_HEADERS)
    pid = str(d.get('pid') or '')
    r.update({
        'record_id': rid, 'player_id': pid, 'race_id': d.get('race_id') or '',
        'date': d.get('date') or '', 'event': d.get('event') or '', 'section': str(d.get('section') or ''),
        'distance_m': _dist_m(d), 'time': no_mark(d) or d.get('mark') or '', 'time_sec': '' if no_mark(d) else (d.get('mark_sec') if d.get('mark_sec') is not None else ''),
        'is_pb': d.get('is_pb') or '', 'is_section_record': d.get('is_section_record') or '',
        'split_times_json': d.get('split_times_json') or '',
        'rank_in_section': d.get('rank_in_section') or _rank_text(d.get('rank')),
        'memo': '' if no_mark(d) and no_mark(d) == str(d.get('note') or '').strip() else (d.get('note') or ''), 'created_at': d.get('created_at') or '', 'updated_at': d.get('updated_at') or '',
        'player_name': d.get('player_name') or ((names or {}).get(pid, '')),
        'race_name': d.get('meet') or '', 'race_type': d.get('race_type') or guess_race_type(d),
        'event_label': norm_event(d.get('event') or d.get('section')),
        'team_record_id': d.get('team_record_id') or '',
        'year': d.get('year') or '', 'src': d.get('src') or '',
    })
    r['row_index'] = rid
    return r


def _rank_text(v):
    s = str(v or '').strip()
    return s[:-2] if s.endswith('.0') else s


def _visible(d):
    return not d.get('dup_of') and not _is_true(d.get('is_deleted'))


def _names():
    return {i: _player_out(i, d)['name'] for i, d in _players_snap.get().items()}


def get_all_records():
    """アプリの選手の記録（二つ目・消した物を除く）"""
    names = _names()
    return [_record_out(i, d, names) for i, d in _records_snap.get().items() if _visible(d)]


def get_records_by_player(player_id):
    pid = str(player_id)
    p = _players_snap.get().get(pid)
    names = _names()
    if p and _is_own(p):
        docs = [(i, d) for i, d in _records_snap.get().items() if str(d.get('pid')) == pid]
    else:
        docs = store.where_eq('records', 'pid', pid)  # ほかのチームの選手＝その人の分だけ読む
    out = [_record_out(i, d, names) for i, d in docs if _visible(d)]
    # 『年別ベスト（大会・日付なし）』の行は、同じ種目・同じタイムで日付の在る行が在れば出さない（二重に見える）
    dated = {(r['event_label'], _short_time(r['time'])) for r in out if r['date']}
    out = [r for r in out if r['date'] or r['race_name'] or (r['event_label'], _short_time(r['time'])) not in dated]
    # 新しい順・日付の無い行は後ろ
    out.sort(key=lambda r: str(r['date'] or ''), reverse=True)
    # 同じ種目・同じタイムが2日以内に2行（前の表と陸連で日付が1日ずれた写し）＝陸連の方を残す
    keep = []
    for r in out:
        twin = next((k for k in keep if k['event_label'] == r['event_label'] and r['time'] and k['time'] == r['time']
                     and r['date'] and k['date'] and _days_apart(k['date'], r['date']) <= 2), None)
        if twin is None:
            keep.append(r)
        elif r.get('src') == 'jaaf' and twin.get('src') != 'jaaf':
            keep[keep.index(twin)] = r
    return keep


def _days_apart(a, b):
    try:
        return abs((datetime.strptime(str(a)[:10], '%Y-%m-%d') - datetime.strptime(str(b)[:10], '%Y-%m-%d')).days)
    except ValueError:
        return 99


def get_records_by_team_record(team_record_id):
    filtered = [r for r in get_all_records() if str(r.get('team_record_id')) == str(team_record_id)]
    return sorted(filtered, key=lambda x: int(x.get('section') or 0) if str(x.get('section') or '0').isdigit() else 999)


def _sec_num(s):
    import unicodedata
    m = re.fullmatch(r'第?(\d+)区?', unicodedata.normalize('NFKC', str(s or '')).strip())
    return int(m.group(1)) if m else None


def _race_day(race_name):
    """『山形県縦断駅伝競走大会 ３日目』→ 3（日の札が無い＝None）"""
    import unicodedata
    m = re.search(r'(\d)日目', unicodedata.normalize('NFKC', str(race_name or '')))
    return int(m.group(1)) if m else None


def _race_base(race_name):
    import unicodedata
    v = unicodedata.normalize('NFKC', str(race_name or ''))
    return re.sub(r'\s*\d日目\s*$', '', v).strip()


def get_team_record_legs(record, race=None):
    """チーム記録の詳細の区間の記録。
      チーム記録の番号（team_record_id）が付いた記録＝そのまま（番号は根拠つきで台本が書く＝team_link_basis・12-03 穴のまとめ5回目）
      県縦断＝公式の区間の表（自チーム・その回・その日）
    その場で推し量らない（12-03 版00056 の合計で分ける推し量りは 2023 山新杯 A を誤った）。
    返り値＝{'legs': [...], 'how': 'link'|'kenjudan'|'', 'sum_sec': int|None, 'total_sec': int|None}"""
    from services import ekiden_data
    tid = str(record.get('team_record_id') or '')
    race_name = (race or {}).get('race_name') or ''
    total_sec = time_to_sec(record.get('total_time')) if record.get('total_time') else None
    total_sec = int(total_sec) if total_sec else None
    out = {'legs': [], 'how': '', 'sum_sec': None, 'total_sec': total_sec}

    linked = get_records_by_team_record(tid)
    # 県縦断は公式の表を先に（記録の追加で1区だけ番号を付けた時、公式の全区が1区に置き換わらないように・12-03）
    kj = '県縦断' in race_name and record.get('edition') and ekiden_data.own_team_legs(record.get('edition'), _race_day(race_name))
    if linked and not kj:
        def _s(v):
            s = time_to_sec(v) if v else None
            return int(s) if s else None
        out.update(legs=[dict(r, sec=_s(r.get('time'))) for r in linked], how='link')
    elif kj:
        ids = {}
        for p in get_all_players():
            ids.setdefault(p.get('name'), []).append(str(p.get('id')))
        legs = []
        for r in ekiden_data.own_team_legs(record.get('edition'), _race_day(race_name)):
            info = ekiden_data.leg_info(record.get('edition'), r['kukan'])
            km = info.get('km')
            pid = ids.get(r['name'], [])
            legs.append({
                'section': str(r['kukan']), 'player_id': pid[0] if len(pid) == 1 else '', 'player_name': r['name'],
                'time': r['time'], 'sec': r['sec'], 'rank_in_section': r['rank'],
                'distance_m': str(int(round(float(km) * 1000))) if km and str(km).replace('.', '', 1).isdigit() else '',
                'route': info.get('route') or '',
            })
        if legs:
            out.update(legs=legs, how='kenjudan')
    out['legs'] = sorted(out['legs'], key=lambda x: (_sec_num(x.get('section')) or 999, x.get('sec') or 0))
    if out['how'] in ('kenjudan', 'link') and out['legs']:
        secs = [x.get('sec') for x in out['legs']]
        if all(secs):
            out['sum_sec'] = int(sum(secs))
    return out


def _record_fields(player_id, event, time, memo, date, race_id, distance_km, section, rank_in_section,
                   player_name, race_name, race_type, is_pb, is_section_record):
    distance_m = ''
    if distance_km:
        try:
            distance_m = str(int(round(float(distance_km) * 1000)))
        except ValueError:
            distance_m = str(distance_km)
    return {
        'pid': str(player_id), 'event': event, 'mark': time, 'mark_sec': time_to_sec(time),
        'note': memo, 'date': date, 'year': str(date or '')[:4], 'race_id': race_id, 'distance_m': distance_m,
        'section': section, 'rank_in_section': rank_in_section, 'rank': rank_in_section,
        'player_name': player_name, 'meet': race_name, 'race_type': race_type,
        'is_pb': is_pb, 'is_section_record': is_section_record,
    }


def add_record(player_id, event, time, memo='', date=None, race_id='', distance_km='',
               time_sec='', is_pb=False, is_section_record=False,
               section='', rank_in_section='', player_name='', race_name='', race_type='',
               team_record_id='', team_link_basis=''):
    if date is None:
        date = datetime.now().strftime('%Y-%m-%d')
    rid = 'app-' + uuid.uuid4().hex[:16]
    doc = _record_fields(player_id, event, time, memo, date, race_id, distance_km, section, rank_in_section,
                         player_name, race_name, race_type, is_pb, is_section_record)
    doc.update({'rid': rid, 'team_record_id': team_record_id, 'team_link_basis': team_link_basis if team_record_id else '',
                'src': 'app', 'src_key': rid, 'dup_of': '',
                'wind': '', 'round': '', 'official': '', 'is_deleted': False})
    _write_new(_records_snap, 'records', rid, doc)
    return rid


def update_record(row_index, date, player_id, event, time, memo='', race_id='', distance_km='',
                  time_sec='', is_pb=False, is_section_record=False,
                  section='', rank_in_section='', player_name='', race_name='', race_type='',
                  team_record_id='', team_link=None):
    """team_link＝(番号, 根拠)＝付け替える時だけ渡す（('', '') で外す）。渡さなければ番号はそのまま。"""
    rid = str(row_index)
    fields = _record_fields(player_id, event, time, memo, date, race_id, distance_km, section, rank_in_section,
                            player_name, race_name, race_type, is_pb, is_section_record)
    if team_record_id:
        fields['team_record_id'] = team_record_id
    if team_link is not None:
        fields['team_record_id'], fields['team_link_basis'] = team_link
    _write_update(_records_snap, 'records', rid, fields)
    return True


def delete_record(row_index):
    """論理削除"""
    _write_update(_records_snap, 'records', str(row_index), {'is_deleted': True})
    return True


def get_record_by_row(row_index):
    rid = str(row_index)
    d = _records_snap.get().get(rid) or store.get('records', rid)
    if not d:
        return None
    r = _record_out(rid, d, _names())
    r['time'], r['memo'] = d.get('mark') or '', d.get('note') or ''  # 編集の頁は元の値のまま（『棄権』の見せ方を保存に混ぜない）
    try:
        r['distance_km'] = str(float(r['distance_m']) / 1000) if r['distance_m'] else ''
    except ValueError:
        r['distance_km'] = ''
    return r


# ============ 統計 ============

def get_team_statistics():
    players = get_all_players()
    records = get_all_records()
    stats = {'total_players': len(players), 'total_records': len(records),
             'groups': {}, 'recent_records': [], 'event_counts': {}}
    stats['unassigned'] = 0
    for player in players:
        affiliation = player.get('affiliation')
        if not affiliation:  # 未入力は円に入れない（入っている人だけで描く）
            stats['unassigned'] += 1
            continue
        stats['groups'][affiliation] = stats['groups'].get(affiliation, 0) + 1
    for record in records:
        event = norm_event(record.get('event')) or ('駅伝' if record.get('race_type') == '駅伝' else '不明')
        stats['event_counts'][event] = stats['event_counts'].get(event, 0) + 1
    stats['recent_records'] = sorted(records, key=lambda x: str(x.get('date', '')), reverse=True)[:10]
    return stats


# 種目の名前の揺れを1つに揃える（統計・自己ベストで使う。記録そのものは書き換えない）
EVENT_ALIASES = {'HF': 'ハーフ', 'ハーフマラソン': 'ハーフ', 'M': 'フル', 'マラソン': 'フル', 'フルマラソン': 'フル',
                 '3000sc': '3000mSC', '3000SC': '3000mSC', '3.0km': '3km', '5.0km': '5km', '6.0km': '6km', '8.0km': '8km',
                 '10.0km': '10km'}
PB_ORDER = ['800m', '1500m', '3000m', '5000m', '10000m', '3000mSC', '3km', '5km', '10km', 'ハーフ', 'フル']


def _leg(r):
    """駅伝の区間の番号（数字の時だけ）。陸連の結果は section に種目名が入っている＝区間ではない"""
    s = str(r.get('section') or '').strip()
    return s if s.isdigit() else ''


def norm_event(ev):
    ev = str(ev or '').strip()
    return EVENT_ALIASES.get(ev, ev)


def guess_race_type(d):
    """race_type が空の記録の種類を、区・種目・大会名から読む（書き換えない＝出す時だけ）"""
    sec = str(d.get('section') or '').strip()
    meet = str(d.get('meet') or '')
    ev = norm_event(d.get('event') or sec)
    if sec.isdigit() or '駅伝' in meet:
        return '駅伝'
    if ev in ('ハーフ', 'フル', 'ロードレース') or ev.endswith('km') or 'マラソン' in meet or 'ロード' in meet:
        return 'ロード'
    if re.fullmatch(r'\d+m(SC|H)?', ev):
        return 'トラック'
    return ''


def _short_time(t):
    """00:16:56 → 16:56／01:15:06 → 1:15:06（見せ方だけ）"""
    t = str(t or '')
    parts = t.split(':')
    if len(parts) == 3 and parts[0].isdigit():
        h = int(parts[0])
        return f"{h}:{parts[1]}:{parts[2]}" if h else f"{int(parts[1])}:{parts[2]}" if parts[1].isdigit() else t
    return t


def get_personal_bests(player_id):
    """種目ごとの一番速い記録（駅伝の区間・その他は外す）。並びは PB_ORDER、無い種目は後ろ。"""
    pbs = {}
    for record in get_records_by_player(player_id):
        event = norm_event(record.get('event'))
        t, date = record.get('time', ''), record.get('date', '')
        if not event or event in ('その他', 'ロードレース') or _leg(record):
            continue
        sec = time_to_sec(t)
        if sec != '' and sec > 0 and (event not in pbs or sec < pbs[event]['_sec']):
            pbs[event] = {'time': t, 'date': date, '_sec': sec, 'race': str(record.get('race_name') or '')}
    order = {e: i for i, e in enumerate(PB_ORDER)}
    out = {}
    for ev in sorted(pbs, key=lambda e: (order.get(e, 99), e)):
        v = pbs[ev]
        out[ev] = {'time': _short_time(v['time']), 'date': v['date'], 'race': v['race']}  # 大会名＝どこで出した記録か（穴のまとめ7回目 9）
    return out



def get_season_form(player_id, today=None):
    """今の調子：今年度（4月から）の種目ごとの一番と、直近3本（駅伝の区間も入れる）。"""
    today = today or datetime.now()
    fy = today.year if today.month >= 4 else today.year - 1
    fy_start = f"{fy}-04-01"
    recs = [r for r in get_records_by_player(player_id) if re.match(r'\d{4}-\d{2}-\d{2}', str(r.get('date', '')))]
    bests = {}
    for r in recs:
        if r['date'] < fy_start or _leg(r):
            continue
        ev = norm_event(r.get('event'))
        sec = time_to_sec(r.get('time'))
        if not ev or ev in ('その他', 'ロードレース') or sec == '' or sec <= 0:
            continue
        if ev not in bests or sec < bests[ev]['_sec']:
            bests[ev] = {'time': _short_time(r.get('time')), 'date': r['date'], '_sec': sec, 'race': str(r.get('race_name') or '')}
    order = {e: i for i, e in enumerate(PB_ORDER)}
    season = {ev: {'time': bests[ev]['time'], 'date': bests[ev]['date'], 'race': bests[ev]['race']}  # 大会名（穴のまとめ8回目 3）
              for ev in sorted(bests, key=lambda e: (order.get(e, 99), e))}
    recent = []
    for r in sorted(recs, key=lambda r: r['date'], reverse=True):
        if time_to_sec(r.get('time')) in ('', 0):
            continue
        label = f"{_leg(r)}区" if _leg(r) else (norm_event(r.get('event')) or '')
        recent.append({'date': r['date'], 'race_name': str(r.get('race_name') or ''), 'label': label,
                       'time': _short_time(r.get('time'))})
        if len(recent) >= 3:
            break
    return {'fy': fy, 'season': season, 'recent': recent}

def get_player_stats(player_id):
    """選手成績統計（12-03 D20）：種目ごとに 本数・登録内の一番・年度ごとの一番（推移）・直近5本（差は出さない＝kota 12-09）。
    ★『自己ベスト』とは名乗らない＝アプリの記録は陸連の分が 2025 年から"""
    recs = [r for r in get_records_by_player(player_id) if re.match(r'\d{4}-\d{2}-\d{2}', str(r.get('date', '')))]
    by = {}
    for r in sorted(recs, key=lambda r: r['date']):
        ev = norm_event(r.get('event'))
        sec = time_to_sec(r.get('time'))
        if _leg(r) or not ev or ev in ('その他', 'ロードレース') or sec == '' or sec <= 0:
            continue
        km = re.fullmatch(r'(\d+(?:\.\d+)?)km', ev)
        m = re.fullmatch(r'(\d+)m', ev)
        dist = float(km.group(1)) * 1000 if km else (float(m.group(1)) if m else None)
        by.setdefault(dist or ev, []).append({'date': r['date'], 'race_name': str(r.get('race_name') or ''),
                                      'time': _short_time(r.get('time')), '_sec': sec, 'ev': ev,
                                      'kind': 'ロード' if km else ('トラック' if m else '')})

    # 同じ距離のトラックとロード（10000m と 10km 等）は1つのタブ（kota 12-12『同じでいい。グラフだって色分けすればいい』）
    order = {e: i for i, e in enumerate(PB_ORDER)}
    def _ev_name(k):
        evs = []
        for x in sorted(by[k], key=lambda x: x['kind'] != 'トラック'):
            if x['ev'] not in evs:
                evs.append(x['ev'])
        return evs
    out = []
    for key in sorted(by, key=lambda k: (min(order.get(e, 99) for e in _ev_name(k)), str(k))):
        runs = by[key]
        evs = _ev_name(key)
        ev = '・'.join(evs)
        mixed = len({x['kind'] for x in runs}) > 1
        best = min(runs, key=lambda x: x['_sec'])
        fys = {}
        for x in runs:
            fy = int(x['date'][:4]) if int(x['date'][5:7]) >= 4 else int(x['date'][:4]) - 1
            if fy not in fys or x['_sec'] < fys[fy]['_sec']:
                fys[fy] = x
        last5 = []
        for i in range(len(runs) - 1, max(-1, len(runs) - 6), -1):
            x = runs[i]
            last5.append({'date': x['date'], 'race_name': x['race_name'], 'time': x['time'],
                          'is_best': x is best, 'kind': x['kind'] if mixed else ''})
        out.append({'event': ev, 'pace_event': evs[0], 'mixed': mixed, 'n': len(runs), 'best': best['time'], 'best_date': best['date'],
                    'best_race': best['race_name'], 'best_kind': best['kind'] if mixed else '',
                    'by_fy': [{'fy': fy, 'time': fys[fy]['time']} for fy in sorted(fys)],
                    'series': [{'d': x['date'], 's': round(x['_sec'], 2), 'r': x['race_name'], 'k': x['kind'] if mixed else ''} for x in runs],  # 折れ線（穴のまとめ3回目 18）・k＝トラック/ロード（色分け）
                    'last5': last5})
    return out

# ============ ホーム（チームの最近）============

def get_home_data(today=None):
    """チームの最近：最近のレース（大会ごとにだれが何分）・自己ベスト更新・今年の数。"""
    today = today or datetime.now()
    recs = [r for r in get_all_records() if re.match(r'\d{4}-\d{2}-\d{2}', str(r.get('date', '')))]

    def ev_of(r):
        ev = norm_event(r.get('event'))
        if _leg(r) or not ev or ev in ('その他', 'ロードレース'):
            return ''
        return ev

    # ★自己ベストは名乗らない＝アプリの記録は陸連の分が 2025 年から（それより前の記録が無い）。
    # 代わりに「その年度の一番」＝年度（4月から）・同じ種目の中で一番速い記録（12-03 C14：年ではなく年度に揃えた）
    def fy_of(d):
        return int(d[:4]) if int(d[5:7]) >= 4 else int(d[:4]) - 1

    best, runs = {}, {}
    for r in recs:
        ev = ev_of(r)
        sec = time_to_sec(r.get('time'))
        if not ev or sec == '' or sec <= 0:
            continue
        k = (str(r.get('player_id')), ev, fy_of(r['date']))
        if k not in best or sec < best[k]:
            best[k] = sec
        runs[k] = runs.get(k, 0) + 1

    def is_best(r):
        ev = ev_of(r)
        sec = time_to_sec(r.get('time'))
        if not ev or sec == '' or sec <= 0:
            return False
        return sec == best.get((str(r.get('player_id')), ev, fy_of(r['date'])))

    def pb_flag(r):  # 大会の欄の印＝その年度・その種目の一番（1本だけの人も＝ホームの『選手の今年度ベスト』の欄の代わり・kota 12-11）
        return 'SB' if is_best(r) else ''

    groups = {}
    for r in recs:
        name = str(r.get('race_name') or '').strip() or '（大会名なし）'
        g = groups.setdefault((r['date'], name), {'date': r['date'], 'race_name': name, 'entries': []})
        label = f"{_leg(r)}区" if _leg(r) else (norm_event(r.get('event')) or '')
        g['entries'].append({'player_id': r.get('player_id'), 'player_name': r.get('player_name') or '',
                             'label': label, 'time': _short_time(r.get('time')), 'pb': pb_flag(r),
                             'group': player_group(get_player_by_id(r.get('player_id')) or {}, fy_of(r['date'])),
                             'rank': r.get('rank_in_section') or '', '_sec': time_to_sec(r.get('time')) or 0})
    for g in groups.values():
        g['entries'].sort(key=lambda e: (e['label'], e['_sec']))
    recent = sorted(groups.values(), key=lambda g: (g['date'], g['race_name']), reverse=True)[:60]  # 区分の札で切り替える＝多めに取る（見せるのは札ごとに10件＋もっと見る）
    for g in recent:
        g['groups'] = ' '.join(sorted({e['group'] for e in g['entries']}))

    fy = fy_of(today.strftime('%Y-%m-%d'))
    if not any(fy_of(r['date']) == fy for r in recs):  # 年度の初めで0件なら前の年度を出す
        fy -= 1
    # 年度のベスト（12-03 C13：1本だけの人も出す）。前の1本・前年度の一番との差は出さない（kota 12-09『無駄に情報を増やしている』）
    pb_updates, seen = [], set()
    for r in sorted(recs, key=lambda r: r['date'], reverse=True):
        if fy_of(r['date']) != fy or not is_best(r):
            continue
        pid, ev = str(r.get('player_id')), ev_of(r)
        if (pid, ev) in seen:  # 同じ記録が2本（同じ秒）なら新しい方だけ
            continue
        seen.add((pid, ev))
        pb_updates.append({'date': r['date'], 'player_id': r.get('player_id'), 'player_name': r.get('player_name') or '',
                           'event': ev, 'time': _short_time(r.get('time')),
                           'race_name': str(r.get('race_name') or ''), 'group': player_group(get_player_by_id(r.get('player_id')) or {}, fy)})
        if len(pb_updates) >= 400:  # 区分の札で切り替える＝年度の分は全部取る（見せるのは札ごとに5件＋もっと見る）
            break

    this_year = [r for r in recs if fy_of(r['date']) == fy]
    counts = {'year': str(fy), 'races': len({(r['date'], r.get('race_name')) for r in this_year}),
              'runners': len({str(r.get('player_id')) for r in this_year}), 'records': len(this_year)}
    # ホームの一覧＝チームとして出た大会と個人のレースを日付で混ぜる（kota 12-11『混ぜていい』・上に社会人／実業団／学生／すべての札）
    feed = [dict(x, kind='team') for x in team_recent_activity(n=10)] + [dict(g, kind='race') for g in recent]
    feed.sort(key=lambda x: x['date'], reverse=True)
    return {'recent': recent, 'pb_updates': pb_updates, 'counts': counts, 'feed': feed}


# ============ ホームの線（kota 12-04『案のとおりでオーケー』＝ChatGPT 相談の C 案）============
# ホームの上＝南陽・東置賜として出た大会（所属を問わず全員）。個人の年度ベストは一般社会人をはじめに出し、
# 実業団・学生は札で切り替える（名簿104名はそのまま）。区分は所属の字から推し量る＝名簿の欄は書き換えない。
JITSUGYODAN = ('NDソフト', 'デンソー', '第一貨物')  # 置賜の実業団（12-04 時点の名簿に出る物）
_STUDENT_AFF = re.compile(r'(高|中|大|大院|高専)(\s*\d年)?$')
_STUDENT_YEARS = {'高': 3, '中': 6, '大': 4, '大院': 2, '高専': 5}  # その大会の年からこの年数たてば卒業＝社会人に数える


def player_group(p, fy):
    """ホームの札の区分＝'社会人'・'実業団'・'学生'・'助っ人'"""
    if '助っ人' in str(p.get('category') or ''):
        return '助っ人'
    aff = str(p.get('affiliation') or '').strip()
    m = re.fullmatch(r'(.+?)（(\d{4})年の大会(?:・同じ名前から)?）', aff)
    name, year = (m.group(1), int(m.group(2))) if m else (aff, None)
    name = name.strip()
    if name.startswith(JITSUGYODAN):
        return '実業団'
    sm = _STUDENT_AFF.search(name)
    if sm:
        if year is None or fy - year < _STUDENT_YEARS.get(sm.group(1), 4):
            return '学生'
    return '社会人'


KUBUN = ('社会人', '大学生', '高校生', '中学生')  # 選手名簿の区分（kota 12-11）＋名簿に居ない人は『名簿外』


def player_kubun(p, fy):
    """選手名簿の区分＝所属の字から推し量る（名簿の欄は書き換えない）"""
    g = player_group(p, fy)
    if g != '学生':
        return '社会人'  # 実業団も社会人に混ぜる（1人しか居ない・kota 12-11）
    aff = re.sub(r'（\d{4}年の大会.*?）$', '', str(p.get('affiliation') or '').strip()).strip()
    m = _STUDENT_AFF.search(aff)
    k = m.group(1) if m else '大'
    return '中学生' if k == '中' else ('高校生' if k in ('高', '高専') else '大学生')


def team_recent_activity(n=4):
    """南陽・東置賜として出た大会（チーム記録）の新しい順。区の記録に名の在る人の数も"""
    out = []
    trs = [t for t in get_all_team_records() if str(t.get('category') or '') == '南陽・東置賜' and str(t.get('date') or '')[:4].isdigit()]
    seen = {}
    for t in sorted(trs, key=lambda t: str(t.get('date') or ''), reverse=True):
        r = get_race_by_id(t.get('race_id')) or {}
        name = r.get('race_name') or str(t.get('race_id') or '')
        dm = re.search(r'\s*([１２３123])日目$', name)
        base = name[:dm.start()] if dm else name
        key = (base, str(t.get('edition') or ''), str(t.get('team_name') or '').strip())
        if dm and key in seen:  # 県縦断＝3日を1行にまとめ、日ごとの順位を並べる
            e = seen[key]
            e['date_from'] = str(t.get('date') or '')[:10]
            e['days'].insert(0, {'day': '１２３123'.index(dm.group(1)) % 3 + 1, 'rank': str(t.get('rank') or '').strip()})
            continue
        if len(out) >= n:
            continue
        e = {'id': t.get('team_record_id'), 'date': str(t.get('date') or '')[:10], 'date_from': '', 'edition': t.get('edition') or '',
             'race_name': base, 'race_id': t.get('race_id'), 'team': key[2],
             'total_time': '' if dm else _short_time(t.get('total_time')), 'rank': '' if dm else str(t.get('rank') or '').strip(),
             'total_teams': str(t.get('total_teams') or '').strip(), 'days': []}
        e['link'] = '/team_record/%s' % e['id']
        if dm:  # 県縦断＝日ごとの記録ではなく大会の頁へ
            pr = next((x for x in get_all_races() if x.get('race_name') == base), None)
            e['link'] = '/ekiden/%s' % pr['race_id'] if pr else e['link']
        if dm:
            e['days'].append({'day': '１２３123'.index(dm.group(1)) % 3 + 1, 'rank': str(t.get('rank') or '').strip()})
            seen[key] = e
        out.append(e)
    return out

# ============ Masters ============

def get_all_masters():
    saved = [dict(_blank(MASTERS_EXPECTED_HEADERS), **{k: v for k, v in d.items() if not k.startswith('_')})
             for d in _live(_snaps['masters']).values()]
    have = {d.get('type') for d in _snaps['masters'].get().values()}  # 消した物も数える（全部消したら初めの値も出さない）
    for t, names in DEFAULT_MASTERS.items():
        if t not in have:
            saved += [{'type': t, 'code': n, 'name': n, 'sort_order': i + 1, 'memo': '初めの値'} for i, n in enumerate(names)]
    return saved


def get_masters_by_type(master_type):
    filtered = [m for m in get_all_masters() if m.get('type') == master_type]

    def order(x):
        try:
            return int(x.get('sort_order', 0) or 0)
        except ValueError:
            return 0
    return sorted(filtered, key=order)


def get_master_choices(master_type):
    return [(m.get('code', ''), m.get('name', '')) for m in get_masters_by_type(master_type)]


def _master_id(master_type, code):
    return f"{master_type}__{code}".replace('/', '_')


def add_master(master_type, code, name, sort_order=0, memo=''):
    snap = _snaps['masters']
    mid = _master_id(master_type, code)
    doc = {'type': master_type, 'code': code, 'name': name, 'sort_order': sort_order, 'memo': memo, 'is_deleted': False}
    if mid in snap.get():
        _write_update(snap, 'masters', mid, doc)
    else:
        # 初めの値を使っていた種別は、初めの値も一緒に入れる（足した途端に他が消えないように）
        if not any(d.get('type') == master_type for d in _live(snap).values()):
            for i, n in enumerate(DEFAULT_MASTERS.get(master_type, [])):
                did = _master_id(master_type, n)
                if did != mid and did not in snap.get():
                    _write_new(snap, 'masters', did, {'type': master_type, 'code': n, 'name': n,
                                                      'sort_order': i + 1, 'memo': '初めの値', 'is_deleted': False})
        _write_new(snap, 'masters', mid, doc)


def delete_master(master_type, code):
    snap = _snaps['masters']
    mid = _master_id(master_type, code)
    if mid not in snap.get():
        # 初めの値を消す時は、その種別の初めの値を全部入れてから消す印を付ける
        if code in DEFAULT_MASTERS.get(master_type, []):
            add_master(master_type, code, code, DEFAULT_MASTERS[master_type].index(code) + 1, '初めの値')
        else:
            return False
    _write_update(snap, 'masters', mid, {'is_deleted': True})
    return True


# ============ Races ============

def get_all_races():
    """大会。Firestore の races に無くても、チーム記録が指す race_id は名前を付けて出す。"""
    races = {}
    for i, d in _live(_snaps['races']).items():
        r = dict(_blank(RACES_EXPECTED_HEADERS), **{k: v for k, v in d.items() if not k.startswith('_')})
        r['race_id'] = d.get('race_id') or i
        r['row_index'] = r['race_id']
        races[r['race_id']] = r
    for d in _live(_snaps['team_records']).values():
        rid = d.get('race_id')
        if rid and rid not in races:
            name = re.sub(r'^第\s*\d+\s*回\s*', '', str(d.get('見出しなし') or '')) or rid
            races[rid] = dict(_blank(RACES_EXPECTED_HEADERS), race_id=rid, race_name=name, type='駅伝',
                              memo='チーム記録から', row_index=rid)
    return sorted(races.values(), key=lambda r: str(r['race_id']))


def get_races_from_records():
    records = get_all_records()
    race_dict = {}
    for record in records:
        race_name = str(record.get('race_name', '')).strip()
        if not race_name:
            continue
        if race_name not in race_dict:
            race_dict[race_name] = {'race_name': race_name, 'race_type': record.get('race_type', ''),
                                    'date': record.get('date', ''), 'records': [], 'player_names': set()}
        rd = race_dict[race_name]
        rd['records'].append(record)
        if str(record.get('date', '')) > str(rd['date']):
            rd['date'] = record.get('date', '')
        if record.get('player_name'):
            rd['player_names'].add(record['player_name'])
    races = [{'race_name': n, 'race_type': d['race_type'], 'date': d['date'],
              'record_count': len(d['records']), 'player_count': len(d['player_names']),
              'player_names': list(d['player_names']), 'records': d['records']} for n, d in race_dict.items()]
    races.sort(key=lambda x: str(x['date']), reverse=True)
    return races


def get_race_by_id(race_id):
    for race in get_all_races():
        if str(race.get('race_id')) == str(race_id):
            return race
    return None


def get_section_results(race_name, section):
    players = {p['id']: p for p in get_all_players()}
    section_records = []
    race_date = race_type = distance_m = ''
    for record in get_all_records():
        if str(record.get('race_name', '')).strip() == race_name and str(record.get('section', '')).strip() == section:
            record['player'] = players.get(str(record.get('player_id', '')), {})
            section_records.append(record)
            race_date = race_date or record.get('date', '')
            race_type = race_type or record.get('race_type', '')
            distance_m = distance_m or record.get('distance_m', '')

    def sort_key(r):
        rank = str(r.get('rank_in_section', ''))
        if rank.isdigit():
            return (0, int(rank), str(r.get('time', 'ZZZ')))
        return (1, 999, str(r.get('time', 'ZZZ')))
    section_records.sort(key=sort_key)
    return {'race_name': race_name, 'section': section, 'date': race_date, 'race_type': race_type,
            'distance_m': distance_m, 'records': section_records, 'record_count': len(section_records)}


def add_race(race_name, short_name='', location='', race_type='', section_count='', importance='', memo=''):
    snap = _snaps['races']
    existing = list(snap.get().keys()) + [r['race_id'] for r in get_all_races()]
    new_id = _next_id('RAC', existing)
    _write_new(snap, 'races', new_id, {'race_id': new_id, 'race_name': race_name, 'short_name': short_name,
                                       'location': location, 'type': race_type, 'section_count': section_count,
                                       'importance': importance, 'memo': memo, 'is_deleted': False})
    return new_id


def update_race(race_id, race_name, short_name='', location='', race_type='', section_count='', importance='', memo=''):
    snap = _snaps['races']
    fields = {'race_id': race_id, 'race_name': race_name, 'short_name': short_name, 'location': location,
              'type': race_type, 'section_count': section_count, 'importance': importance, 'memo': memo,
              'is_deleted': False}
    if str(race_id) in snap.get():
        _write_update(snap, 'races', race_id, fields)
    else:
        _write_new(snap, 'races', race_id, fields)  # チーム記録から作った大会を、初めて保存する
    return True


def delete_race(race_id):
    snap = _snaps['races']
    if str(race_id) not in snap.get():
        return False
    _write_update(snap, 'races', race_id, {'is_deleted': True})
    return True


# ============ TeamRecords ============

def _team_record_out(i, d):
    r = dict(_blank(TEAM_RECORDS_EXPECTED_HEADERS), **{k: v for k, v in d.items() if not k.startswith('_')})
    r['team_record_id'] = d.get('team_record_id') or i
    r['row_index'] = r['team_record_id']
    if not r.get('total_time_sec') and r.get('total_time'):
        s = time_to_sec(r['total_time'])
        r['total_time_sec'] = int(s) if s != '' else ''
    if not r.get('race_name'):
        r['race_name'] = d.get('見出しなし') or ''
    return r


def _is_heading_row(d):
    """前の表の見出しが1行 記録として入っている（日付の欄が『開催日』など）＝出さない"""
    day = str(d.get('date') or '').strip()
    return bool(day) and not day[:1].isdigit()


def get_all_team_records():
    return [_team_record_out(i, d) for i, d in sorted(_live(_snaps['team_records']).items()) if not _is_heading_row(d)]


def get_team_record_by_id(team_record_id):
    for r in get_all_team_records():
        if str(r.get('team_record_id')) == str(team_record_id):
            return r
    return None


def add_team_record(race_id, edition='', date='', total_time='', total_time_sec='', rank='', total_teams='', category='', team_name='', memo=''):
    snap = _snaps['team_records']
    new_id = _next_id('TR', snap.get().keys())
    _write_new(snap, 'team_records', new_id, {
        'team_record_id': new_id, '_id': new_id, 'race_id': race_id, 'edition': edition, 'date': date,
        'total_time': total_time, 'total_time_sec': total_time_sec, 'rank': rank, 'total_teams': total_teams,
        'category': category, 'team_name': team_name, 'memo': memo, 'is_deleted': False})
    return new_id


def update_team_record(team_record_id, race_id, edition='', date='', total_time='', total_time_sec='', rank='', total_teams='', category='', team_name='', memo=''):
    snap = _snaps['team_records']
    if str(team_record_id) not in snap.get():
        return False
    _write_update(snap, 'team_records', team_record_id, {
        'race_id': race_id, 'edition': edition, 'date': date, 'total_time': total_time,
        'total_time_sec': total_time_sec, 'rank': rank, 'total_teams': total_teams,
        'category': category, 'team_name': team_name, 'memo': memo})
    return True


def delete_team_record(team_record_id):
    snap = _snaps['team_records']
    if str(team_record_id) not in snap.get():
        return False
    _write_update(snap, 'team_records', team_record_id, {'is_deleted': True})
    return True


# ============ Events（カレンダー）============

def get_all_events():
    out = []
    for i, d in _live(_snaps['events']).items():
        r = dict(_blank(EVENTS_EXPECTED_HEADERS), **{k: v for k, v in d.items() if not k.startswith('_')})
        r['event_id'] = d.get('event_id') or i
        r['row_index'] = r['event_id']
        out.append(r)
    return sorted(out, key=lambda x: (str(x.get('date', '')), str(x.get('start_time', ''))))


def get_events_by_month(year, month):
    month_prefix = f"{year}-{month:02d}"
    return [e for e in get_all_events() if str(e.get('date', '')).startswith(month_prefix)]


def get_event_by_id(event_id):
    for e in get_all_events():
        if str(e.get('event_id')) == str(event_id):
            return e
    return None


def add_event(date, event_type, title, start_time='', end_time='', location='', memo=''):
    snap = _snaps['events']
    new_id = _next_id('EVT', snap.get().keys())
    _write_new(snap, 'events', new_id, {'event_id': new_id, 'date': date, 'event_type': event_type, 'title': title,
                                        'start_time': start_time, 'end_time': end_time, 'location': location,
                                        'memo': memo, 'is_deleted': False})
    return new_id


def update_event(event_id, date, event_type, title, start_time='', end_time='', location='', memo=''):
    snap = _snaps['events']
    if str(event_id) not in snap.get():
        return False
    _write_update(snap, 'events', event_id, {'date': date, 'event_type': event_type, 'title': title,
                                             'start_time': start_time, 'end_time': end_time,
                                             'location': location, 'memo': memo})
    return True


def delete_event(event_id):
    snap = _snaps['events']
    if str(event_id) not in snap.get():
        return False
    _write_update(snap, 'events', event_id, {'is_deleted': True})
    return True


# ============ PracticeLogs（練習日誌）============

def get_all_practice_logs():
    out = []
    for i, d in _live(_snaps['practice_logs']).items():
        r = dict(_blank(PRACTICE_LOGS_EXPECTED_HEADERS), **{k: v for k, v in d.items() if not k.startswith('_')})
        r['log_id'] = d.get('log_id') or i
        r['row_index'] = r['log_id']
        out.append(r)
    return sorted(out, key=lambda x: str(x.get('date', '')), reverse=True)


def get_practice_log_by_id(log_id):
    for log in get_all_practice_logs():
        if str(log.get('log_id')) == str(log_id):
            return log
    return None


def get_practice_log_by_date(date):
    for log in get_all_practice_logs():
        if log.get('date') == date:
            return log
    return None


def add_practice_log(date, title, content='', weather='', temperature='', participants='', memo='', menu_data='', report='',
                     place='', meeting=''):
    snap = _snaps['practice_logs']
    new_id = _next_id('LOG', snap.get().keys())
    _write_new(snap, 'practice_logs', new_id, {
        'log_id': new_id, 'date': date, 'title': title, 'content': content, 'menu_data': menu_data,
        'weather': weather, 'temperature': temperature, 'participants': participants, 'memo': memo,
        'report': _norm_report(report), 'place': (place or '').strip(), 'meeting': _norm_report(meeting),
        'is_deleted': False})
    return new_id


def update_practice_log(log_id, date, title, content='', weather='', temperature='', participants='', memo='', menu_data=None, report=None,
                        place=None, meeting=None):
    snap = _snaps['practice_logs']
    if str(log_id) not in snap.get():
        return False
    fields = {'date': date, 'title': title, 'content': content, 'weather': weather,
              'temperature': temperature, 'participants': participants, 'memo': memo}
    if menu_data is not None:
        fields['menu_data'] = menu_data
    # 欄が無い書き込み（古い画面など）は、その欄を消さない
    if report is not None:
        fields['report'] = _norm_report(report)
    if place is not None:
        fields['place'] = place.strip()
    if meeting is not None:
        fields['meeting'] = _norm_report(meeting)
    _write_update(snap, 'practice_logs', log_id, fields)
    return True


def merge_practice_logs(keep_id, other_id):
    """同じ日の日誌2件を1つにする：other の中身を keep へ足し、other を消す（is_deleted）。
    題は keep が空・数字だけなら other の題。本文・メモは両方を改行でつなぐ。メニューは並べる。
    天候・気温は keep が空なら other。参加人数は多い方。日付が違えば何もしない。"""
    import json as _json
    keep, other = get_practice_log_by_id(keep_id), get_practice_log_by_id(other_id)
    if not keep or not other or str(keep_id) == str(other_id) or keep.get('date') != other.get('date'):
        return False

    def _t(v):
        v = str(v or '').strip()
        return '' if v.isdigit() else v

    def _join(a, b):
        a, b = str(a or '').strip(), str(b or '').strip()
        return a + chr(10) + b if a and b and a != b else (a or b)

    def _menus(v):
        try:
            return list((_json.loads(v) if v else {}).get('menus') or [])
        except Exception:
            return []

    def _num(v):
        try:
            return int(float(str(v).strip()))
        except Exception:
            return 0
    n = max(_num(keep.get('participants')), _num(other.get('participants')))
    fields = {
        'title': _t(keep.get('title')) or _t(other.get('title')) or str(keep.get('title') or ''),
        'content': _join(keep.get('content'), other.get('content')),
        'memo': _join(keep.get('memo'), other.get('memo')),
        'report': _join_report(keep.get('report'), other.get('report')),
        'meeting': _join_report(keep.get('meeting'), other.get('meeting')),
        'place': keep.get('place') or other.get('place') or '',
        'menu_data': _json.dumps({'menus': _menus(keep.get('menu_data')) + _menus(other.get('menu_data'))}, ensure_ascii=False),
        'weather': keep.get('weather') or other.get('weather') or '',
        'temperature': keep.get('temperature') or other.get('temperature') or '',
        'participants': str(n) if n else '',
        'merged_from': str(other_id),
    }
    snap = _snaps['practice_logs']
    _write_update(snap, 'practice_logs', str(keep_id), fields)
    _write_update(snap, 'practice_logs', str(other_id), {'is_deleted': True, 'merged_into': str(keep_id)})
    return True


def _norm_report(t):
    # 改行を揃え、行末の空白と前後の空行を落とす（同じ文を2度入れても1つにするため）
    lines = [ln.rstrip() for ln in str(t or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')]
    return '\n'.join(lines).strip('\n')


def _join_report(a, b):
    a, b = _norm_report(a), _norm_report(b)
    if not b or b in a:
        return a
    if not a or a in b:
        return b
    return a + '\n\n' + b


def add_practice_report(date, text, weather='', temperature='', field='report', place=''):
    """練習の報告の文（LINE に送る文）を、その日の練習日誌へ原文のまま入れる（kota 12-12『テキストが正本・アプリは取り込む』）。
    その日の日誌が在ればそこへ足す（同じ文は2度入れない）。無ければ題『練習会』で作る。返り値＝(log_id, 'new'|'added'|'same'|'empty')
    field='meeting' は練習前の打ち合わせ（録音の文字起こしから書いた要点・12-13）。"""
    if field not in ('report', 'meeting'):
        raise ValueError(field)
    text = _norm_report(text)
    if not date or not text:
        return None, 'empty'
    log = get_practice_log_by_date(date)
    if not log:
        return add_practice_log(date, '練習会', weather=weather or '', temperature=temperature or '', place=place or '',
                                **{field: text}), 'new'
    old = _norm_report(log.get(field))
    joined = _join_report(old, text)
    fields = {}
    if joined != old:
        fields[field] = joined
    if place and not log.get('place'):
        fields['place'] = place
    if weather and not log.get('weather'):
        fields['weather'] = weather
    if temperature and not log.get('temperature'):
        fields['temperature'] = temperature
    if fields:
        _write_update(_snaps['practice_logs'], 'practice_logs', str(log['log_id']), fields)
    return log['log_id'], ('added' if field in fields else 'same')


def add_practice_menu(date, menu):
    """その日の練習日誌のメニューに1つ足す（組ごとの記録・12-13）。同じ組・同じ名前のメニューは置き換える。無ければ日誌を作る。"""
    import json as _json
    log = get_practice_log_by_date(date)
    if not log:
        log_id = add_practice_log(date, '練習会', menu_data=_json.dumps({'menus': [menu]}, ensure_ascii=False))
        return log_id, 'new'
    try:
        menus = list((_json.loads(log.get('menu_data') or '{}')).get('menus') or [])
    except Exception:
        menus = []
    key = (menu.get('group'), menu.get('name'))
    how = 'replaced' if any((m.get('group'), m.get('name')) == key for m in menus) else 'added'
    menus = [m for m in menus if (m.get('group'), m.get('name')) != key] + [menu]
    menus.sort(key=lambda m: str(m.get('group') or 'Z'))
    _write_update(_snaps['practice_logs'], 'practice_logs', str(log['log_id']),
                  {'menu_data': _json.dumps({'menus': menus}, ensure_ascii=False)})
    return log['log_id'], how


def delete_practice_log(log_id):
    snap = _snaps['practice_logs']
    if str(log_id) not in snap.get():
        return False
    _write_update(snap, 'practice_logs', log_id, {'is_deleted': True})
    return True


# ============ Attendance（出欠）============
# 文書 ID＝{日付}_{選手ID}（同じ日・同じ人は1件＝直す時は上書き。消す＝is_deleted）

def get_all_attendance():
    out = []
    for i, d in _live(_snaps['attendance']).items():
        r = dict(_blank(ATTENDANCE_EXPECTED_HEADERS), **{k: v for k, v in d.items() if not k.startswith('_')})
        r['attendance_id'] = i
        r['row_index'] = i
        out.append(r)
    return out


def get_attendance_by_date(date):
    return [a for a in get_all_attendance() if a.get('date') == date]


def get_attendance_by_player(player_id):
    return [a for a in get_all_attendance() if str(a.get('player_id')) == str(player_id)]


def get_player_attendance_rate(player_id):
    attendance = get_attendance_by_player(player_id)
    if not attendance:
        return None
    present = len([a for a in attendance if a.get('status') == '出席'])
    return round(present / len(attendance) * 100, 1)


def add_attendance(date, player_id, status, memo=''):
    snap = _snaps['attendance']
    aid = f"{date}_{player_id}"
    fields = {'date': date, 'player_id': str(player_id), 'status': status, 'memo': memo, 'is_deleted': False}
    if aid in snap.get():
        _write_update(snap, 'attendance', aid, fields)
    else:
        _write_new(snap, 'attendance', aid, fields)
    return aid


def add_attendance_bulk(date, attendance_list):
    for att in attendance_list:
        add_attendance(date, att['player_id'], att['status'], att.get('memo', ''))


def merge_attendance_by_date(date, sets, clears, guests, orig_guests):
    """その日の出欠を、この人が変えた所だけ書く（2人が同時に入れても相手の分を消さない）。
    sets＝[{player_id, status}]（変えた人）・clears＝[player_id]（未回答に戻した人）。
    助っ人は、読み込んだ時から誰も変えていなければ渡された物に揃える。変わっていたら（ほかの人が足した）
    名前の無い分だけ後ろに足す（消さない）。返す＝助っ人がぶつかったか"""
    cur = get_attendance_by_date(date)
    by_pid = {str(a.get('player_id')): a for a in cur}
    for pid in clears:
        a = by_pid.get(str(pid))
        if a:
            _write_update(_snaps['attendance'], 'attendance', a['attendance_id'], {'is_deleted': True})
    add_attendance_bulk(date, sets)
    cur_g = [a for a in cur if str(a.get('player_id', '')).startswith('GUEST_')]
    sig = sorted(f"{a.get('memo', '')}:{a.get('status', '')}" for a in cur_g)
    if sig == sorted(x for x in orig_guests if x):
        keep = {str(g['player_id']) for g in guests}
        for a in cur_g:
            if str(a.get('player_id')) not in keep:
                _write_update(_snaps['attendance'], 'attendance', a['attendance_id'], {'is_deleted': True})
        add_attendance_bulk(date, guests)
        return False
    have = {a.get('memo', '') for a in cur_g}
    nxt = 1 + max([int(str(a.get('player_id'))[6:]) for a in cur_g if str(a.get('player_id'))[6:].isdigit()] or [-1])
    for g in guests:
        if g.get('memo', '') not in have:
            add_attendance(date, f'GUEST_{nxt}', g['status'], g.get('memo', ''))
            nxt += 1
    return True


def update_attendance_by_date(date, attendance_list):
    """その日の出欠を、渡された物に揃える（渡されなかった人は消した印）"""
    keep = {str(a['player_id']) for a in attendance_list}
    for a in get_attendance_by_date(date):
        if str(a.get('player_id')) not in keep:
            _write_update(_snaps['attendance'], 'attendance', a['attendance_id'], {'is_deleted': True})
    add_attendance_bulk(date, attendance_list)


# ============ 県縦断駅伝（services/ekiden_data.py）============
from services.ekiden_data import (  # noqa: E402
    get_ekiden_legs, filter_ekiden_pace_data, get_ekiden_teams, get_ekiden_editions,
    get_ekiden_section_results, get_team_edition_sections, get_team_section_all_editions,
    get_section_history,
)
