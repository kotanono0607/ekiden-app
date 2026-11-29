"""Firestore の読み書きの口（2026-11-28）。★Firestore に触るのはこのファイルだけ。

決まり（チーム基盤の移行計画 2026-11-05 に合わせる）
- 消さない。消す＝is_deleted を立てる（delete を1つも呼ばない）。
- 前の値を上書きする時は、前の値を `_changes` へ1件残してから書く。
- 書いた文書には `_hash`（fs_import.py と同じ作り方）を付け直す。

読む量を抑える仕組み（無料枠＝読み 5万/日）
- 画面が使う集まりは「写し」（`app_cache/{名前}`＝圧縮した1文書）から読む。
  写しは 24時間で作り直す。アプリが書いた時は、手元の写しを直して写しの文書を書き直す（読みは0）。
- Cloud Run は1台だけで動かす（max-instances=1）＝手元の写しは1つ。

手元で試す時
- 環境変数 STORE_LOCAL=<fs_export のフォルダ> で、Firestore の代わりに書き出しの jsonl を読む。
  書いた物はメモリにだけ残る（本物へは書かない）。
- 環境変数 FS_PREFIX=<前置き> で、集まりの名前の頭に前置きを付ける（本物に書く試験用）。
"""
import base64
import hashlib
import io
import json
import os
import threading
import time
import zlib
from datetime import datetime, timezone

PROJECT = os.environ.get("FS_PROJECT", "judan-ekiden-team")
PREFIX = os.environ.get("FS_PREFIX", "")
LOCAL_DIR = os.environ.get("STORE_LOCAL", "")
SNAPSHOT_TTL = int(os.environ.get("SNAPSHOT_TTL", str(24 * 3600)))
CHUNK = 700_000  # 1文書 1MiB の上限より小さく

NOT_IN_HASH = {"_hash", "_imported_at", "updated_at", "updated_by"}
# 書いた人（main.py が入れる＝選手ID／admin-pw／login-off）。無ければ空
WHO = lambda: ""


def _who():
    try:
        return WHO() or ""
    except Exception:
        return ""

# 読んだ文書の数（試験で「全件を読まない」を確かめる）
READS = {"n": 0}

_lock = threading.RLock()


def _name(col):
    return PREFIX + col


def doc_hash(d):
    """fs_import.py と同じ指紋"""
    body = {k: v for k, v in d.items() if k not in NOT_IN_HASH}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]


def now_iso():
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")


# ============ 下の口（Firestore か、手元の jsonl）============

class _FirestoreBackend:
    def __init__(self):
        from google.cloud import firestore
        self.fs = firestore
        self.db = firestore.Client(project=PROJECT)

    def get(self, col, doc_id):
        s = self.db.collection(_name(col)).document(str(doc_id)).get()
        READS["n"] += 1
        return s.to_dict() if s.exists else None

    def where_eq(self, col, field, value):
        from google.cloud.firestore_v1.base_query import FieldFilter
        q = self.db.collection(_name(col)).where(filter=FieldFilter(field, "==", value))
        out = [(s.id, s.to_dict() or {}) for s in q.stream()]
        READS["n"] += max(1, len(out))
        return out

    def all_docs(self, col):
        out = [(s.id, s.to_dict() or {}) for s in self.db.collection(_name(col)).stream()]
        READS["n"] += max(1, len(out))
        return out

    def set(self, col, doc_id, data):
        self.db.collection(_name(col)).document(str(doc_id)).set(data)

    def add(self, col, data):
        self.db.collection(_name(col)).document().set(data)


class _LocalBackend:
    """書き出し（fs_export の jsonl）を読む。書いた物はメモリだけ。"""

    def __init__(self, folder):
        self.folder = folder
        self.cols = {}

    def _col(self, col):
        if col not in self.cols:
            path = os.path.join(self.folder, f"{col}.jsonl")
            docs = {}
            if os.path.exists(path):
                for line in io.open(path, encoding="utf-8"):
                    if line.strip():
                        r = json.loads(line)
                        docs[r["id"]] = r["data"]
            self.cols[col] = docs
        return self.cols[col]

    def get(self, col, doc_id):
        READS["n"] += 1
        d = self._col(col).get(str(doc_id))
        return json.loads(json.dumps(d)) if d is not None else None

    def where_eq(self, col, field, value):
        out = [(i, dict(d)) for i, d in self._col(col).items() if d.get(field) == value]
        READS["n"] += max(1, len(out))
        return out

    def all_docs(self, col):
        out = [(i, dict(d)) for i, d in self._col(col).items()]
        READS["n"] += max(1, len(out))
        return out

    def set(self, col, doc_id, data):
        self._col(col)[str(doc_id)] = json.loads(json.dumps(data, default=str))

    def add(self, col, data):
        import uuid
        self.set(col, uuid.uuid4().hex[:20], data)


_backend = None


def backend():
    global _backend
    if _backend is None:
        _backend = _LocalBackend(LOCAL_DIR) if LOCAL_DIR else _FirestoreBackend()
    return _backend


# ============ 写し（app_cache）============

def _pack(obj):
    raw = zlib.compress(json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"), 9)
    s = base64.b64encode(raw).decode("ascii")
    return [s[i:i + CHUNK] for i in range(0, len(s), CHUNK)] or [""]


def _unpack(parts):
    return json.loads(zlib.decompress(base64.b64decode("".join(parts))).decode("utf-8"))


class Snapshot:
    """1つの集まり（または作った表）の写し。data＝{文書ID: 中身}。"""

    def __init__(self, key, builder, version='1'):
        self.key = key
        self.version = version  # 作り方を変えた時に上げる＝保存した写しを使わず作り直す
        self.builder = builder  # () -> {id: dict}（全部を読む＝作り直す時だけ呼ぶ）
        self.data = None
        self.built_at = 0.0

    def _load_saved(self):
        meta = backend().get("app_cache", self.key)
        if not meta or time.time() - float(meta.get("built_at", 0)) > SNAPSHOT_TTL or \
                str(meta.get("version", "1")) != self.version:
            return False
        parts = [meta.get("p0", "")]
        for i in range(1, int(meta.get("parts", 1))):
            d = backend().get("app_cache", f"{self.key}__{i}") or {}
            parts.append(d.get("p", ""))
        try:
            self.data = _unpack(parts)
        except Exception:
            return False
        self.built_at = float(meta["built_at"])
        return True

    def _save(self):
        parts = _pack(self.data)
        backend().set("app_cache", self.key, {
            "built_at": self.built_at, "parts": len(parts), "p0": parts[0],
            "count": len(self.data), "version": self.version, "note": "ekiden-app の読みを減らす写し（消してもよい・自動で作り直す）",
        })
        for i, p in enumerate(parts[1:], start=1):
            backend().set("app_cache", f"{self.key}__{i}", {"p": p})

    def rebuild(self):
        with _lock:
            self.data = self.builder()
            self.built_at = time.time()
            self._save()

    def get(self):
        with _lock:
            if self.data is not None and time.time() - self.built_at < SNAPSHOT_TTL:
                return self.data
            if not self._load_saved():
                self.rebuild()
            return self.data

    def patch(self, doc_id, doc):
        """アプリが書いた時に写しも直す（読みは0）。doc=None なら写しから外す。"""
        with _lock:
            data = self.get()
            if doc is None:
                data.pop(str(doc_id), None)
            else:
                data[str(doc_id)] = doc
            self._save()


def collection_builder(col, keep=None):
    """集まりを丸ごと読んで写しにする（keep で行を選ぶ）"""
    def build():
        return {i: _clean(d) for i, d in backend().all_docs(col) if keep is None or keep(d)}
    return build


def _clean(d):
    return {k: (v.isoformat() if hasattr(v, "isoformat") else v)
            for k, v in d.items() if k not in ("_imported_at",)}


# ============ 書く（消さない・前の値を残す）============

def create(col, doc_id, data):
    """新しく足す。★同じ ID が在れば上書きせず失敗。"""
    with _lock:
        if backend().get(col, doc_id) is not None:
            raise ValueError(f"{col}/{doc_id} は既に在る")
        data = dict(data)
        data.setdefault("created_at", now_iso())
        data["updated_at"] = now_iso()
        if _who():
            data.setdefault("created_by", _who())
            data["updated_by"] = _who()
        data["_hash"] = doc_hash(data)
        backend().set(col, doc_id, data)
        return _clean(data)


def update(col, doc_id, fields, before=None):
    """欄を直す。前の値を _changes へ残してから書く。返り値＝書いた後の中身。"""
    with _lock:
        if before is None:
            before = backend().get(col, doc_id)
        if before is None:
            raise KeyError(f"{col}/{doc_id} が無い")
        after = dict(before)
        after.update(fields)
        after.pop("_imported_at", None)
        after["updated_at"] = now_iso()
        if _who():
            after["updated_by"] = _who()
        after["_hash"] = doc_hash(after)
        if after.get("_hash") == before.get("_hash"):
            return _clean(before)
        backend().add("_changes", {
            "col": _name(col), "id": str(doc_id), "before": json.dumps(before, ensure_ascii=False, default=str),
            "after_hash": after["_hash"], "at": now_iso(), "by": "ekiden-app" + (":" + _who() if _who() else ""),
        })
        backend().set(col, doc_id, after)
        return _clean(after)


def soft_delete(col, doc_id, before=None):
    return update(col, doc_id, {"is_deleted": True}, before=before)


def where_eq(col, field, value):
    return [(i, _clean(d)) for i, d in backend().where_eq(col, field, value)]


def get(col, doc_id):
    d = backend().get(col, doc_id)
    return _clean(d) if d is not None else None
