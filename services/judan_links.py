"""県縦断駅伝のコース動画・配信・報告ツールの入口（kota 12-04「アプリのその他に統合」「特に、コース動画は必須」）。
元＝チームの Google サイト『南陽東置賜サイト』のボタンと、チームの YouTube の題名（2026-12-04 に写した）。"""

# (区, 区間, km, 撮った日, YouTube の動画 ID)
COURSE = [
    (1, '遊佐～酒田', '17.1', '2024-05-03', 'QpbZHAUmn4I'),
    (2, '酒田～黒森', '10.4', '2024-05-03', 'mCS00UmN6wI'),
    (3, '黒森～湯野浜', '10.9', '2024-05-03', 'fzE1nb2_YyE'),
    (4, '湯野浜～大山', '7.4', '2024-05-03', 'UXo91p6GOEA'),
    (5, '大山～鶴岡', '6.2', '2024-05-03', 'o-SrNDX8E0A'),
    (6, '鶴岡～藤島', '9.2', '2024-05-03', 'rXslJ_ikhbM'),
    (7, '藤島～狩川', '6.8', '2024-05-03', '1MOlz6asGsk'),
    (8, '狩川～古口', '20.2', '2024-05-03', 'LhdRGAm8YkY'),
    (9, '古口～升形', '9.6', '2024-05-03', 'pyCTEmgO0WA'),
    (10, '升形～鮭川', '5.9', '2024-05-03', 'h7X6iGUYizk'),
    (11, '鮭川～新庄', '10', '2024-05-03', '0rGDIOs4cMU'),
    (12, '新庄～舟形', '9.3', '2024-05-03', '9ys2fAZhiaY'),
    (13, '舟形～尾花沢', '13.9', '2024-05-03', 'JFm3zhcZrq4'),
    (14, '尾花沢～村山', '18.1', '2024-05-03', 'm-GcPBeqwk0'),
    (15, '村山～東根', '6.1', '2024-05-03', 'XfFyDhdqasM'),
    (16, '東根～天童', '8.5', '2024-05-03', 'b1EgBw9VvFs'),
    (17, '天童～寒河江', '11.3', '2024-05-03', 'nSujIH81Av8'),
    (18, '寒河江～大江', '7.2', '2024-05-03', '5b1yF1aOsjk'),
    (19, '大江～朝日', '11.3', '2024-05-03', 'O-wWB40s0KE'),
    (20, '朝日～白鷹', '16.1', '2024-05-03', 'T4mac1_-O2c'),
    (21, '白鷹～長井', '11.6', '2024-05-03', 'zeLV0USPiNc'),
    (22, '長井～川西', '13.0', '2026-04-12', 'gEQSAKZIsfI'),
    (23, '川西～米沢', '13.4', '2026-04-12', 'FM_sv6WdO5Q'),
    (24, '米沢～上郷', '3.3', '2026-04-12', '65RzY2ZOgSo'),
    (25, '上郷～亀岡', '7.6', '2026-04-12', 'in5XNPFJYuU'),
    (26, '亀岡～高畠', '3.1', '2026-04-12', 'V1rfkO_knGY'),
    (27, '高畠～南陽', '8.7', '2026-04-12', 'IGJwfGH1WXQ'),
    (28, '南陽～上山', '16.6', '2026-04-15', 's1yNC0tqBNY'),
    (29, '上山～山形', '14.2', '2026-04-15', 'NbhsnvVfHp8'),
]

# 大会の日の道具（サイトのボタンと同じ先）
TOOLS = [
    ('タイム差報告ツール', 'https://judan-ekiden.uk/report', 'bi-stopwatch'),
    ('タイム差報告ツールの使い方（PDF）', 'https://drive.google.com/file/d/1XYoCBNfV5CumRvhxmojY75QDLamtdWPA/view', 'bi-file-earmark-pdf'),
]
LIVE = [
    ('1日目', 'https://youtube.com/live/9Yvny_BojrY'),
    ('2日目', 'https://youtube.com/live/Z2VBD6va9Vc'),
    ('3日目', 'https://youtube.com/live/ESAAbMYYVis'),
]


def course_list():
    return [{'leg': n, 'route': r, 'km': km, 'shot': d, 'vid': v,
             'url': f'https://youtu.be/{v}', 'thumb': f'https://i.ytimg.com/vi/{v}/mqdefault.jpg'} for n, r, km, d, v in COURSE]


def course_of(leg):
    return next((c for c in course_list() if c['leg'] == int(leg)), None)
