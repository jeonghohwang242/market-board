# -*- coding: utf-8 -*-
"""
마켓 보드 — 매일 공개 데이터를 모아 계산한 뒤 docs/data/latest.json 으로 저장합니다.
GitHub Actions 가 자동으로 실행합니다. (파이썬 기본 기능만 사용)

데이터 출처
  · 공공데이터포털 금융위원회_주식시세정보, 금융위원회_지수시세정보  (DATA_GO_KR_KEY)
  · 한국은행 ECOS 원/달러 환율, 국고채 금리                          (ECOS_KEY)
  · 미국 연준 FRED VIX                                              (FRED_KEY, 선택)

직접 실행:  python build.py          (환경변수에 키가 있어야 해요)
테스트:     MOCK=1 python build.py   (가짜 데이터로 화면만 확인)
"""
import json
import math
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
OUT = os.path.join(HERE, "docs", "data")
CONF = os.path.join(HERE, "config")
ROOT = HERE
sys.path.insert(0, HERE)
import insights  # noqa: E402  (같은 폴더의 분석 모듈)
KST = timezone(timedelta(hours=9))
LOOKBACK_DAYS = 300        # 종목 시세를 모아 둘 거래일 수 (시장 폭·주가 강도 계산용)
MOCK = os.environ.get("MOCK") == "1"

DATA_GO_KR_KEY = os.environ.get("DATA_GO_KR_KEY", "").strip()
if "%" in DATA_GO_KR_KEY:  # Encoding 형태(%2B 등)로 넣었어도 원래 키로 되돌려서 쓴다
    DATA_GO_KR_KEY = urllib.parse.unquote(DATA_GO_KR_KEY)
ECOS_KEY = os.environ.get("ECOS_KEY", "").strip()
FRED_KEY = os.environ.get("FRED_KEY", "").strip()

# 공공데이터포털 주소: 최근 발급 키는 V2 주소에만 등록돼요. V2 → 옛 주소 순으로 시도하고, 되는 주소를 계속 써요.
# (직접 지정하려면 환경변수 STOCK_URL, INDEX_URL 에 활용신청 상세의 End Point 를 넣으면 돼요)
STOCK_URL = "stock"
INDEX_URL = "index"
GOV_CANDIDATES = {
    "stock": [os.environ.get("STOCK_URL", "").strip(),
              "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
              "https://apis.data.go.kr/1160100/service/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
              "https://apis.data.go.kr/1160100/service/GetStockSecuritiesInfoService/getStockPriceInfo"],
    "index": [os.environ.get("INDEX_URL", "").strip(),
              "https://apis.data.go.kr/1160100/GetMarketIndexInfoService_V2/getStockMarketIndex_V2",
              "https://apis.data.go.kr/1160100/service/GetMarketIndexInfoService_V2/getStockMarketIndex_V2",
              "https://apis.data.go.kr/1160100/service/GetMarketIndexInfoService/getStockMarketIndex"],
}
GOV_RESOLVED = {}
ECOS_URL = "https://ecos.bok.or.kr/api/StatisticSearch/{key}/json/kr/1/1000/{stat}/D/{start}/{end}/{item}"
FRED_URL = "https://api.stlouisfed.org/fred/series/observations"

WARNINGS = []


def log(msg):
    print("[%s] %s" % (datetime.now(KST).strftime("%H:%M:%S"), msg), flush=True)


def warn(msg):
    WARNINGS.append(msg)
    log("⚠ " + msg)


def num(x, d=None):
    try:
        v = float(str(x).replace(",", ""))
        return v if math.isfinite(v) else d
    except (TypeError, ValueError):
        return d


def now_kst():
    return datetime.now(KST)


def ymd(d):
    return d.strftime("%Y%m%d")


def iso(s):
    s = str(s)
    return "%s-%s-%s" % (s[:4], s[4:6], s[6:8]) if len(s) == 8 else s


# ─────────────────────────────────────────────
# HTTP
# ─────────────────────────────────────────────
class ApiError(Exception):
    pass


def _hint(code, body):
    b = body or ""
    if "NOT_REGISTERED" in b or code == 401:
        return " → 이 주소에 키가 등록돼 있지 않아요(주소 버전 V2 불일치, 키 미활성화, 다른 API 신청 중 하나)."
    if "PERMISSION_DENIED" in b:
        return " → 이 API를 활용신청하지 않았어요. 공공데이터포털에서 활용신청 현황을 확인해 주세요."
    if "BLACKLIST" in b:
        return " → 이 서버 IP가 차단됐어요."
    if "EXCEEDS" in b:
        return " → 하루 호출 한도를 넘었어요. 내일 다시 실행하면 이어서 받아요."
    if code == 403:
        return (" → 거부됨. ① 해당 API 활용신청·키 활성화 여부, ② 해외 서버(GitHub) 접속 차단 여부를 확인해야 해요."
                " 안내서 '문제 해결'의 브라우저 확인 방법을 해 보세요.")
    return ""


def http_json(url, params=None, tries=4, timeout=60):
    full = url + ("?" + urllib.parse.urlencode(params) if params else "")
    host = urllib.parse.urlparse(url).netloc
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(full, headers={
                "Accept": "application/json, text/xml;q=0.9, */*;q=0.8",
                "User-Agent": "Mozilla/5.0 (compatible; market-board/1.0; +https://github.com)"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read().decode("utf-8", "replace")
            if "PER_SECOND" in body:
                time.sleep(2 + 2 * i)  # 초당 호출 한도 → 잠시 쉬고 다시
                last = "초당 호출 한도 초과"
                continue
            try:
                time.sleep(0.15)
                return json.loads(body)
            except ValueError:
                # 공공데이터포털은 키 오류를 XML 로 돌려줘요
                msg = body
                for tag in ("returnAuthMsg", "returnReasonCode", "errMsg", "resultMsg"):
                    a, b = body.find("<%s>" % tag), body.find("</%s>" % tag)
                    if a >= 0 and b > a:
                        msg = body[a + len(tag) + 2:b]
                        break
                raise ApiError("%s 응답 오류: %s%s" % (host, msg[:200].strip(), _hint(200, msg)))
        except ApiError:
            raise
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                body = ""
            for k in (DATA_GO_KR_KEY, ECOS_KEY, FRED_KEY):  # 혹시 키가 응답에 섞여 나오면 가린다
                if k:
                    body = body.replace(k, "***")
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                time.sleep(3 * (i + 1))
                last = "HTTP %d" % e.code
                continue
            raise ApiError("%s 에서 HTTP %d %s — 응답: %s%s" % (host, e.code, e.reason, body.strip() or "(내용 없음)", _hint(e.code, body)))
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
            time.sleep(2 * (i + 1))
    raise ApiError("%s 연결 실패: %s" % (host, last))


# ─────────────────────────────────────────────
# 공공데이터포털 (금융위원회)
# ─────────────────────────────────────────────
def gov_items(url, params):
    """페이지를 넘기며 items 를 모두 받는다. url 이 "stock"/"index" 면 되는 주소를 찾아서 쓴다"""
    if url in GOV_CANDIDATES:
        kind = url
        if kind in GOV_RESOLVED:
            return _gov_items(GOV_RESOLVED[kind], params)
        errors = []
        for cand in [c for c in GOV_CANDIDATES[kind] if c]:
            try:
                out = _gov_items(cand, params)
                GOV_RESOLVED[kind] = cand
                log("  · %s 주소 사용: %s" % (kind, cand.split("/1160100/")[-1]))
                return out
            except ApiError as e:
                if "EXCEEDS" in str(e) or "한도" in str(e):
                    raise
                errors.append("[%s] %s" % (cand.split("/1160100/")[-1], e))
        raise ApiError("모든 주소에서 실패했어요:\n      " + "\n      ".join(errors))
    return _gov_items(url, params)


def _gov_items(url, params):
    out, page = [], 1
    while True:
        p = dict(params, serviceKey=DATA_GO_KR_KEY, resultType="json", numOfRows=1000, pageNo=page)
        res = http_json(url, p)
        resp = res.get("response") or {}
        head = resp.get("header") or {}
        if head.get("resultCode") not in (None, "00"):
            raise ApiError("공공데이터포털 오류 %s: %s" % (head.get("resultCode"), head.get("resultMsg")))
        body = resp.get("body") or {}
        items = (body.get("items") or {})
        items = items.get("item") if isinstance(items, dict) else []
        if isinstance(items, dict):
            items = [items]
        out += items or []
        total = int(num(body.get("totalCount"), 0) or 0)
        if not items or len(out) >= total or page >= 20:
            break
        page += 1
    return out


def trading_days(n_back_days):
    """삼성전자 시세로 거래일 목록을 얻는다 (오래된 순)"""
    start = ymd(now_kst() - timedelta(days=n_back_days))
    items = gov_items(STOCK_URL, {"likeSrtnCd": "005930", "beginBasDt": start})
    days = sorted({str(i.get("basDt")) for i in items if str(i.get("srtnCd", "")).endswith("005930")})
    return days


def fetch_day(basdt):
    """하루치 전 종목 시세 → 압축 저장 형식 {code: [name, mkt, close, chg%, high, low, value, cap]}"""
    items = gov_items(STOCK_URL, {"basDt": basdt})
    day = {}
    for it in items:
        code = str(it.get("srtnCd", "")).strip().lstrip("A")
        mkt = it.get("mrktCtg")
        if mkt not in ("KOSPI", "KOSDAQ") or not code:
            continue
        c = num(it.get("clpr"))
        if not c:
            continue
        day[code] = [it.get("itmsNm"), mkt, c, num(it.get("fltRt"), 0), num(it.get("hipr"), c), num(it.get("lopr"), c),
                     num(it.get("trPrc"), 0), num(it.get("mrktTotAmt"), 0)]
    return day


def index_history(name, days=800):
    start = ymd(now_kst() - timedelta(days=days))
    items = gov_items(INDEX_URL, {"idxNm": name, "beginBasDt": start})
    if not any((it.get("idxNm") or "").strip() == name for it in items):
        items = gov_items(INDEX_URL, {"likeIdxNm": name, "beginBasDt": start})  # 이름 검색 방식이 다를 때 대비
    rows = {}
    for it in items:
        if (it.get("idxNm") or "").strip() != name:
            continue
        d = str(it.get("basDt"))
        rows[d] = {"date": iso(d), "c": num(it.get("clpr")), "h": num(it.get("hipr")), "l": num(it.get("lopr")),
                   "chg": num(it.get("fltRt")), "value": num(it.get("trPrc"))}
    return [rows[k] for k in sorted(rows) if rows[k]["c"]]


# ─────────────────────────────────────────────
# ECOS / FRED
# ─────────────────────────────────────────────
def ecos_series(stat, item, days=500):
    if not ECOS_KEY:
        return []
    end = now_kst()
    url = ECOS_URL.format(key=urllib.parse.quote(ECOS_KEY), stat=stat, start=ymd(end - timedelta(days=days)), end=ymd(end), item=item)
    res = http_json(url)
    if "RESULT" in res and "StatisticSearch" not in res:
        raise ApiError("ECOS 오류: %s" % (res["RESULT"].get("MESSAGE")))
    rows = (res.get("StatisticSearch") or {}).get("row") or []
    return [{"date": iso(r.get("TIME")), "v": num(r.get("DATA_VALUE"))} for r in rows if num(r.get("DATA_VALUE")) is not None]


def fred_series(series_id, days=500):
    if not FRED_KEY:
        return []
    res = http_json(FRED_URL, {"series_id": series_id, "api_key": FRED_KEY, "file_type": "json",
                               "observation_start": (now_kst() - timedelta(days=days)).strftime("%Y-%m-%d")})
    return [{"date": o["date"], "v": num(o.get("value"))} for o in res.get("observations") or [] if num(o.get("value")) is not None]


# ─────────────────────────────────────────────
# 캐시 (GitHub Actions 캐시에 저장되는 종목 일별 시세)
# ─────────────────────────────────────────────
def cache_path(d):
    return os.path.join(CACHE, "prices", d + ".json")


def load_day(d):
    try:
        with open(cache_path(d), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def save_day(d, data):
    os.makedirs(os.path.dirname(cache_path(d)), exist_ok=True)
    with open(cache_path(d), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))


def collect_prices():
    days = trading_days(int(LOOKBACK_DAYS * 1.5) + 10)[-LOOKBACK_DAYS:]
    if not days:
        raise ApiError("거래일 목록을 받지 못했어요")
    have, fetched = {}, 0
    for d in days:
        data = load_day(d)
        if data is None or d == days[-1]:  # 마지막 날은 정정될 수 있어 다시 받는다
            try:
                data = fetch_day(d)
                save_day(d, data)
                fetched += 1
            except ApiError as e:
                warn("%s 시세 받기 실패: %s" % (d, e))
                continue
        if data:
            have[d] = data
    # 오래된 캐시 정리
    keep = set(days)
    pdir = os.path.join(CACHE, "prices")
    for fn in os.listdir(pdir) if os.path.isdir(pdir) else []:
        if fn[:8] not in keep:
            os.remove(os.path.join(pdir, fn))
    log("종목 시세 %d거래일 (새로 받음 %d일)" % (len(have), fetched))
    return [d for d in days if d in have], have


# ─────────────────────────────────────────────
# 계산 도우미
# ─────────────────────────────────────────────
def sma(xs, n):
    return sum(xs[-n:]) / n if len(xs) >= n else None


def rsi_series(c, n=14):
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


def realized_vol(c, n=20):
    if len(c) < n + 1:
        return None
    r = [math.log(b / a) for a, b in zip(c[-n - 1:-1], c[-n:]) if a and b]
    m = sum(r) / len(r)
    return math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252) * 100


def pct_rank(hist, x):
    h = [v for v in hist if v is not None]
    if len(h) < 20 or x is None:
        return None
    return (sum(1 for v in h if v < x) + sum(1 for v in h if v == x) / 2) / len(h) * 100


def label(v):
    if v is None:
        return "-"
    return "극단적 공포" if v < 25 else "공포" if v < 45 else "중립" if v < 56 else "탐욕" if v < 76 else "극단적 탐욕"


def series_on(dates, rows):
    m = {r["date"]: r["v"] for r in rows}
    out, last = [], None
    for d in dates:  # 휴일이 다른 데이터는 직전 값으로 채운다
        if d in m:
            last = m[d]
        out.append(last)
    return out


def r2(v, k=2):
    return None if v is None else round(v, k)


# ─────────────────────────────────────────────
# 본 계산
# ─────────────────────────────────────────────
def build(days, prices, kospi, kosdaq, fx, b3, b10, vix):
    kospi_full, kosdaq_full = kospi, kosdaq
    kospi, kosdaq = kospi[-560:], kosdaq[-560:]  # 카드·공포탐욕은 최근 2년 남짓만
    latest = days[-1]
    today = prices[latest]
    prev = prices[days[-2]] if len(days) > 1 else {}
    out = {"asOf": iso(latest), "builtAt": now_kst().strftime("%Y-%m-%d %H:%M"), "warnings": WARNINGS}

    # ── 지수 카드
    def idx_card(rows, name):
        if not rows:
            return None
        c = [r["c"] for r in rows]
        rs = rsi_series(c)
        vals = [r["value"] for r in rows if r.get("value")]
        last = rows[-1]
        return {"name": name, "date": last["date"], "close": last["c"], "chg": last["chg"],
                "diff": (last["c"] - rows[-2]["c"]) if len(rows) > 1 else None,
                "ma20": r2(sma(c, 20)), "ma60": r2(sma(c, 60)), "ma120": r2(sma(c, 120)), "rsi": r2(rs[-1], 1),
                "vol20": r2(realized_vol(c), 1), "high2y": max(c), "fromHigh": r2((last["c"] / max(c) - 1) * 100),
                "value": last.get("value"), "valueRatio": r2(vals[-1] / (sum(vals[-21:-1]) / 20), 2) if len(vals) > 21 else None,
                "spark": [{"d": r["date"], "c": r["c"]} for r in rows[-120:]]}
    out["indices"] = [x for x in (idx_card(kospi, "코스피"), idx_card(kosdaq, "코스닥")) if x]

    # ── 시장 폭 (전 종목)
    breadth_hist = []
    for i, d in enumerate(days):
        p = prices[d]
        up = sum(1 for v in p.values() if v[3] > 0)
        dn = sum(1 for v in p.values() if v[3] < 0)
        breadth_hist.append({"date": iso(d), "up": up, "down": dn, "flat": len(p) - up - dn, "n": len(p)})
    out["breadth"] = {"today": breadth_hist[-1], "history": breadth_hist[-60:],
                      "byMarket": {m: {"up": sum(1 for v in today.values() if v[1] == m and v[3] > 0),
                                       "down": sum(1 for v in today.values() if v[1] == m and v[3] < 0),
                                       "n": sum(1 for v in today.values() if v[1] == m)} for m in ("KOSPI", "KOSDAQ")}}

    # ── 6개월 고점·저점 근처 종목 (주가 강도) — 종목별 120거래일 이동 최고·최저 (덱으로 빠르게)
    from collections import deque
    look = 120
    nD = len(days)
    nh_cnt, nl_cnt, n_cnt = [0] * nD, [0] * nD, [0] * nD
    hi_now = set()
    codes = set().union(*(prices[d].keys() for d in days[-look:])) if nD >= look else set()
    for code in codes:
        cl = [(prices[d].get(code) or [None, None, None])[2] for d in days]
        qmax, qmin = deque(), deque()
        valid = 0
        for i, c in enumerate(cl):
            while qmax and qmax[0] <= i - look:
                qmax.popleft()
            while qmin and qmin[0] <= i - look:
                qmin.popleft()
            if c is None:
                continue
            valid += 1
            while qmax and cl[qmax[-1]] <= c:
                qmax.pop()
            qmax.append(i)
            while qmin and cl[qmin[-1]] >= c:
                qmin.pop()
            qmin.append(i)
            if i >= look - 1 and valid >= look * 0.8:
                n_cnt[i] += 1
                if c >= cl[qmax[0]] * 0.97:
                    nh_cnt[i] += 1
                    if i == nD - 1:
                        hi_now.add(code)
                if c <= cl[qmin[0]] * 1.03:
                    nl_cnt[i] += 1
    strength = {days[i]: ((nh_cnt[i] - nl_cnt[i]) / n_cnt[i] * 100 if n_cnt[i] >= 200 else None) for i in range(nD)}
    out["strengthToday"] = {"nearHigh": nh_cnt[-1], "nearLow": nl_cnt[-1], "n": n_cnt[-1]}

    # ── 공포·탐욕 지수 (코스피 기준)
    kd = [r["date"] for r in kospi]
    kc = [r["c"] for r in kospi]
    nK = len(kospi)
    mom = [None] * nK
    for i in range(124, nK):
        mom[i] = (kc[i] / (sum(kc[i - 124:i + 1]) / 125) - 1) * 100
    rs = rsi_series(kc)
    vol = [realized_vol(kc[:i + 1]) if i >= 21 else None for i in range(nK)]
    bmap = {b["date"]: (b["up"] - b["down"]) / b["n"] * 100 if b["n"] else None for b in breadth_hist}
    bser = [bmap.get(d) for d in kd]
    breadth10 = [None] * nK
    for i in range(nK):
        w = [x for x in bser[max(0, i - 9):i + 1] if x is not None]
        breadth10[i] = sum(w) / len(w) if len(w) >= 5 and bser[i] is not None else None
    sser = [strength.get(d.replace("-", "")) for d in kd]
    y10 = series_on(kd, b10)
    safe = [None] * nK
    for i in range(20, nK):
        if y10[i] is not None and y10[i - 20] is not None:
            safe[i] = (kc[i] / kc[i - 20] - 1) * 100 - (-8 * (y10[i] - y10[i - 20]))
    fxs = series_on(kd, fx)
    fx20 = [None] * nK
    for i in range(20, nK):
        if fxs[i] and fxs[i - 20]:
            fx20[i] = (fxs[i] / fxs[i - 20] - 1) * 100
    vx = series_on(kd, vix)
    comps = [
        ("momentum", "코스피 모멘텀", "125일 이동평균 대비 이격", mom, False, "%"),
        ("rsi", "RSI (14일)", "단기 과열·과매도", rs, False, ""),
        ("vol", "변동성", "20일 실제 변동성 — 낮을수록 탐욕", vol, True, "%"),
        ("breadth", "시장 폭", "전 종목 상승−하락 비율, 10일 평균", breadth10, False, "%p"),
        ("strength", "주가 강도", "6개월 고점 근처 − 저점 근처 종목 비율", sser, False, "%p"),
        ("safe", "안전자산 수요", "주식 vs 국채 20일 수익률 차이", safe, False, "%p"),
        ("fx", "환율", "원/달러 20일 변화 — 원화 약세일수록 공포", fx20, True, "%"),
        ("vix", "미국 VIX", "미국 변동성 지수 — 높을수록 공포", vx, True, ""),
    ]
    W = 250

    def score(ser, i, inv):
        if i < 0 or ser[i] is None:
            return None
        p = pct_rank(ser[max(0, i - W + 1):i + 1], ser[i])
        return None if p is None else (100 - p if inv else p)
    comp_out = []
    for key, name, desc, ser, inv, unit in comps:
        sc = score(ser, nK - 1, inv)
        if all(v is None for v in ser):
            continue
        comp_out.append({"key": key, "name": name, "desc": desc, "value": r2(ser[-1]), "unit": unit, "score": r2(sc, 1), "label": label(sc)})
    hist = []
    for i in range(max(0, nK - 250), nK):
        sc = [score(ser, i, inv) for _, _, _, ser, inv, _ in comps]
        sc = [x for x in sc if x is not None]
        hist.append({"date": kd[i], "v": r2(sum(sc) / len(sc), 1) if len(sc) >= 4 else None, "kospi": kc[i]})
    valid = [c["score"] for c in comp_out if c["score"] is not None]
    total = sum(valid) / len(valid) if valid else None

    def ago(k):
        j = len(hist) - 1 - k
        return hist[j]["v"] if j >= 0 else None
    out["fearGreed"] = {"score": r2(total, 1), "label": label(total), "components": comp_out, "history": hist,
                        "prev1": ago(1), "prev5": ago(5), "prev20": ago(20), "date": kd[-1] if kd else None}

    # ── 업종 히트맵
    try:
        with open(os.path.join(CONF, "sectors.json"), encoding="utf-8") as f:
            sectors = json.load(f)
    except (OSError, ValueError):
        sectors = []
        warn("config/sectors.json 을 읽지 못했어요")
    sec_out = []
    for s in sectors:
        tiles = []
        for code in s.get("symbols", []):
            v = today.get(code)
            if not v:
                continue
            tiles.append({"code": code, "name": v[0], "chg": v[3], "cap": v[7], "value": v[6], "close": v[2]})
        w = sum(t["cap"] for t in tiles)
        sec_out.append({"name": s["name"], "chg": r2(sum(t["chg"] * t["cap"] for t in tiles) / w) if w else None,
                        "cap": w, "up": sum(1 for t in tiles if t["chg"] > 0), "down": sum(1 for t in tiles if t["chg"] < 0),
                        "tiles": sorted(tiles, key=lambda t: -t["cap"])})
    out["sectors"] = sec_out

    # ── 상위 종목
    rows = [{"code": k, "name": v[0], "mkt": v[1], "close": v[2], "chg": v[3], "value": v[6], "cap": v[7]} for k, v in today.items()]
    liquid = [r for r in rows if r["value"] >= 1e9]
    out["top"] = {
        "value": sorted(rows, key=lambda r: -r["value"])[:30],
        "gainers": sorted(liquid, key=lambda r: -r["chg"])[:30],
        "losers": sorted(liquid, key=lambda r: r["chg"])[:30],
        "cap": sorted(rows, key=lambda r: -r["cap"])[:30],
        "newHigh": sorted([r for r in rows if r["code"] in hi_now], key=lambda r: -r["value"])[:30],
    }
    out["marketValue"] = {m: sum(r["value"] for r in rows if r["mkt"] == m) for m in ("KOSPI", "KOSDAQ")}

    # ── 금리·환율·VIX
    def macro(rows, name, unit):
        if not rows:
            return None
        v = [r["v"] for r in rows]
        return {"name": name, "unit": unit, "date": rows[-1]["date"], "v": v[-1],
                "chg1": r2(v[-1] - v[-2], 3) if len(v) > 1 else None, "chg20": r2(v[-1] - v[-21], 3) if len(v) > 21 else None,
                "spark": [{"d": r["date"], "v": r["v"]} for r in rows[-120:]]}
    out["macro"] = [x for x in (macro(fx, "원/달러 환율", "원"), macro(b3, "국고채 3년", "%"), macro(b10, "국고채 10년", "%"),
                                macro(vix, "미국 VIX", "")) if x]
    out["events"] = events()
    try:
        with open(os.path.join(CONF, "widgets.json"), encoding="utf-8") as f:
            out["widgets"] = json.load(f)
    except (OSError, ValueError):
        warn("config/widgets.json 을 읽지 못해서 실시간 위젯은 기본 종목으로 보여요")
    # ── 분석 (국면·전략 성적표·업종 순환·주도주·시장 노트)
    try:
        b10_now = next((x for x in reversed(breadth10) if x is not None), None)
        out.update(insights.analyze(days, prices, kospi_full, kosdaq_full, sectors, b10_now, sser[-1] if sser else None, ROOT))
    except Exception as e:  # 분석이 실패해도 기본 화면은 나오게
        import traceback
        traceback.print_exc()
        warn("분석 계산 실패: %r" % (e,))
    return out


# ─────────────────────────────────────────────
# 일정
# ─────────────────────────────────────────────
BUILTIN_EVENTS = [
    ("2026-12-10", "04:00", "FOMC 금리 결정 (12/8~9 회의, 점도표)", "FOMC"),
    ("2027-01-28", "04:00", "FOMC 금리 결정 (1/26~27 회의)", "FOMC"),
    ("2027-03-18", "03:00", "FOMC 금리 결정 (3/16~17 회의, 점도표)", "FOMC"),
    ("2027-04-29", "03:00", "FOMC 금리 결정 (4/27~28 회의)", "FOMC"),
    ("2027-06-10", "03:00", "FOMC 금리 결정 (6/8~9 회의, 점도표)", "FOMC"),
    ("2027-07-29", "03:00", "FOMC 금리 결정 (7/27~28 회의)", "FOMC"),
    ("2027-09-16", "03:00", "FOMC 금리 결정 (9/14~15 회의, 점도표)", "FOMC"),
    ("2027-10-27", "", "FOMC 회의 (10/26~27) — 정책 결정 없이 전략 논의", "FOMC"),
    ("2027-11-18", "04:00", "FOMC 금리 결정 (11/16~17 회의)", "FOMC"),
    ("2027-01-14", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-02-25", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-04-09", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-05-27", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-07-15", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-08-26", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-10-15", "", "한은 금통위 기준금리 결정", "한국은행"),
    ("2027-11-25", "", "한은 금통위 기준금리 결정", "한국은행"),
]


def events():
    rows = []
    t = now_kst().date()
    y, m = t.year, t.month
    for _ in range(13):  # 선물·옵션 만기: 매달 둘째 목요일
        first = date(y, m, 1)
        thu = [first + timedelta(days=k) for k in range(31) if (first + timedelta(days=k)).month == m and (first + timedelta(days=k)).weekday() == 3]
        rows.append((thu[1].isoformat(), "15:20", "선물·옵션 동시만기" if m in (3, 6, 9, 12) else "옵션 만기 (월물)", "만기"))
        m += 1
        if m > 12:
            y, m = y + 1, 1
    try:
        with open(os.path.join(CONF, "events.json"), encoding="utf-8") as f:
            for e in json.load(f):
                rows.append((e["date"], e.get("time", ""), e["title"], e.get("cat", "기타")))
    except (OSError, ValueError, KeyError):
        warn("config/events.json 을 읽지 못했어요 (형식을 확인해 주세요)")
    out = []
    for d, tm, title, cat in BUILTIN_EVENTS + rows:
        try:
            dd = (date.fromisoformat(d) - t).days
        except ValueError:
            continue
        if -3 <= dd <= 120:
            out.append({"date": d, "time": tm, "title": title, "cat": cat, "dday": dd})
    return sorted(out, key=lambda e: (e["date"], e["time"] or "99"))


# ─────────────────────────────────────────────
# 테스트용 가짜 데이터
# ─────────────────────────────────────────────
def mock_data():
    rnd = random.Random(7)
    with open(os.path.join(CONF, "sectors.json"), encoding="utf-8") as f:
        secs = json.load(f)
    names = {"005930": "삼성전자", "000660": "SK하이닉스", "402340": "SK스퀘어", "009150": "삼성전기", "000150": "두산",
             "373220": "LG에너지솔루션", "005380": "현대차", "000270": "기아", "012450": "한화에어로스페이스", "105560": "KB금융",
             "003490": "대한항공", "089590": "제주항공", "207940": "삼성바이오로직스", "068270": "셀트리온", "352820": "하이브",
             "035420": "NAVER", "035720": "카카오", "329180": "HD현대중공업", "042660": "한화오션", "267260": "HD현대일렉트릭"}
    codes = list(dict.fromkeys([c for s in secs for c in s["symbols"]] + ["%06d" % (100000 + i) for i in range(560)]))
    base = {c: rnd.uniform(5000, 400000) for c in codes}
    cap = {c: rnd.uniform(3e11, 4e14) if c in names else rnd.uniform(5e10, 3e12) for c in codes}
    beta = {c: rnd.uniform(0.6, 1.6) for c in codes}
    d0 = date.today() - timedelta(days=int(LOOKBACK_DAYS * 1.45))
    days, d = [], d0
    while len(days) < LOOKBACK_DAYS:
        if d.weekday() < 5:
            days.append(ymd(d))
        d += timedelta(days=1)
    prices, mk = {}, []
    k = 5200.0
    lvl = {c: base[c] for c in codes}
    for i, dd in enumerate(days):
        drift = 0.0012 if i < 150 else (-0.0035 if i < 270 else 0.012)
        m = drift + rnd.gauss(0, 0.014)
        k *= 1 + m
        day = {}
        for c in codes:
            r = beta[c] * m + rnd.gauss(0, 0.02)
            lvl[c] *= 1 + r
            day[c] = [names.get(c, "종목" + c), "KOSPI" if int(c[-1]) % 3 else "KOSDAQ", round(lvl[c]), round(r * 100, 2),
                      round(lvl[c] * 1.01), round(lvl[c] * 0.99), rnd.uniform(1e8, 3e12) if c in names else rnd.uniform(1e7, 2e11), cap[c] * lvl[c] / base[c]]
        prices[dd] = day
        mk.append({"date": iso(dd), "c": round(k, 2), "h": k * 1.01, "l": k * 0.99, "chg": round(m * 100, 2), "value": rnd.uniform(1.5e13, 3.5e13)})
    # 국면 통계용으로 지수는 더 긴 과거를 붙인다 (가짜)
    pre, kk, dd = [], mk[0]["c"], date.fromisoformat(mk[0]["date"])
    for i in range(1300):
        dd -= timedelta(days=1)
        while dd.weekday() >= 5:
            dd -= timedelta(days=1)
        r_ = 0.0004 + 0.012 * math.sin(i / 90) * 0.1 + rnd.gauss(0, 0.011)
        kk /= 1 + r_
        pre.append({"date": dd.isoformat(), "c": round(kk, 2), "h": kk * 1.01, "l": kk * 0.99, "chg": round(r_ * 100, 2), "value": rnd.uniform(1e13, 2e13)})
    mk = pre[::-1] + mk
    kq = [{"date": r["date"], "c": round(r["c"] / 5.5, 2), "h": 0, "l": 0, "chg": r["chg"] * 1.2, "value": r["value"] / 2} for r in mk]
    fx = [{"date": r["date"], "v": round(1380 + 40 * math.sin(i / 30) + rnd.gauss(0, 3), 1)} for i, r in enumerate(mk)]
    b3 = [{"date": r["date"], "v": round(3.0 + 0.3 * math.sin(i / 50), 3)} for i, r in enumerate(mk)]
    b10 = [{"date": r["date"], "v": round(3.3 + 0.3 * math.sin(i / 45), 3)} for i, r in enumerate(mk)]
    vix = [{"date": r["date"], "v": round(18 + 6 * math.sin(i / 20) + rnd.gauss(0, 1), 2)} for i, r in enumerate(mk)]
    return days, prices, mk, kq, fx, b3, b10, vix


# ─────────────────────────────────────────────
def gh_output(k, v):
    """GitHub Actions 다음 단계에 값 넘기기"""
    p = os.environ.get("GITHUB_OUTPUT")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write("%s=%s\n" % (k, v))


def new_day_missing():
    """공공데이터포털에 새 거래일 시세가 아직 안 올라왔으면 True (이번 실행은 건너뜀)"""
    try:
        items = gov_items(STOCK_URL, {"likeSrtnCd": "005930", "beginBasDt": ymd(now_kst() - timedelta(days=10))})
        newest = max(str(it.get("basDt")) for it in items)
        with open(os.path.join(OUT, "latest.json"), encoding="utf-8") as f:
            prev = json.load(f).get("asOf", "").replace("-", "")
    except (ApiError, OSError, ValueError, TypeError):
        return False
    if newest and newest == prev:
        log("공공데이터포털에 새 거래일 시세가 아직 없어요 (%s 그대로) → 이번엔 건너뛰고 다음 실행 때 다시 확인해요" % prev)
        gh_output("skip", "true")
        return True
    log("새 거래일 시세 확인: %s → %s" % (prev or "-", newest))
    return False


def main():
    os.makedirs(OUT, exist_ok=True)
    if MOCK:
        log("가짜 데이터로 실행해요 (MOCK=1)")
        days, prices, kospi, kosdaq, fx, b3, b10, vix = mock_data()
    else:
        if not DATA_GO_KR_KEY:
            print("\n[오류] DATA_GO_KR_KEY 가 없어요. GitHub 저장소 Settings → Secrets 에 공공데이터포털 키를 넣어 주세요.\n")
            sys.exit(1)
        if not ECOS_KEY:
            warn("ECOS_KEY 가 없어서 금리·환율 지표를 건너뛰어요")
        if not FRED_KEY:
            warn("FRED_KEY 가 없어서 VIX 를 건너뛰어요")
        log("연결 확인 중 (각 API 한 번씩)")
        checks = [("공공데이터포털 주식시세", lambda: gov_items(STOCK_URL, {"likeSrtnCd": "005930", "beginBasDt": ymd(now_kst() - timedelta(days=10))})),
                  ("공공데이터포털 지수시세", lambda: gov_items(INDEX_URL, {"idxNm": "코스피", "beginBasDt": ymd(now_kst() - timedelta(days=10))}))]
        if ECOS_KEY:
            checks.append(("한국은행 ECOS", lambda: ecos_series("731Y001", "0000001", 15)))
        if FRED_KEY:
            checks.append(("FRED", lambda: fred_series("VIXCLS", 15)))
        bad = []
        for name, fn in checks:
            try:
                n = len(fn())
                log("  ✔ %s: 정상 (%d건)" % (name, n))
            except ApiError as e:
                log("  ✘ %s: %s" % (name, e))
                bad.append(name)
        if any(b.startswith("공공데이터포털") for b in bad):
            raise ApiError("공공데이터포털 연결이 안 돼서 멈춰요. 위 ✘ 줄의 이유를 확인해 주세요.")
        if os.environ.get("SKIP_IF_SAME") == "1" and new_day_missing():
            return
        log("코스피·코스닥 지수 받는 중")
        kospi, kosdaq = index_history("코스피", 2600), index_history("코스닥", 2600)
        if not kospi:
            raise ApiError("코스피 지수를 받지 못했어요. 지수시세정보 API 활용신청을 확인해 주세요.")
        log("코스피 %d일, 코스닥 %d일" % (len(kospi), len(kosdaq)))
        days, prices = collect_prices()

        def safe_get(fn, *a, label_=""):
            try:
                return fn(*a)
            except ApiError as e:
                warn("%s 받기 실패: %s" % (label_, e))
                return []
        fx = safe_get(ecos_series, "731Y001", "0000001", label_="원/달러 환율")
        b3 = safe_get(ecos_series, "817Y002", "010200000", label_="국고채 3년")
        b10 = safe_get(ecos_series, "817Y002", "010210000", label_="국고채 10년")
        vix = safe_get(fred_series, "VIXCLS", label_="VIX")
    if len(days) < 30:
        raise ApiError("종목 시세가 %d거래일뿐이라 계산할 수 없어요" % len(days))
    out = build(days, prices, kospi, kosdaq, fx, b3, b10, vix)
    path = os.path.join(OUT, "latest.json")
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(path + ".tmp", path)
    fg = out["fearGreed"]
    log("완료: %s 기준, 공포·탐욕 %s (%s), 파일 %.0fKB" % (out["asOf"], fg["score"], fg["label"], os.path.getsize(path) / 1024))


if __name__ == "__main__":
    try:
        main()
    except ApiError as e:
        print("\n[오류] %s\n" % e)
        sys.exit(1)
