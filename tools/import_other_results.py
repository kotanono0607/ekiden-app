"""県縦断11チームの名簿と、陸連の結果（チーム基盤が名簿に当てた表）を Firestore へ入れる（2026-11-29）。

入れる物：
  kj_roster      ← data/roster.csv（第70回の登録・文書ID＝no）
  other_results  ← data/jaaf_matched.csv の「確定」で記録の在る行だけ（要確認は入れない＝同姓同名の他人の恐れ）
★上書きは中身が変わった時だけ。消えた行は消さない（印も付けない＝元の表は追記で育つ）。
★陸連の結果を集める・名簿に当てるのはチーム基盤（C:\\LifeOS\\team の jaaf_results.py → jaaf_match.py）。
  その後にこれを回すと、アプリの「他チームの今年」が新しくなる。

使い方: python tools/import_other_results.py <チーム基盤の data フォルダ> [--dry]
"""
import csv
import hashlib
import io
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services import store  # noqa: E402

KEEP_ROSTER = ('no', 'team', 'name', 'affil', 'grade')
KEEP_RES = ('no', 'team', 'season', 'date', 'meet', 'event', 'event_raw', 'round', 'heat', 'mark', 'mark_sec',
            'wind', 'rank', 'affil_res', 'grade_res', 'why')


def _rows(path):
    return list(csv.DictReader(io.open(path, encoding='utf-8-sig', newline='')))


def _id(r):
    k = '|'.join(r.get(x, '') for x in ('no', 'meet_key', 'event_raw', 'round', 'heat', 'mark'))
    return hashlib.sha1(k.encode('utf-8')).hexdigest()[:20]


def main():
    data, dry = sys.argv[1], '--dry' in sys.argv
    roster = {r['no']: {k: r.get(k, '') for k in KEEP_ROSTER} for r in _rows(os.path.join(data, 'roster.csv'))}
    res = {}
    for r in _rows(os.path.join(data, 'jaaf_matched.csv')):
        if r.get('level') != '確定' or not r.get('mark_sec') or r.get('relay') == '1' or r.get('no') not in roster:
            continue
        res[_id(r)] = {k: r.get(k, '') for k in KEEP_RES}
    print('roster', len(roster), 'results', len(res))
    if dry:
        return
    fs = store.backend()
    from google.cloud import firestore
    db = fs.db
    stat = {'new': 0, 'changed': 0, 'same': 0}
    for col, docs in (('kj_roster', roster), ('other_results', res)):
        have = {i: d.get('_hash') for i, d in fs.all_docs(col)}
        batch, n = db.batch(), 0
        for i, d in docs.items():
            d = dict(d)
            d['_hash'] = store.doc_hash(d)
            if have.get(i) == d['_hash']:
                stat['same'] += 1
                continue
            stat['new' if i not in have else 'changed'] += 1
            d['updated_at'] = store.now_iso()
            d['src'] = 'jaaf_matched' if col == 'other_results' else 'roster'
            batch.set(db.collection(store._name(col)).document(i), d)
            n += 1
            if n % 400 == 0:
                batch.commit()
                batch = db.batch()
        batch.commit()
        print(col, json.dumps(stat, ensure_ascii=False))
    _ = firestore  # 使う前に読み込めるか確かめるだけ


if __name__ == '__main__':
    main()
