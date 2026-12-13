import os
import io
import csv
import json
import calendar
from datetime import datetime, timedelta
import hmac
import time as _time
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, Response, session, g, make_response
from services import sheet_api

app = Flask(__name__)

# ============ ログイン（2026-11-28・11-29 選手ごとの4桁）============
# 入り方は2段：
#   門＝チームのパスワード（TEAM_PASSWORD）か招待リンク（/join/<合言葉>）＝見るだけ（role=team）
#   その内側で、名簿から自分を選んで4桁の数字（services/pins.py）＝足す・直す（role=player）
#   管理者＝ADMIN_PASSWORD（非常口）か、kota さんが管理者に指名した選手＝全部（消す・選手の追加・数字の発行）
# ★値は環境変数（Cloud Run は Secret Manager）。コードにも画面にも出さない。無ければ起動しない。
def _required_env(name):
    v = os.environ.get(name, '')
    if not v:
        raise RuntimeError(f'環境変数 {name} が無い（ログインに要る）')
    return v

app.secret_key = _required_env('SECRET_KEY')
TEAM_PASSWORD = _required_env('TEAM_PASSWORD')
ADMIN_PASSWORD = _required_env('ADMIN_PASSWORD')
from services import pins, store as _store
pins.init(app.secret_key)
# LOGIN_OFF=1 の間はパスワード無しで誰でも全部できる（kota 11-28「いったんからにして」）。
# ★session には書かない＝戻した時に、その間に開いた人が管理者のまま残らない。
# ★ただし数字の発行（pins_*）は LOGIN_OFF でも本物の管理者だけ。
LOGIN_OFF = os.environ.get('LOGIN_OFF', '') == '1'
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_INSECURE', '') != '1',
    PERMANENT_SESSION_LIFETIME=timedelta(days=400),  # 一度入れれば入ったまま（ブラウザの上限が400日・開くたびに延びる）
)

# ログイン無しで開ける所。★駅伝ペース分析（pace_analysis と api_*）も今はログインの内側
# （第70回の選手名・所属が出るため）。公開に戻すなら、その4つをここへ足すだけ。
PUBLIC_ENDPOINTS = {'login', 'logout', 'static', 'health', 'join'}
# 門の内側なら（見るだけでも）開ける所＝自分の名前で入る画面
GATE_ENDPOINTS = {'login_me'}
# 管理者だけの所（GET でも）
ADMIN_ENDPOINTS = {'masters', 'export_players', 'export_records', 'pins_admin'}
# 選手（4桁で入った人）が書ける所。★ここに無い書き込みは管理者だけ（消す・選手の追加・マスタ・数字の発行）
PLAYER_WRITE = {'record_add', 'record_edit', 'race_add', 'race_edit', 'team_record_add', 'team_record_section_add',
                'event_add', 'event_edit', 'practice_log_add', 'practice_log_edit', 'practice_log_report', 'practice_log_meeting', 'practice_log_menu_add', 'attendance_save',
                'player_edit'}  # player_edit は自分の頁だけ
REAL_ADMIN_ONLY = {'pins_admin', 'pins_issue', 'pins_revoke', 'pins_set_admin'}
_fails = []  # 門のパスワードの失敗（全体で数える＝送り元の名乗りは偽れるため。Cloud Run は1台で動かす）
MAX_FAILS = 20  # 10分に20回まちがえたら、10分 だれも入れない（入っている人はそのまま）


def _pw_mark(role):
    """パスワードの指紋。パスワードを替えたら、前のパスワードで入っていた人は入り直しになる。"""
    pw = ADMIN_PASSWORD if role == 'admin' else TEAM_PASSWORD
    return hmac.new(app.secret_key.encode('utf-8'), (role + ':' + pw).encode('utf-8'), 'sha256').hexdigest()[:16]


def _invite_token():
    """招待リンクの合言葉。TEAM_PASSWORD を替えると変わる。"""
    return hmac.new(app.secret_key.encode('utf-8'), ('invite:' + TEAM_PASSWORD).encode('utf-8'), 'sha256').hexdigest()[:24]


def _who():
    """今の人（session を確かめた後の値）＝(role, pid, is_admin)。role は None/team/player/admin"""
    role = session.get('role')
    if role in ('team', 'admin'):
        if session.get('pw') != _pw_mark(role):
            return None, '', False
        return role, '', role == 'admin'
    if role == 'player':
        pid = session.get('pid', '')
        v = pins.version(pid)
        if not v or session.get('pv') != v:
            return None, '', False
        return 'player', pid, pins.is_admin(pid)
    return None, '', False


def _writer_label():
    """書いた人として記録に残す名前（選手ID／admin-pw／login-off）"""
    from flask import has_request_context
    if not has_request_context():
        return ''
    role, pid, _adm = _who()
    if role == 'player':
        return pid
    if role == 'admin':
        return 'admin-pw'
    return 'login-off' if LOGIN_OFF else (role or '')


_store.WHO = _writer_label


def _is_write(endpoint):
    return (request.method not in ('GET', 'HEAD', 'OPTIONS')
            or endpoint in ADMIN_ENDPOINTS
            or endpoint.endswith('_add') or endpoint.endswith('_edit'))


def _player_may(endpoint, pid):
    if endpoint not in PLAYER_WRITE:
        return False
    if endpoint == 'player_edit':
        return (request.view_args or {}).get('player_id') == pid
    return True


def _back():
    ref = request.referrer or ''
    return redirect(ref if ref.startswith(request.host_url) else '/')


@app.before_request
def _login_gate():
    ep = request.endpoint or ''
    if ep in PUBLIC_ENDPOINTS:
        return None
    role, pid, adm = _who()
    if role is None and session.get('role'):
        session.clear()
    g.role, g.pid, g.is_admin = role, pid, adm
    if ep in REAL_ADMIN_ONLY:
        if adm:
            return None
        flash('数字の発行は管理者だけです', 'warning')
        return redirect(url_for('login', next=request.path, admin=1))
    if LOGIN_OFF:
        return None
    if role is None:
        if request.path.startswith('/api/'):
            return jsonify({'error': 'login required'}), 401
        return redirect(url_for('login', next=request.full_path if request.query_string else request.path))
    if ep in GATE_ENDPOINTS or not _is_write(ep) or adm:
        return None
    if role == 'player':
        if _player_may(ep, pid):
            return None
        flash('この操作は管理者だけです', 'warning')
        return _back()
    # 見るだけの人が書こうとした
    if ep in PLAYER_WRITE:
        flash('書くには、自分の名前と4桁の数字で入ってください', 'info')
        return redirect(url_for('login_me', next=request.path))
    flash('この操作には管理者のパスワードが要ります', 'warning')
    return redirect(url_for('login', next=request.path, admin=1))


@app.context_processor
def _inject_role():
    role, pid, adm = getattr(g, 'role', None), getattr(g, 'pid', ''), getattr(g, 'is_admin', False)
    me = ''
    if pid:
        me = (sheet_api.get_player_by_id(pid) or {}).get('name', '') or pid
    label = {'admin': '管理者', 'team': '見るだけ', 'player': me + ('（管理者）' if adm else '')}.get(role, '')
    if LOGIN_OFF:
        return {'user_role': 'admin', 'is_admin': True, 'login_off': True, 'me_pid': pid, 'me_label': label, 'real_admin': adm}
    return {'user_role': role, 'is_admin': adm, 'login_off': False, 'me_pid': pid, 'me_label': label, 'real_admin': adm}


def _norm_pw(s):
    import unicodedata
    return unicodedata.normalize('NFKC', s or '').strip()


def _safe_next(nxt):
    if not nxt or not nxt.startswith('/') or nxt.startswith('//') or chr(92) in nxt:
        return '/'
    return nxt


@app.route('/login', methods=['GET', 'POST'])
def login():
    nxt = _safe_next(request.values.get('next', '/'))
    if request.method == 'POST':
        now = _time.time()
        _fails[:] = [t for t in _fails if now - t < 600]
        if len(_fails) >= MAX_FAILS:
            flash('間違いが続いたので10分止めています', 'danger')
            return render_template('login.html', next=nxt), 429
        # 全角・前後の空白・貼り付けた改行で外れないよう揃える（11-28 kota の Chrome で4回とも外れた）
        pw = _norm_pw(request.form.get('password', ''))
        role = None
        if hmac.compare_digest(pw.encode('utf-8'), _norm_pw(ADMIN_PASSWORD).encode('utf-8')):
            role = 'admin'
        elif hmac.compare_digest(pw.encode('utf-8'), _norm_pw(TEAM_PASSWORD).encode('utf-8')):
            role = 'team'
        if role:
            session.clear()
            session.permanent = True
            session['role'] = role
            session['pw'] = _pw_mark(role)
            return redirect(nxt)
        _fails.append(now)
        flash('パスワードが違います', 'danger')
    return render_template('login.html', next=nxt, want_admin=request.args.get('admin'))


@app.route('/join/<token>')
def join(token):
    """招待リンク＝チームのパスワードの代わり（見るだけ）。★合言葉が違えば何も言わずログインへ"""
    if hmac.compare_digest(str(token).encode('utf-8'), _invite_token().encode('utf-8')):
        if _who()[0] is None:
            session.clear()
            session.permanent = True
            session['role'] = 'team'
            session['pw'] = _pw_mark('team')
        return redirect(url_for('login_me'))
    return redirect(url_for('login'))


def _roster_with_pin():
    docs = pins.all_docs()
    ok = {i for i, d in docs.items() if d.get('h') and not d.get('revoked')}
    return [p for p in sheet_api.get_all_players() if p.get('id') in ok]


@app.route('/login/me', methods=['GET', 'POST'])
def login_me():
    """名簿から自分を選んで4桁の数字（門の内側だけ＝名簿は門の外に出さない。LOGIN_OFF の間は門が無い）"""
    nxt = _safe_next(request.values.get('next', '/'))
    if request.method == 'POST':
        pid = request.form.get('player_id', '')
        pin = _norm_pw(request.form.get('pin', ''))
        lk = pins.locked(pid)
        if lk:
            flash('間違いが続いたので、しばらく止めています' + ('（この名前）' if lk == 'one' else ''), 'danger')
            return render_template('login_me.html', players=_roster_with_pin(), next=nxt, sel=pid), 429
        d = pins.check(pid, pin) if (len(pin) == 4 and pin.isdigit()) else None
        if d:
            pins.clear_fails(pid)
            session.clear()
            session.permanent = True
            session['role'] = 'player'
            session['pid'] = pid
            session['pv'] = d.get('v')
            return redirect(nxt)
        pins.fail(pid)
        flash('名前か数字が違います', 'danger')
        return render_template('login_me.html', players=_roster_with_pin(), next=nxt, sel=pid)
    return render_template('login_me.html', players=_roster_with_pin(), next=nxt, sel=getattr(g, 'pid', ''))


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ============ 4桁の数字の発行（管理者だけ）============

def _render_pins(new_pin=None, new_pid=''):
    docs = pins.all_docs()
    rows = []
    for p in sheet_api.get_all_players():
        d = docs.get(p.get('id')) or {}
        rows.append({'id': p.get('id'), 'name': p.get('name'), 'status': p.get('status', ''),
                     'has_pin': bool(d.get('h')) and not d.get('revoked'), 'set_at': d.get('set_at', ''),
                     'admin': bool(d.get('admin'))})
    invite = request.host_url.rstrip('/') + url_for('join', token=_invite_token())
    resp = make_response(render_template('pins.html', rows=rows, invite=invite, new_pin=new_pin, new_pid=new_pid,
                                         new_name=next((r['name'] for r in rows if r['id'] == new_pid), '')))
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@app.route('/pins')
def pins_admin():
    return _render_pins()


@app.route('/pins/<player_id>/issue', methods=['POST'])
def pins_issue(player_id):
    if not sheet_api.get_player_by_id(player_id):
        flash('選手が見つかりません', 'warning')
        return redirect(url_for('pins_admin'))
    pin = pins.issue(player_id, _writer_label())
    return _render_pins(new_pin=pin, new_pid=player_id)


@app.route('/pins/<player_id>/revoke', methods=['POST'])
def pins_revoke(player_id):
    pins.revoke(player_id, _writer_label())
    flash('数字を取り消しました（その人の端末は外れます）', 'success')
    return redirect(url_for('pins_admin'))


@app.route('/pins/<player_id>/admin', methods=['POST'])
def pins_set_admin(player_id):
    pins.set_admin(player_id, request.form.get('on') == '1', _writer_label())
    flash('管理者の指名を変えました', 'success')
    return redirect(url_for('pins_admin'))


@app.route('/health')  # ★/healthz は Cloud Run が横取りする
def health():
    return 'ok ' + datetime.now().strftime('%Y-%m-%d %H:%M')

# ============ カスタムJinja2フィルター ============

import re

@app.template_filter('st')
def short_time_filter(t):
    """タイムの見せ方を揃える：00:23:17→23:17／01:05:57→1:05:57（14:32.50 などはそのまま）"""
    return sheet_api._short_time(t)


@app.template_filter('ku')
def section_label_filter(s):
    """区の見せ方を揃える：4→4区／４区→4区（数字でない物はそのまま）"""
    import unicodedata
    v = unicodedata.normalize('NFKC', str(s or '')).strip()
    m = re.fullmatch(r'第?(\d+)区?', v)
    return f"{int(m.group(1))}区" if m else v


@app.template_filter('aff_at')
def aff_at_filter(player, date):
    """その回の所属だけを返す（穴のまとめ6回目 7）。
    記録から入れた『NDソフト（2019年の大会）』は 2019 年の回にだけ出す。今の所属（aff_now）は今年の回にだけ出す。
    ★どの回の所属か分からない時は出さない（別の年の所属を過去の回に出さない）"""
    if not player:
        return ''
    m = re.match(r'(\d{4})', str(date or ''))
    if not m:
        return ''
    year = m.group(1)
    aff = str(player.get('affiliation') or '').strip()
    t = re.fullmatch(r'(.+?)（(\d{4})年の大会(?:・同じ名前から)?）', aff)
    if t:
        return t.group(1) if t.group(2) == year else ''
    import datetime as _dt
    return aff if aff and year == str(_dt.date.today().year) else ''


@app.template_filter('aff_pick')
def aff_pick_filter(player):
    """選ぶ欄に添える短い所属：今の所属／分からなければ『米沢工高・2015年』"""
    if not player:
        return ''
    aff = str(player.get('affiliation') or '').strip()
    t = re.fullmatch(r'(.+?)（(\d{4})年の大会(?:・同じ名前から)?）', aff)
    if t and not sheet_api._STUDENT_AFF.search(t.group(1).strip()):  # 年を添えるのは学生だけ（kota 12-11）
        return t.group(1).strip()
    return f"{t.group(1)}・{t.group(2)}年" if t else aff


@app.template_filter('memo_parts')
def memo_parts_filter(memo):
    """記録のメモを（字, 出典の URL の並び）に分ける＝長い URL は『出典』の入口に畳む（穴のまとめ3回目 12）。
    『（2026-11-29 kota 確認）』のような入れた時の覚え書きも頁には出さない（編集の頁には全部残る）"""
    s = str(memo or '')
    urls = re.findall(r'https?://[^\s（）()]+', s)
    t = re.sub(r'https?://[^\s（）()]+', ' ', s)
    t = re.sub(r'（[^（）]*(?:kota|確認|確定)[^（）]*）', '', t)
    t = re.sub(r'\s+', ' ', t).strip(' ／/・:：')
    return t, urls


@app.template_filter('race_sources')
def race_sources_filter(records):
    """大会の頁の出典＝記録のメモの URL を重ねずに並べる（名前は『陸協の公式結果』『インスタの投稿』の短い形）"""
    out, seen = [], set()
    for r in records or []:
        t, urls = memo_parts_filter(r.get('memo'))
        for u in urls:
            if u in seen:
                continue
            seen.add(u)
            if '公式' in t:
                label = '公式の結果'
            elif '写真' in t:
                label = '結果表の写真'
            elif 'インスタ' in t or 'instagram' in u:
                label = 'インスタの投稿'
            elif 'Facebook' in t or 'facebook' in u:
                label = 'Facebook の投稿'
            elif re.search(r'\bX\b', t) or 'x.com' in u or 'twitter' in u:
                label = 'X の投稿'
            else:
                label = '結果'
            out.append((label, u))
    total = {}
    for l, _ in out:
        total[l] = total.get(l, 0) + 1
    n, named = {}, []
    for l, u in out:  # 同じ名前が並ぶ時は番号を付ける
        n[l] = n.get(l, 0) + 1
        named.append((l + (str(n[l]) if total[l] > 1 else ''), u))
    return named[:8]


@app.template_filter('ekiden_leg')
def ekiden_leg_filter(record):
    """駅伝の区の見せ方を揃える＝『4区 亀岡~高畠』（区の番号と区間名が別の欄に入っているので両方を出す・穴のまとめ12-03 C15）"""
    import unicodedata
    sec = section_label_filter(record.get('section'))
    ev = str(record.get('event') or '').strip()
    evn = unicodedata.normalize('NFKC', ev)
    if re.fullmatch(r'第?\d+区?', evn):
        sec, ev = sec or section_label_filter(ev), ''
    if re.fullmatch(r'[\d.]+\s*(k?m)?', evn) and record.get('distance_m'):
        ev = ''  # 距離は横に別に出る
    if ev in ('駅伝', sec):
        ev = ''
    return ' '.join(x for x in (sec, ev) if x) or '区は不明'


@app.template_filter('parse_distance_km')
def parse_distance_km(value):
    """距離文字列をkm単位の数値に変換するフィルター

    対応形式:
    - "5.8km" → 5.8
    - "5800m" → 5.8
    - "5800" (数値のみ、メートル想定) → 5.8
    - 5800 (数値) → 5.8
    """
    if value is None or value == '':
        return None

    value_str = str(value).strip().lower()

    # 数値部分を抽出
    match = re.match(r'^([\d.]+)\s*(km|m)?$', value_str)
    if not match:
        return None

    try:
        num = float(match.group(1))
        unit = match.group(2)

        if unit == 'km':
            return round(num, 2)
        elif unit == 'm':
            return round(num / 1000, 2)
        else:
            # 単位なしの場合、100より大きければメートル、それ以下ならkm
            if num > 100:
                return round(num / 1000, 2)
            else:
                return round(num, 2)
    except (ValueError, TypeError):
        return None


@app.template_filter('calc_pace')
def calc_pace(time_str, distance_m):
    """タイムと距離から1km平均ペースを計算するフィルター

    Args:
        time_str: タイム文字列 (mm:ss または hh:mm:ss)
        distance_m: 距離（単位付き文字列対応: "5.8km", "5800m", "5800"）

    Returns:
        平均ペース文字列 (例: "3:45") または None
    """
    if not time_str or not distance_m:
        return None

    # 距離をkmに変換
    distance_km = parse_distance_km(distance_m)
    if not distance_km or distance_km <= 0:
        return None

    # タイムを秒に変換
    try:
        parts = time_str.split(':')
        if len(parts) == 3:
            total_seconds = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        elif len(parts) == 2:
            total_seconds = int(parts[0]) * 60 + float(parts[1])
        else:
            return None
    except (ValueError, TypeError):
        return None

    if total_seconds <= 0:
        return None

    # 1kmあたりの秒数を計算
    pace_seconds = total_seconds / distance_km

    # mm:ss形式に変換
    pace_minutes = int(pace_seconds // 60)
    pace_secs = int(pace_seconds % 60)

    return f"{pace_minutes}:{pace_secs:02d}"


def event_km(ev):
    """種目の名から距離（km）を読む＝『5000m』『10km』『ハーフ』『フル』。障害・ハードル・1km 未満は出さない"""
    import unicodedata
    e = unicodedata.normalize('NFKC', str(ev or '')).strip().lower()
    if e in ('ハーフ', 'ハーフマラソン'):
        return 21.0975
    if e in ('フル', 'マラソン', 'フルマラソン'):
        return 42.195
    m = re.fullmatch(r'([\d.]+)\s*マイル', e)
    if m:
        return float(m.group(1)) * 1.609344
    m = re.fullmatch(r'([\d.]+)\s*(km|m)', e)
    if not m:
        return None
    try:
        km = float(m.group(1)) / (1000 if m.group(2) == 'm' else 1)
    except ValueError:
        return None
    return km if km >= 1 else None


@app.template_filter('km_pace')
def km_pace_filter(time_str, distance_m=None, event=None):
    """1kmあたりのペース（kota 12-09『キロ平均ペースを書いたほうがよっぽど建設的』）。
    距離の欄が空なら種目の名から読む。距離が分からない物（駅伝の区の多く）は出さない"""
    if distance_m:
        return calc_pace(str(time_str or ''), distance_m)
    km = event_km(event)
    return calc_pace(str(time_str or ''), str(km) + 'km') if km else None


# メモのうち、記録の出どころ・照合の覚え書き（インスタ・陸協・結果表の写真・直し…）は一覧に出さない（kota 12-09『誰がそんな情報を知りたいのか』）
_MEMO_SRC = re.compile(r'インスタ|Facebook|X @|@\S|投稿|写真|陸協|公式|照合|直し|時間を|時間＝|出典|kota|確認|確定|年別ベスト|\.jpg')


@app.template_filter('memo_show')
def memo_show_filter(memo):
    """一覧に出すメモの字＝『決勝』『区新』『関門オーバー』のような、その走りの短い一言だけ。URL・出どころ・照合の覚え書きは出さない（編集の頁には全部残る）"""
    t = memo_parts_filter(memo)[0]
    parts = [p.strip() for p in re.split(r'[／/]', t) if p.strip()]
    return '・'.join(p for p in parts if len(p) <= 10 and not _MEMO_SRC.search(p) and not p.isascii())


# ============ 選手一覧 (ホーム) ============

@app.route("/")
def home():
    """ホーム＝チームの最近（kota 11-29：選手が見て気持ちが上がる）"""
    try:
        # 次の予定（カレンダーの今日から先・3件・穴のまとめ3回目 11）
        today = datetime.now().strftime('%Y-%m-%d')
        try:
            upcoming = [e for e in sheet_api.get_all_events() if str(e.get('date') or '') >= today][:3]
        except Exception:
            upcoming = []
        return render_template("home.html", home=sheet_api.get_home_data(), upcoming=upcoming, today=today)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('home.html', home={'recent': [], 'pb_updates': [], 'feed': [], 'counts': {'year': '', 'races': 0, 'runners': 0, 'records': 0}})


@app.route("/players")
def index():
    """選手一覧画面"""
    try:
        all_players = sheet_api.mark_recent(sheet_api.get_all_players())

        # チームの人（sheet_api.TEAM_MEMBERS）とほかに分ける＝ほかは「ほかの人も出す」で出す
        active_players = [p for p in all_players if p['recent']]  # 現役・休止の札は外した（kota 12-11『機能していない』）
        inactive_players = [p for p in all_players if p not in active_players]

        # 区分＝社会人・実業団・大学生・高校生・中学生（所属の字から）＋名簿外（kota 12-11）
        fy = datetime.now().year if datetime.now().month >= 4 else datetime.now().year - 1
        for p in active_players:
            p['kubun'] = sheet_api.player_kubun(p, fy)
        for p in inactive_players:
            p['kubun'] = '名簿外'
        categories = list(sheet_api.KUBUN)

        # ソートパラメータ
        sort_by = request.args.get('sort', 'name')
        if sort_by == 'name':  # 五十音（読み＝kana）
            active_players = sorted(active_players, key=sheet_api.kana_key)
            inactive_players = sorted(inactive_players, key=sheet_api.kana_key)
        elif sort_by == 'category':
            active_players = sorted(active_players, key=lambda x: x.get('category', ''))
            inactive_players = sorted(inactive_players, key=lambda x: x.get('category', ''))
        elif sort_by == 'pb_5000m':
            active_players = sorted(active_players, key=lambda x: x.get('pb_5000m', '') or 'ZZZ')
            inactive_players = sorted(inactive_players, key=lambda x: x.get('pb_5000m', '') or 'ZZZ')

        # 表示モード
        view_mode = request.args.get('view', 'card')

        return render_template('index.html',
                               players=active_players,
                               inactive_players=inactive_players,
                               categories=categories,
                               sort_by=sort_by,
                               view_mode=view_mode)
    except Exception as e:
        flash(f'データの取得に失敗しました: {str(e)}', 'danger')
        return render_template('index.html', players=[], inactive_players=[], categories=[], sort_by='name', view_mode='card')

# ============ 選手詳細 ============

def _fill_kenjudan_legs(records):
    """県縦断の記録で区間名・距離が空の物を、同じ回の区間の表から補う（穴のまとめ3回目 9）。元の記録は書き換えない"""
    import unicodedata
    from services import ekiden_data
    out = []
    for r in records:
        name = unicodedata.normalize('NFKC', str(r.get('race_name') or ''))
        sec = unicodedata.normalize('NFKC', str(r.get('section') or '')).strip()
        m = re.search(r'第(\d+)回', name)
        if '縦断' in name and m and sec.isdigit() and (not str(r.get('event') or '').strip() or not r.get('distance_m')):
            info = ekiden_data.leg_info(m.group(1), sec)
            if info:
                r = dict(r)
                if not str(r.get('event') or '').strip() and info.get('route'):
                    r['event'] = info['route']
                if not r.get('distance_m') and info.get('km'):
                    try:
                        r['distance_m'] = str(int(round(float(info['km']) * 1000)))
                    except ValueError:
                        pass
        out.append(r)
    return out


@app.route("/player/<player_id>")
def player_detail(player_id):
    """選手詳細画面"""
    try:
        player = sheet_api.get_player_by_id(player_id)
        if not player:
            flash('選手が見つかりません', 'warning')
            return redirect(url_for('index'))

        records = _fill_kenjudan_legs(sheet_api.get_records_by_player(player_id))
        records_json = json.dumps(records, ensure_ascii=False)
        personal_bests = sheet_api.get_personal_bests(player_id)
        form = sheet_api.get_season_form(player_id)
        # 今年度のベストと自己ベストの差は出さない（kota 12-09『計算できるから書きたいんだろうけれど…無駄に情報を増やしている』）

        return render_template('detail.html',
                               form=form,
                               player=player,
                               records=records,
                               records_json=records_json,
                               personal_bests=personal_bests)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('index'))

# ============ 選手追加 ============

@app.route("/player/add", methods=['GET', 'POST'])
def player_add():
    """選手追加画面"""
    if request.method == 'POST':
        try:
            name_sei = request.form.get('name_sei')
            name_mei = request.form.get('name_mei')
            registration_number = request.form.get('registration_number', '')
            affiliation = request.form.get('affiliation', '')
            category = request.form.get('category', '')
            status = request.form.get('status', '現役')
            role = request.form.get('role', '')
            grade = request.form.get('grade', '')
            birth_date = request.form.get('birth_date', '')
            pb_1500m = request.form.get('pb_1500m', '')
            pb_3000m = request.form.get('pb_3000m', '')
            pb_5000m = request.form.get('pb_5000m', '')
            pb_10000m = request.form.get('pb_10000m', '')
            pb_half = request.form.get('pb_half', '')
            pb_full = request.form.get('pb_full', '')
            comment = request.form.get('comment', '')

            sheet_api.add_player(name_sei, name_mei, affiliation, category, status, role, grade, birth_date,
                                pb_1500m, pb_3000m, pb_5000m, pb_10000m, pb_half, pb_full, comment, registration_number)
            flash(f'{name_sei} {name_mei}さんを登録しました', 'success')
            return redirect(url_for('index'))
        except Exception as e:
            flash(f'登録に失敗しました: {str(e)}', 'danger')

    category_list = sheet_api.get_master_choices('category_list')
    status_list = sheet_api.get_master_choices('status_list')
    grade_list = sheet_api.get_master_choices('grade_list')
    affiliation_list = sheet_api.get_master_choices('affiliation_list')
    role_list = sheet_api.get_master_choices('role_list')
    return render_template('player_add.html',
                           category_list=category_list,
                           status_list=status_list,
                           grade_list=grade_list,
                           affiliation_list=affiliation_list,
                           role_list=role_list)

# ============ 選手編集 ============

@app.route("/player/<player_id>/edit", methods=['GET', 'POST'])
def player_edit(player_id):
    """選手編集画面"""
    player = sheet_api.get_player_by_id(player_id)
    if not player:
        flash('選手が見つかりません', 'warning')
        return redirect(url_for('index'))

    if request.method == 'POST':
        try:
            name_sei = request.form.get('name_sei')
            name_mei = request.form.get('name_mei')
            registration_number = request.form.get('registration_number', '')
            affiliation = request.form.get('affiliation', '')
            category = request.form.get('category', '')
            status = request.form.get('status') or player.get('status') or '現役'  # 頁から札は外した＝前の値のまま
            role = request.form.get('role', '')
            grade = request.form.get('grade', '')
            birth_date = request.form.get('birth_date', '')
            pb_1500m = request.form.get('pb_1500m', '')
            pb_3000m = request.form.get('pb_3000m', '')
            pb_5000m = request.form.get('pb_5000m', '')
            pb_10000m = request.form.get('pb_10000m', '')
            pb_half = request.form.get('pb_half', '')
            pb_full = request.form.get('pb_full', '')
            comment = request.form.get('comment', '')
            photo_url = request.form.get('photo_url', '').strip()
            is_deleted = '1' if request.form.get('is_deleted') else ''

            sheet_api.update_player(player_id, name_sei, name_mei, affiliation, category, status, role, grade, birth_date,
                                   pb_1500m, pb_3000m, pb_5000m, pb_10000m, pb_half, pb_full, comment, registration_number, photo_url, is_deleted)
            flash(f'{name_sei} {name_mei}さんの情報を更新しました', 'success')
            return redirect(url_for('player_detail', player_id=player_id))
        except Exception as e:
            flash(f'更新に失敗しました: {str(e)}', 'danger')

    category_list = sheet_api.get_master_choices('category_list')
    status_list = sheet_api.get_master_choices('status_list')
    grade_list = sheet_api.get_master_choices('grade_list')
    affiliation_list = sheet_api.get_master_choices('affiliation_list')
    role_list = sheet_api.get_master_choices('role_list')
    return render_template('player_edit.html',
                           player=player,
                           category_list=category_list,
                           status_list=status_list,
                           grade_list=grade_list,
                           affiliation_list=affiliation_list,
                           role_list=role_list)


# ============ 記録登録 ============

@app.route("/api/record_check")
def api_record_check():
    """登録の前に：同じ人の同じ日の記録（重複の見張り・12-03 穴B9）"""
    pid, date = request.args.get('player_id', ''), request.args.get('date', '')
    out = []
    if pid and date:
        for r in sheet_api.get_records_by_player(pid):
            if str(r.get('date') or '')[:10] == date[:10]:
                ev = r.get('event') or (f"{r.get('section')}区" if str(r.get('section') or '').isdigit() else r.get('event_label'))
                out.append({'event': ev, 'time': r.get('time'),
                            'race_name': r.get('race_name')})
    return jsonify({'same_day': out})


@app.route("/api/team_record_choices")
def api_team_record_choices():
    """記録の追加・編集：その日のチーム記録（駅伝の区をどのチームの記録に繋ぐか・12-03）"""
    date = (request.args.get('date') or '')[:10]
    return jsonify({'choices': [t for t in _team_record_choices() if t['date'] == date]})


def _race_name_choices():
    """大会名の候補＝登録済みの大会＋チームの記録に出てくる大会名（新しい順・同じ名前は1つ）"""
    race_names = []
    try:
        seen = set()
        for r in sheet_api.get_all_races():
            n = str(r.get('race_name') or '').strip()
            if n and n not in seen:
                seen.add(n); race_names.append(n)
        for r in sorted(sheet_api.get_all_records(), key=lambda r: str(r.get('date') or ''), reverse=True):
            n = str(r.get('race_name') or '').strip()
            if n and n not in seen:
                seen.add(n); race_names.append(n)
            if len(race_names) >= 150:
                break
    except Exception:
        pass
    return race_names


def _team_record_choices():
    """記録の追加・編集で駅伝の区間を繋ぐチーム記録の選び欄（日付の在る物・新しい順）"""
    out = []
    try:
        for t in sheet_api.get_all_team_records():
            day = str(t.get('date') or '').strip().replace('/', '-')
            if not day[:1].isdigit():
                continue
            team = str(t.get('team_name') or t.get('category') or '').strip()
            out.append({'id': str(t.get('team_record_id')), 'date': day[:10], 'race_id': str(t.get('race_id') or ''),
                        'label': ' '.join(x for x in [str(t.get('race_name') or '').strip(), team,
                                                      str(t.get('total_time') or '').strip()] if x)})
    except Exception:
        pass
    return sorted(out, key=lambda x: x['date'], reverse=True)


def _team_link_from_form(race_type, race_id):
    """選び欄の答え→(番号, 大会の番号)。駅伝でない時・選ばない時は ''。"""
    tid = (request.form.get('team_record_id') or '').strip() if race_type == '駅伝' else ''
    if tid == 'none':  # 『繋がない（自チームの区ではない）』
        tid = ''
    if tid and not race_id:
        tr = sheet_api.get_team_record_by_id(tid)
        race_id = str((tr or {}).get('race_id') or '')
    return tid, race_id


@app.route("/record/add", methods=['GET', 'POST'])
def record_add():
    """記録登録画面"""
    if request.method == 'POST':
        try:
            player_id = request.form.get('player_id')
            date = request.form.get('date')
            event = request.form.get('event')
            time = request.form.get('time')
            memo = request.form.get('memo', '')
            race_id = request.form.get('race_id', '')
            distance_km = request.form.get('distance_km', '')
            race_type = request.form.get('race_type', '')
            race_name = request.form.get('race_name', '')
            section = request.form.get('section', '')
            rank_in_section = request.form.get('rank_in_section', '')
            team_record_id, race_id = _team_link_from_form(race_type, race_id)

            # 選手名を取得
            player = sheet_api.get_player_by_id(player_id)
            player_name = player.get('name', '') if player else ''

            sheet_api.add_record(
                team_record_id=team_record_id, team_link_basis='app',
                player_id=player_id,
                event=event,
                time=time,
                memo=memo,
                date=date,
                race_id=race_id,
                distance_km=distance_km,
                section=section,
                rank_in_section=rank_in_section,
                player_name=player_name,
                race_name=race_name,
                race_type=race_type
            )
            flash('記録を登録しました', 'success')
            return redirect(url_for('player_detail', player_id=player_id))
        except Exception as e:
            flash(f'登録に失敗しました: {str(e)}', 'danger')

    players = sheet_api.get_all_players()
    selected_player_id = request.args.get('player_id', '')
    today = datetime.now().strftime('%Y-%m-%d')
    race_names = _race_name_choices()
    return render_template('record_add.html',
                           players=players,
                           selected_player_id=selected_player_id,
                           today=today, race_names=race_names)

# ============ 記録編集 ============

@app.route("/record/<row_index>/edit", methods=['GET', 'POST'])
def record_edit(row_index):
    """記録編集画面"""
    record = sheet_api.get_record_by_row(row_index)
    if not record:
        flash('記録が見つかりません', 'warning')
        return redirect(url_for('index'))

    if request.method == 'POST':
        try:
            date = request.form.get('date')
            player_id = request.form.get('player_id')
            event = request.form.get('event')
            time = request.form.get('time')
            memo = request.form.get('memo', '')
            race_id = request.form.get('race_id', '')
            distance_km = request.form.get('distance_km', '')
            race_type = request.form.get('race_type', '')
            race_name = request.form.get('race_name', '')
            section = request.form.get('section', '')
            rank_in_section = request.form.get('rank_in_section', '')
            old_tid = str(record.get('team_record_id') or '')
            team_record_id, race_id = _team_link_from_form(race_type, race_id)
            # 番号は変わった時だけ書く（台本が付けた根拠 instagram 等を、触らない保存で app に上書きしない）
            # 駅伝でない保存・選び欄の無い送信では番号に触らない
            if race_type != '駅伝' or 'team_record_id' not in request.form or team_record_id == old_tid:
                team_link = None
            else:
                team_link = (team_record_id, 'app' if team_record_id else '')

            # 選手名を取得
            player = sheet_api.get_player_by_id(player_id)
            player_name = player.get('name', '') if player else ''

            sheet_api.update_record(
                team_link=team_link,
                row_index=row_index,
                date=date,
                player_id=player_id,
                event=event,
                time=time,
                memo=memo,
                race_id=race_id,
                distance_km=distance_km,
                section=section,
                rank_in_section=rank_in_section,
                player_name=player_name,
                race_name=race_name,
                race_type=race_type
            )
            flash('記録を更新しました', 'success')
            return redirect(url_for('player_detail', player_id=player_id))
        except Exception as e:
            flash(f'更新に失敗しました: {str(e)}', 'danger')

    players = sheet_api.get_all_players()
    # 日付フォーマットを変換（YYYY/MM/DD → YYYY-MM-DD）
    if record.get('date'):
        record['date'] = record['date'].replace('/', '-')
    # 距離をkmに変換して表示
    if record.get('distance_m'):
        try:
            record['distance_km'] = str(float(record['distance_m']) / 1000)
        except:
            record['distance_km'] = ''
    return render_template('record_edit.html', record=record, players=players, race_names=_race_name_choices())

# ============ 記録削除 ============

@app.route("/record/<row_index>/delete", methods=['POST'])
def record_delete(row_index):
    """記録を削除"""
    try:
        record = sheet_api.get_record_by_row(row_index)
        player_id = record.get('player_id') if record else None

        sheet_api.delete_record(row_index)
        flash('記録を削除しました', 'success')

        if player_id:
            return redirect(url_for('player_detail', player_id=player_id))
    except Exception as e:
        flash(f'削除に失敗しました: {str(e)}', 'danger')

    return redirect(url_for('index'))

# ============ チーム統計 ============

@app.route("/statistics")
def statistics():
    """チーム統計画面"""
    try:
        stats = sheet_api.get_team_statistics()
        players = sheet_api.get_all_players()

        # 選手名をIDから取得するための辞書
        player_names = {str(p.get('id')): p.get('name') for p in players}

        return render_template('statistics.html', stats=stats, player_names=player_names)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('statistics.html', stats={}, player_names={})

# ============ CSVエクスポート ============

@app.route("/export/players")
def export_players():
    """選手一覧をCSVエクスポート"""
    try:
        players = sheet_api.get_all_players_including_inactive()

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['ID', '登録番号', '姓', '名', '氏名', '生年月日', '学年', '所属', 'カテゴリ', 'ステータス',
                        '1500m PB', '3000m PB', '5000m PB', '10000m PB', 'ハーフPB', 'フルPB', 'コメント'])

        for p in players:
            writer.writerow([
                p.get('id', ''),
                p.get('registration_number', ''),
                p.get('name_sei', ''),
                p.get('name_mei', ''),
                p.get('name', ''),
                p.get('birth_date', ''),
                p.get('grade', ''),
                p.get('aff_now') or p.get('aff_then') or '',  # 画面と同じ見せ方（kota 12-12＝照合の覚え書きを人に見える所へ出さない）
                p.get('category', ''),
                p.get('status', ''),
                p.get('pb_1500m', ''),
                p.get('pb_3000m', ''),
                p.get('pb_5000m', ''),
                p.get('pb_10000m', ''),
                p.get('pb_half', ''),
                p.get('pb_full', ''),
                p.get('comment', '')
            ])

        output.seek(0)
        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={'Content-Disposition': 'attachment; filename=players.csv'}
        )
    except Exception as e:
        flash(f'エクスポートに失敗しました: {str(e)}', 'danger')
        return redirect(url_for('index'))

@app.route("/export/records")
def export_records():
    """記録一覧をCSVエクスポート"""
    try:
        records = sheet_api.get_all_records()
        players = sheet_api.get_all_players()
        player_names = {str(p.get('id')): p.get('name') for p in players}

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(['日付', '選手ID', '選手名', '種目', 'タイム', 'メモ'])

        for r in records:
            player_id = str(r.get('player_id', ''))
            writer.writerow([
                r.get('date', ''),
                player_id,
                player_names.get(player_id, ''),
                r.get('event', ''),
                r.get('time', ''),
                r.get('memo', '')
            ])

        output.seek(0)
        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={'Content-Disposition': 'attachment; filename=records.csv'}
        )
    except Exception as e:
        flash(f'エクスポートに失敗しました: {str(e)}', 'danger')
        return redirect(url_for('index'))

# ============ 大会管理 ============

def _race_date_span(race):
    """大会の記録の日付から表示用の期間を作る。"""
    days = {str(r.get('date') or '')[:10] for r in race.get('records') or []}
    days = {d for d in days if re.fullmatch(r'\d{4}-\d{2}-\d{2}', d)}
    if len(days) < 2:
        return race.get('date') or ''
    first, last = min(days), max(days)
    # 2日以上にまたがる1つの大会（例：日体大 11-28・29）だけ。7日を超える＝同じ札に別の年の回が入っている＝期間にしない
    if (datetime.strptime(last, '%Y-%m-%d') - datetime.strptime(first, '%Y-%m-%d')).days > 7:
        return race.get('date') or ''
    return f"{first}〜{last[5:] if first[:4] == last[:4] else last}"


@app.route("/races")
def races():
    """大会一覧画面（Recordsから集計）"""
    try:
        race_list = sheet_api.get_races_from_records()
        # 種目・距離で絞る（穴のまとめ4回目 12）。区の番号だけの物（駅伝の区）は『駅伝の区間』に寄せる
        from collections import Counter
        ev_count = Counter()
        for r in race_list:
            r['date_span'] = _race_date_span(r)
            evs = set()
            for x in r.get('records') or []:
                e = str(x.get('event_label') or '').strip()
                if e:
                    evs.add('駅伝の区間' if re.fullmatch(r'\d+', e) else e)
            r['events'] = sorted(evs)
            ev_count.update(evs)
        events = [e for e, n in ev_count.most_common() if n >= 3]
        return render_template('races.html', races=race_list, events=events)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('races.html', races=[])

@app.route("/race/detail/<path:race_name>")
def race_detail(race_name):
    """大会詳細画面（Recordsから取得）"""
    try:
        race_list = sheet_api.get_races_from_records()
        race = None
        for r in race_list:
            if r['race_name'] == race_name:
                race = r
                break

        if not race:
            flash('大会が見つかりません', 'warning')
            return redirect(url_for('races'))

        # 選手情報を取得
        players = sheet_api.get_all_players()
        player_dict = {str(p.get('id')): p for p in players}

        race['date_span'] = _race_date_span(race)
        return render_template('race_detail.html', race=race, player_dict=player_dict)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('races'))

@app.route("/race/section/<path:race_name>/<section>")
def section_result(race_name, section):
    """区間別結果画面（Recordsテーブルから）"""
    try:
        result = sheet_api.get_section_results(race_name, section)

        if not result['records']:
            flash('該当する記録が見つかりません', 'warning')
            return redirect(url_for('races'))

        return render_template('section_result.html', result=result)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('races'))

@app.route("/ekiden/section/<int:edition>/<path:leg>")
def ekiden_section_result(edition, leg):
    """縦断駅伝区間別結果画面（全チーム表示）"""
    try:
        result = sheet_api.get_ekiden_section_results(edition, leg)

        if 'error' in result and result.get('error'):
            flash(result['error'], 'warning')
            return redirect(url_for('analysis_menu'))

        if not result['records']:
            flash('該当する記録が見つかりません', 'warning')
            return redirect(url_for('analysis_menu'))

        return render_template('ekiden_section_result.html', result=result)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('analysis_menu'))

@app.route("/ekiden/leg/<int:kukan>")
def ekiden_leg_history(kukan):
    """県縦断の区間別の歴代（回ごとの区間1位と自チーム）"""
    h = sheet_api.get_section_history(kukan)
    if h.get('error'):
        flash(h['error'], 'warning')
        return redirect(url_for('ekiden_menu'))
    from services import judan_links
    return render_template('ekiden_leg_history.html', h=h, course=judan_links.course_of(kukan))


@app.route("/judan")
def judan_links_page():
    """県縦断駅伝：コース動画（1〜29区）だけ（配信・報告ツールは大会の日の物＝載せない・kota 12-04）（チームの Google サイトから移した・kota 12-04）"""
    from services import judan_links
    return render_template('judan.html', course=judan_links.course_list())

@app.route("/race/add", methods=['GET', 'POST'])
def race_add():
    """大会追加画面"""
    if request.method == 'POST':
        try:
            race_name = request.form.get('race_name')
            short_name = request.form.get('short_name', '')
            location = request.form.get('location', '')
            race_type = request.form.get('type', '')
            section_count = request.form.get('section_count', '')
            importance = request.form.get('importance', '')
            memo = request.form.get('memo', '')

            sheet_api.add_race(race_name, short_name, location, race_type, section_count, importance, memo)
            flash(f'{race_name}を登録しました', 'success')
            return redirect(url_for('races'))
        except Exception as e:
            flash(f'登録に失敗しました: {str(e)}', 'danger')

    race_types = sheet_api.get_master_choices('race_type_list')
    importance_list = sheet_api.get_master_choices('importance_list')
    return render_template('race_add.html', race_types=race_types, importance_list=importance_list)

@app.route("/race/<race_id>/edit", methods=['GET', 'POST'])
def race_edit(race_id):
    """大会編集画面"""
    race = sheet_api.get_race_by_id(race_id)
    if not race:
        flash('大会が見つかりません', 'warning')
        return redirect(url_for('races'))

    if request.method == 'POST':
        try:
            race_name = request.form.get('race_name')
            short_name = request.form.get('short_name', '')
            location = request.form.get('location', '')
            race_type = request.form.get('type', '')
            section_count = request.form.get('section_count', '')
            importance = request.form.get('importance', '')
            memo = request.form.get('memo', '')

            sheet_api.update_race(race_id, race_name, short_name, location, race_type, section_count, importance, memo)
            flash('大会情報を更新しました', 'success')
            return redirect(url_for('races'))
        except Exception as e:
            flash(f'更新に失敗しました: {str(e)}', 'danger')

    race_types = sheet_api.get_master_choices('race_type_list')
    importance_list = sheet_api.get_master_choices('importance_list')
    return render_template('race_edit.html', race=race, race_types=race_types, importance_list=importance_list)

@app.route("/race/<race_id>/delete", methods=['POST'])
def race_delete(race_id):
    """大会を削除"""
    try:
        sheet_api.delete_race(race_id)
        flash('大会を削除しました', 'success')
    except Exception as e:
        flash(f'削除に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('races'))

# ============ 駅伝メニュー ============

# 山形県縦断駅伝の親race_name（１日目〜３日目をまとめる）
KENJUDAN_PARENT = '山形県縦断駅伝競走大会'

@app.route("/others")
def others():
    """県縦断11チームの今年度の記録。区分（一般・高校・中学）ごとに、チームの速い3人を並べる（kota 12-12『そんなに複雑にしなくていい。しかし、区分はいる』）"""
    from services import other_results as O
    ss = O.seasons()
    season = request.args.get('season') or (ss[0] if ss else '')
    grade = request.args.get('grade', '')
    grade = grade if grade in O.GRADES else O.GRADES[0]
    evs = O.grade_events(season, grade) if season else []
    event = request.args.get('event', '')
    if event not in evs:
        event = O.DEFAULT_EVENT.get(grade) if O.DEFAULT_EVENT.get(grade) in evs else (evs[0] if evs else '')
    team = request.args.get('team', '')
    rows_all = O.ranking(season, event, '', grade) if season and event else []
    rows = [r for r in rows_all if r['team'] == team] if team else rows_all
    for i, r in enumerate(rows, 1):
        r['pos'] = i
    return render_template('others.html', seasons=ss, season=season, events=evs, event=event, team=team,
                           grade=grade, grades=O.GRADES, top3=O.team_top3(rows_all), rows=rows,
                           last=O.last_date(), own_team='南陽・東置賜')


@app.route("/player_stats")
def player_stats():
    """選手成績統計：種目ごとの推移（年度ごとの一番）・直近5本（穴のまとめ12-03 D20）"""
    pid = request.args.get('player', '')
    players = sheet_api.mark_recent(sheet_api.get_all_players())
    players = [p for p in players if str(p.get('status', 'TRUE')).upper() != 'FALSE']
    players.sort(key=lambda p: (not p['recent'], sheet_api.kana_key(p)))
    player = next((p for p in players if str(p.get('id')) == pid), None)
    stats = sheet_api.get_player_stats(pid) if player else []
    return render_template('player_stats.html', players=players, player=player, stats=stats)


def _kj_date_spans(team_records, kj_ids):
    """県縦断の回→『2026-04-27〜04-29』（日ごとのチーム記録の日付から・穴のまとめ4回目 16）"""
    days = {}
    for r in team_records:
        d = str(r.get('date') or '')[:10]
        if r.get('race_id') in kj_ids and re.fullmatch(r'\d{4}-\d{2}-\d{2}', d):
            days.setdefault(str(r.get('edition') or ''), set()).add(d)
    return {k: f"{min(v)}〜{max(v)[5:]}" for k, v in days.items() if len(v) >= 2}


@app.route("/ekiden")
def ekiden_menu():
    """駅伝メニュー画面"""
    try:
        all_races = sheet_api.get_all_races()
        # 駅伝大会のみフィルタリング（race_nameに「駅伝」を含むもの）
        ekiden_races = [r for r in all_races if '駅伝' in r.get('race_name', '')]
        # 山形県縦断駅伝の「X日目」は除外（親の「山形県縦断駅伝競走大会」のみ表示）
        ekiden_races = [r for r in ekiden_races
                        if not (KENJUDAN_PARENT in r.get('race_name', '')
                               and r.get('race_name', '') != KENJUDAN_PARENT)]
        # 県縦断を一番上に（チームの本命の大会・穴のまとめ12-03 C12）。ほかは今の並びのまま
        ekiden_races.sort(key=lambda r: r.get('race_name', '') != KENJUDAN_PARENT)
        # 区間数＝区の記録が在る一番新しい回の実数（大会の登録の数は全部 7 のままだった・12-03）＝大会の頁と同じ
        from services.ekiden_history import get_ekiden_history, latest_leg_count
        for r in ekiden_races:
            hist = get_ekiden_history(r)
            r['leg_kai'], r['leg_n'] = latest_leg_count(hist)
            # 記録の最新の回（区がそろっていなくても）＝区がそろった回と分けて出す（ChatGPT 12回目 重い1：東日本の第67回が第58回に見えた）
            r['last_kai'] = hist[0].get('kai') if hist else None
        return render_template('ekiden_menu.html', ekiden_races=ekiden_races)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('ekiden_menu.html', ekiden_races=[])

@app.route("/ekiden/<race_id>")
def ekiden_race_detail(race_id):
    """駅伝大会別の記録一覧"""
    try:
        race = sheet_api.get_race_by_id(race_id)
        if not race:
            flash('大会が見つかりません', 'warning')
            return redirect(url_for('ekiden_menu'))

        all_records = sheet_api.get_all_team_records()

        # 山形県縦断駅伝の場合、１日目〜３日目も含めて取得
        if race.get('race_name') == KENJUDAN_PARENT:
            all_races = sheet_api.get_all_races()
            # 「山形県縦断駅伝競走大会」を含む全てのrace_idを取得
            related_race_ids = [r.get('race_id') for r in all_races
                               if KENJUDAN_PARENT in r.get('race_name', '')]
            records = [r for r in all_records if r.get('race_id') in related_race_ids]
        else:
            records = [r for r in all_records if r.get('race_id') == race_id]

        # 日付の新しい順にソート
        records = sorted(records, key=lambda x: x.get('date', ''), reverse=True)

        from services.ekiden_history import get_ekiden_history
        history = get_ekiden_history(race)
        from services.ekiden_history import latest_leg_count
        leg_kai, leg_n = latest_leg_count(history)
        # 『総合』が記録のある区の合計とぴったり同じで途中の区が抜けている＝総合ではない（2018 ベーダー・ChatGPT 8回目 ②）
        if KENJUDAN_PARENT not in (race.get('race_name') or ''):  # 県縦断は区の数が回で変わる（第69回＝28区）＝言わない
            for h in history or []:
                legs = h.get('legs') or []
                for t in (h.get('split') or h.get('team_totals') or []):
                    t['partial'] = _partial_legs([l for l in legs if l.get('team') == t.get('name')], t.get('total_time'))
                if not h.get('split') and (h.get('n_team_totals') or 0) < 2:
                    h['partial'] = _partial_legs(legs, h.get('total_time'))
        if race.get('race_name') == KENJUDAN_PARENT:  # 3日間の回は期間で（チーム記録の一覧と同じ）
            spans = _kj_date_spans(all_records, set(related_race_ids))
            for h in history or []:
                h['date_span'] = spans.get(str(h.get('kai')), '')
        return render_template('ekiden_race_detail.html', race=race, records=records, history=history, leg_kai=leg_kai, leg_n=leg_n)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('ekiden_menu'))

# ============ チーム記録管理 ============

@app.route("/team_records")
def team_records():
    """チーム記録一覧画面"""
    try:
        all_records = sheet_api.get_all_team_records()
        # タイムも順位も無い行（県縦断の日ごとの見出しだけ）はカードにしない＝駅伝の頁へまとめて案内
        race_list = sheet_api.get_all_races()
        race_dict = {r.get('race_id'): r for r in race_list}
        # 県縦断は日ごと（1〜3日目）の行がばらばらに並ぶ＝回ごとに1枚へまとめ、総合と日ごとを出す（12-03 穴A1）
        kj_ids = {r.get('race_id') for r in race_list if KENJUDAN_PARENT in (r.get('race_name') or '')}
        records = [r for r in all_records if r.get('race_id') not in kj_ids and (r.get('total_time') or r.get('rank'))]
        parent = next((r for r in race_list if r.get('race_name') == KENJUDAN_PARENT), None)
        # 3日間の大会は『2026-04-27〜04-29』と期間で（日ごとのチーム記録の日付から・穴のまとめ4回目 16）
        spans = _kj_date_spans(all_records, kj_ids)
        if parent:
            from services.ekiden_history import get_ekiden_history
            for h in get_ekiden_history(parent):
                if h.get('total_time') or h.get('days'):
                    records.append({'kj': True, 'race_id': parent.get('race_id'), 'edition': h['kai'], 'date_span': spans.get(str(h['kai']), ''),
                                    'date': h.get('date') or h.get('year') or '', 'total_time': h.get('total_time'),
                                    'rank': h.get('rank'), 'total_teams': h.get('total_teams'), 'days': h.get('days') or [], 'note': h.get('note')})
        records.sort(key=lambda r: str(r.get('date') or ''), reverse=True)  # 新しい順
        # 大会・年度で絞る（穴のまとめ12-03 D22）。大会＝頭の『第N回』を外した名前、年度＝4月から
        for r in records:
            if r.get('kj'):
                r['_race'] = KENJUDAN_PARENT
            else:
                rc = race_dict.get(r.get('race_id'))
                nm = (rc.get('race_name') if rc else '') or r.get('race_name') or str(r.get('race_id') or '')
                r['_race'] = re.sub(r'^第\s*\d+\s*回\s*', '', nm).strip()
            d = str(r.get('date') or '')
            m = re.match(r'(\d{4})(?:-(\d{2}))?', d)
            r['_fy'] = '' if not m else str(int(m.group(1)) - (1 if m.group(2) and int(m.group(2)) < 4 else 0))
        # 『総合』が記録のある区の合計とぴったり同じで、途中の区が抜けている回（2018 ベーダー）＝総合ではないと札を付ける（穴のまとめ8回目 6・詳細の頁と同じ決め方）
        by_tr = {}
        for x in sheet_api.get_all_records():
            if x.get('team_record_id'):
                by_tr.setdefault(str(x.get('team_record_id')), []).append(x)
        for r in records:
            linked = by_tr.get(str(r.get('team_record_id'))) if not r.get('kj') else None
            if not linked or not r.get('total_time'):
                continue
            r['_partial'] = _partial_legs(linked, r.get('total_time'))
        race_names = sorted({r['_race'] for r in records}, key=lambda n: (n != KENJUDAN_PARENT, n))
        fys = sorted({r['_fy'] for r in records if r['_fy']}, reverse=True)
        f_race, f_fy = request.args.get('race', ''), request.args.get('fy', '')
        shown = [r for r in records if (not f_race or r['_race'] == f_race) and (not f_fy or r['_fy'] == f_fy)]
        return render_template('team_records.html', records=shown, race_dict=race_dict, hidden_count=0,
                               race_names=race_names, fys=fys, f_race=f_race, f_fy=f_fy, n_all=len(records))
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('team_records.html', records=[], race_dict={}, hidden_count=0)

def _partial_legs(legs, total):
    """区の記録の合計が『総合』とぴったり同じで、途中の区が抜けている時＝{'n': 区の数, 'miss': '3・4'}（総合ではない）。それ以外は None"""
    if not legs or not total:
        return None
    got = sorted({sheet_api._sec_num(l.get('leg') if l.get('leg') is not None else l.get('section')) for l in legs} - {None})
    secs = [sheet_api.time_to_sec(l.get('time')) for l in legs]
    miss = [i for i in range(1, (got[-1] if got else 0) + 1) if i not in got]
    if miss and all(s not in ('', None, 0) for s in secs) and int(sum(secs)) == int(sheet_api.time_to_sec(total) or -1):
        return {'n': len(got), 'of': got[-1], 'miss': '・'.join(map(str, miss))}  # of＝最後の区（『3/5区』＝何区のうちか・ChatGPT 14回目 軽い）
    return None


@app.route("/team_record/add", methods=['GET', 'POST'])
def team_record_add():
    """チーム記録追加画面"""
    if request.method == 'POST':
        try:
            race_id = request.form.get('race_id')
            edition = request.form.get('edition', '')
            date = request.form.get('date', '')
            total_time = request.form.get('total_time')
            total_time_sec = request.form.get('total_time_sec', '')
            rank = request.form.get('rank', '')
            total_teams = request.form.get('total_teams', '')
            category = request.form.get('category', '')
            team_name = request.form.get('team_name', '')
            memo = request.form.get('memo', '')

            team_record_id = sheet_api.add_team_record(race_id, edition, date, total_time, total_time_sec, rank, total_teams, category, team_name, memo)
            flash('チーム記録を登録しました', 'success')
            return redirect(url_for('team_record_detail', team_record_id=team_record_id))
        except Exception as e:
            flash(f'登録に失敗しました: {str(e)}', 'danger')

    races = sheet_api.get_all_races()
    today = datetime.now().strftime('%Y-%m-%d')
    return render_template('team_record_add.html', races=races, today=today)

@app.route("/team_record/<team_record_id>")
def team_record_detail(team_record_id):
    """チーム記録詳細画面"""
    try:
        record = sheet_api.get_team_record_by_id(team_record_id)
        if not record:
            flash('チーム記録が見つかりません', 'warning')
            return redirect(url_for('team_records'))

        race = sheet_api.get_race_by_id(record.get('race_id'))
        # 区間記録＝番号で繋いだ記録・無ければ県縦断の公式の表／同じ日・同じ大会の記録で補う（穴のまとめ4回目 1・2）
        legs = sheet_api.get_team_record_legs(record, race)
        section_records = legs['legs']
        players = sheet_api.get_all_players()
        player_dict = {str(p.get('id')): p for p in players}

        def hms(v):
            v = int(v)
            return f"{v // 3600}:{v % 3600 // 60:02d}:{v % 60:02d}"
        # 区の合計は、区が1区から最後の区まで欠けずに揃っている時だけ（3区しか無い回の和をチームの時間のように出さない・12-03）
        try:
            n_sec = int(str((race or {}).get('section_count') or '').strip())
        except ValueError:
            n_sec = -1
        nums = sorted(sheet_api._sec_num(x.get('section')) or 0 for x in section_records)
        legs_sum = hms(legs['sum_sec']) if legs['sum_sec'] and nums == list(range(1, n_sec + 1)) else ''
        legs_diff = (legs['sum_sec'] - legs['total_sec']) if legs['sum_sec'] and legs['total_sec'] else None
        # 区が一部しかない回＝公式の総合と区の小計を分けて書く（穴のまとめ8回目 6）
        #   same＝登録の『総合』が区の小計とぴったり同じ＋途中の区が抜けている（2018 ベーダー＝1・2・5区の和・3・4区が無い）＝総合ではない
        #     ★1区から欠けずに揃っている時は言わない（その年の区の数が台帳の数と違うかもしれない＝1〜5区で終わる年）
        #   diff＝公式の総合と区の小計は別の物／unknown＝小計が出せない。県縦断の日ごと（小計＝その日の総合）は出さない
        legs_part = None
        got = sorted({n for n in nums if n})
        miss = [i for i in range(1, (got[-1] if got else 0) + 1) if i not in got]
        kind = 'same' if legs_diff == 0 else ('diff' if legs_diff else 'unknown')
        if section_records and not legs_sum and record.get('total_time') and legs['how'] != 'kenjudan' and (kind != 'same' or miss):
            legs_part = {'n': len(section_records), 'sum': hms(legs['sum_sec']) if legs['sum_sec'] else '', 'kind': kind,
                         'secs': '・'.join(map(str, got)), 'miss': '・'.join(map(str, miss))}

        # 記録の無い途中の区も『記録なし』の行で並べる（ChatGPT 14回目 軽い・県縦断の日ごとは除く）
        miss_legs = miss if legs['how'] != 'kenjudan' else []
        for x in section_records:
            x['_n'] = sheet_api._sec_num(x.get('section')) or 0
        return render_template('team_record_detail.html',
                               record=record,
                               race=race,
                               section_records=section_records, miss_legs=miss_legs,
                               legs_how=legs['how'], legs_sum=legs_sum, legs_diff=legs_diff, legs_part=legs_part,
                               player_dict=player_dict,
                               players=players)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('team_records'))

@app.route("/team_record/<team_record_id>/delete", methods=['POST'])
def team_record_delete(team_record_id):
    """チーム記録を削除"""
    try:
        sheet_api.delete_team_record(team_record_id)
        flash('チーム記録を削除しました', 'success')
    except Exception as e:
        flash(f'削除に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('team_records'))

# ============ チーム記録の区間管理 ============

@app.route("/team_record/<team_record_id>/section/add", methods=['POST'])
def team_record_section_add(team_record_id):
    """チーム記録に区間記録を追加（Recordsテーブルに登録）"""
    try:
        # TeamRecordから情報を取得
        team_record = sheet_api.get_team_record_by_id(team_record_id)
        if not team_record:
            flash('チーム記録が見つかりません', 'warning')
            return redirect(url_for('team_records'))

        # フォームデータ取得
        section = request.form.get('section')
        player_id = request.form.get('player_id')
        time = request.form.get('time', '')
        rank_in_section = request.form.get('rank_in_section', '')
        distance_km = request.form.get('distance_km', '')
        memo = request.form.get('memo', '')

        # 選手情報を取得
        player = sheet_api.get_player_by_id(player_id)
        player_name = player.get('name', '') if player else ''

        # 大会情報を取得
        race = sheet_api.get_race_by_id(team_record.get('race_id'))
        race_name = race.get('race_name', '') if race else ''
        race_type = '駅伝'  # チーム記録の区＝いつも駅伝（大会の type は『陸協』『実業団』など別の分け方・12-03）

        # Recordsテーブルに追加
        sheet_api.add_record(
            player_id=player_id,
            event='',
            time=time,
            memo=memo,
            date=team_record.get('date'),
            race_id=team_record.get('race_id'),
            distance_km=distance_km,
            section=section,
            rank_in_section=rank_in_section,
            player_name=player_name,
            race_name=race_name,
            race_type=race_type,
            team_record_id=team_record_id, team_link_basis='app'
        )
        flash('区間記録を追加しました', 'success')
    except Exception as e:
        flash(f'追加に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('team_record_detail', team_record_id=team_record_id))

# ============ マスタ管理 ============

# 大会の追加の種別（トラック・ロード・駅伝）と重要度（A・B・C）・出欠は頁に固定＝マスタは読まない
MASTERS_NOT_USED = {'race_type_list', 'importance_list', 'attendance_status_list', 'status_list'}


@app.route("/masters")
def masters():
    """マスタ管理画面"""
    try:
        all_masters = sheet_api.get_all_masters()
        # タイプ別にグループ化
        grouped = {}
        for m in all_masters:
            t = m.get('type', '未分類')
            if t in MASTERS_NOT_USED:  # どの画面も読まない種別＝変えても何も起きないので出さない（12-03）
                continue
            if t not in grouped:
                grouped[t] = []
            grouped[t].append(m)
        return render_template('masters.html', grouped_masters=grouped)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('masters.html', grouped_masters={})

@app.route("/master/add", methods=['POST'])
def master_add():
    """マスタを追加"""
    try:
        master_type = request.form.get('type')
        code = request.form.get('code')
        name = request.form.get('name')
        sort_order = request.form.get('sort_order', 0)
        memo = request.form.get('memo', '')

        sheet_api.add_master(master_type, code, name, sort_order, memo)
        flash('マスタを追加しました', 'success')
    except Exception as e:
        flash(f'追加に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('masters'))

@app.route("/master/delete", methods=['POST'])
def master_delete():
    """マスタを削除"""
    try:
        master_type = request.form.get('type')
        code = request.form.get('code')
        sheet_api.delete_master(master_type, code)
        flash('マスタを削除しました', 'success')
    except Exception as e:
        flash(f'削除に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('masters'))

# ============ カレンダー ============

@app.route("/calendar")
def calendar_view():
    """カレンダー画面"""
    try:
        # 年月パラメータ取得（デフォルトは今月）
        today = datetime.now()
        year = int(request.args.get('year', today.year))
        month = int(request.args.get('month', today.month))

        # カレンダーデータ作成
        cal = calendar.Calendar(firstweekday=6)  # 日曜始まり
        month_days = cal.monthdayscalendar(year, month)

        # イベント取得
        events = sheet_api.get_events_by_month(year, month)
        # 練習日誌取得
        practice_logs = sheet_api.get_all_practice_logs()
        logs_by_date = {log.get('date'): log for log in practice_logs}

        # 日付ごとのイベントをマップ
        events_by_date = {}
        for event in events:
            date = event.get('date', '')
            if date not in events_by_date:
                events_by_date[date] = []
            events_by_date[date].append(event)

        # 前月・次月
        prev_month = month - 1
        prev_year = year
        if prev_month < 1:
            prev_month = 12
            prev_year -= 1

        next_month = month + 1
        next_year = year
        if next_month > 12:
            next_month = 1
            next_year += 1

        event_types = sheet_api.get_master_choices('event_type_list')
        # 空の月＝『登録が無い』と分かるように出し、これからの予定を3つ添える（穴のまとめ12-03 C17）
        ym = f"{year}-{month:02d}"
        month_empty = not events and not any(str(d).startswith(ym) for d in logs_by_date)
        upcoming = [e for e in sheet_api.get_all_events() if str(e.get('date', '')) >= today.strftime('%Y-%m-%d')][:3] if month_empty else []

        return render_template('calendar.html',
                               month_empty=month_empty,
                               upcoming=upcoming,
                               year=year,
                               month=month,
                               month_days=month_days,
                               events_by_date=events_by_date,
                               logs_by_date=logs_by_date,
                               prev_year=prev_year,
                               prev_month=prev_month,
                               next_year=next_year,
                               next_month=next_month,
                               today=today.strftime('%Y-%m-%d'),
                               event_types=event_types)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('calendar.html',
                               year=datetime.now().year,
                               month=datetime.now().month,
                               month_days=[],
                               events_by_date={},
                               logs_by_date={},
                               prev_year=datetime.now().year,
                               prev_month=datetime.now().month,
                               next_year=datetime.now().year,
                               next_month=datetime.now().month,
                               today=datetime.now().strftime('%Y-%m-%d'),
                               event_types=[])

@app.route("/event/add", methods=['GET', 'POST'])
def event_add():
    """イベント追加画面"""
    if request.method == 'POST':
        try:
            date = request.form.get('date')
            event_type = request.form.get('event_type')
            title = request.form.get('title')
            start_time = request.form.get('start_time', '')
            end_time = request.form.get('end_time', '')
            location = request.form.get('location', '')
            memo = request.form.get('memo', '')

            sheet_api.add_event(date, event_type, title, start_time, end_time, location, memo)
            flash('予定を追加しました', 'success')
            return redirect(url_for('calendar_view'))
        except Exception as e:
            flash(f'登録に失敗しました: {str(e)}', 'danger')

    event_types = sheet_api.get_master_choices('event_type_list')
    date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
    return render_template('event_add.html', event_types=event_types, date=date)

@app.route("/event/<event_id>/edit", methods=['GET', 'POST'])
def event_edit(event_id):
    """イベント編集画面"""
    event = sheet_api.get_event_by_id(event_id)
    if not event:
        flash('予定が見つかりません', 'warning')
        return redirect(url_for('calendar_view'))

    if request.method == 'POST':
        try:
            date = request.form.get('date')
            event_type = request.form.get('event_type')
            title = request.form.get('title')
            start_time = request.form.get('start_time', '')
            end_time = request.form.get('end_time', '')
            location = request.form.get('location', '')
            memo = request.form.get('memo', '')

            sheet_api.update_event(event_id, date, event_type, title, start_time, end_time, location, memo)
            flash('予定を更新しました', 'success')
            return redirect(url_for('calendar_view'))
        except Exception as e:
            flash(f'更新に失敗しました: {str(e)}', 'danger')

    event_types = sheet_api.get_master_choices('event_type_list')
    return render_template('event_edit.html', event=event, event_types=event_types)

@app.route("/event/<event_id>/delete", methods=['POST'])
def event_delete(event_id):
    """イベントを削除"""
    try:
        sheet_api.delete_event(event_id)
        flash('予定を削除しました', 'success')
    except Exception as e:
        flash(f'削除に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('calendar_view'))

# ============ 練習日誌 ============

@app.route("/practice_logs")
def practice_logs():
    """練習日誌一覧画面"""
    try:
        logs = sheet_api.get_all_practice_logs()
        att_dates = {a.get('date') for a in sheet_api.get_all_attendance() if a.get('status')}  # 中身の無い日誌でも出欠がある日は『出欠だけ』（ChatGPT 14回目 軽い）
        return render_template('practice_logs.html', logs=logs, att_dates=att_dates)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('practice_logs.html', logs=[])

@app.route("/practice_log/add", methods=['GET', 'POST'])
def practice_log_add():
    """練習日誌追加画面"""
    if request.method == 'POST':
        try:
            date = request.form.get('date')
            title = request.form.get('title')
            content = request.form.get('content', '')
            weather = request.form.get('weather', '')
            temperature = request.form.get('temperature', '')
            participants = request.form.get('participants', '')
            memo = request.form.get('memo', '')

            # メニューデータを取得
            menu_data = request.form.get('menu_data', '')

            log_id = sheet_api.add_practice_log(date, title, content, weather, temperature, participants, memo, menu_data,
                                                report=request.form.get('report', ''), place=request.form.get('place', ''),
                                                meeting=request.form.get('meeting', ''))

            # 出欠データも保存
            all_players = sheet_api.get_all_players()
            players = [p for p in all_players if str(p.get('status', 'TRUE')).upper() != 'FALSE']

            attendance_list = []
            for player in players:
                player_id = str(player.get('id'))
                status = request.form.get(f'status_{player_id}', '')
                if status:
                    attendance_list.append({
                        'player_id': player_id,
                        'status': status,
                        'memo': ''
                    })

            # ゲストデータを処理
            guest_index = 0
            while guest_index <= 100:
                guest_name = request.form.get(f'guest_name_{guest_index}', '').strip()
                guest_status = request.form.get(f'guest_status_{guest_index}', '')
                if guest_name and guest_status:
                    attendance_list.append({
                        'player_id': f'GUEST_{guest_index}',
                        'status': guest_status,
                        'memo': guest_name
                    })
                guest_index += 1
                if f'guest_name_{guest_index}' not in request.form and f'guest_status_{guest_index}' not in request.form:
                    has_more = False
                    for i in range(guest_index, guest_index + 10):
                        if f'guest_name_{i}' in request.form or f'guest_status_{i}' in request.form:
                            guest_index = i
                            has_more = True
                            break
                    if not has_more:
                        break

            if attendance_list:
                # ★出欠は『出欠』の頁と同じ記録（日付ごと）。ここでは選んだ人だけ入れる＝出欠の頁で先に入れた人を消さない
                # ゲストは番号がぶつからないよう、その日に既に在る GUEST_n の後ろから振る（穴のまとめ12-03 D23）
                have = [str(a.get('player_id', '')) for a in sheet_api.get_attendance_by_date(date)]
                nxt = max([int(h[6:]) for h in have if h.startswith('GUEST_') and h[6:].isdigit()] + [-1]) + 1
                for a in attendance_list:
                    if a['player_id'].startswith('GUEST_'):
                        a['player_id'] = f'GUEST_{nxt}'
                        nxt += 1
                sheet_api.add_attendance_bulk(date, attendance_list)

            flash('練習日誌を追加しました', 'success')
            return redirect(url_for('practice_log_detail', log_id=log_id))
        except Exception as e:
            flash(f'登録に失敗しました: {str(e)}', 'danger')

    weather_list = sheet_api.get_master_choices('weather_list')
    date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))

    # 出欠入力用のデータ＝出欠の頁と同じ人の範囲（最近の人が先・ほかは畳む・穴のまとめ3回目 6）
    all_players = sheet_api.mark_recent(sheet_api.get_all_players())
    players = [p for p in all_players if str(p.get('status', 'TRUE')).upper() != 'FALSE']
    players.sort(key=lambda p: (not p['recent'], sheet_api.kana_key(p)))

    # その日に出欠の頁で入れた分を、ここにも出す（同じ記録・穴のまとめ12-03 D23）
    att_by = {str(a.get('player_id')): a for a in sheet_api.get_attendance_by_date(date)}
    return render_template('practice_log_add.html', weather_list=weather_list, date=date, players=players, att_by=att_by)

@app.route("/practice_log/<log_id>")
def practice_log_detail(log_id):
    """練習日誌詳細画面"""
    try:
        log = sheet_api.get_practice_log_by_id(log_id)
        if not log:
            flash('練習日誌が見つかりません', 'warning')
            return redirect(url_for('practice_logs'))

        # その日の出欠データ取得
        attendance = sheet_api.get_attendance_by_date(log.get('date', ''))
        all_players = sheet_api.mark_recent(sheet_api.get_all_players())  # 未回答の数を出欠の頁と同じ人の範囲で（ChatGPT 13回目 重い4）
        # statusがFALSE（非アクティブ）の選手は非表示
        players = [p for p in all_players if str(p.get('status', 'TRUE')).upper() != 'FALSE']
        player_dict = {str(p.get('id')): p for p in all_players}
        attendance_by_player = {str(a.get('player_id')): a for a in attendance}

        # ゲストデータを抽出
        guests = []
        for att in attendance:
            player_id = str(att.get('player_id', ''))
            if player_id.startswith('GUEST_'):
                guests.append({
                    'name': att.get('memo', ''),
                    'status': att.get('status', '出席')
                })

        same_day = [l for l in sheet_api.get_all_practice_logs()
                    if l.get('date') == log.get('date') and str(l.get('log_id')) != str(log_id)]
        return render_template('practice_log_detail.html',
                               log=log,
                               same_day=same_day,
                               attendance=attendance,
                               players=players,
                               player_dict=player_dict,
                               attendance_by_player=attendance_by_player,
                               guests=guests)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('practice_logs'))

@app.route("/practice_log/<log_id>/edit", methods=['GET', 'POST'])
def practice_log_edit(log_id):
    """練習日誌編集画面"""
    log = sheet_api.get_practice_log_by_id(log_id)
    if not log:
        flash('練習日誌が見つかりません', 'warning')
        return redirect(url_for('practice_logs'))

    if request.method == 'POST':
        try:
            date = request.form.get('date')
            title = request.form.get('title')
            content = request.form.get('content', '')
            weather = request.form.get('weather', '')
            temperature = request.form.get('temperature', '')
            participants = request.form.get('participants', '')
            memo = request.form.get('memo', '')
            menu_data = request.form.get('menu_data', None)

            sheet_api.update_practice_log(log_id, date, title, content, weather, temperature, participants, memo, menu_data,
                                          report=request.form.get('report', None), place=request.form.get('place', None),
                                          meeting=request.form.get('meeting', None))
            flash('練習日誌を更新しました', 'success')
            return redirect(url_for('practice_log_detail', log_id=log_id))
        except Exception as e:
            flash(f'更新に失敗しました: {str(e)}', 'danger')

    weather_list = sheet_api.get_master_choices('weather_list')
    # メニュー編集用に選手リストと出欠データを取得
    all_players = sheet_api.get_all_players()
    players = [p for p in all_players if str(p.get('status', 'TRUE')).upper() != 'FALSE']
    attendance_data = sheet_api.get_attendance_by_date(log.get('date', ''))
    return render_template('practice_log_edit.html', log=log, weather_list=weather_list, players=players, attendance_data=attendance_data)

@app.route("/practice_log/report", methods=['POST'])
def practice_log_report():
    """練習の報告の文を、その日の練習日誌へ原文のまま入れる（ラップ計の『練習日誌に入れる』・日誌の一覧の『報告の文を貼る』）"""
    date = (request.form.get('date') or '').strip()
    text = request.form.get('text') or ''
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
        flash('日付を選んでください', 'warning')
        return redirect(url_for('practice_logs'))
    if not text.strip():
        flash('報告の文が空です', 'warning')
        return redirect(url_for('practice_logs'))
    try:
        log_id, how = sheet_api.add_practice_report(date, text, request.form.get('weather', ''), request.form.get('temperature', ''),
                                                   place=request.form.get('place', ''))
    except Exception as e:
        flash(f'入れられませんでした: {str(e)}', 'danger')
        return redirect(url_for('practice_logs'))
    flash({'new': '練習日誌を作って、報告の文を入れました', 'added': 'この日の練習日誌に、報告の文を入れました',
           'same': 'この報告の文は、もう入っています'}.get(how, '入れました'), 'success')
    return redirect(url_for('practice_log_detail', log_id=log_id))

@app.route("/practice_log/meeting", methods=['POST'])
def practice_log_meeting():
    """練習前の打ち合わせの要点を、その日の練習日誌へ入れる（録音→文字起こし→要点・12-13）。返事は JSON（台本から送る）"""
    date = (request.form.get('date') or '').strip()
    text = request.form.get('text') or ''
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) or not text.strip():
        return jsonify({'ok': False, 'error': 'date と text が要ります'}), 400
    log_id, how = sheet_api.add_practice_report(date, text, field='meeting', place=request.form.get('place', ''))
    return jsonify({'ok': True, 'log_id': log_id, 'how': how, 'url': url_for('practice_log_detail', log_id=log_id, _external=True)})

@app.route("/practice_log/menu_add", methods=['POST'])
def practice_log_menu_add():
    """その日の練習日誌のメニューに1つ足す（form：date・menu＝JSON 1つ）。返事は JSON（台本から送る）"""
    date = (request.form.get('date') or '').strip()
    try:
        menu = json.loads(request.form.get('menu') or '')
    except ValueError:
        menu = None
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date) or not isinstance(menu, dict) or menu.get('type') not in ('pace_run', 'interval', 'tt'):
        return jsonify({'ok': False, 'error': 'date と menu（type＝pace_run/interval/tt）が要ります'}), 400
    log_id, how = sheet_api.add_practice_menu(date, menu)
    return jsonify({'ok': True, 'log_id': log_id, 'how': how})

@app.route("/practice_log/<log_id>/merge", methods=['POST'])
def practice_log_merge(log_id):
    """同じ日のもう1件をこの日誌へまとめる（もう1件は消える＝中身はこちらへ移る）"""
    other = request.form.get('other', '')
    try:
        if sheet_api.merge_practice_logs(log_id, other):
            flash('同じ日の日誌を1つにまとめました', 'success')
        else:
            flash('まとめられませんでした（日付が違うか、日誌が見つかりません）', 'warning')
    except Exception as e:
        flash(f'まとめるのに失敗しました: {str(e)}', 'danger')
    return redirect(url_for('practice_log_detail', log_id=log_id))

@app.route("/practice_log/<log_id>/delete", methods=['POST'])
def practice_log_delete(log_id):
    """練習日誌を削除"""
    try:
        sheet_api.delete_practice_log(log_id)
        flash('練習日誌を削除しました', 'success')
    except Exception as e:
        flash(f'削除に失敗しました: {str(e)}', 'danger')
    return redirect(url_for('practice_logs'))


@app.route("/lap")
def lap_timer():
    """ラップ計（kota 12-12：物理ボタンで2組まで・押した記録は携帯の中だけ・終わりに LINE の報告の文を作る）"""
    try:
        ps = [p for p in sheet_api.mark_recent(sheet_api.get_all_players()) if p.get('recent')]
        names = [p.get('name') for p in sorted(ps, key=sheet_api.kana_key) if p.get('name')]
    except Exception:
        names = []
    return render_template('lap.html', names=names)

# ============ 出欠管理 ============

@app.route("/attendance")
def attendance():
    """出欠管理画面"""
    try:
        date = request.args.get('date', datetime.now().strftime('%Y-%m-%d'))
        all_players = sheet_api.mark_recent(sheet_api.get_all_players())
        # statusがFALSE（非アクティブ）の選手は非表示
        players = [p for p in all_players if str(p.get('status', 'TRUE')).upper() != 'FALSE']
        players.sort(key=lambda p: (not p['recent'], sheet_api.kana_key(p)))  # 最近の人が先（ほかは畳む）・五十音
        attendance_data = sheet_api.get_attendance_by_date(date)

        # 選手ごとの出欠をマップ
        attendance_by_player = {str(a.get('player_id')): a for a in attendance_data}

        # ゲストデータを抽出（player_idが'GUEST_'で始まるもの）
        guests = []
        for att in attendance_data:
            player_id = str(att.get('player_id', ''))
            if player_id.startswith('GUEST_'):
                guests.append({
                    'name': att.get('memo', ''),  # ゲスト名はmemoに保存
                    'status': att.get('status', '出席')
                })

        day_logs = [l for l in sheet_api.get_all_practice_logs() if l.get('date') == date]
        return render_template('attendance.html',
                               date=date,
                               day_logs=day_logs,
                               players=players,
                               attendance_by_player=attendance_by_player,
                               guests=guests)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return render_template('attendance.html',
                               date=datetime.now().strftime('%Y-%m-%d'),
                               players=[],
                               attendance_by_player={},
                               guests=[])

@app.route("/attendance/save", methods=['POST'])
def attendance_save():
    """出欠を保存"""
    try:
        date = request.form.get('date')
        all_players = sheet_api.get_all_players()
        # statusがFALSE（非アクティブ）の選手は除外
        players = [p for p in all_players if str(p.get('status', 'TRUE')).upper() != 'FALSE']

        attendance_list = []
        for player in players:
            player_id = str(player.get('id'))
            status = request.form.get(f'status_{player_id}', '')

            if status:  # ステータスが設定されている場合のみ追加
                attendance_list.append({
                    'player_id': player_id,
                    'status': status,
                    'memo': ''
                })

        # ゲストデータを処理
        guest_index = 0
        while True:
            guest_name = request.form.get(f'guest_name_{guest_index}', '').strip()
            guest_status = request.form.get(f'guest_status_{guest_index}', '')
            if guest_name and guest_status:
                attendance_list.append({
                    'player_id': f'GUEST_{guest_index}',
                    'status': guest_status,
                    'memo': guest_name  # ゲスト名はmemoに保存
                })
            guest_index += 1
            # 100件以上のゲストは想定しない
            if guest_index > 100:
                break
            # フォームにデータがなくなったら終了
            if f'guest_name_{guest_index}' not in request.form and f'guest_status_{guest_index}' not in request.form:
                # 次のインデックスも確認（スパースなインデックスに対応）
                has_more = False
                for i in range(guest_index, guest_index + 10):
                    if f'guest_name_{i}' in request.form or f'guest_status_{i}' in request.form:
                        guest_index = i
                        has_more = True
                        break
                if not has_more:
                    break

        if request.form.get('merge') == '1':
            # 変えた人だけ書く（読み込んだ時の値＝orig_ と違う人）＝同じ日を2人が同時に入れても、相手の分を消さない（ChatGPT 14回目）
            sets, clears = [], []
            for player in players:
                pid = str(player.get('id'))
                if f'orig_{pid}' not in request.form:
                    continue
                st, orig = request.form.get(f'status_{pid}', ''), request.form.get(f'orig_{pid}', '')
                if st == orig:
                    continue
                if st:
                    sets.append({'player_id': pid, 'status': st, 'memo': ''})
                else:
                    clears.append(pid)
            guests = [a for a in attendance_list if str(a['player_id']).startswith('GUEST_')]
            clash = sheet_api.merge_attendance_by_date(date, sets, clears, guests, request.form.get('orig_guests', '').split('|'))
            flash('出欠を保存しました' + ('（ほかの人が同じ日に助っ人を入れていたので、消さずに足しました）' if clash else ''), 'success')
        else:
            sheet_api.update_attendance_by_date(date, attendance_list)
            flash('出欠を保存しました', 'success')
    except Exception as e:
        flash(f'保存に失敗しました: {str(e)}', 'danger')

    # redirect_to が指定されていればそこにリダイレクト
    redirect_to = request.form.get('redirect_to')
    if redirect_to:
        return redirect(redirect_to)
    return redirect(url_for('attendance', date=request.form.get('date')))

@app.route("/attendance/player/<player_id>")
def attendance_player(player_id):
    """選手別出欠履歴"""
    try:
        player = sheet_api.get_player_by_id(player_id)
        if not player:
            flash('選手が見つかりません', 'warning')
            return redirect(url_for('index'))

        attendance_data = sheet_api.get_attendance_by_player(player_id)
        attendance_rate = sheet_api.get_player_attendance_rate(player_id)

        return render_template('attendance_player.html',
                               player=player,
                               attendance=attendance_data,
                               attendance_rate=attendance_rate)
    except Exception as e:
        flash(f'エラーが発生しました: {str(e)}', 'danger')
        return redirect(url_for('index'))

# ============ ペース分析 ============

@app.route("/analysis")
def analysis_menu():
    """分析メニュー画面"""
    return render_template('analysis_menu.html')

@app.route("/pace_analysis")
def pace_analysis():
    """県縦断駅伝ペース分析画面"""
    legs = sheet_api.get_ekiden_legs()
    positions = list(range(1, 12))  # 1〜11位
    teams = sheet_api.get_ekiden_teams()
    editions = sheet_api.get_ekiden_editions()
    # 回→年は大会の記録から取る（回+1956 の決め打ちは 2011・2020 の中止でずれていた＝穴のまとめ7回目 1）
    kai_year = {}
    try:
        from services import ekiden_history
        for r in sheet_api.get_all_races():
            if r.get('race_name') == '山形県縦断駅伝競走大会':
                for x in ekiden_history.get_ekiden_history(r):
                    if x.get('kai') and x.get('year'):
                        kai_year.setdefault(int(x['kai']), str(x['year']))
    except Exception as e:
        print('pace_analysis kai_year', e)
    return render_template('pace_analysis.html',
                           legs=legs,
                           positions=positions,
                           teams=teams,
                           editions=editions,
                           kai_year=kai_year)


@app.route("/api/pace_analysis")
def api_pace_analysis():
    """ペース分析APIエンドポイント"""
    leg = request.args.get('leg', '第１区遊佐～酒田')
    position = request.args.get('position', '1')

    try:
        data = sheet_api.filter_ekiden_pace_data(leg, position)
        if isinstance(data, dict) and 'error' in data:
            return jsonify({'error': data['error']}), 400
        return jsonify({'data': data})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route("/api/team_sections")
def api_team_sections():
    """チーム大会別区間一覧APIエンドポイント"""
    team = request.args.get('team', '南陽東置賜')
    edition = request.args.get('edition', '60')

    try:
        data = sheet_api.get_team_edition_sections(team, edition)
        if isinstance(data, dict) and 'error' in data:
            return jsonify({'error': data['error']}), 400
        return jsonify({'data': data})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route("/api/team_section_all_editions")
def api_team_section_all_editions():
    """チーム区間全大会一覧APIエンドポイント"""
    team = request.args.get('team', '南陽東置賜')
    leg = request.args.get('leg', '第１区遊佐～酒田')

    try:
        data = sheet_api.get_team_section_all_editions(team, leg)
        if isinstance(data, dict) and 'error' in data:
            return jsonify({'error': data['error']}), 400
        return jsonify({'data': data})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ============ メイン ============

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1", host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
