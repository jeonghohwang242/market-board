"""마켓보드 분석 모듈 — 시장 국면, 단기 전략 성적표, 업종 순환·주도주, 시장 노트.

build.py 가 모은 데이터(종목 일별 시세, 지수 일봉)만 쓴다. 외부 라이브러리 없음.
종목 가격은 거래소 등락률(fltRt)을 이어 붙여 '수정주가'처럼 만든다 → 액면분할·유상증자로 생기는 가짜 급등락을 피한다.
"""
import math
import os
import re
from statistics import median

REGIMES = ["상승 추세", "상승 중 조정", "상승 둔화", "방향 탐색", "회복 시도", "하락 중 반등", "하락 추세"]
REG_GROUP = {"상승 추세": "up", "상승 중 조정": "up", "상승 둔화": "side", "방향 탐색": "side", "회복 시도": "side", "하락 중 반등": "down", "하락 추세": "down"}
COST = 0.25  # 왕복 수수료+세금 대략치(%) — 성적표 설명에만 쓴다


def _r(v, k=2):
    return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else round(v, k)


def iso(d):
    d = str(d)
    return "%s-%s-%s" % (d[:4], d[4:6], d[6:8]) if len(d) == 8 and "-" not in d else d


def roll_mean(xs, n):
    out, s, q = [None] * len(xs), 0.0, 0
    for i, x in enumerate(xs):
        s += x
        q += 1
        if q > n:
            s -= xs[i - n]
            q = n
        if q == n:
            out[i] = s / n
    return out


def rsi_list(c, n=14):
    out = [None] * len(c)
    if len(c) < n + 1:
        return out
    g = [max(0.0, b - a) for a, b in zip(c[:-1], c[1:])]
    l_ = [max(0.0, a - b) for a, b in zip(c[:-1], c[1:])]
    ag, al = sum(g[:n]) / n, sum(l_[:n]) / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n, len(g)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l_[i]) / n
        out[i + 1] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def stats(xs):
    """수익률(%) 목록 → 건수·평균·중앙값·오른 비율"""
    xs = [x for x in xs if x is not None]
    if not xs:
        return {"n": 0}
    return {"n": len(xs), "avg": _r(sum(xs) / len(xs)), "med": _r(median(xs)), "win": _r(sum(1 for x in xs if x > 0) / len(xs) * 100, 1)}


# ─────────────────────────────────────────────
# 1) 시장 국면·추세
# ─────────────────────────────────────────────
def regime_series(c):
    ma20, ma60, ma120 = roll_mean(c, 20), roll_mean(c, 60), roll_mean(c, 120)
    reg = [None] * len(c)
    for i in range(len(c)):
        if ma120[i] is None or i < 140 or ma60[i - 20] is None:
            continue
        slope = ma60[i] / ma60[i - 20] - 1
        if ma60[i] > ma120[i] and slope > 0:
            reg[i] = "상승 추세" if c[i] > ma20[i] > ma60[i] else "상승 중 조정"
        elif ma60[i] < ma120[i] and slope < 0:
            reg[i] = "하락 추세" if c[i] < ma20[i] < ma60[i] else "하락 중 반등"
        elif ma60[i] < ma120[i] and c[i] > ma60[i] and c[i] > ma20[i]:
            reg[i] = "회복 시도"   # 장기선 아래지만 60일선이 고개를 들고 가격이 위로
        elif ma60[i] > ma120[i] and c[i] < ma60[i] and c[i] < ma20[i]:
            reg[i] = "상승 둔화"   # 장기 구조는 위지만 60일선이 꺾이고 가격이 아래로
        else:
            reg[i] = "방향 탐색"
    return reg, ma20, ma60, ma120


def regime_block(rows, name, breadth10=None, strength=None):
    if not rows or len(rows) < 160:
        return None
    d = [r["date"] for r in rows]
    c = [r["c"] for r in rows]
    n = len(c)
    reg, ma20, ma60, ma120 = regime_series(c)
    rs = rsi_list(c)
    cur = reg[-1]
    run = 0
    for x in reversed(reg):
        if x != cur:
            break
        run += 1
    # 국면별 과거 성과 (그날 종가에 샀다면 5일·20일 뒤)
    by = {k: {"f5": [], "f20": []} for k in REGIMES}
    for i in range(n):
        if reg[i] is None:
            continue
        if i + 5 < n:
            by[reg[i]]["f5"].append((c[i + 5] / c[i] - 1) * 100)
        if i + 20 < n:
            by[reg[i]]["f20"].append((c[i + 20] / c[i] - 1) * 100)
    days_in = {k: sum(1 for x in reg if x == k) for k in REGIMES}
    table = [{"regime": k, "days": days_in[k], "f5": stats(by[k]["f5"]), "f20": stats(by[k]["f20"])} for k in REGIMES]
    allf5 = [(c[i + 5] / c[i] - 1) * 100 for i in range(140, n - 5)]
    allf20 = [(c[i + 20] / c[i] - 1) * 100 for i in range(140, n - 20)]
    # 국면이 바뀐 날
    changes = []
    for i in range(1, n):
        if reg[i] and reg[i - 1] and reg[i] != reg[i - 1]:
            changes.append({"date": d[i], "from": reg[i - 1], "to": reg[i], "c": c[i]})
    hi250 = max(c[-250:])
    slope = (ma60[-1] / ma60[-21] - 1) * 100 if ma60[-21] else None
    ev = {"close": c[-1], "ma20": _r(ma20[-1]), "ma60": _r(ma60[-1]), "ma120": _r(ma120[-1]),
          "gap20": _r((c[-1] / ma20[-1] - 1) * 100), "gap60": _r((c[-1] / ma60[-1] - 1) * 100), "gap120": _r((c[-1] / ma120[-1] - 1) * 100),
          "slope60": _r(slope), "fromHigh": _r((c[-1] / hi250 - 1) * 100), "rsi": _r(rs[-1], 1),
          "ret5": _r((c[-1] / c[-6] - 1) * 100), "ret20": _r((c[-1] / c[-21] - 1) * 100), "ret60": _r((c[-1] / c[-61] - 1) * 100)}
    flags = []
    gap20 = ev["gap20"] or 0
    if (ev["rsi"] or 50) >= 70 or gap20 >= 6:
        flags.append({"level": "hot", "label": "단기 과열", "text": "20일선 대비 %+.1f%%, RSI %.0f — 단기간 급하게 올랐어요. 추세가 살아 있어도 쉬어 가는 경우가 많아요." % (gap20, ev["rsi"] or 0)})
    if (ev["rsi"] or 50) <= 30 or gap20 <= -6:
        flags.append({"level": "cold", "label": "단기 과매도", "text": "20일선 대비 %+.1f%%, RSI %.0f — 단기간 급하게 빠졌어요. 기술적 반등이 잦은 구간이지만 추세 하락 중엔 더 밀리기도 해요." % (gap20, ev["rsi"] or 0)})
    if breadth10 is not None and ev["ret20"] is not None:
        if ev["ret20"] > 2 and breadth10 < 0:
            flags.append({"level": "down", "label": "소수 종목 장세", "text": "지수는 20일간 %+.1f%% 올랐는데, 최근 10일 평균으로 내린 종목이 더 많아요. 대형주 몇 개가 지수를 끌어올리는 장이에요." % ev["ret20"]})
        elif ev["ret20"] < -2 and breadth10 > 0:
            flags.append({"level": "up", "label": "종목이 지수보다 강함", "text": "지수는 20일간 %+.1f%%인데 오른 종목이 더 많아요. 대형주만 약하고 시장 전반은 버티는 중이에요." % ev["ret20"]})
    if strength is not None:
        if strength >= 15:
            flags.append({"level": "up", "label": "신고가 종목 확산", "text": "6개월 고점 근처 종목이 저점 근처보다 전체의 %.0f%%p 많아요. 상승이 여러 종목으로 퍼진 상태예요." % strength})
        elif strength <= -15:
            flags.append({"level": "cold", "label": "신저가 종목 확산", "text": "6개월 저점 근처 종목이 고점 근처보다 전체의 %.0f%%p 많아요. 약세가 넓게 퍼진 상태예요." % -strength})
    hist = [{"d": d[i], "c": c[i], "m20": _r(ma20[i]), "m60": _r(ma60[i]), "m120": _r(ma120[i]), "r": reg[i]} for i in range(max(0, n - 250), n)]
    return {"name": name, "date": d[-1], "regime": cur, "run": run, "evidence": ev, "flags": flags, "table": table,
            "base": {"f5": stats(allf5), "f20": stats(allf20)}, "changes": changes[-8:][::-1], "history": hist,
            "sample": {"from": d[140] if n > 140 else d[0], "to": d[-1], "days": sum(days_in.values())}}


# ─────────────────────────────────────────────
# 공통 준비: 종목별 수정주가 시계열
# ─────────────────────────────────────────────
def prep(days, prices, sectors):
    sec_of = {}
    for s in sectors:
        for code in s.get("symbols", []):
            sec_of.setdefault(code, s["name"])
    S = {}
    last = prices[days[-1]]
    for di, d in enumerate(days):
        for code, v in prices[d].items():
            st = S.get(code)
            if st is None:
                st = S[code] = {"pos": [], "a": [], "v": [], "ch": [], "cap": []}
            ch = v[3] or 0.0
            if st["a"]:
                a = st["a"][-1] * (1 + ch / 100)
            else:
                a = float(v[2])
            st["pos"].append(di)
            st["a"].append(a)
            st["v"].append(v[6] or 0.0)
            st["ch"].append(ch)
            st["cap"].append(v[7] or 0.0)
    for code, st in S.items():
        lv = last.get(code)
        st["name"] = lv[0] if lv else None
        st["mkt"] = lv[1] if lv else None
        st["close"] = lv[2] if lv else None
        st["sector"] = sec_of.get(code)
        st["live"] = lv is not None
    return S


def kospi_on_days(days, kospi_rows):
    m = {r["date"].replace("-", ""): r["c"] for r in kospi_rows}
    out, last = [], None
    for d in days:
        if d in m:
            last = m[d]
        out.append(last)
    return out


# ─────────────────────────────────────────────
# 2) 단기 전략 성적표
# ─────────────────────────────────────────────
STRATS = [
    ("pullback", "눌림목", "추세 추종",
     "20일선이 60일선 위(상승 추세)인 종목이 최근 고점에서 5% 이상 밀려 20일선 근처(−3%~+1%)까지 내려온 날"),
    ("breakout", "20일 신고가 돌파", "추세 추종",
     "종가가 직전 20거래일 최고가를 처음 넘은 날, 거래대금이 20일 평균의 1.5배 이상이고 양봉"),
    ("surge", "거래대금 급증 양봉", "수급 추종",
     "거래대금이 20일 평균의 3배 이상 · 50억 원 이상이면서 3% 이상 오른 날 (큰 돈이 들어온 날)"),
    ("trend", "정배열 신고가권 진입", "추세 추종",
     "20일선 > 60일선 > 120일선 정배열이면서 종가가 6개월 최고가의 3% 안으로 처음 들어온 날"),
    ("oversold", "과매도 반등", "역추세",
     "전날 RSI(14)가 30 미만으로 많이 빠진 종목이 그날 상승 마감한 날"),
]


def strategy_board(days, S, kc, regime_by_day):
    nD = len(days)
    rec = {k: [] for k, *_ in STRATS}
    today = {k: [] for k, *_ in STRATS}
    base5, base20 = [], []
    for code, st in S.items():
        a, v, ch, pos = st["a"], st["v"], st["ch"], st["pos"]
        L = len(a)
        if L < 70:
            continue
        ma20, ma60, ma120 = roll_mean(a, 20), roll_mean(a, 60), roll_mean(a, 120)
        v20 = [None] * L
        s = 0.0
        for i in range(L):  # 오늘을 뺀 직전 20일 평균 거래대금
            if i >= 20:
                v20[i] = s / 20
            s += v[i]
            if i >= 20:
                s -= v[i - 20]
        rs = rsi_list(a)
        prev_trend = False
        prev_break = False
        for i in range(70, L):
            if v[i] < 1e9 or v20[i] is None:  # 거래대금 10억 미만은 제외
                prev_trend = prev_break = False
                continue
            # 연속 거래일만 (거래정지 등으로 비면 건너뜀)
            if pos[i] - pos[i - 60] != 60:
                continue
            fired = []
            if ma20[i] > ma60[i] and a[i] > ma60[i] and ma60[i] > ma60[i - 10] and 0.97 <= a[i] / ma20[i] <= 1.01 and max(a[i - 10:i]) >= a[i] * 1.05:
                fired.append("pullback")
            hi20 = max(a[i - 20:i])
            brk = a[i] > hi20 and ch[i] > 0 and v[i] >= v20[i] * 1.5
            if brk and not prev_break:
                fired.append("breakout")
            prev_break = a[i] > hi20
            if v[i] >= v20[i] * 3 and v[i] >= 5e9 and ch[i] >= 3:
                fired.append("surge")
            if ma120[i] is not None and i >= 120:
                tr = ma20[i] > ma60[i] > ma120[i] and a[i] >= max(a[i - 119:i + 1]) * 0.97
                if tr and not prev_trend:
                    fired.append("trend")
                prev_trend = tr
            if rs[i - 1] is not None and rs[i - 1] < 30 and ch[i] > 0:
                fired.append("oversold")
            di = pos[i]
            f5 = (a[i + 5] / a[i] - 1) * 100 if i + 5 < L and pos[i + 5] == di + 5 else None
            f20 = (a[i + 20] / a[i] - 1) * 100 if i + 20 < L and pos[i + 20] == di + 20 else None
            k5 = (kc[di + 5] / kc[di] - 1) * 100 if di + 5 < nD and kc[di] and kc[di + 5] else None
            k20 = (kc[di + 20] / kc[di] - 1) * 100 if di + 20 < nD and kc[di] and kc[di + 20] else None
            if f5 is not None:
                base5.append(f5)
            if f20 is not None:
                base20.append(f20)
            for k in fired:
                rec[k].append((di, f5, f20, None if f5 is None or k5 is None else f5 - k5, None if f20 is None or k20 is None else f20 - k20))
                if di == nD - 1 and st["live"]:
                    today[k].append({"code": code, "name": st["name"], "mkt": st["mkt"], "close": st["close"], "chg": _r(ch[i]),
                                     "value": v[i], "vRatio": _r(v[i] / v20[i], 1) if v20[i] else None, "sector": st["sector"],
                                     "gap20": _r((a[i] / ma20[i] - 1) * 100, 1)})
    out = []
    recent_from = nD - 60
    for k, name, kind, rule in STRATS:
        R = rec[k]
        grp = {}
        for g in ("up", "side", "down"):
            sub = [r for r in R if REG_GROUP.get(regime_by_day.get(r[0])) == g]
            grp[g] = {"f5": stats([r[1] for r in sub]), "f20": stats([r[2] for r in sub])}
        out.append({"key": k, "name": name, "kind": kind, "rule": rule, "count": len(R),
                    "f5": stats([r[1] for r in R]), "f20": stats([r[2] for r in R]),
                    "ex5": stats([r[3] for r in R]), "ex20": stats([r[4] for r in R]),
                    "recent5": stats([r[1] for r in R if r[0] >= recent_from]),
                    "byRegime": grp,
                    "today": sorted(today[k], key=lambda x: -x["value"])[:20]})
    return {"strategies": out, "base": {"f5": stats(base5), "f20": stats(base20)}, "cost": COST,
            "period": {"from": iso(days[70]) if nD > 70 else iso(days[0]), "to": iso(days[-1]), "days": nD}}


# ─────────────────────────────────────────────
# 3) 업종 순환 · 주도주
# ─────────────────────────────────────────────
def rotation(days, prices, sectors, kc, S):
    nD = len(days)
    tot_val = [sum(v[6] or 0 for v in prices[d].values()) for d in days]
    out = []
    for s in sectors:
        mem = [c for c in s.get("symbols", []) if c in S]
        if not mem:
            continue
        lvl, val = [100.0], []
        for di in range(nD):
            d = days[di]
            day = prices[d]
            val.append(sum((day.get(c) or [0] * 8)[6] or 0 for c in mem))
            if di == 0:
                continue
            prev = prices[days[di - 1]]
            w = r = 0.0
            for c in mem:
                if c in day and c in prev:
                    cap = prev[c][7] or 0
                    w += cap
                    r += cap * (day[c][3] or 0)
            lvl.append(lvl[-1] * (1 + (r / w if w else 0) / 100))

        def ret(t, k):
            return (lvl[t] / lvl[t - k] - 1) * 100 if t - k >= 0 else None

        def kret(t, k):
            return (kc[t] / kc[t - k] - 1) * 100 if t - k >= 0 and kc[t] and kc[t - k] else None

        def xy(t):
            r60, k60, r10, k10 = ret(t, 60), kret(t, 60), ret(t, 10), kret(t, 10)
            if None in (r60, k60, r10, k10):
                return None
            return {"x": _r(r60 - k60, 1), "y": _r(r10 - k10, 1)}
        t = nD - 1
        cur = xy(t)
        trail = [p for p in (xy(t - k) for k in (15, 10, 5, 0)) if p]
        share5 = sum(val[-5:]) / max(1, sum(tot_val[-5:])) * 100
        share60 = sum(val[-60:]) / max(1, sum(tot_val[-60:])) * 100
        above = 0
        cnt = 0
        for c in mem:
            a = S[c]["a"]
            if len(a) >= 20 and S[c]["pos"][-1] == nD - 1:
                cnt += 1
                above += a[-1] >= sum(a[-20:]) / 20
        quad = None
        if cur:
            quad = "주도" if cur["x"] >= 0 and cur["y"] >= 0 else "약화" if cur["x"] >= 0 else "개선" if cur["y"] >= 0 else "소외"
        out.append({"name": s["name"], "n": len(mem), "ret1": _r(ret(t, 1)), "ret5": _r(ret(t, 5)), "ret20": _r(ret(t, 20)), "ret60": _r(ret(t, 60)),
                    "pos": cur, "trail": trail, "quad": quad, "share5": _r(share5), "share60": _r(share60),
                    "flow": _r(share5 / share60, 2) if share60 else None, "above20": _r(above / cnt * 100, 0) if cnt else None,
                    "line": [_r(x, 2) for x in lvl[-120:]]})
    kl = [(kc[i] / kc[max(0, nD - 120)] * 100) if kc[i] and kc[max(0, nD - 120)] else None for i in range(max(0, nD - 120), nD)]
    k = {"ret5": _r((kc[-1] / kc[-6] - 1) * 100) if nD > 5 and kc[-6] else None,
         "ret20": _r((kc[-1] / kc[-21] - 1) * 100) if nD > 20 and kc[-21] else None,
         "ret60": _r((kc[-1] / kc[-61] - 1) * 100) if nD > 60 and kc[-61] else None, "line": [_r(x, 2) for x in kl]}
    return {"sectors": out, "kospi": k, "dates": [iso(d) for d in days[-120:]]}


def leaders(days, S, kc, top=30):
    nD = len(days)
    rows = []
    k60 = (kc[-1] / kc[-61] - 1) * 100 if nD > 60 and kc[-61] else 0
    k20 = (kc[-1] / kc[-21] - 1) * 100 if nD > 20 and kc[-21] else 0
    for code, st in S.items():
        a, v = st["a"], st["v"]
        if not st["live"] or len(a) < 125 or st["pos"][-1] != nD - 1 or st["pos"][-121] != nD - 121:
            continue
        v20 = sum(v[-20:]) / 20
        if v20 < 3e9:  # 20일 평균 거래대금 30억 미만 제외
            continue
        m20, m60, m120 = sum(a[-20:]) / 20, sum(a[-60:]) / 60, sum(a[-120:]) / 120
        if not (a[-1] > m20 > m60 > m120):
            continue
        hi = max(a[-120:])
        if a[-1] < hi * 0.9:
            continue
        r20, r60 = (a[-1] / a[-21] - 1) * 100, (a[-1] / a[-61] - 1) * 100
        rows.append({"code": code, "name": st["name"], "mkt": st["mkt"], "sector": st["sector"], "close": st["close"], "chg": _r(st["ch"][-1]),
                     "ret20": _r(r20, 1), "ret60": _r(r60, 1), "rs60": _r(r60 - k60, 1), "rs20": _r(r20 - k20, 1),
                     "fromHigh": _r((a[-1] / hi - 1) * 100, 1), "value20": v20})
    rows.sort(key=lambda r: -r["rs60"])
    cnt = {}
    for r in rows[:100]:
        key = r["sector"] or "기타(목록 밖)"
        cnt[key] = cnt.get(key, 0) + 1
    return {"list": rows[:top], "total": len(rows), "bySector": sorted(([k, v] for k, v in cnt.items()), key=lambda x: -x[1])}


# ─────────────────────────────────────────────
# 4) 시장 노트 (notes/*.md)
# ─────────────────────────────────────────────
def read_notes(root, limit=60):
    nd = os.path.join(root, "notes")
    if not os.path.isdir(nd):
        return []
    out = []
    for fn in sorted(os.listdir(nd), reverse=True):
        if not fn.lower().endswith(".md") or fn.lower().startswith("readme"):
            continue
        try:
            with open(os.path.join(nd, fn), encoding="utf-8") as f:
                body = f.read()[:20000]
        except (OSError, UnicodeDecodeError):
            continue
        m = re.match(r"(\d{4}-\d{2}-\d{2})", fn)
        title = None
        lines = body.splitlines()
        for i, ln in enumerate(lines):
            if ln.startswith("# "):
                title = ln[2:].strip()
                lines = lines[:i] + lines[i + 1:]
                break
        out.append({"file": fn, "date": m.group(1) if m else "", "title": title or fn[:-3], "body": "\n".join(lines).strip()})
        if len(out) >= limit:
            break
    return out


def analyze(days, prices, kospi_full, kosdaq_full, sectors, breadth10=None, strength=None, root="."):
    out = {}
    out["regime"] = [x for x in (regime_block(kospi_full, "코스피", breadth10, strength), regime_block(kosdaq_full, "코스닥")) if x]
    kreg, *_ = regime_series([r["c"] for r in kospi_full]) if kospi_full else ([], None)
    rmap = {r["date"].replace("-", ""): g for r, g in zip(kospi_full, kreg)}
    regime_by_day = {i: rmap.get(d) for i, d in enumerate(days)}
    kc = kospi_on_days(days, kospi_full)
    S = prep(days, prices, sectors)
    out["strategy"] = strategy_board(days, S, kc, regime_by_day)
    out["rotation"] = rotation(days, prices, sectors, kc, S)
    out["leaders"] = leaders(days, S, kc)
    out["notes"] = read_notes(root)
    return out
