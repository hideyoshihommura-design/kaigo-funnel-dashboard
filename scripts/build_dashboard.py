#!/usr/bin/env python3
"""介護校ファネルダッシュボード HTML ジェネレータ.

data.json（生の実数のみ）を受け取り、単一 HTML ファイルを出力する。

    python3 build_dashboard.py data.json -o index.html

出力に分析コメント・示唆・改善提案・データ品質注記は一切含めない。表・数値のみ。

2026-12-04 に全面的に作り直した。社長の会議で出る問い
（「今月は目標に届くか」「何月に取ったリードが何月に予約・面談・成約したか」
「残りのリードはあと何件か」）に、上から順に答えられる並びにしてある。
  1 今月の進捗（目標と実績・着地見込み）＋ 残り ＋ 率と単価
  2 リードがどう流れたか（① 獲得→予約 ② 予約→面談 ③ 面談→成約）
  3 ウェビナー別・展示会別
  4 赤が出たときに開く（折りたたみ）
  5 事業全体の累計（代理店はここだけ）
決めごとの理由は CLAUDE.md の「表示の決めごと」に書いてある。
"""

import argparse
import calendar
import datetime as dt
import html
import json
import os
import sys
from collections import defaultdict

# Chart.js はリポジトリ同梱のものをHTMLに埋め込む。CDN参照だと、社内ネットワークや
# オフラインで開いたときにグラフ枠が空白になり、しかも「データが無い」のか
# 「読み込めていない」のか閲覧者に区別がつかない。
CHARTJS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "assets", "chart.umd.js"
)

# **`config/channel_map.json` の channels（agency を除く）と、
# `fetch_data.py` の CHANNELS と、3つとも同じ並びにすること。**
# 「その他」は受け皿なので必ず最後。
CHANNELS = [
    ("event", "イベント"),
    ("web", "web"),
    ("line", "LINE"),
    ("referral", "紹介"),
    # ACG CareTech研究所（受託開発）。介護校とは別事業。
    ("caretech", "CareTech"),
    # 本部から一括でもらった架電リスト（2026-12-07 に314件）。
    ("honbu", "本部リスト"),
    ("other", "その他"),
]
CHANNEL_KEYS = [k for k, _ in CHANNELS]
# 本部リストは「取ったリード」ではないので、リード獲得（目標300と比べる行）・
# 全体CPLの分母には入れない。架電・予約・面談・成約・残りには入れる。
# ①の表では獲得月の行から外して1行にまとめる（獲得月が全部12月になるため）。
LIST_CH = "honbu"
# 古い data.json には無いチャネル。無ければ0件として扱う。
OPTIONAL_CHANNELS = {LIST_CH}

# 取引作成者別の内訳（data.json の is_attr）。検査で使う。
ATTR_BUCKETS = [("vendor", "架電業者"), ("inhouse", "社内")]
ATTR_KEYS = [k for k, _ in ATTR_BUCKETS]
ATTR_FIELDS = ("appts", "deals", "wons", "wonamt")

# 集計期間の頭。累計（全期間）はここから。
PERIOD_FROM = "2025-09"

# 架電業者の稼働開始日（2026-08-19）。この月は途中から動いているので、
# 1件あたりの費用（月額÷件数）を出さない。率と単価の「業者の架電単価」も
# 翌月から数える。
VENDOR_START_MONTH = "2026-08"

# ---- 1 今月の進捗 ----
# 目標（月あたり）。2026-12-04 に面談実施を 40 → 30 に変更（社長の黒字化の鎖
# 300/300/30/30/3 にそろえる）。商談化率・成約率は努力目標で、件数はマスト。
TARGETS = {"leads": 300, "cpl": 2000, "called": 300, "cappts": 30, "mtgs": 30,
           "wons": 3}
CONV_TARGET = 0.10   # 商談化率（面談予約 ÷ 架電件数）
WIN_TARGET = 0.10    # 成約率（成約 ÷ 面談実施）
# 社長のシミュレーターの前提単価。率と単価の箱の「前提」列に出す。
UNIT_PRICE = 800000
# 過去の月は何ヶ月ぶん並べるか（今月・着地見込みの右に続く）。
PROGRESS_PAST_MONTHS = 4
# 月初は数日ぶんの実績を月末まで引き伸ばすので、見込みが大きく振れる。
# この日数に満たないうちは見込みに達成・未達の色を付けない（灰色）。
PROJECT_MIN_DAYS = 7
# 率と単価の「直近」は締まった月をいくつ足すか。
RECENT_MONTHS = 3

# ---- 残り ----
# 入り（リード獲得）と出（新規着手）は常に同じ長さの窓で見る。
FLOW_WINDOW_DAYS = 30

# ---- 2 リードがどう流れたか ----
# これより前の月は1行・1列にまとめる。2026-04 より前は web広告も架電も無く、
# 予約も全期間で20件ほどで全部決着済み。
CHAIN_FROM = "2026-04"

# CareTech の折りたたみはこの月から（2026-12-04 ユーザー指示「11月の分からでいい」）。
CARETECH_FROM = "2026-11"

# 日次架電グラフの窓。90日あれば四半期ぶんの稼働が1日単位で残る。
DAILY_WINDOW_DAYS = 90
WD_JA = ["月", "火", "水", "木", "金", "土", "日"]

# 架電の棒は「新規着手」と「追いかけ」の2色。
CALL_NEW_COLOR = "#08959C"
CALL_FOLLOW_COLOR = "#C9C4B4"



# --------------------------------------------------------------------------
# 検証
# --------------------------------------------------------------------------

def fail(msg):
    print(f"[ERROR] {msg}", file=sys.stderr)
    sys.exit(1)


def warn(msg):
    print(f"[WARN] {msg}", file=sys.stderr)


def validate(data):
    weeks = data.get("week_starts")
    if not weeks:
        fail("week_starts が空です。")

    dates = []
    for w in weeks:
        try:
            d = dt.date.fromisoformat(w)
        except (ValueError, TypeError):
            fail(f"week_starts に不正な日付があります: {w!r}")
        if d.weekday() != 0:
            fail(f"week_starts は月曜日である必要があります: {w} ({d.strftime('%A')})")
        dates.append(d)

    for prev, cur in zip(dates, dates[1:]):
        gap = (cur - prev).days
        if gap != 7:
            fail(
                f"week_starts が連続していません: {prev.isoformat()} → {cur.isoformat()} "
                f"({gap}日)。リード0の週も飛ばさず入れてください。"
            )

    direct = data.get("direct")
    agency = data.get("agency")
    if not isinstance(direct, dict):
        fail("direct がありません。")
    if not isinstance(agency, dict):
        fail("agency がありません。")

    for w in weeks:
        if w not in direct:
            fail(f"direct に週 {w} がありません（0埋めで入れてください）。")
        if w not in agency:
            fail(f"agency に週 {w} がありません（0埋めで入れてください）。")

        row = direct[w]
        extra = set(row) - set(CHANNEL_KEYS)
        missing = set(CHANNEL_KEYS) - set(row)
        if extra:
            fail(f"direct[{w}] に未知のチャネルキー: {sorted(extra)}")
        if missing - OPTIONAL_CHANNELS:
            fail(f"direct[{w}] にチャネルキーが不足: {sorted(missing)}")

        for ch in CHANNEL_KEYS:
            if ch not in row:
                continue
            cell = row[ch]
            for f in ("leads", "deals", "won"):
                v = cell.get(f)
                if not isinstance(v, int) or isinstance(v, bool):
                    fail(f"direct[{w}][{ch}].{f} は整数である必要があります: {v!r}")
                if v < 0:
                    fail(f"direct[{w}][{ch}].{f} が負数です: {v}")
            cost = cell.get("cost", None)
            if cost is not None and (not isinstance(cost, (int, float)) or cost < 0):
                fail(f"direct[{w}][{ch}].cost が不正です: {cost!r}")
            wa = cell.get("won_amount", 0)
            if not isinstance(wa, (int, float)) or wa < 0:
                fail(f"direct[{w}][{ch}].won_amount が不正です: {wa!r}")
            if cell["won"] == 0 and wa:
                warn(f"direct[{w}][{ch}]: 成約0件なのに成約金額 {wa}")
            if cell["won"] > cell["deals"]:
                warn(f"direct[{w}][{ch}]: 成約数 {cell['won']} > 商談数 {cell['deals']}")
            # 商談はリード獲得週に置く決まりなので、商談数がリード数を超えるのは
            # 1コンタクトが複数取引を持つ場合だけ。多発するなら週の寄せ方を疑う。
            if cell["deals"] > cell["leads"]:
                warn(f"direct[{w}][{ch}]: 商談数 {cell['deals']} > リード数 {cell['leads']}")

        a = agency[w]
        for f in ("leads", "deals", "won"):
            v = a.get(f)
            if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                fail(f"agency[{w}].{f} が不正です: {v!r}")
        if a["won"] > a["deals"]:
            warn(f"agency[{w}]: 成約数 {a['won']} > 商談数 {a['deals']}")
        if a["deals"] > a["leads"]:
            warn(f"agency[{w}]: 商談数 {a['deals']} > リード数 {a['leads']}")

    lo, hi = dates[0], dates[-1] + dt.timedelta(days=6)
    for e in data.get("expos", []):
        try:
            d = dt.date.fromisoformat(e["date"])
        except (ValueError, TypeError, KeyError):
            fail(f"expos の date が不正です: {e!r}")
        if not (lo <= d <= hi):
            fail(f"expos '{e.get('name')}' の date {e['date']} が集計期間外です。")

    validate_calls(data)


def validate_calls(data):
    """calls は任意。無ければ日次架電ブロックを出さないだけで、他は従来通り動く。"""
    calls = data.get("calls")
    if calls is None:
        return
    if not isinstance(calls, dict):
        fail("calls は日付をキーにしたオブジェクトである必要があります。")
    for k, v in sorted(calls.items()):
        try:
            dt.date.fromisoformat(k)
        except (ValueError, TypeError):
            fail(f"calls に不正な日付キーがあります: {k!r}（YYYY-MM-DD）")
        if not isinstance(v, dict):
            fail(f"calls[{k}] がオブジェクトではありません。")
        # mtgs/props/wons/wonamt は一時期ここに入れていた（今は fs ブロック）。
        # 生成の途中で古い data.json を読むことがあるので、あっても弾かない。
        unknown = set(v) - {"calls", "connected", "appts", "called", "leads",
                            "mtgs", "props", "wons", "wonamt",
                            "vcalls", "vconn", "vcalled", "cappts"}
        if unknown:
            fail(f"calls[{k}] に未知のキー: {sorted(unknown)}")
        for f in ("calls", "connected", "appts", "called", "leads",
                  "vcalls", "vconn", "vcalled"):
            n = v.get(f, 0)
            if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                fail(f"calls[{k}].{f} は0以上の整数である必要があります: {n!r}")
        if v.get("connected", 0) > v.get("calls", 0):
            warn(f"calls[{k}]: 接続数 {v.get('connected')} > 架電数 {v.get('calls', 0)}")
        # かけた人数は架電数を超えられない（同じ人に複数回かけるので必ず以下）。
        for cnt, tot, lbl in (("called", "calls", "全体"),
                              ("vcalled", "vcalls", "架電業者")):
            if v.get(cnt, 0) > v.get(tot, 0):
                warn(f"calls[{k}]: {lbl}の架電件数 {v.get(cnt)} > "
                     f"架電数 {v.get(tot, 0)}")

    validate_conversion(data)


def validate_conversion(data):
    """call_conversion は週次（月曜キー）。架電→面談予約の転換。任意。"""
    conv = data.get("call_conversion")
    if conv is None:
        return
    if not isinstance(conv, dict):
        fail("call_conversion は週（月曜日）をキーにしたオブジェクトである必要があります。")
    for k, v in sorted(conv.items()):
        try:
            d = dt.date.fromisoformat(k)
        except (ValueError, TypeError):
            fail(f"call_conversion に不正な日付キーがあります: {k!r}")
        if d.weekday() != 0:
            fail(f"call_conversion のキーは月曜日である必要があります: {k}")
        unknown = set(v) - {"called", "appointed"}
        if unknown:
            fail(f"call_conversion[{k}] に未知のキー: {sorted(unknown)}")
        for f in ("called", "appointed"):
            n = v.get(f, 0)
            if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                fail(f"call_conversion[{k}].{f} は0以上の整数である必要があります: {n!r}")
        # 分母より分子が多いのは突き合わせ間違い。転換率が100%を超える。
        if v.get("appointed", 0) > v.get("called", 0):
            warn(f"call_conversion[{k}]: 面談予約 {v.get('appointed')} > "
                 f"架電したリード {v.get('called', 0)}")

    validate_is_attr(data)


def validate_is_attr(data):
    """is_attr は日次。取引作成者別（架電業者／社内）の内訳。任意."""
    attr = data.get("is_attr")
    if attr is None:
        return
    if not isinstance(attr, dict):
        fail("is_attr は日付をキーにしたオブジェクトである必要があります。")
    fs = data.get("fs") or {}
    tot = {f: 0 for f in ATTR_FIELDS}
    for k, v in sorted(attr.items()):
        try:
            dt.date.fromisoformat(k)
        except (ValueError, TypeError):
            fail(f"is_attr に不正な日付キーがあります: {k!r}（YYYY-MM-DD）")
        unknown = set(v) - set(ATTR_KEYS)
        if unknown:
            fail(f"is_attr[{k}] に未知の作成者キー: {sorted(unknown)}")
        for b in ATTR_KEYS:
            row = v.get(b) or {}
            for f in ATTR_FIELDS:
                n = row.get(f, 0)
                if not isinstance(n, int) or isinstance(n, bool) or n < 0:
                    fail(f"is_attr[{k}][{b}].{f} は0以上の整数である必要があります: {n!r}")
                tot[f] += n
            if row.get("wons", 0) == 0 and row.get("wonamt", 0):
                warn(f"is_attr[{k}][{b}]: 成約0件なのに成約金額 {row['wonamt']}")
    # 作成者2つを足した成約数は、FS側の成約数と同じ母集団（直契約）を
    # 割ったものなので一致するはず。ズレたらどちらかの絞り込みが変わっている。
    # FS側が多い方向は、成約日が集計期間の頭より前という稀なケースで起きうる。
    fs_wons = sum(v.get("wons", 0) for v in fs.values())
    if tot["wons"] > fs_wons:
        warn(f"is_attr の成約数合計 {tot['wons']} が fs の成約数合計 {fs_wons} を"
             "超えています。母集団の絞り込みがズレています。")

    # 面談予約は2つの軸で持っている。is_attr は「予約が入った日」、
    # direct は「そのリードを獲得した日」。同じ取引を違う日付に載せている
    # だけなので、直契約の合計は一致するはず。ズレたら軸の取り違えか、
    # どちらかの絞り込みが変わっている。
    direct_appts = sum(
        cell.get("appts", 0)
        for wk in (data.get("direct") or {}).values()
        for cell in wk.values()
    )
    if direct_appts and tot["appts"] != direct_appts:
        warn(f"面談予約の合計が軸によって違います: is_attr(予約日軸) {tot['appts']} "
             f"／ direct(獲得日軸) {direct_appts}。軸の取り違えを疑ってください。")

# --------------------------------------------------------------------------
# 書式
# --------------------------------------------------------------------------

def safe_div(num, den):
    """分母が 0/None なら None。0 や Infinity を作らない。"""
    if num is None or not den:
        return None
    return num / den


ZERO = '<span class="z">0</span>'
DASH = '<span class="z">—</span>'


def n(v):
    return f"{v:,.0f}" if v else ZERO


def yen(v):
    return f"¥{v:,.0f}" if v else DASH


def pct(a, b):
    r = safe_div(a, b)
    return DASH if r is None else f"{r * 100:.1f}%"


def prev_m(m):
    y, mo = int(m[:4]), int(m[5:7]) - 1
    return f"{y - 1}-12" if mo == 0 else f"{y}-{mo:02d}"


def next_m(m):
    y, mo = int(m[:4]), int(m[5:7]) + 1
    return f"{y + 1}-01" if mo == 13 else f"{y}-{mo:02d}"


class Page:
    """data.json から画面の部品を作る。集計は全部ここ。"""

    def __init__(self, data):
        self.D = data
        self.gen = data.get("generated_at") or ""
        calls = data.get("calls") or {}
        # 「今日」は架電データの最終日。生成日（JSTの今日）は朝の時点で
        # 架電0件なので、それを今日にすると経過日数だけ進んで見込みが下がる。
        self.last = max(calls) if calls else self.gen
        self.today = dt.date.fromisoformat(self.last)
        self.cur = self.last[:7]
        self.dim = calendar.monthrange(self.today.year, self.today.month)[1]
        self.elapsed = self.today.day
        self._monthly()
        self._cohort()

    # ---- 月の名前。今年は「12月」、それ以外は「25/09」 ----
    def ml(self, m):
        if m[:4] == self.cur[:4]:
            return f"{int(m[5:7])}月"
        return f"{m[2:4]}/{m[5:7]}"

    # ---- イベント軸の月次（重要値と同じ取り方） ----
    def _monthly(self):
        D = self.D
        K = defaultdict(lambda: defaultdict(float))
        for day, chs in (D.get("direct_day") or {}).items():
            K[day[:7]]["leads"] += sum(v.get("leads", 0) for c, v in chs.items()
                                       if c != LIST_CH)
        cats = D.get("ad_campaigns") or {}
        webinar = {c for c, kind in cats.items() if kind == "webinar"}
        if not cats:
            warn("data.json に ad_campaigns がありません。CPL（ウェビナー広告）が空欄になります。")
        for day, camps in (D.get("ad_day") or {}).items():
            for key, v in camps.items():
                if key.split("/", 1)[-1] in webinar:
                    K[day[:7]]["spend"] += v.get("spend", 0)
                    K[day[:7]]["cv"] += v.get("cv", 0)
        for day, v in (D.get("calls") or {}).items():
            for f in ("called", "cappts", "calls", "connected", "vcalls", "vconn",
                      "vcalled"):
                K[day[:7]][f] += v.get(f, 0)
        for day, v in (D.get("fs") or {}).items():
            for f in ("mtgs", "wons", "wonamt"):
                K[day[:7]][f] += v.get(f, 0)
        for day, v in (D.get("is_attr") or {}).items():
            K[day[:7]]["vappts"] += (v.get("vendor") or {}).get("appts", 0)
        for m in K:
            K[m]["cpl"] = safe_div(K[m]["spend"], K[m]["cv"]) or 0
        self.K = K
        self.months = sorted((m for m in K if m <= self.cur), reverse=True)
        self.shown = self.months[:PROGRESS_PAST_MONTHS + 1]

    # ---- コホート軸（獲得月）の月次 ----
    def _cohort(self):
        co = defaultdict(lambda: defaultdict(int))
        ch = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
        for day, chs in (self.D.get("direct_day") or {}).items():
            for c, v in chs.items():
                for f in ("leads", "called", "mtgs", "won", "backlog", "taisho"):
                    co[day[:7]][f] += v.get(f, 0)
                    ch[day[:7]][c][f] += v.get(f, 0)
        self.co, self.co_ch = co, ch
        # 本部リストを除いた獲得月の集計（①の月の行）と、本部リストだけの合計（①の1行）。
        self.co_x = defaultdict(lambda: defaultdict(int))
        self.co_list = defaultdict(int)
        for m, chs in ch.items():
            for c, v in chs.items():
                for f, x in v.items():
                    if c == LIST_CH:
                        self.co_list[f] += x
                    else:
                        self.co_x[m][f] += x
        self.has_taisho = any("taisho" in v for chs in
                              (self.D.get("direct_day") or {}).values()
                              for v in chs.values())
        if not self.has_taisho:
            warn("data.json に taisho がありません。対象外は0件として出します"
                 "（fetch_data.py を新しくしてから集計し直すと出ます）。")

    def backlog_total(self):
        return sum(v["backlog"] for v in self.co.values())

    def taisho_total(self):
        return sum(v["taisho"] for v in self.co.values())

    # ======================================================================
    # 1 今月の進捗
    # ======================================================================
    ROWS = [("leads", "リード獲得", None),
            ("cpl", "CPL", "ウェビナー広告"),
            ("called", "架電（新規着手）", None),
            ("cappts", "面談予約", None),
            ("mtgs", "面談実施", None),
            ("wons", "成約", None)]

    @staticmethod
    def _ok(f, v):
        return v <= TARGETS[f] if f == "cpl" else v >= TARGETS[f]

    def _cell(self, f, m, project=False, plain=False):
        k = self.K[m]
        v = k[f]
        if project:
            if f == "cpl":
                return f"<td>{DASH}</td>"
            v = v * self.dim / self.elapsed
        if f == "cpl" and not v:
            return f"<td>{DASH}</td>"
        cls = "good" if self._ok(f, v) else "bad"
        if plain:
            cls = "plain"
        elif project and self.elapsed < PROJECT_MIN_DAYS:
            cls = "weak"
        txt = yen(v) if f == "cpl" else f"{v:,.0f}"
        sub = ""
        # 率はセルの中に小さく。架電件数はすぐ上の行にあるので分母は書かない。
        # 成約率はここに出さない（2026-12-09）。その月の成約はその月の面談から
        # 出たものではなく（面談→成約に1ヶ月以上かかる）、月0〜2件で 0%↔25% を
        # 行き来するだけだった。着地見込みでは必ず今月と同じ値にもなる。
        # 成約率は ③（面談月ごと・同じ人で割る）に出す。
        if f == "cappts":
            sub = f"<i>商談化率 {pct(k['cappts'], k['called'])}</i>"
        return f'<td class="{cls}">{txt}{sub}</td>'

    def sec_progress(self):
        past = [m for m in self.shown if m != self.cur]
        h = ['<table class="prog"><thead><tr><th class="l">指標</th><th>目標／月</th>',
             f'<th class="now">{self.ml(self.cur)}<i>{self.elapsed}日経過／{self.dim}日</i></th>',
             '<th class="now">着地見込み<i>このペースなら</i></th>']
        h += [f"<th>{self.ml(m)}</th>" for m in past]
        h.append("</tr></thead><tbody>")
        for f, label, note in self.ROWS:
            t = yen(TARGETS[f]) if f == "cpl" else f"{TARGETS[f]:,}"
            if f == "cappts":
                t += f"<i>商談化率 {CONV_TARGET:.0%}</i>"
            lab = label + (f"<i>{note}</i>" if note else "")
            h.append(f'<tr><td class="l">{lab}</td><td class="tg">{t}</td>')
            h.append(self._cell(f, self.cur, plain=True))
            h.append(self._cell(f, self.cur, project=True))
            h += [self._cell(f, m) for m in past]
            h.append("</tr>")
        return "".join(h) + "</tbody></table>"

    # ---- 残り（今の状態。期間では動かさない） ----
    def sec_stock(self):
        since = (self.today - dt.timedelta(days=FLOW_WINDOW_DAYS - 1)).isoformat()
        inflow = sum(v.get("leads", 0)
                     for d, chs in (self.D.get("direct_day") or {}).items() if d >= since
                     for v in chs.values())
        out = sum(v.get("called", 0) for d, v in (self.D.get("calls") or {}).items()
                  if d >= since)
        return (f'<div class="stock"><div class="sl">残り（まだ架電していない）</div>'
                f'<div class="sb">{self.backlog_total():,}<small>件</small></div>'
                f'<div class="row"><span>リード獲得 {FLOW_WINDOW_DAYS}日</span><b>{inflow:,}</b></div>'
                f'<div class="row"><span>新規着手 {FLOW_WINDOW_DAYS}日</span><b>{out:,}</b></div>'
                f'<div class="row"><span>増減 {FLOW_WINDOW_DAYS}日</span><b>{inflow - out:+,}</b></div>'
                f'<div class="row sep"><span>対象外（架電せず）</span>'
                f'<b>{self.taisho_total():,}</b></div></div>')

    # ---- 率と単価（社長のシミュレーターの入力と同じ並び） ----
    def _vendor_full_months(self, keys):
        return [m for m in keys if VENDOR_START_MONTH < m < self.cur]

    def _rates(self, keys, win_rate=True):
        K = self.K
        s = {f: sum(K[m][f] for m in keys)
             for f in ("spend", "cv", "called", "cappts", "mtgs", "wons", "wonamt")}
        fee = self.D.get("vendor_fee")
        vm = self._vendor_full_months(keys)
        vc = sum(K[m]["vcalled"] for m in vm)
        unit = yen(fee * len(vm) / vc) if fee and vc else DASH
        return [("CPL", yen(safe_div(s["spend"], s["cv"]) or 0), yen(TARGETS["cpl"])),
                ("商談化率", pct(s["cappts"], s["called"]), f"{CONV_TARGET:.0%}"),
                # 直近3ヶ月では出さない（1 の成約率を外したのと同じ理由。
                # 面談と成約の月がずれるので、短い期間だと別の人で割ることになる）。
                ("成約率", pct(s["wons"], s["mtgs"]) if win_rate else DASH,
                 f"{WIN_TARGET:.0%}"),
                ("平均成約単価", yen(safe_div(s["wonamt"], s["wons"]) or 0),
                 f"¥{UNIT_PRICE // 10000}万"),
                ("架電単価（業者）", unit, "—")]

    def sec_rates(self):
        done = [m for m in self.months if m < self.cur][:RECENT_MONTHS]
        allm = [m for m in self.months if m >= PERIOD_FROM]
        if not done:
            return ""
        a, b = self._rates(done, win_rate=False), self._rates(allm)
        h = ['<table class="side"><thead><tr><th class="l"></th><th>前提</th>'
             f'<th>直近{len(done)}ヶ月<i>{self.ml(done[-1])}〜{self.ml(done[0])}</i></th>'
             '<th>全期間</th></tr></thead><tbody>']
        for (lab, v1, pre), (_, v2, _) in zip(a, b):
            h.append(f'<tr><td class="l">{lab}</td><td class="tg">{pre}</td>'
                     f"<td><b>{v1}</b></td><td>{v2}</td></tr>")
        return "".join(h) + "</tbody></table>"

    # ======================================================================
    # 2 リードがどう流れたか
    # ======================================================================
    def mcols(self):
        """月の列（新しいほうが左）。CHAIN_FROM より前は1列にまとめる。"""
        out, m = [], self.cur
        while m >= CHAIN_FROM:
            out.append(m)
            m = prev_m(m)
        return out

    def mhead(self):
        cs = self.mcols()
        return ([(self.ml(m), "mc br" if i == 0 else "mc") for i, m in enumerate(cs)]
                + [(f"〜{self.ml(prev_m(CHAIN_FROM))}", "mc")])

    def mcells(self, d, start=None):
        """{"YYYY-MM": 件数} を月の列に並べる。
        その行の月（start）より前の列は起こりえないので空欄。それ以外の0は灰色の0。"""
        cs = self.mcols()
        vals = [d.get(m, 0) for m in cs]
        vals.append(sum(v for k, v in d.items() if k[:2] == "20" and k < CHAIN_FROM))
        ok = [start is None or m >= start for m in cs] + [start is None or start < CHAIN_FROM]
        return [n(v) if o else "" for v, o in zip(vals, ok)]

    def old_label(self):
        return f"{self.ml(PERIOD_FROM)}〜{self.ml(prev_m(CHAIN_FROM))}"

    def _matrix(self, agg, head, metrics, group, extra=None, fmt=None):
        """行＝月、左に件数の列、右に月の列。agg[行の月] = {列の月|lost|pending: 件数}.
        extra=(見出し, 件数の列, {列の月: 件数}) は月の行の下に1行足す（合計にも入る）。"""
        # fmt は件数の列を文字にする。率の列を足すときに使う（率は行を足せないので、
        # 合計行も足した件数から計算し直す）。
        fmt = fmt or (lambda r: [n(x) for x in r])
        rows, tot, old = [], None, None
        tm, om = defaultdict(int), defaultdict(int)
        for m in sorted(agg, reverse=True):
            if m < PERIOD_FROM or m > self.cur:
                continue
            a = agg[m]
            r = metrics(m, a)
            tot = r if tot is None else [x + y for x, y in zip(tot, r)]
            mo = {k: v for k, v in a.items() if k[:2] == "20"}
            for k, v in mo.items():
                tm[k] += v
            if m < CHAIN_FROM:
                old = r if old is None else [x + y for x, y in zip(old, r)]
                for k, v in mo.items():
                    om[k] += v
                continue
            rows.append((self.ml(m), *fmt(r), *self.mcells(mo, m)))
        if old is not None:
            rows.append((self.old_label(), *fmt(old), *self.mcells(om)))
        if extra is not None:
            lab, r, mo = extra
            tot = r if tot is None else [x + y for x, y in zip(tot, r)]
            for k, v in mo.items():
                tm[k] += v
            rows.append((lab, *fmt(r), *self.mcells(mo)))
        if tot is None:
            return ""
        return tbl(head + self.mhead(), rows,
                   ("合計", *fmt(tot), *self.mcells(tm)), (len(head), group))

    def sec_chain1(self):
        # 獲得月 → 予約月。リード・架電・面談・成約・残りもすべて獲得月（コホート）。
        # 本部リストは獲得月の行から外して、下に1行でまとめる。
        chain = self.D.get("chain") or {}
        hb = self.D.get("chain_honbu") or {}
        hb_am = defaultdict(int)
        agg = {}
        months = set(chain) | {m for m, v in self.co_x.items() if v["leads"]}
        for gm in months:
            row = {a: sum(o.values()) for a, o in chain.get(gm, {}).items()}
            for a, o in hb.get(gm, {}).items():
                row[a] = row.get(a, 0) - sum(o.values())
                hb_am[a] += sum(o.values())
            agg[gm] = row

        def cols(c, appts):
            return [c["leads"], c["called"], appts, c["mtgs"], c["won"],
                    c["backlog"], c["taisho"]]

        def metrics(gm, a):
            return cols(self.co_x[gm], sum(a.values()))
        extra = None
        if self.co_list.get("leads"):
            extra = ("本部リスト", cols(self.co_list, sum(hb_am.values())), hb_am)
        head = [("リードを取った月", "l"), ("リード", ""), ("架電した", "a"),
                ("予約になった", "a"), ("面談した", ""), ("成約", "a"),
                ("未着手（架電できる）", ""), ("対象外", "x")]
        return self._matrix(agg, head, metrics, "予約になった月", extra)

    def sec_chain2(self):
        # 予約月 → 面談月。行ごとに 予約 ＝ 面談 ＋ 流れた ＋ まだ で閉じる。
        agg = {}
        for per in (self.D.get("chain") or {}).values():
            for am, outs in per.items():
                s = agg.setdefault(am, defaultdict(int))
                for k, v in outs.items():
                    s[k] += v

        def metrics(am, s):
            done = sum(v for k, v in s.items() if k[:2] == "20")
            return [sum(s.values()), done, s.get("lost", 0), s.get("pending", 0)]
        head = [("予約が入った月", "l"), ("予約", ""), ("面談した", "a"),
                ("流れた", ""), ("まだ", "")]
        return self._matrix(agg, head, metrics, "面談した月")

    def sec_chain3(self):
        # 面談月 → 成約月。行ごとに 面談 ＝ 成約 ＋ 不成約 ＋ まだ で閉じる。
        mc = self.D.get("mtg_chain")
        if mc is None:
            warn("data.json に mtg_chain がありません。③ 面談→成約 を出せません"
                 "（fetch_data.py を新しくしてから集計し直すと出ます）。")
            return ""

        def metrics(mm, a):
            won = sum(v for k, v in a.items() if k[:2] == "20")
            return [sum(a.values()), won, a.get("lost", 0), a.get("pending", 0)]
        # 成約率＝成約 ÷ 面談（その月に面談した人のうち何人成約したか）。
        # 分子と分母が同じ人なので、1 の表から移した（2026-12-09）。
        # 新しい月は「まだ」が多いので低く出る。決着してから読む。
        def fmt(r):
            return [n(r[0]), n(r[1]), pct(r[1], r[0]), n(r[2]), n(r[3])]
        head = [("面談した月", "l"), ("面談", ""), ("成約", "a"),
                (f"成約率<i>目標 {WIN_TARGET:.0%}</i>", ""), ("不成約", ""), ("まだ", "")]
        return self._matrix(mc, head, metrics, "成約した月", fmt=fmt)

    # ======================================================================
    # 3 ウェビナー別・展示会別
    # ======================================================================
    def dig_webinar(self):
        head = [("回", "l"), ("費用", ""), ("CV", ""), ("CPL", "a"), ("CTR", ""),
                ("商談", ""), ("商談化率", ""), ("成約", "")]
        rows = []
        for w in reversed(self.D.get("webinars") or []):
            # 分母は広告シートのCV（申込の延べ数）。HubSpotのコンタクトは
            # ユニークなので、同じ人が複数回申し込むと少なく出てCPLが高く見える。
            cv = w.get("cv")
            if cv is None:
                cv = w.get("leads", 0)
            cost = w.get("cost") or 0
            rows.append((html.escape(w["name"]), yen(cost), n(cv), yen(safe_div(cost, cv) or 0),
                         pct(w.get("clicks", 0), w.get("imp", 0)),
                         n(w.get("deals", 0)), pct(w.get("deals", 0), cv),
                         n(w.get("won", 0))))
        return tbl(head, rows)

    def dig_expo(self):
        # 費用の分かる展示会だけ（channel_map.json の expo_route_to_sheet_name）。
        head = [("展示会", "l"), ("費用", ""), ("リード", ""), ("CPL", "a"),
                ("商談", ""), ("商談化率", ""), ("成約", "")]
        rows = []
        for e in sorted(self.D.get("expos") or [], key=lambda x: x["date"], reverse=True):
            cost, ld = e.get("cost") or 0, e.get("leads") or 0
            rows.append((html.escape(e["name"]), yen(cost), n(ld), yen(safe_div(cost, ld) or 0),
                         n(e.get("deals", 0)), pct(e.get("deals", 0), ld),
                         n(e.get("won", 0))))
        return tbl(head, rows)

    # ======================================================================
    # 4 赤が出たときに開く
    # ======================================================================
    def dig_leads(self):
        by = defaultdict(lambda: defaultdict(int))
        for day, chs in (self.D.get("direct_day") or {}).items():
            for c, v in chs.items():
                by[day[:7]][c] += v.get("leads", 0)
        # 合計は1の「リード獲得」と同じ数（本部リストを除く）。
        head = [("月", "l"), ("合計<i>本部リスト除く</i>", "a")] + [(nm, "") for _, nm in CHANNELS]
        rows = [(self.ml(m), n(sum(v for c, v in by[m].items() if c != LIST_CH)),
                 *[n(by[m][c]) for c in CHANNEL_KEYS])
                for m in self.months if m >= PERIOD_FROM]
        return tbl(head, rows)

    def dig_cpl(self):
        head = [("月", "l"), ("広告費", ""), ("CV", ""), ("CPL", "a")]
        rows = [(self.ml(m), yen(self.K[m]["spend"]), n(self.K[m]["cv"]),
                 yen(self.K[m]["cpl"])) for m in self.months if self.K[m]["spend"]]
        return tbl(head, rows)

    def dig_calls(self):
        fee = self.D.get("vendor_fee")
        if not fee:
            warn("data.json に vendor_fee がありません。架電単価・予約単価が空欄になります"
                 "（config/callers.json の monthly_fee_yen）。")
        head = [("月", "l"), ("業者 新規着手", "a"), ("目標", ""), ("架電数", ""),
                ("接続率", ""), ("業者が取った予約", ""), ("架電単価", ""), ("予約単価", "")]
        rows = []
        for m in [x for x in self.months if x >= VENDOR_START_MONTH]:
            k = self.K[m]
            part = m == self.cur or m == VENDOR_START_MONTH
            mid = '<span class="z">月の途中</span>'
            rows.append((self.ml(m), n(k["vcalled"]), f"{TARGETS['called']:,}",
                         n(k["vcalls"]), pct(k["vconn"], k["vcalls"]), n(k["vappts"]),
                         mid if part else yen(safe_div(fee, k["vcalled"]) or 0),
                         mid if part else yen(safe_div(fee, k["vappts"]) or 0)))
        return tbl(head, rows)

    def dig_vendor_weeks(self):
        """架電業者の週次。業者のアカウントで切るので、社内が架電しても混ざらない。"""
        wk = defaultdict(lambda: defaultdict(int))
        for d, v in (self.D.get("calls") or {}).items():
            key = monday_of(dt.date.fromisoformat(d)).isoformat()
            wk[key]["calls"] += v.get("vcalls", 0)
            wk[key]["conn"] += v.get("vconn", 0)
            wk[key]["called"] += v.get("vcalled", 0)
            wk[key]["days"] += 1 if v.get("vcalls", 0) else 0
        for d, v in (self.D.get("is_attr") or {}).items():
            key = monday_of(dt.date.fromisoformat(d)).isoformat()
            wk[key]["appts"] += (v.get("vendor") or {}).get("appts", 0)
        keys = sorted((k for k in wk if wk[k]["calls"]), reverse=True)
        head = [("週", "l"), ("架電数", ""), ("架電件数", "a"), ("稼働日数", ""),
                ("接続数", ""), ("接続率", ""), ("面談予約", "a"), ("商談化率", "")]
        rows = []
        for k in keys:
            w = wk[k]
            d = dt.date.fromisoformat(k)
            rows.append((f"{d.month}/{d.day}〜", n(w["calls"]), n(w["called"]),
                         n(w["days"]), n(w["conn"]), pct(w["conn"], w["calls"]),
                         n(w["appts"]), pct(w["appts"], w["called"])))
        return tbl(head, rows)

    def daily_chart(self):
        """直近の日次の架電（新規着手＋追いかけ）。平日と、土日でも架電があった日。"""
        calls = self.D.get("calls") or {}
        if not calls:
            return None
        end = self.today
        start = end - dt.timedelta(days=DAILY_WINDOW_DAYS - 1)
        first = dt.date.fromisoformat(min(calls))
        d = max(start, first)
        labels, new, follow = [], [], []
        while d <= end:
            v = calls.get(d.isoformat(), {})
            c, cd = v.get("calls", 0), v.get("called", 0)
            if d.weekday() < 5 or c:
                labels.append(f"{d.month}/{d.day}({WD_JA[d.weekday()]})")
                new.append(cd)
                follow.append(c - cd)
            d += dt.timedelta(days=1)
        return {"labels": labels, "new": new, "follow": follow,
                "span": f"{max(start, first).isoformat()} 〜 {end.isoformat()}"}

    def dig_stock(self):
        head = ([("リードを取った月", "l"), ("残り", "a")] + [(nm, "") for _, nm in CHANNELS]
                + [("対象外", "x")])
        rows = []
        for m in sorted(self.co_ch, reverse=True):
            chs = self.co_ch[m]
            b = sum(chs[c]["backlog"] for c in CHANNEL_KEYS)
            t = sum(chs[c]["taisho"] for c in CHANNEL_KEYS)
            if not b and not t:
                continue
            rows.append((self.ml(m), n(b), *[n(chs[c]["backlog"]) for c in CHANNEL_KEYS],
                         n(t)))
        return tbl(head, rows)

    def dig_won(self):
        K = self.K
        head = [("月", "l"), ("面談実施", ""), ("成約", "a"), ("成約率", ""),
                ("成約金額", ""), ("平均単価", "")]
        rows = [(self.ml(m), n(K[m]["mtgs"]), n(K[m]["wons"]), pct(K[m]["wons"], K[m]["mtgs"]),
                 yen(K[m]["wonamt"]), yen(safe_div(K[m]["wonamt"], K[m]["wons"]) or 0))
                for m in self.months if m >= PERIOD_FROM]
        return tbl(head, rows)

    def dig_caretech(self):
        sp, cv = defaultdict(float), defaultdict(float)
        for day, camps in (self.D.get("ad_day") or {}).items():
            v = camps.get("Meta/あおぞらTech")
            if v:
                sp[day[:7]] += v.get("spend", 0)
                cv[day[:7]] += v.get("cv", 0)
        # リードから後ろはコホート軸（そのリードを獲得した月に載せる）。
        # 率の分子と分母が同じ集団になるのはこの軸だけ。
        # 面談率＝面談実施÷着手数、成約率＝成約÷面談実施（1 の成約率と同じ式）。
        keys = ("leads", "called", "appts", "mtgs", "won")
        co = defaultdict(lambda: dict.fromkeys(keys, 0))
        ct = self.D.get("caretech")
        if isinstance(ct, dict):
            # 受託開発資料請求フォームを出した人全員（介護校から来ていた人も含む）。
            # 月はフォームを出した月。人数で数える（fetch_data.build_caretech）。
            for m, v in ct.items():
                for k in keys:
                    co[m][k] += v.get(k, 0)
        else:
            warn("data.json に caretech がありません。CareTech の表は route が "
                 "受託開発資料請求フォームの人だけで出します（介護校から来ていた人が抜けます）。")
            for day, chs in (self.D.get("direct_day") or {}).items():
                v = chs.get("caretech", {})
                for k in keys:
                    co[day[:7]][k] += v.get(k, 0)
        # 本番の配信を始めた 2026-11 から。9月のテスト配信と4月の1件は出さない
        # （合計にも入れない）。
        ms = sorted((m for m in set(sp) | {m for m in co if co[m]["leads"]}
                     if m >= CARETECH_FROM), reverse=True)
        head = [("獲得月", "l"), ("広告費", ""), ("CV", ""), ("CPL", "a"), ("リード", ""),
                ("着手数", ""), ("面談予約", ""), ("面談実施", ""), ("面談率", "a"),
                ("成約", ""), ("成約率", "a")]

        def row(label, s, c, v):
            return (label, yen(s), n(c), yen(safe_div(s, c) or 0), n(v["leads"]),
                    n(v["called"]), n(v["appts"]), n(v["mtgs"]),
                    pct(v["mtgs"], v["called"]), n(v["won"]), pct(v["won"], v["mtgs"]))

        rows = [row(self.ml(m), sp[m], cv[m], co[m]) for m in ms]
        tot = {k: sum(co[m][k] for m in ms) for k in keys}
        total = row("合計", sum(sp[m] for m in ms), sum(cv[m] for m in ms), tot)
        return tbl(head, rows, total_row=total)

    # ======================================================================
    # 5 事業全体の累計
    # ======================================================================
    def sec_business(self):
        s, a = defaultdict(float), defaultdict(float)
        for chs in (self.D.get("direct") or {}).values():
            for c, v in chs.items():
                for k in ("leads", "cost", "deals", "won", "won_amount"):
                    s[k] += v.get(k) or 0
                # CPLの分母は広告シートのCV（あるチャネル）とリード数。
                # 本部リストは費用をかけて取ったリードではないので分母に入れない。
                if c != LIST_CH:
                    s["cvden"] += v.get("cv") or v.get("leads") or 0
        for v in (self.D.get("agency") or {}).values():
            for k in ("leads", "deals", "won", "won_amount"):
                a[k] += v.get(k) or 0

        def cards(items):
            return '<div class="biz">' + "".join(
                f'<div class="bc"><div class="cl">{lab}</div><div class="cv">{val}</div></div>'
                for lab, val in items) + "</div>"
        direct = cards([("総リード数", n(s["leads"])), ("総費用", yen(s["cost"])),
                        ("全体CPL", yen(safe_div(s["cost"], s["cvden"]) or 0)),
                        ("総商談数", n(s["deals"])), ("商談化率", pct(s["deals"], s["leads"])),
                        ("総成約数", n(s["won"])), ("成約率", pct(s["won"], s["deals"])),
                        ("成約金額", yen(s["won_amount"]))])
        agency = cards([("総リード数", n(a["leads"])), ("総商談数", n(a["deals"])),
                        ("商談化率", pct(a["deals"], a["leads"])), ("総成約数", n(a["won"])),
                        ("成約率", pct(a["won"], a["deals"])), ("成約金額", yen(a["won_amount"]))])
        return (f'<div class="q"><b>直契約</b></div>{direct}'
                f'<div class="q" style="margin-top:10px"><b>代理店</b></div>{agency}')


def monday_of(d):
    return d - dt.timedelta(days=d.weekday())


def tbl(head, rows, total_row=None, group=None):
    """head = [(見出し, class)]。group=(左の列数, 月の列の見出し) で月の列に上見出しを付ける。"""
    h = ['<table class="mat"><thead>' if group else "<table><thead>"]
    if group:
        pre, label = group
        h.append(f'<tr class="grp"><th colspan="{pre}"></th>'
                 f'<th class="mc br" colspan="{len(head) - pre}">{label}</th></tr>')
    h.append("<tr>")
    h += [f'<th class="{c}">{t}</th>' for t, c in head]
    h.append("</tr></thead><tbody>")
    if total_row:
        h.append('<tr class="tot">' + "".join(
            f'<td class="{c}">{v}</td>' for v, (_, c) in zip(total_row, head)) + "</tr>")
    for r in rows:
        h.append("<tr>" + "".join(
            f'<td class="{c}">{v}</td>' for v, (_, c) in zip(r, head)) + "</tr>")
    return "".join(h) + "</tbody></table>"


def fold(fid, title, summary, body, opened=False):
    """折りたたみ。開閉はこの端末に憶える（FOLD_JS）。opened は初めて開いた人の既定。"""
    op = " open" if opened else ""
    return (f'<details class="fold" id="{fid}"{op}><summary><b>{title}</b>'
            f'<span class="sm">{summary}</span></summary>'
            f'<div class="fb">{body}</div></details>')



# --------------------------------------------------------------------------
# 見た目
# --------------------------------------------------------------------------

CSS = """
:root{--ink:#575656;--strong:#3E3D3C;--muted:#8A8785;--line:#E3DCCC;--bg:#f8f5ee;
--card:#fff;--head:#F2EEE3;--brand:#08959C;--ans:#EAF6F6;--good:#2e7d4f;--bad:#b3261e;}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font-size:13px;line-height:1.5;
font-family:-apple-system,BlinkMacSystemFont,"Hiragino Kaku Gothic ProN","Yu Gothic",
"Noto Sans JP",Meiryo,sans-serif;}
.wrap{max-width:1180px;margin:0 auto;padding:20px 16px 60px;}
header h1{font-size:18px;margin:0;color:var(--strong);}
header .sub{color:var(--muted);font-size:11px;}
h2{font-size:15px;color:var(--strong);margin:30px 0 2px;}
h2 .num{display:inline-block;background:var(--brand);color:#fff;border-radius:50%;width:20px;
height:20px;text-align:center;font-size:12px;line-height:20px;margin-right:6px;}
.q{font-size:12px;color:var(--muted);margin:0 0 10px;}
.box{background:var(--card);border:1px solid var(--line);border-radius:10px;overflow-x:auto;}
.top{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:16px;align-items:start;}
@media (max-width:1000px){.top{grid-template-columns:1fr;}}
table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums;}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap;}
th{background:var(--head);font-size:11px;color:var(--muted);font-weight:700;}
th i,td i{display:block;font-style:normal;font-size:10px;font-weight:400;color:var(--muted);}
td{font-size:13px;color:var(--strong);}
.l{text-align:left;} td.l{font-weight:700;}
th.a{background:#d7eeee;color:#05676c;} td.a{background:var(--ans);font-weight:700;}
th.x,td.x{color:#9a948a;}
tr.tot td{border-bottom:2px solid #c9c0aa;}
.z{color:#c9c4b4;font-weight:400;}
/* 月の列が並ぶ表は中身の幅で止める。幅いっぱいに広げると、左の件数の列と
   月の列のあいだが大きく空く（2026-12-04 に一度そうなった）。 */
th.mc,td.mc{min-width:44px;font-weight:400;}
th.mc.br,td.mc.br{border-left:2px solid var(--line);}
table.mat{width:auto;}
.box:has(table.mat){width:fit-content;max-width:100%;}
tr.grp th{background:var(--head);border-bottom:none;padding-bottom:0;}
tr.grp th.mc{text-align:left;color:var(--strong);}
table.prog td{font-size:15px;font-weight:700;padding:9px 12px;}
table.prog td.l{font-size:13px;}
table.prog th.now{background:#d7eeee;color:#05676c;}
td.tg{color:var(--muted);font-weight:400!important;font-size:13px!important;}
/* 過去の月は文字の色だけ。背景まで塗ると表全体が赤と緑で埋まる。 */
td.good{color:var(--good);}
td.bad{color:var(--bad);}
td.plain{background:var(--ans);}
td.weak{color:var(--muted);}
.stack{display:grid;gap:12px;}
.stock{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;}
.stock .sl,.boxh{font-size:11px;color:var(--muted);font-weight:700;}
.boxh{padding:10px 12px 0;}
.stock .sb{font-size:34px;font-weight:700;color:var(--strong);line-height:1.2;margin:2px 0 6px;}
.stock .sb small{font-size:13px;color:var(--muted);margin-left:2px;}
.stock .row{display:flex;justify-content:space-between;border-top:1px solid var(--line);
padding:5px 0;font-size:12px;}
.stock .row b{color:var(--strong);font-size:14px;}
.stock .row.sep{border-top:1px dashed #d8d0bf;margin-top:6px;padding-top:6px;color:#9a948a;}
table.side td{font-size:13px;}
details{background:var(--card);border:1px solid var(--line);border-radius:10px;margin:8px 0;}
summary{cursor:pointer;padding:10px 14px;list-style:none;display:flex;align-items:center;gap:10px;
flex-wrap:wrap;}
summary::-webkit-details-marker{display:none;}
summary::before{content:"▶";font-size:10px;color:var(--muted);}
details[open] summary::before{content:"▼";}
summary b{color:var(--strong);font-size:13px;}
summary .sm{font-size:11px;color:var(--muted);}
.fb{border-top:1px solid var(--line);overflow-x:auto;}
.fb h4{margin:12px 12px 6px;font-size:12px;color:var(--strong);}
.chart{position:relative;height:240px;padding:8px 12px 4px;}
.biz{display:grid;grid-template-columns:repeat(8,1fr);gap:8px;}
@media (max-width:1000px){.biz{grid-template-columns:repeat(4,1fr);}}
.bc{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:8px 10px;}
.bc .cl{font-size:10px;color:var(--muted);font-weight:700;}
.bc .cv{font-size:16px;font-weight:700;color:var(--strong);}
"""

CHART_JS = """
Chart.defaults.font.family='-apple-system,BlinkMacSystemFont,"Hiragino Kaku Gothic ProN",'
 +'"Yu Gothic","Noto Sans JP",Meiryo,sans-serif';
Chart.defaults.font.size=11;
Chart.defaults.color='#8A8785';
/* 架電の日次棒。棒の高さが架電数で、内訳が新規着手と追いかけ。 */
function mkCallBar(id,labels,called,followup,cNew,cFol){
  new Chart(document.getElementById(id),{type:'bar',
    data:{labels:labels,datasets:[
      {label:'新規着手',data:called,backgroundColor:cNew,borderWidth:0,stack:'c',
       barPercentage:1,categoryPercentage:.86},
      {label:'追いかけ',data:followup,backgroundColor:cFol,borderWidth:0,stack:'c',
       barPercentage:1,categoryPercentage:.86}]},
    options:{responsive:true,maintainAspectRatio:false,
      interaction:{mode:'index',intersect:false},
      plugins:{legend:{position:'bottom',labels:{boxWidth:10,boxHeight:10,padding:12}},
        tooltip:{callbacks:{
          label:function(c){if(!c.parsed.y) return null;
            return c.dataset.label+': '+Math.round(c.parsed.y).toLocaleString();},
          footer:function(items){var t=0;items.forEach(function(i){t+=i.parsed.y||0;});
            return '架電数: '+t.toLocaleString();}}}},
      scales:{x:{stacked:true,grid:{display:false},
                 ticks:{maxRotation:0,autoSkip:true,maxTicksLimit:16}},
              y:{stacked:true,beginAtZero:true,grid:{color:'#EFEADC'},
                 ticks:{precision:0}}}}});
}
"""

FOLD_JS = """
/* 開閉はこの端末に憶えておく。プライベートウィンドウなどで localStorage が
   例外を投げても、ページは普通に動く（既定の開閉のまま）。
   キーの頭を旧ページ（kfold:）と変えてあるので、作り直す前の開閉は引き継がない。 */
(function(){
  var K='kfold2:';
  var ds=document.querySelectorAll('details.fold');
  for(var i=0;i<ds.length;i++){
    (function(d){
      var k=K+d.id;
      try{var v=localStorage.getItem(k);
        if(v==='1'){d.open=true;}else if(v==='0'){d.open=false;}
      }catch(e){}
      d.addEventListener('toggle',function(){
        try{localStorage.setItem(k,d.open?'1':'0');}catch(e){}
        /* 閉じている間に幅0で作られたグラフは、開いたときに測り直す。 */
        if(d.open&&window.Chart&&Chart.getChart){
          var cs=d.querySelectorAll('canvas');
          for(var j=0;j<cs.length;j++){var ch=Chart.getChart(cs[j]); if(ch){ch.resize();}}
        }
      });
    })(ds[i]);
  }
})();
"""


def js(obj):
    return json.dumps(obj, ensure_ascii=False)


def render(data):
    P = Page(data)
    with open(CHARTJS_PATH, encoding="utf-8") as f:
        chartjs = f.read()

    daily = P.daily_chart()
    calls_body = P.dig_calls()
    chart_js = ""
    if daily:
        calls_body = (f'<h4>日次の架電（{daily["span"]}）</h4>'
                      '<div class="chart"><canvas id="c_call"></canvas></div>'
                      + calls_body
                      + '<h4>架電業者の週次</h4>' + P.dig_vendor_weeks())
        chart_js = (f"mkCallBar('c_call',{js(daily['labels'])},{js(daily['new'])},"
                    f"{js(daily['follow'])},'{CALL_NEW_COLOR}','{CALL_FOLLOW_COLOR}');")

    back = P.backlog_total()
    chain3 = P.sec_chain3()
    chain3_html = (f'<div class="q" style="margin-top:12px"><b>③ 面談したあと、成約したか</b>'
                   f'（まだ＝提案・見積もりなど商談中）</div><div class="box">{chain3}</div>'
                   if chain3 else "")
    nweb = len(data.get("webinars") or [])
    nexpo = len(data.get("expos") or [])
    title = html.escape(data.get("title") or "ホリエモンAI学校 介護校 ファネルダッシュボード")

    return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>{CSS}</style></head><body><div class="wrap">
<header><h1>{title}</h1>
<div class="sub">生成日 {P.gen}（架電は {P.last} まで）</div></header>

<h2><span class="num">1</span>今月の進捗</h2>
<div class="q">目標に届いているか。上から見て、最初に赤い行が詰まっている場所</div>
<div class="top">
<div class="box">{P.sec_progress()}</div>
<div class="stack">{P.sec_stock()}
<div class="box"><div class="boxh">率と単価（予算を上げてよいかの判定）</div>{P.sec_rates()}</div>
</div></div>

<h2><span class="num">2</span>リードがどう流れたか</h2>
<div class="q">「何月に取ったリードが、何月に予約になり、何月に面談したか」</div>
<div class="q"><b>① 取ったリードが、いつ予約になったか</b></div><div class="box">{P.sec_chain1()}</div>
<div class="q" style="margin-top:12px"><b>② 予約したあと、どうなったか</b>（流れた＝ドタキャン・キャンセル）</div><div class="box">{P.sec_chain2()}</div>
{chain3_html}

<h2><span class="num">3</span>ウェビナー別・展示会別</h2>
<div class="q">どのお題・どの展示会が良かったか。新しい回が上</div>
{fold("f-webinar", "ウェビナー別", f"{nweb}回分", P.dig_webinar(), opened=True)}
{fold("f-expo", "展示会別", f"{nexpo}件", P.dig_expo())}

<h2><span class="num">4</span>赤が出たときに開く</h2>
<div class="q">1 の行ごとに、原因を探すための中身。ふだんは閉じておく</div>
{fold("f-leads", "リード獲得", "チャネル別の月ごとのリード数", P.dig_leads())}
{fold("f-cpl", "CPL", "ウェビナー広告の月別 広告費・CV・CPL", P.dig_cpl())}
{fold("f-calls", "架電", "日次の架電・業者の月別と週次・1件あたりの費用", calls_body)}
{fold("f-stock", "残リード", f"いつ取ったリードが残っているか（合計 {back:,}件）", P.dig_stock())}
{fold("f-won", "成約", "月ごとの成約件数・金額・平均単価", P.dig_won())}
{fold("f-caretech", "CareTech（別事業）", "受託開発の資料請求・着手数・面談率・成約率", P.dig_caretech())}

<h2><span class="num">5</span>事業全体の累計</h2>
<div class="q">全期間（{P.ml(PERIOD_FROM)}〜）。代理店はここだけに出す</div>
{P.sec_business()}
</div>
<script>{chartjs}
{CHART_JS}{chart_js}{FOLD_JS}</script>
</body></html>"""


def main():
    ap = argparse.ArgumentParser(description="介護校ファネルダッシュボードHTMLを生成")
    ap.add_argument("data", help="data.json のパス")
    ap.add_argument("-o", "--output", default="funnel_dashboard.html")
    args = ap.parse_args()

    with open(args.data, encoding="utf-8") as f:
        data = json.load(f)

    validate(data)
    html = render(data)
    with open(args.output, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"wrote {args.output} ({len(html):,} bytes)")


if __name__ == "__main__":
    main()
