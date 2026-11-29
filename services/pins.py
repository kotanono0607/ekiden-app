"""選手ごとの4桁の数字（2026-11-29）。

- 置き場＝Firestore の auth_pins（文書ID＝選手ID）。★選手の文書・写し・書き出しには入れない。
- 数字そのものは持たない＝HMAC(SECRET_KEY, 選手ID:数字) だけ。数字は発行した時に1度だけ画面に出す。
- v＝数字の版。振り直すと変わる＝前の数字で入っていた端末は外れる。
- admin＝管理者に指名された人（kota さんが指名）。cookie には焼かず、ここを毎回見る。
"""
import hmac
import secrets
import threading
import time

from services import store

COL = 'auth_pins'
_TTL = 60  # 1台で動かすので、振り直しはこの台では即、遅くても60秒で効く
_cache = {}
_lock = threading.Lock()
_secret = {'k': b''}


def init(secret_key):
    _secret['k'] = secret_key.encode('utf-8')


def _h(pid, pin):
    return hmac.new(_secret['k'], f'pin:{pid}:{pin}'.encode('utf-8'), 'sha256').hexdigest()


def get(pid):
    pid = str(pid or '')
    if not pid:
        return None
    now = time.time()
    with _lock:
        hit = _cache.get(pid)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    d = store.backend().get(COL, pid)
    with _lock:
        _cache[pid] = (now, d)
    return d


def all_docs():
    return {i: d for i, d in store.backend().all_docs(COL)}


def _put(pid, d):
    store.backend().set(COL, pid, d)
    with _lock:
        _cache[pid] = (time.time(), d)


def issue(pid, by):
    """新しい数字を作って返す（★返り値は画面に1度だけ出す。どこにも書かない）"""
    pin = '%04d' % secrets.randbelow(10000)
    d = dict(get(pid) or {})
    d.update(h=_h(pid, pin), v=secrets.token_hex(8), set_at=store.now_iso(), set_by=by, revoked=False)
    d.setdefault('admin', False)
    _put(pid, d)
    return pin


def revoke(pid, by):
    d = dict(get(pid) or {})
    if not d:
        return
    d.update(h='', v=secrets.token_hex(8), revoked=True, set_at=store.now_iso(), set_by=by)
    _put(pid, d)


def set_admin(pid, flag, by):
    d = dict(get(pid) or {})
    d.update(admin=bool(flag), admin_by=by, admin_at=store.now_iso())
    d.setdefault('h', '')
    d.setdefault('v', secrets.token_hex(8))
    _put(pid, d)


def check(pid, pin):
    d = get(pid)
    if not d or not d.get('h') or d.get('revoked'):
        return None
    return d if hmac.compare_digest(d['h'], _h(pid, pin)) else None


def version(pid):
    d = get(pid)
    if not d or not d.get('h') or d.get('revoked'):
        return None
    return d.get('v')


def is_admin(pid):
    d = get(pid)
    return bool(d and d.get('admin') and d.get('h') and not d.get('revoked'))


# ---- 締め出し：選手ごと（5回で15分）＋全体（10分に30回で10分）。入っている人はそのまま ----
_fails = {}
_all_fails = []
PER_MAX, PER_WIN = 5, 900
ALL_MAX, ALL_WIN = 30, 600


def locked(pid):
    now = time.time()
    with _lock:
        _all_fails[:] = [t for t in _all_fails if now - t < ALL_WIN]
        f = _fails.get(pid, [])
        f = [t for t in f if now - t < PER_WIN]
        _fails[pid] = f
        if len(_all_fails) >= ALL_MAX:
            return 'all'
        if len(f) >= PER_MAX:
            return 'one'
    return ''


def fail(pid):
    now = time.time()
    with _lock:
        _fails.setdefault(pid, []).append(now)
        _all_fails.append(now)


def clear_fails(pid):
    with _lock:
        _fails.pop(pid, None)
