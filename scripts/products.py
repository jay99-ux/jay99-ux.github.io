"""금융상품 페이지: ELS(docs/els.html)와 펀드(docs/funds.html). 예전 주소 products.html 은 els.html 로 이동.

1. ELS 기초자산 위험 체크  — Yahoo Finance 5년치 일별 종가 (키 필요 없음)
2. 신규 ELS 공시(청약 상품) — 금융감독원 DART 공시검색 API (DART_API_KEY)
3. ELS 발행·상환 동향       — 공공데이터포털 금융투자협회종합통계 (DATA_GO_KR_KEY)
4. 펀드 자금 흐름           — 공공데이터포털 금융투자협회종합통계 (DATA_GO_KR_KEY)

어느 항목이 실패해도 나머지와 모닝 브리핑 본 페이지에는 영향을 주지 않습니다.
설정은 config.json 의 "products" 에 있습니다.
"""
import hashlib
import json
import math
import os
import random
import re
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from html import escape

import render
import els_terms
import funds
import sources

KST = timezone(timedelta(hours=9))


def warn(label, exc):
    print("[금융상품-경고] " + label + ": " + str(exc)[:200], file=sys.stderr)


# ---------------------------------------------------------------- 수집

def yahoo_series(symbol, rng="5y"):
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/" + urllib.parse.quote(symbol, safe="")
           + "?range=" + rng + "&interval=1d")
    res = json.loads(sources.get(url))["chart"]["result"][0]
    meta = res["meta"]
    offset = meta.get("gmtoffset", 0)
    by_date = {}
    for ts, v in zip(res.get("timestamp") or [], res["indicators"]["quote"][0]["close"]):
        if v is not None:
            by_date[datetime.fromtimestamp(ts + offset, timezone.utc).strftime("%Y-%m-%d")] = float(v)
    # 장중에 실행되면 오늘 값은 '종가'가 아니라 장중 시세이므로 버림 (아시아 지수는 한국 낮 시간에 장중)
    reg = (meta.get("currentTradingPeriod") or {}).get("regular") or {}
    now_ts = datetime.now(timezone.utc).timestamp()
    if reg.get("start") and reg.get("end") and reg["start"] <= now_ts < reg["end"]:
        by_date.pop(datetime.fromtimestamp(reg["start"] + offset, timezone.utc).strftime("%Y-%m-%d"), None)
    pts = sorted(by_date.items())
    if len(pts) < 300:
        raise ValueError("일별 종가가 부족합니다(" + str(len(pts)) + "일)")
    return pts


def series_with_fallback(it):
    """심볼별로 기간을 바꿔 다시 시도하고, 그래도 안 되면 대체 심볼(ETF 등)을 씀."""
    tries = [(it["symbol"], r) for r in ("5y", "max", "2y")]
    tries += [(f, "5y") for f in it.get("fallback", [])]
    last = None
    for sym, rng in tries:
        try:
            return sym, yahoo_series(sym, rng)
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last


def months_ago(d, k):
    y, m = d.year, d.month - k
    while m <= 0:
        m += 12
        y -= 1
    day = min(d.day, [31, 29 if y % 4 == 0 and (y % 100 or y % 400 == 0) else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1])
    return date(y, m, day)


def analyze(points, ref, months):
    """기초자산 하나: 현재 수준과 'k개월 전 발행분' 기준 현재 비율·발행 후 최저 비율."""
    dates = [d for d, _ in points]
    closes = [v for _, v in points]
    last_d, last = points[-1]
    prev = closes[-2]
    three_y = [v for d, v in points if d > months_ago(date.fromisoformat(last_d), 36).isoformat()]
    hi3 = max(three_y)
    out = {"date": last_d, "close": last, "pct": (last / prev - 1) * 100, "spark": [round(v, 2) for v in closes[-60:]],
           "dd3y": (last / hi3 - 1) * 100, "vintages": {}}
    for k in months:
        issue = months_ago(ref, k).isoformat()
        idx = max((i for i, d in enumerate(dates) if d <= issue), default=None)
        if idx is None:
            continue
        base = closes[idx]
        out["vintages"][str(k)] = {"issue": dates[idx], "base": base,
                                   "now": last / base * 100, "low": min(closes[idx:]) / base * 100}
    return out


def els_watch(cfg):
    pc = cfg["products"]
    months = pc["vintage_months"]
    series, out, subs = {}, [], {}
    for it in pc["underlyings"]:
        try:
            used, pts = series_with_fallback(it)
            series[it["symbol"]] = pts
            if used != it["symbol"]:
                it = dict(it)
                warn(it["name"], "지수 데이터가 없어 " + used + "로 대체")
                subs[it["symbol"]] = used
        except Exception as exc:  # noqa: BLE001
            warn(it["name"] + " 시세", exc)
    if not series:
        return None
    # 기준일: 미국 지수 마감일(가장 늦은 날짜) — 각 지수는 그날까지의 마지막 종가를 씀
    ref = date.fromisoformat(max(p[-1][0] for p in series.values()))
    for it in pc["underlyings"]:
        pts = series.get(it["symbol"])
        if pts:
            a = analyze(pts, ref, months)
            a.update({"name": it["name"], "short": it.get("short", it["name"]), "symbol": it["symbol"],
                      "chart": it.get("chart", ""), "sub": subs.get(it["symbol"], "")})
            out.append(a)
    return {"ref": ref.isoformat(), "items": out}


FIRM_ALIASES = {
    "미래에셋증권": ["미래에셋증권", "미래에셋"],
    "삼성증권": ["삼성증권"],
    "NH투자증권": ["NH투자증권", "엔에이치투자증권", "NH"],
    "한국투자증권": ["한국투자증권", "한국투자"],
    "KB증권": ["KB증권", "케이비증권", "KB"],
}


def firm_of(corp, firms):
    """DART 회사명 표기(영문·한글·주식회사 등)가 달라도 같은 증권사로 묶음."""
    c = corp.replace("주식회사", "").replace("(주)", "").replace(" ", "").upper()
    for f in firms:
        for a in FIRM_ALIASES.get(f, [f]):
            if c.startswith(a.upper()) and ("증권" in c or a.upper() == c):
                return f
    return ""


def dart_filings(cfg, now):
    key = os.environ.get("DART_API_KEY", "").strip()
    if not key:
        return {"enabled": False}
    pc = cfg["products"]["dart"]
    firms = pc.get("firms") or []
    end = now.astimezone(KST).date()
    begin = end - timedelta(days=pc.get("days", 7))
    rows, page, all_corps = [], 1, {}
    try:
        while page <= 30:
            q = urllib.parse.urlencode({
                "crtfc_key": key, "bgn_de": begin.strftime("%Y%m%d"), "end_de": end.strftime("%Y%m%d"),
                "pblntf_ty": "C", "page_no": page, "page_count": 100, "last_reprt_at": "Y",
            })
            res = json.loads(sources.get("https://opendart.fss.or.kr/api/list.json?" + q))
            if res.get("status") == "013":  # 조회된 데이터 없음
                break
            if res.get("status") != "000":
                raise ValueError("DART 응답 " + str(res.get("status")) + " " + str(res.get("message")))
            for r in res.get("list") or []:
                name, corp = r.get("report_nm", ""), r.get("corp_name", "")
                if not any(w in name for w in pc["keywords"]):
                    continue
                all_corps[corp] = all_corps.get(corp, 0) + 1
                firm = firm_of(corp, firms)
                if firm:
                    rows.append({"corp": firm, "corp_raw": corp, "report": " ".join(name.split()),
                                 "no": r.get("rcept_no", ""), "date": r.get("rcept_dt", "")})
            if page >= int(res.get("total_page") or 1):
                break
            page += 1
    except Exception as exc:  # noqa: BLE001 (키가 담긴 주소는 출력하지 않음)
        warn("DART 공시", exc)
        return {"enabled": True, "error": True, "rows": [], "items": []}
    rows.sort(key=lambda r: (r["date"], r["no"]), reverse=True)
    items, debug = [], {"docs": 0, "failed": 0, "empty": 0}
    for r in rows[: pc.get("max_docs", 40)]:
        try:
            q = urllib.parse.urlencode({"crtfc_key": key, "rcept_no": r["no"]})
            req = urllib.request.Request("https://opendart.fss.or.kr/api/document.xml?" + q, headers=sources.UA)
            with urllib.request.urlopen(req, timeout=60) as resp:
                blob = resp.read()
            if not blob.startswith(b"PK"):
                raise ValueError(blob[:120].decode("utf-8", errors="replace"))
            text = els_terms.zip_to_text(blob)
            found = els_terms.extract(text)
            debug["docs"] += 1
            if not found:
                debug["empty"] += 1
                i = max(0, text.find("기초자산") - 800)
                debug.setdefault("samples", {}).setdefault(r["corp"], text[i:i + 8000])
            else:
                miss = [f for f in found if not f.get("barriers") or not f.get("sub_end") or not f.get("maturity_m")]
                if miss and r["corp"] not in debug.setdefault("probe", {}):
                    i = max(0, text.find("자동조기상환평가일") - 1500)
                    j = max(0, text.find("청약") - 300)
                    debug["probe"][r["corp"]] = {"missing": {k: sum(1 for f in found if not f.get(k)) for k in
                                                             ("barriers", "sub_end", "maturity_m", "period_m", "knock_in", "underlyings")},
                                                 "of": len(found), "at_early": text[i:i + 6000], "at_sub": text[j:j + 2000]}
            for f in found:
                f.update({"corp": r["corp"], "no": r["no"], "filed": r["date"]})
                items.append(f)
        except Exception as exc:  # noqa: BLE001
            debug["failed"] += 1
            warn("DART 원문 " + r["no"], exc)
    print("[금융상품] ELS 공시 " + str(len(rows)) + "건, 원문 " + str(debug["docs"]) + "건, 회차 " + str(len(items))
          + "개 (조건 못 찾음 " + str(debug["empty"]) + ", 실패 " + str(debug["failed"]) + ")", file=sys.stderr)
    debug["all_corps"] = all_corps  # ELS 공시를 낸 모든 회사(이름 표기 확인용)
    print("[금융상품] ELS 공시 회사: " + ", ".join(k + " " + str(v) for k, v in sorted(all_corps.items(), key=lambda x: -x[1])),
          file=sys.stderr)
    return {"enabled": True, "begin": begin.isoformat(), "end": end.isoformat(), "rows": rows, "items": items,
            "debug": debug}


def kofia(cfg, op_key, begin):
    """공공데이터포털 금융투자협회종합통계. begin: 시작 기준일자(ELS는 YYYYMM, 펀드는 YYYYMMDD)."""
    key = os.environ.get("DATA_GO_KR_KEY", "").strip()
    kc = cfg["products"]["kofia"]
    op = kc.get(op_key, "")
    if not key or not op:
        return {"enabled": False, "has_key": bool(key)}
    items, page = [], 1
    try:
        while page <= 10:
            q = urllib.parse.urlencode({"serviceKey": key, "resultType": "json", "numOfRows": 1000, "pageNo": page,
                                        "beginBasDt": begin})
            res = json.loads(sources.get(kc["base"] + "/" + op + "?" + q))
            resp = res.get("response", {})
            code = (resp.get("header") or {}).get("resultCode", "00")
            if code not in ("00", "0"):
                raise ValueError("응답 코드 " + str(code) + " " + str((resp.get("header") or {}).get("resultMsg")))
            body = resp.get("body", {})
            got = body.get("items", {})
            got = got.get("item", []) if isinstance(got, dict) else got
            if isinstance(got, dict):
                got = [got]
            items += got or []
            if not got or len(items) >= int(body.get("totalCount") or 0):
                break
            page += 1
    except Exception as exc:  # noqa: BLE001 (키가 담긴 주소는 출력하지 않음)
        warn("금융투자협회 " + op, exc)
        return {"enabled": True, "error": True, "items": []}
    print("[금융상품] 금융투자협회 " + op + " " + str(len(items)) + "행", file=sys.stderr)
    return {"enabled": True, "items": items}


def _amt(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


def els_monthly(items):
    """getELSAndELBInfo → 월별 {발행, 상환, 잔고} (ELS=원금비보장형, ELB=원금보장형; 공모+사모)."""
    out = {}
    for r in items:
        ym_, kind, how, pres = str(r.get("basDt", ""))[:6], r.get("ctgElbEls", ""), r.get("ctgPrplcPsub", ""), r.get("presCtg", "")
        v = _amt(r.get("amt"))
        if v is None or kind not in ("원금비보장형", "원금보장형") or pres not in ("발행실적", "상환현황", "미상환잔고"):
            continue
        slot = out.setdefault(ym_, {}).setdefault(("ELS" if kind == "원금비보장형" else "ELB"), {}).setdefault(pres, {})
        slot[how] = v
    rows = []
    for ym_ in sorted(out):
        row = {"ym": ym_}
        for k, by in out[ym_].items():
            for pres, d in by.items():
                tot = d.get("합계", (d.get("공모") or 0) + (d.get("사모") or 0) if ("공모" in d or "사모" in d) else None)
                row[k + "_" + pres] = tot
                if pres == "발행실적" and "공모" in d:
                    row[k + "_발행_공모"] = d["공모"]
        rows.append(row)
    return rows


def fund_daily(items):
    """getFundTotalNetEssetInfo → {유형: {날짜: {"all": 공모+사모, "pub": 공모}}}."""
    out = {}
    for r in items:
        ctg, how, d = r.get("ctg", ""), r.get("tstMthdCtg", ""), str(r.get("basDt", ""))
        v = _amt(r.get("nPptTotAmt"))
        if v is None or not d:
            continue
        slot = out.setdefault(ctg, {}).setdefault(d, {"all": 0.0})
        slot["all"] += v
        if how == "공모":
            slot["pub"] = v
    return out


def collect(cfg, now):
    data = {"generated_at": now.isoformat(timespec="seconds")}
    try:
        data["els"] = els_watch(cfg)
    except Exception as exc:  # noqa: BLE001
        warn("기초자산", exc)
        data["els"] = None
    data["dart"] = dart_filings(cfg, now)
    today = now.astimezone(KST).date()
    data["els_trend"] = kofia(cfg, "els_op", months_ago(today, 14).strftime("%Y%m"))
    data["fund"] = kofia(cfg, "fund_op", (today - timedelta(days=cfg["products"]["kofia"].get("days", 45))).strftime("%Y%m%d"))
    return data


# ---------------------------------------------------------------- 계산

def barrier_for(k, schedule, step):
    """발행 후 k개월 경과 → 다음(또는 이번) 상환 평가의 기준(%)."""
    n = max(1, math.ceil(k / step))
    return schedule[min(n, len(schedule)) - 1], n * step


def combo_rows(els, pc):
    by = {i["symbol"]: i for i in els["items"]}
    rows = []
    for k in pc["vintage_months"]:
        bar, due = barrier_for(k, pc["barriers"], pc["step_months"])
        row = {"k": k, "barrier": bar, "due": due, "combos": []}
        for c in pc["combos"]:
            mem = [by[s] for s in c["members"] if s in by and str(k) in by[s]["vintages"]]
            if len(mem) != len(c["members"]):
                row["combos"].append(None)
                continue
            vs = [m["vintages"][str(k)] for m in mem]
            worst = min(range(len(vs)), key=lambda i: vs[i]["now"])
            now_ = vs[worst]["now"]
            low = min(v["low"] for v in vs)
            if low < pc["knock_in"]:
                status = ("ki", "낙인 터치")
            elif now_ >= bar:
                status = ("ok", "상환권")
            elif now_ >= pc["knock_in"] + 15:
                status = ("wait", "대기")
            else:
                status = ("warn", "주의")
            row["combos"].append({"now": now_, "low": low, "worst": mem[worst]["short"], "status": status})
        rows.append(row)
    return rows


# ---------------------------------------------------------------- 렌더링

def lvl_cls(v, bar, ki):
    if v < ki:
        return "lv-ki"
    if v >= bar:
        return "lv-ok"
    if v < ki + 15:
        return "lv-warn"
    return ""


def ym(iso):
    return iso[2:4] + "." + iso[5:7]


def render_watch(els, pc):
    if not els or not els.get("items"):
        return render.empty("기초자산 시세를 가져오지 못했습니다.")
    cards = []
    for it in els["items"]:
        url = "https://www.tradingview.com/chart/?symbol=" + urllib.parse.quote(it["chart"], safe=":") if it["chart"] else ""
        inner = ('<div class="name"><span>' + escape(it["name"]) + "</span>"
                 + ('<span class="go">↗<span class="gt"> 차트</span></span>' if url else "") + "</div>"
                 '<div class="level">' + format(it["close"], ",.2f") + "</div>"
                 '<div class="chg"><span class="' + render.sign(it["pct"]) + '">' + render.pct(it["pct"]) + "</span>"
                 '<span class="flat">3년 고점 ' + format(it["dd3y"], "+.1f") + "%</span></div>"
                 + render.spark(it["spark"], render.sign(it["spark"][-1] - it["spark"][0]))
                 + '<div class="date">' + escape(it["date"]) + " 종가"
                 + (" · " + escape({"069500.KS": "KODEX 200 ETF"}.get(it["sub"], it["sub"])) + " 대체" if it.get("sub") else "") + "</div>")
        cards.append('<a class="card idx" href="' + escape(url, quote=True) + '" target="_blank" rel="noopener noreferrer">'
                     + inner + "</a>" if url else '<div class="card idx">' + inner + "</div>")
    ki = pc["knock_in"]
    rows = combo_rows(els, pc)
    items = els["items"]
    head = ("<thead><tr><th>발행 시점</th><th>다음 평가<br><small>기준</small></th>"
            + "".join("<th>" + escape(i["short"]) + "</th>" for i in items)
            + "".join('<th class="combo">' + escape(c["name"]) + "<br><small>최약 지수 · 발행 후 최저</small></th>"
                      for c in pc["combos"]) + "</tr></thead>")
    body = []
    for r in rows:
        k = str(r["k"])
        issue = next((i["vintages"][k]["issue"] for i in items if k in i["vintages"]), "")
        cells = ["<th>" + ym(issue) + " <small>(" + k + "개월 전)</small></th>",
                 "<td>" + str(r["due"]) + "개월 <small>" + str(r["barrier"]) + "%</small></td>"]
        for i in items:
            v = i["vintages"].get(k)
            cells.append('<td class="' + lvl_cls(v["now"], r["barrier"], ki) + '">' + format(v["now"], ".0f") + "</td>"
                         if v else "<td>–</td>")
        for c in r["combos"]:
            if not c:
                cells.append('<td class="combo">–</td>')
                continue
            cells.append('<td class="combo" title="가장 약한 지수: ' + escape(c["worst"], quote=True) + '">'
                         '<span class="tag ' + c["status"][0] + '">' + c["status"][1] + "</span> "
                         + format(c["now"], ".0f") + " <small>최저 " + format(c["low"], ".0f") + "</small></td>")
        body.append("<tr>" + "".join(cells) + "</tr>")
    sched = "·".join(str(b) for b in pc["barriers"])
    legend = ('<p class="note">숫자는 <b>발행 당시 기준가격을 100</b>으로 본 현재 수준입니다. '
              "일반적인 3년 스텝다운 구조(" + str(pc["step_months"]) + "개월마다 " + sched + "%, 낙인 " + str(ki)
              + "%)를 가정해 단순 계산했어요. <span class=\"tag ok\">상환권</span> 다음 평가 기준 이상, "
              "<span class=\"tag wait\">대기</span> 기준 미달이지만 낙인과 거리 있음, "
              "<span class=\"tag warn\">주의</span> 낙인+15%p 이내, <span class=\"tag ki\">낙인 터치</span> 발행 후 "
              "종가 기준 한 번이라도 " + str(ki) + "% 아래로 내려감. 실제 조건(기준·낙인·관찰 방식)은 상품마다 다르니 "
              "개별 상품 설명서로 확인하세요.</p>")
    return ('<div class="grid4 g5">' + "".join(cards) + "</div>"
            '<h3>발행 시점별 현재 수준 (발행 기준가 = 100)</h3>'
            '<div class="card tablewrap"><table class="perf vint">' + head + "<tbody>" + "".join(body)
            + "</tbody></table></div>" + legend)


def summary(els, pc):
    if not els or not els.get("items"):
        return []
    rows = combo_rows(els, pc)
    lines = []
    for n, c in enumerate(pc["combos"]):
        got = [r["combos"][n] for r in rows if r["combos"][n]]
        if not got:
            continue
        cnt = {s: sum(1 for g in got if g["status"][0] == s) for s in ("ok", "wait", "warn", "ki")}
        lines.append(
            escape(c["name"]) + " 3지수 ELS는 최근 3년 발행 시점 " + str(len(got)) + "곳 중 "
            '<b class="tagtxt ok">상환권 ' + str(cnt["ok"]) + "</b>, 대기 " + str(cnt["wait"])
            + ", 주의 " + str(cnt["warn"]) + ', <b class="tagtxt ki">낙인 터치 ' + str(cnt["ki"]) + "</b>")
    worst = min(els["items"], key=lambda i: i["dd3y"])
    lines.append("3년 고점 대비 가장 많이 빠져 있는 지수는 " + escape(worst["name"]) + ' <b class="'
                 + render.sign(worst["dd3y"]) + '">' + format(worst["dd3y"], "+.1f") + "%</b>")
    return lines


FIRM_SHORT = {"미래에셋증권": "미래", "삼성증권": "삼성", "NH투자증권": "NH", "한국투자증권": "한투", "KB증권": "KB"}


def short_ul(u):
    """'S&P500 지수' → 'S&P500', '삼성전자 보통주' → '삼성전자'."""
    for w in (" 지수", "지수", " 보통주", "보통주", " Inc.", " Inc", " Corp"):
        u = u.replace(w, "")
    return u.strip() or u


INDEX_WORDS = ("지수", "KOSPI", "S&P", "SPX", "EURO", "STOXX", "NIKKEI", "닛케이", "HSCEI", "HSI", "항셍", "NASDAQ",
               "나스닥", "NDX", "DOW", "다우", "RUSSELL", "CSI", "TOPIX", "DAX", "FTSE", "SX5E", "NKY", "MSCI")


def kind_of(unders):
    """기초자산이 모두 지수 → 지수형, 하나라도 개별 종목 → 종목형(지수+종목 혼합 포함), 모르면 ''."""
    if not unders:
        return ""
    is_idx = [any(w in u.upper() for w in INDEX_WORDS) for u in unders]
    return "idx" if all(is_idx) else "stk"


def _md(iso):
    try:
        d = date.fromisoformat(iso)
    except ValueError:
        return ""
    return str(d.month) + "/" + str(d.day) + "(" + render.WEEKDAYS[d.weekday()] + ")"


def els_card(it, today):
    firm = FIRM_SHORT.get(it["corp"], it["corp"])
    end = it.get("sub_end", "")
    closed = bool(end) and end < today
    state = ('<span class="tag">마감</span>' if closed else
             '<span class="tag warn">오늘 마감</span>' if end == today else
             '<span class="tag ok">청약중</span>' if it.get("sub_start", "") <= today else
             '<span class="tag wait">예정</span>') if end else ""
    unders = "".join('<span class="ul">' + escape(short_ul(u)) + "</span>" for u in it.get("underlyings") or [])
    coupon = ('<span class="cp">연 ' + format(it["coupon"], ".2f").rstrip("0").rstrip(".") + "%</span>"
              if it.get("coupon") else '<span class="cp na">수익률 원문 확인</span>')
    bars = it.get("barriers") or []
    steps = bars + ([it["maturity_barrier"]] if it.get("maturity_barrier") else [])
    sched = "-".join(format(b, "g") for b in steps) if bars else ""
    if not bars and it.get("maturity_barrier"):
        sched = "조기상환 원문 확인 · 만기 " + str(it["maturity_barrier"])
    term = []
    if it.get("maturity_m"):
        mm = it["maturity_m"]
        term.append((format(mm / 12, "g") + "년" if mm % 6 == 0 else str(mm) + "개월") + " 만기")
    if it.get("period_m"):
        term.append(str(it["period_m"]) + "개월 평가")
    ki = it.get("knock_in", "?")
    ki_txt = "노낙인" if ki is None else ("낙인 " + str(ki) + "%" if ki != "?" else "낙인 원문 확인")
    facts = []
    if ki_txt:
        facts.append(('<b class="ki">' if ki not in (None, "?") else "<b>") + ki_txt + "</b>")
    if it.get("grade"):
        facts.append(str(it["grade"]) + "등급")
    if term:
        facts.insert(0, "<b>" + " · ".join(term) + "</b>")
    period = (_md(it.get("sub_start", "")) + " ~ " + _md(end)) if end else ""
    url = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=" + it["no"]
    attrs = {
        "data-firm": firm,
        "data-cp": format(it.get("coupon") or -1, "g"),
        "data-ki": "0" if ki is None else (str(ki) if ki != "?" else "999"),  # 노낙인=0, 모름=맨 뒤
        "data-step": format(bars[0], "g") if bars else "999",  # 1차 조기상환 기준 (모르면 맨 뒤)
        "data-stepavg": format(sum(steps) / len(steps), ".2f") if steps else "999",
        "data-open": "0" if closed else "1",
        "data-kind": kind_of(it.get("underlyings") or []),
    }
    return ('<a class="card els' + (" closed" if closed else "") + '" '
            + " ".join(k + '="' + escape(v, quote=True) + '"' for k, v in attrs.items())
            + ' href="' + escape(url, quote=True) + '" target="_blank" rel="noopener noreferrer">'
            '<div class="eh"><span class="firm">' + escape(firm) + " " + escape(it["round"]) + "회</span>" + state + "</div>"
            '<div class="uls">' + (unders or '<span class="ul">기초자산 원문 확인</span>') + "</div>"
            + coupon
            + ('<div class="steps">' + escape(sched) + "</div>" if sched else '<div class="steps na">상환조건 원문 확인</div>')
            + '<div class="facts">' + " · ".join(facts) + "</div>"
            '<div class="date">' + (("청약 " + period) if period else "청약일 원문 확인") + "</div></a>")


def render_dart(d, today=None):
    if not d or not d.get("enabled"):
        return render.empty("DART 인증키(DART_API_KEY)를 등록하면 최근 1주일 대형 증권사 ELS의 조건이 여기에 나옵니다.")
    if d.get("error") and not d.get("items"):
        return render.empty("DART 공시를 가져오지 못했습니다. 다음 갱신 때 다시 시도합니다.")
    items = d.get("items") or []
    if not items:
        return render.empty("최근 기간에 해당 증권사의 ELS 공시가 없거나, 원문에서 조건을 찾지 못했습니다.")
    today = today or datetime.now(KST).date().isoformat()
    open_ = [i for i in items if not i.get("sub_end") or i["sub_end"] >= today]
    shut = [i for i in items if i not in open_]
    key = lambda i: (-(i.get("coupon") or 0), i.get("sub_end", ""))  # noqa: E731
    ordered = sorted(open_, key=key) + sorted(shut, key=key)
    firms = []
    for i in ordered:
        f = FIRM_SHORT.get(i["corp"], i["corp"])
        if f not in firms:
            firms.append(f)
    order = [f for f in ("미래", "삼성", "NH", "한투", "KB") if f in firms] + [f for f in firms if f not in FIRM_SHORT.values()]
    count = {f: sum(1 for i in items if FIRM_SHORT.get(i["corp"], i["corp"]) == f) for f in order}
    chips = ('<div class="chips" role="group" aria-label="증권사"><button class="on" data-f="">전체 ' + str(len(items)) + "</button>"
             + "".join('<button data-f="' + escape(f, quote=True) + '">' + escape(f) + " " + str(count[f]) + "</button>" for f in order)
             + "</div>"
             '<div class="chips sorts" role="group" aria-label="정렬"><span class="lab">정렬</span>'
             '<button class="on" data-sort="cp">수익률순</button><button data-sort="ki">저낙인순</button>'
             '<button data-sort="step">저스텝순</button>'
             '<span class="lab">조건</span><button data-only="noki">노낙인만</button><button data-only="open">청약 가능만</button>'
             '<button data-kind="idx">지수형</button><button data-kind="stk">종목형</button></div>')
    coupons = [i["coupon"] for i in open_ if i.get("coupon")]
    note = ""
    if coupons:
        note = ('<div class="knote">청약 가능 ' + str(len(open_)) + "개 · 연 수익률 " + format(min(coupons), ".2f")
                + "% ~ " + format(max(coupons), ".2f") + "% (중간값 " + format(sorted(coupons)[len(coupons) // 2], ".2f") + "%)</div>")
    script = """<script>(function(){
var grid=document.querySelector('.elsgrid'),cards=[].slice.call(grid.children),st={f:'',sort:'cp',noki:false,open:false,kind:''},PAGE=20,limit=PAGE,more=document.querySelector('.elsmore');
function n(c,k){return parseFloat(c.getAttribute('data-'+k))}
var cmp={cp:function(a,b){return n(b,'cp')-n(a,'cp')},
ki:function(a,b){return n(a,'ki')-n(b,'ki')||n(b,'cp')-n(a,'cp')},
step:function(a,b){return n(a,'step')-n(b,'step')||n(a,'stepavg')-n(b,'stepavg')||n(b,'cp')-n(a,'cp')}};
function apply(){
cards.sort(function(a,b){return n(b,'open')-n(a,'open')||cmp[st.sort](a,b)});
var shown=0;cards.forEach(function(c){grid.appendChild(c);
var ok=(!st.f||c.getAttribute('data-firm')===st.f)&&(!st.noki||n(c,'ki')===0)&&(!st.open||n(c,'open')===1)&&(!st.kind||c.getAttribute('data-kind')===st.kind);
if(ok)shown++;c.style.display=ok&&shown<=limit?'':'none'});
document.querySelector('.elsnone').style.display=shown?'none':'';
var left=shown-limit;more.style.display=left>0?'':'none';
more.textContent='더보기 ('+Math.min(left,PAGE)+'개 · 남은 '+left+'개)'}
more.addEventListener('click',function(){limit+=PAGE;apply()});
document.querySelectorAll('.chips button').forEach(function(b){b.addEventListener('click',function(){
if(b.hasAttribute('data-f')){st.f=b.getAttribute('data-f');b.parentNode.querySelectorAll('[data-f]').forEach(function(x){x.classList.toggle('on',x===b)})}
else if(b.hasAttribute('data-sort')){st.sort=b.getAttribute('data-sort');b.parentNode.querySelectorAll('[data-sort]').forEach(function(x){x.classList.toggle('on',x===b)})}
else if(b.hasAttribute('data-kind')){var v=b.getAttribute('data-kind');st.kind=st.kind===v?'':v;b.parentNode.querySelectorAll('[data-kind]').forEach(function(x){x.classList.toggle('on',x.getAttribute('data-kind')===st.kind)})}
else{var k=b.getAttribute('data-only');st[k]=!st[k];b.classList.toggle('on',st[k])}
limit=PAGE;apply()})});apply()})()</script>"""
    return (note + chips + '<div class="elsgrid">' + "".join(els_card(i, today) for i in ordered) + "</div>"
            '<button class="elsmore" type="button" style="display:none">더보기</button>'
            '<p class="empty elsnone" style="display:none">조건에 맞는 상품이 없습니다.</p>'
            '<p class="note">청약 가능한 상품이 항상 위에 옵니다. <b>저낙인순</b>은 낙인 기준이 낮은(안전한) 순이며 노낙인이 맨 앞, '
            "<b>저스텝순</b>은 1차 조기상환 기준이 낮은 순이고, 같으면 전체 스텝 평균이 낮은 순입니다. <b>지수형</b>은 기초자산이 모두 지수, "
            "<b>종목형</b>은 개별 종목이 하나라도 들어간 상품(지수+종목 혼합 포함)입니다. 같은 값이면 수익률 높은 순. 상환조건은 차수별 조기상환 기준(최초기준가 대비 %)이고 "
            "마지막 숫자가 만기 기준입니다. 공시 원문에서 자동으로 읽어 온 값이라 틀릴 수 있으니, 카드를 눌러 DART 원문으로 꼭 확인하세요.</p>"
            + script)


def won(v, sign=False):
    """원 단위 금액 → '12.3조' / '4,560억'."""
    if v is None:
        return "–"
    a = abs(v)
    sg = ("+" if v > 0 else "−" if v < 0 else "") if sign else ("−" if v < 0 else "")
    if a >= 1e12:
        return sg + format(a / 1e12, ",.1f" if a < 1e14 else ",.0f") + "조"
    if a >= 1e8:
        return sg + format(a / 1e8, ",.0f") + "억"
    return (sg + format(a / 1e8, ".1f") + "억") if a >= 1e6 else "0"


def kofia_off(d, what):
    if not d or not d.get("enabled"):
        need = "공공데이터포털 인증키(DATA_GO_KR_KEY)" if not (d or {}).get("has_key") else "API 주소 연결"
        return render.empty(need + " 후 금융투자협회 " + what + " 통계가 여기에 나옵니다.")
    if d.get("error") or not d.get("items"):
        return render.empty("금융투자협회 " + what + " 통계를 가져오지 못했습니다. 다음 갱신 때 다시 시도합니다.")
    return ""


def nice_step(peak, n=4):
    raw = peak / n
    mag = 10 ** math.floor(math.log10(raw))
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            return m * mag
    return 10 * mag


def els_svg(rows, W, H, cls, every):
    """월별 ELS 발행·상환 선 그래프 (SVG)."""
    L, R, T, B = 40, 10, 12, 24
    pw, ph = W - L - R, H - T - B
    vals = [v for r in rows for v in (r.get("ELS_발행실적"), r.get("ELS_상환현황")) if v is not None]
    hi, lo = (max(vals), min(vals)) if vals else (1.0, 0.0)
    step = nice_step(max(hi - lo, hi * 0.2) / 1e12, 4) * 1e12
    top = math.ceil(hi / step) * step
    bot = max(0.0, math.floor(lo / step) * step - step)  # 선 그래프라 0부터 시작하지 않아도 됨(축에 표시)
    if top - bot < step * 2:
        top = bot + step * 2
    y = lambda v: T + ph - (v - bot) / (top - bot) * ph  # noqa: E731
    n = len(rows)
    slot = pw / n
    xs = [L + slot * i + slot / 2 for i in range(n)]
    out = ['<svg class="elschart ' + cls + '" viewBox="0 0 ' + str(W) + " " + str(H) + '" role="img" '
           'aria-label="월별 ELS 발행액과 상환액 선 그래프 (아래 표에 같은 숫자)">']
    t = bot
    while t <= top + 1:
        yy = y(t)
        out.append('<line class="grid" x1="' + str(L) + '" x2="' + str(W - R) + '" y1="' + format(yy, ".1f") + '" y2="' + format(yy, ".1f") + '"/>'
                   '<text class="ax" x="' + str(L - 6) + '" y="' + format(yy + 4, ".1f") + '" text-anchor="end">'
                   + format(round(t / 1e12, 2), "g") + ("조" if t else "") + "</text>")
        t += step
    # 마우스/터치 영역 + 세로 기준선
    for i, r in enumerate(rows):
        iss, red = r.get("ELS_발행실적"), r.get("ELS_상환현황")
        net = (iss - red) if iss is not None and red is not None else None
        tip = (r["ym"][:4] + "년 " + str(int(r["ym"][4:6])) + "월|발행 " + won(iss) + "|상환 " + won(red)
               + ("|순발행 " + won(net, True) if net is not None else ""))
        out.append('<rect class="hit" x="' + format(L + slot * i, ".1f") + '" y="' + str(T) + '" width="' + format(slot, ".1f")
                   + '" height="' + str(ph) + '" data-tip="' + escape(tip, quote=True) + '"/>'
                   '<line class="xh" x1="' + format(xs[i], ".1f") + '" x2="' + format(xs[i], ".1f") + '" y1="' + str(T)
                   + '" y2="' + str(T + ph) + '"/>')
        if (n - 1 - i) % every == 0:
            out.append('<text class="ax" x="' + format(xs[i], ".1f") + '" y="' + str(H - 8) + '" text-anchor="middle">'
                       + r["ym"][2:4] + "." + r["ym"][4:6] + "</text>")
    for key, c in (("ELS_상환현황", "red"), ("ELS_발행실적", "iss")):
        pts, seg = [], []
        for i, r in enumerate(rows):
            v = r.get(key)
            if v is None:
                if seg:
                    pts.append(seg)
                seg = []
                continue
            seg.append((xs[i], y(v)))
        if seg:
            pts.append(seg)
        for sg in pts:
            out.append('<polyline class="ln ' + c + '" points="' + " ".join(format(a, ".1f") + "," + format(b_, ".1f") for a, b_ in sg) + '"/>')
            out.extend('<circle class="pt ' + c + '" cx="' + format(a, ".1f") + '" cy="' + format(b_, ".1f") + '" r="3.5"/>' for a, b_ in sg)
    out.append("</svg>")
    return "".join(out)


def els_chart(rows):
    """월별 ELS 발행·상환 묶음 막대 (SVG, PC용·모바일용). 마우스를 올리거나 누르면 그 달 숫자가 뜸."""
    out = [els_svg(rows, 720, 260, "wide", 1), els_svg(rows, 360, 250, "narrow", 2)]
    legend = ('<div class="legend"><span><i class="sw iss"></i>ELS 발행</span><span><i class="sw red"></i>ELS 상환</span></div>')
    script = ("<script>(function(){var box=document.querySelector('.chartbox'),tip=box.querySelector('.tip');"
              "box.querySelectorAll('.hit').forEach(function(h){function show(){if(!h.getBoundingClientRect().width)return;var p=h.getAttribute('data-tip').split('|');"
              "tip.innerHTML='<b>'+p[0]+'</b><br>'+p.slice(1).join('<br>');tip.style.display='block';"
              "box.querySelectorAll('.hit').forEach(function(x){x.classList.toggle('on',x===h)});"
              "var b=box.getBoundingClientRect(),r=h.getBoundingClientRect(),x=r.left-b.left+r.width/2;"
              "if(x>b.width/2){tip.style.left='auto';tip.style.right=(b.width-r.left+b.left+4)+'px'}else{tip.style.right='auto';tip.style.left=(r.right-b.left+4)+'px'}}"
              "h.addEventListener('mouseenter',show);h.addEventListener('click',show)});"
              "box.addEventListener('mouseleave',function(){tip.style.display='none';"
              "box.querySelectorAll('.hit').forEach(function(x){x.classList.remove('on')})})})()</script>")
    return ('<div class="card chartbox">' + legend + "".join(out) + '<div class="tip" style="display:none"></div></div>' + script)


def render_els_trend(d):
    off = kofia_off(d, "ELS 발행·상환")
    if off:
        return off
    rows = [r for r in els_monthly(d["items"]) if r.get("ELS_발행실적") is not None or r.get("ELS_미상환잔고") is not None]
    if not rows:
        return render.empty("금융투자협회 ELS 통계 형식을 읽지 못했습니다.")
    rows = rows[-12:]
    last = rows[-1]
    prev = rows[-2] if len(rows) > 1 else {}
    iss, red, bal = last.get("ELS_발행실적"), last.get("ELS_상환현황"), last.get("ELS_미상환잔고")
    yy, mm = last["ym"][:4], str(int(last["ym"][4:6]))
    lines = []
    if iss is not None:
        chg = ""
        if prev.get("ELS_발행실적"):
            p = (iss / prev["ELS_발행실적"] - 1) * 100
            chg = ' (전월 대비 <b class="' + render.sign(p) + '">' + format(p, "+.0f") + "%</b>)"
        lines.append(yy + "년 " + mm + "월 ELS 발행 <b>" + won(iss) + "</b>" + chg)
    if red is not None:
        lines.append("상환 <b>" + won(red) + "</b>" + (" · 순발행 <b class=\"" + render.sign(iss - red) + "\">" + won(iss - red, True)
                                                       + "</b>" if iss is not None else ""))
    if bal is not None:
        lines.append("미상환잔고 <b>" + won(bal) + "</b>")
    def bar(v, cls):
        return won(v)
    body = []
    for r in reversed(rows):
        i, rd = r.get("ELS_발행실적"), r.get("ELS_상환현황")
        net = (i - rd) if i is not None and rd is not None else None
        pub = r.get("ELS_발행_공모")
        body.append("<tr><th>" + r["ym"][2:4] + "." + r["ym"][4:6] + "</th><td class=\"bc\">" + bar(i, "iss") + "</td>"
                    "<td class=\"bc\">" + bar(rd, "red") + "</td>"
                    '<td class="' + (render.sign(net) if net is not None else "") + '">' + won(net, True) + "</td>"
                    "<td>" + won(r.get("ELS_미상환잔고")) + "</td>"
                    "<td>" + (format(pub / i * 100, ".0f") + "%" if pub is not None and i else "–") + "</td>"
                    "<td>" + won(r.get("ELB_발행실적")) + "</td></tr>")
    return ('<div class="knote">' + " · ".join(lines) + "</div>" + els_chart(rows)
            + '<div class="card tablewrap"><table class="perf trend"><thead><tr><th>월</th><th>ELS 발행</th><th>ELS 상환</th>'
            "<th>순발행</th><th>미상환잔고</th><th>공모 비중</th><th>ELB 발행</th></tr></thead><tbody>"
            + "".join(body) + "</tbody></table></div>"
            '<p class="note">ELS는 원금비보장형, ELB는 원금보장형이며 공모와 사모를 합친 금액입니다. 금융투자협회 월간 통계라 '
            "한 달 정도 늦게 반영됩니다.</p>")


FUND_ORDER = ("주식형", "혼합주식형", "혼합채권형", "채권형", "단기금융", "재간접", "파생상품", "부동산", "특별자산",
              "혼합자산", "투자계약", "PEF")


def render_funds(d):
    off = kofia_off(d, "펀드 순자산")
    if off:
        return off
    data = fund_daily(d["items"])
    days = sorted({day for by in data.values() for day in by})
    if not days:
        return render.empty("금융투자협회 펀드 통계 형식을 읽지 못했습니다.")
    last = days[-1]

    def at(ctg, back, key="all"):
        by = data.get(ctg, {})
        i = len(days) - 1 - back
        if i < 0:
            return None
        return (by.get(days[i]) or {}).get(key)

    def chg(ctg, back, key="all"):
        a, b = at(ctg, 0, key), at(ctg, back, key)
        return a - b if a is not None and b is not None else None

    w, m = min(5, len(days) - 1), min(20, len(days) - 1)
    cats = [c for c in FUND_ORDER if c in data] + sorted(c for c in data if c not in FUND_ORDER + ("합계", "-"))
    total = "합계" if "합계" in data else None

    def cell(v):
        return '<td class="' + (render.sign(v) if v else "") + '">' + won(v, True) + "</td>"
    rows = []
    for c in ([total] if total else []) + cats:
        rows.append("<tr" + (' class="tot"' if c == total else "") + "><th>" + escape("전체" if c == "합계" else c) + "</th>"
                    "<td>" + won(at(c, 0)) + "</td>" + cell(chg(c, 1)) + cell(chg(c, w)) + cell(chg(c, m))
                    + cell(chg(c, m, "pub")) + "</tr>")
    note = []
    if total and chg(total, m) is not None:
        note.append("전체 펀드 순자산 <b>" + won(at(total, 0)) + "</b>, 최근 " + str(m) + '영업일 <b class="'
                    + render.sign(chg(total, m)) + '">' + won(chg(total, m), True) + "</b>")
    moves = [(c, chg(c, m)) for c in cats if chg(c, m) is not None]
    if moves:
        up = max(moves, key=lambda x: x[1])
        dn = min(moves, key=lambda x: x[1])
        if up[1] > 0:
            note.append('가장 많이 늘어난 유형 <b>' + escape(up[0]) + ' <span class="up">' + won(up[1], True) + "</span></b>")
        if dn[1] < 0:
            note.append('가장 많이 줄어든 유형 <b>' + escape(dn[0]) + ' <span class="down">' + won(dn[1], True) + "</span></b>")
    d0 = last[:4] + "-" + last[4:6] + "-" + last[6:8]
    return (('<div class="knote">' + " · ".join(note) + "</div>" if note else "")
            + '<div class="card tablewrap"><table class="perf fund"><thead><tr><th>유형</th><th>순자산</th><th>1일</th>'
            "<th>1주</th><th>1개월</th><th>1개월<br><small>공모만</small></th></tr></thead><tbody>" + "".join(rows)
            + "</tbody></table></div>"
            '<p class="note">' + d0 + " 기준 · 공모+사모 순자산총액 증감(1주=5영업일, 1개월=20영업일). 순자산 증감에는 자금 유출입과 "
            "운용 손익이 함께 들어 있습니다. 금융투자협회 통계라 하루 이틀 늦게 반영됩니다.</p>")


def og_meta(cfg, page, title, desc):
    """카톡·문자·슬랙 링크 미리보기(오픈그래프): 큰 이미지 카드로 나오게 함."""
    site = cfg.get("site_url", "")
    img_file = render._CSS.parent / ("og-" + page + ".png")
    ver = hashlib.md5(img_file.read_bytes()).hexdigest()[:8] if img_file.exists() else "0"
    tags = [
        ("property", "og:type", "website"), ("property", "og:site_name", title.split(" ")[0] + " 동향 · by Jay"),
        ("property", "og:title", title), ("property", "og:description", desc),
        ("property", "og:url", site + page + ".html"), ("property", "og:image", site + "og-" + page + ".png?v=" + ver),
        ("property", "og:image:width", "1200"), ("property", "og:image:height", "630"),
        ("name", "twitter:card", "summary_large_image"), ("name", "description", desc),
    ]
    return "".join('<meta ' + k + '="' + n + '" content="' + escape(v, quote=True) + '">' for k, n, v in tags)


def share_day(d):
    try:
        t = datetime.fromisoformat(d.get("generated_at", "")).astimezone(KST)
    except ValueError:
        t = datetime.now(KST)
    return str(t.month) + "/" + str(t.day) + "(" + render.WEEKDAYS[t.weekday()] + ")"


def shell(active, label, title, asof, body, foot, meta=""):
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>" + escape(title) + " · by Jay</title>" + meta + render.icons("")
        + '<link rel="stylesheet" href="style.css?v=' + render.CSS_VER + '"></head><body><div class="wrap">'
        "<header>" + render.tabs(active) + '<div class="label">' + label + "</div>"
        "<h1>" + escape(title) + '<span class="byline">by Jay</span></h1>'
        '<div class="asof">' + asof + "</div></header>"
        + body + "<footer><p>" + foot + "</p></footer></div></body></html>"
    )


def _gen(d):
    gen = d.get("generated_at", "")
    try:
        return datetime.fromisoformat(gen).astimezone(KST).strftime("%Y-%m-%d %H:%M") + " KST"
    except ValueError:
        return gen


def page_els(d, cfg):
    pc = cfg["products"]
    lines = summary(d.get("els"), pc)
    glance = ('<section class="glance"><h2>기초자산 한눈에 보기</h2><ul>' + "".join("<li>" + s + "</li>" for s in lines)
              + "</ul></section>") if lines else ""
    first = "<section><h2>신규 ELS 조건 (대형 5개사 · 최근 1주 공시)</h2>" + render_dart(d.get("dart")) + "</section>"
    sections = [
        ("ELS 기초자산 위험 체크", render_watch(d.get("els"), pc)),
        ("ELS 발행 · 상환 동향 (월별)", render_els_trend(d.get("els_trend"))),
    ]
    body = first + glance + "".join("<section><h2>" + escape(t) + "</h2>" + h + "</section>" for t, h in sections)
    ref = (d.get("els") or {}).get("ref", "")
    asof = ("<b>" + render.kdate(ref) + " 종가 기준</b> · " if ref else "") + "자동 갱신 " + escape(_gen(d))
    today = datetime.now(KST).date().isoformat()
    items = (d.get("dart") or {}).get("items") or []
    open_ = [i for i in items if not i.get("sub_end") or i["sub_end"] >= today]
    cps = sorted(i["coupon"] for i in open_ if i.get("coupon"))
    parts = []
    if open_:
        parts.append("청약 가능 신규 ELS " + str(len(open_)) + "개" + (" · 연 " + format(cps[0], "g") + "~" + format(cps[-1], "g") + "%" if cps else ""))
    if lines:
        parts.append(re.sub(r"<[^>]+>", "", lines[-1]))
    desc = " | ".join(parts) or "대형 5개사 신규 ELS 조건, 기초자산 위험 체크, 발행·상환 흐름"
    meta = og_meta(cfg, "els", "ELS 동향 " + share_day(d) + " · by Jay", desc)
    return shell("els", "Equity-Linked Securities", "ELS 동향", asof, body,
                 "업무 참고용 정보이며 투자 권유가 아닙니다. 신규 ELS 조건은 금융감독원 DART 공시 원문, 지수는 Yahoo Finance, "
                 "발행 통계는 금융투자협회(공공데이터포털)에서 가져옵니다. 조건은 원문에서 자동으로 읽은 값이고, "
                 "상환·낙인 판정은 일반 구조를 가정한 단순 계산이라 실제와 다를 수 있습니다.", meta)


def fund_desc(f):
    try:
        data = fund_daily((f or {}).get("items") or [])
        tot = data.get("합계") or {}
        days = sorted(tot)
        if len(days) >= 2:
            a, b = tot[days[-1]]["all"], tot[days[max(0, len(days) - 21)]]["all"]
            return "전체 펀드 순자산 " + won(a) + " · 최근 1개월 " + won(a - b, True)
    except (KeyError, TypeError):
        pass
    return "펀드 유형별 순자산과 1일·1주·1개월 증감"


ETF_BRANDS = ("KODEX", "TIGER", "ACE", "RISE", "KBSTAR", "HANARO", "SOL", "PLUS", "KIWOOM", "KOSEF", "TIMEFOLIO", "WON",
              "1Q", "BNK", "TRUSTON", "UNICORN", "FOCUS", "마이다스", "에셋플러스", "히어로즈", "ITF", "VITA", "DAISHIN343", "파워")


def etf_name(name, comp=""):
    """'삼성KODEX미국AI광통신네트워크증권상장지수투자신탁[주식]' → 'KODEX 미국AI광통신네트워크'."""
    n = re.sub(r"(증권)?상장지수(투자신탁|투자회사)?.*$", "", name).strip()
    for b in ETF_BRANDS:
        i = n.find(b)
        if 0 <= i <= 12:
            rest = n[i + len(b):].strip()
            return b + (" " + rest if rest else "")
    pre = re.sub(r"(자산운용|투자신탁운용|운용)$", "", comp or "")
    if pre and n.startswith(pre):
        n = n[len(pre):].strip()
    return n or name


def _slim(rows, key, kind):
    out = []
    for r in rows:
        sub = r.get("region") or r.get("type") or ""
        tag = " · ETF" if r.get("etf") and kind != "etf" else ""
        nm = etf_name(r["name"], r.get("comp", "")) if kind == "etf" else r["name"]
        out.append({"n": nm, "c": r.get("comp", ""), "t": (sub + tag).strip(" ·"),
                    "v": r.get(key), "s": r.get("size"), "r": r.get("risk", ""), "k": r.get("code", "")})
    return out


MODES = {
    "fund": {"k": ("fund", "all"), "toggle": "ETF 포함", "what": "펀드",
             "note": "공모펀드 중 규모 100억 이상, 같은 펀드의 여러 클래스는 하나로 묶었어요. 주간은 매일 갱신되는 전주말 대비 기준가 등락률, "
                     "1개월·1년은 매달 초 금융투자협회가 공시하는 운용실적 기준입니다. 레버리지 ETF가 상위를 차지하지 않도록 기본은 ETF를 뺐어요."},
    "etf": {"k": ("etf", "etf_lev"), "toggle": "레버리지·인버스 포함", "what": "ETF",
            "note": "상장지수펀드(ETF) 중 규모 100억 이상. 수익률은 시장가격이 아니라 기준가(NAV) 기준이라 실제 매매 수익률과 조금 다를 수 있어요. "
                    "주간은 전주말 대비 기준가 등락률, 1개월·1년은 매달 초 금융투자협회 운용실적 기준입니다. "
                    "레버리지·인버스 ETF가 순위를 차지하지 않도록 기본은 뺐어요."},
}


def render_rank(fr, mode="fund"):
    """수익률 순위: 기간 탭(주간/1개월/1년) × 유형 버튼 × 상위/하위 × (ETF 포함 | 레버리지·인버스 포함). 데이터는 페이지에 넣고 화면에서 고름."""
    fr = fr or {}
    M = MODES[mode]
    ks = (M["k"][0], M["k"][1], M["k"][0] + "_low", M["k"][1] + "_low")
    wk, mo = fr.get("weekly") or {}, fr.get("monthly") or {}
    data, labels = {}, {}
    if wk.get("top"):
        data["w"] = {g: {e: _slim(v.get(e, []), "w1", mode) for e in ks} for g, v in wk["top"].items()}
        bd = fr.get("base_date", "")
        labels["w"] = (bd[4:6].lstrip("0") + "/" + bd[6:8].lstrip("0") + " 기준가 · 전주말 대비") if bd else "전주말 대비"
    for key, p, lab in (("r1m", "m", "최근 1개월"), ("r1y", "y", "최근 1년")):
        if mo.get(key):
            data[p] = {g: {e: _slim(v.get(e, []), key, mode) for e in ks} for g, v in mo[key].items()}
            m = mo.get("month", "")
            labels[p] = lab + " · " + (m[:4] + "년 " + m[4:].lstrip("0") + "월 월초 기준" if m else "")
    if not data:
        return render.empty(M["what"] + " 수익률 자료를 아직 받지 못했습니다. 다음 갱신 때 다시 시도합니다.")
    tabs = "".join('<button data-p="' + p + '"' + (' class="on"' if i == 0 else "") + ">" + lab + "</button>"
                   for i, (p, lab) in enumerate((p, l) for p, l in (("w", "주간"), ("m", "1개월"), ("y", "1년")) if p in data))
    groups = "".join('<button data-g="' + g + '"' + (' class="on"' if g == "전체" else "") + ">" + g + "</button>"
                     for g in funds.GROUPS)
    js = ("<script>(function(){var D=" + json.dumps(data, ensure_ascii=False) + ",L=" + json.dumps(labels, ensure_ascii=False) + ","
          "st={p:'" + next(iter(data)) + "',g:'전체',etf:false,low:false},box=document.querySelector('.frank');"
          "function esc(x){return String(x==null?'':x).replace(/[&<>\"]/g,function(c){return{'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;'}[c]})}"
          "function f(v){return v==null?'–':(v>0?'+':'')+v.toFixed(2)+'%'}"
          "function draw(){var rows=((D[st.p]||{})[st.g]||{})[(st.etf?'" + M["k"][1] + "':'" + M["k"][0] + "')+(st.low?'_low':'')]||[];"
          "box.querySelector('.fr-lab').textContent=L[st.p]||'';"
          "box.querySelector('tbody').innerHTML=rows.length?rows.map(function(r,i){return '<tr><td class=\"rk\">'+(i+1)+'</td>'"
          "+'<td class=\"fn\"><b>'+esc(r.n)+'</b>'"
          "+'<small>'+esc(r.c)+(r.t?' · '+esc(r.t):'')+(r.r?' · '+esc(r.r):'')+'</small></td>'"
          "+'<td class=\"'+(r.v>0?'up':r.v<0?'down':'')+' rv\">'+f(r.v)+'</td><td class=\"sz\">'+(r.s==null?'–':Math.round(r.s).toLocaleString()+'억')+'</td></tr>'}).join('')"
          ":'<tr><td colspan=\"4\" class=\"empty\">해당 조건의 " + M["what"] + "가 없습니다.</td></tr>'}"
          "box.querySelectorAll('button').forEach(function(b){b.addEventListener('click',function(){"
          "if(b.dataset.p){st.p=b.dataset.p;box.querySelectorAll('[data-p]').forEach(function(x){x.classList.toggle('on',x===b)})}"
          "else if(b.dataset.g){st.g=b.dataset.g;box.querySelectorAll('[data-g]').forEach(function(x){x.classList.toggle('on',x===b)})}"
          "else if(b.dataset.o){st.low=b.dataset.o==='low';box.querySelectorAll('[data-o]').forEach(function(x){x.classList.toggle('on',x===b)})}"
          "else{st.etf=!st.etf;b.classList.toggle('on',st.etf)}draw()})});draw()})()</script>")
    return ('<div class="frank"><div class="chips">' + tabs + '</div><div class="chips sorts">' + groups
            + '<span class="lab">순서</span><button data-o="high" class="on">상위</button><button data-o="low">하위</button>'
            '<span class="lab">조건</span><button data-etf="1">' + M["toggle"] + "</button></div>"
            '<div class="knote fr-lab"></div>'
            '<div class="card tablewrap"><table class="perf ftab"><thead><tr><th>#</th><th>' + M["what"] + "</th><th>수익률</th><th>규모</th></tr></thead>"
            "<tbody></tbody></table></div>"
            '<p class="note">' + M["note"] + "</p></div>" + js)


def render_flows(fr, mode="fund"):
    fl = (fr or {}).get("flows") or {}
    etfm = mode == "etf"
    what = "ETF" if etfm else "펀드"
    if not fl:
        return render.empty(what + " 자금 유출입 자료를 아직 받지 못했습니다. 다음 갱신 때 다시 시도합니다.")
    names = (("1", "전일 대비"), ("2", "전주말 대비"), ("3", "전월말 대비"))

    def table(rows, cls):
        if not rows:
            return '<p class="empty">해당 펀드가 없습니다.</p>'
        body = "".join(
            '<tr><td class="rk">' + str(i + 1) + '</td><td class="fn"><b>' + escape(etf_name(r["name"], r["comp"]) if etfm else r["name"])
            + "</b><small>" + escape(r["comp"])
            + " · " + escape(r["type"]) + (" · ETF" if r.get("etf") and not etfm else "") + "</small></td>"
            '<td class="' + cls + ' rv">' + format(r["chg"], "+,.0f") + '억</td><td class="sz">'
            + (format(r["orig"], ",.0f") + "억" if r.get("orig") is not None else "–") + "</td></tr>"
            for i, r in enumerate(rows))
        return ('<table class="perf ftab"><thead><tr><th>#</th><th>' + what + "</th><th>증감</th><th>" + ("순자산" if etfm else "설정원본")
                + "</th></tr></thead><tbody>" + body + "</tbody></table>")
    keys = [k for k, _ in names if k in fl]
    first = "2" if "2" in keys else keys[0]
    tabs = "".join('<button data-f="' + k + '"' + (' class="on"' if k == first else "") + ">" + lab + "</button>"
                   for k, lab in names if k in fl)
    panels = ""
    for k in keys:
        for etf in ("0", "1"):
            v = fl[k]
            if etfm:
                ins, outs = (v.get("in_el", []), v.get("out_el", [])) if etf == "1" else (v.get("in_e", []), v.get("out_e", []))
            else:
                ins, outs = (v["in"], v["out"]) if etf == "1" else (v.get("in_f", v["in"]), v.get("out_f", v["out"]))
            panels += ('<div class="fpanel" data-f="' + k + '" data-e="' + etf + '"'
                       + ("" if (k == first and etf == "0") else ' style="display:none"') + '><div class="fgrid">'
                       '<div class="card tablewrap"><h3>' + ("순유입" if etfm else "순매수(설정 증가)") + " 상위</h3>" + table(ins, "up") + "</div>"
                       '<div class="card tablewrap"><h3>' + ("순유출" if etfm else "순매도(설정 감소)") + " 상위</h3>" + table(outs, "down") + "</div></div></div>")
    bd = (fr or {}).get("base_date", "")
    js = ("<script>(function(){var b=document.querySelector('.fflow'),st={f:'" + first + "',e:'0'};"
          "function show(){b.querySelectorAll('.fpanel').forEach(function(p){p.style.display=(p.dataset.f===st.f&&p.dataset.e===st.e)?'':'none'})}"
          "b.querySelectorAll('[data-f]').forEach(function(x){if(x.tagName!=='BUTTON')return;x.addEventListener('click',function(){"
          "b.querySelectorAll('button[data-f]').forEach(function(y){y.classList.toggle('on',y===x)});st.f=x.dataset.f;show()})});"
          "b.querySelector('button[data-fe]').addEventListener('click',function(){st.e=st.e==='1'?'0':'1';this.classList.toggle('on',st.e==='1');show()});"
          "})()</script>")
    if etfm:
        return ('<div class="fflow"><div class="chips">' + tabs + '<span class="lab">조건</span><button data-fe="1">레버리지·인버스 포함</button></div>'
                + ('<div class="knote">' + bd[:4] + "-" + bd[4:6] + "-" + bd[6:] + " 기준 · ETF 순자산 증감(억원)</div>" if bd else "")
                + panels
                + '<p class="note">금융투자협회 \'주요증감펀드\'의 ETF 순자산 증감입니다. ETF는 설정원본 대신 순자산으로 공시되어 '
                "가격 변동분도 함께 들어 있어요. 기본은 레버리지·인버스 ETF를 뺐습니다. "
                "월요일에는 전일과 전주말이 같은 날(지난 금요일)이라 두 탭이 같아요.</p></div>" + js)
    return ('<div class="fflow"><div class="chips">' + tabs + '<span class="lab">조건</span><button data-fe="1">ETF 포함</button></div>'
            + ('<div class="knote">' + bd[:4] + "-" + bd[4:6] + "-" + bd[6:] + " 기준 · 공모펀드 설정원본 증감(억원)</div>" if bd else "")
            + panels
            + '<p class="note">설정원본 증감은 투자자가 새로 넣거나(설정) 뺀(해지) 돈이라 순매수·순매도로 볼 수 있어요. '
            "금융투자협회 '주요증감펀드'를 펀드 유형별로 받아 합쳤고, MMF(단기금융)는 법인 단기자금이라 뺐습니다. "
            "기본은 ETF를 뺀 펀드만 보여 주고, ETF는 순자산 기준입니다. 월요일에는 전일과 전주말이 같은 날(지난 금요일)이라 두 탭이 같아요.</p></div>" + js)


def page_funds(d, cfg):
    meta = og_meta(cfg, "funds", "펀드 동향 " + share_day(d) + " · by Jay", fund_desc(d.get("fund")))
    fr = d.get("fund_rank")
    warn_html = ""
    bd = (fr or {}).get("base_date", "")
    if bd:
        try:
            age = (datetime.now(KST).date() - datetime.strptime(bd, "%Y%m%d").date()).days
            if age > 4:
                warn_html = ('<div class="knote">펀드 순위는 ' + bd[:4] + "-" + bd[4:6] + "-" + bd[6:]
                             + " 기준이에요. 수집용 PC에서 최근 자료가 올라오지 않았어요.</div>")
        except ValueError:
            pass
    body = (warn_html + "<section><h2>펀드 수익률 순위</h2>" + render_rank(fr) + "</section>"
            "<section><h2>자금 유입 · 유출 상위 펀드</h2>" + render_flows(fr) + "</section>"
            "<section><h2>펀드 유형별 순자산 흐름</h2>" + render_funds(d.get("fund")) + "</section>")
    return shell("funds", "Funds", "펀드 동향", "자동 갱신 " + escape(_gen(d)), body,
                 "업무 참고용 정보이며 투자 권유가 아닙니다. 펀드별 수익률·설정 증감은 금융투자협회 전자공시서비스, 유형별 통계는 "
                 "금융투자협회(공공데이터포털)에서 가져옵니다. 과거 수익률은 미래 수익을 보장하지 않습니다.", meta)


def page_etf(d, cfg):
    fr = d.get("fund_rank")
    meta = og_meta(cfg, "etf", "ETF 동향 " + share_day(d) + " · by Jay", "ETF 수익률 순위(주간·1개월·1년)와 자금 유입·유출 상위")
    body = ("<section><h2>ETF 수익률 순위</h2>" + render_rank(fr, "etf") + "</section>"
            "<section><h2>ETF 자금 유입 · 유출 상위</h2>" + render_flows(fr, "etf") + "</section>")
    return shell("etf", "Exchange-Traded Funds", "ETF 동향", "자동 갱신 " + escape(_gen(d)), body,
                 "업무 참고용 정보이며 투자 권유가 아닙니다. 금융투자협회 전자공시서비스 자료(기준가·운용실적·순자산 증감) 기준이며, "
                 "과거 수익률은 미래 수익을 보장하지 않습니다.", meta)


REDIRECT = ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=els.html">'
            '<link rel="canonical" href="els.html"><title>ELS 동향으로 이동</title></head>'
            '<body><a href="els.html">ELS 동향으로 이동</a></body></html>')


# ---------------------------------------------------------------- 샘플

def demo_els(rnd, end):
    out = []
    for k in range(13, 0, -1):
        d = months_ago(end, k)
        for how, share in (("공모", 0.62), ("사모", 0.38)):
            iss = rnd.uniform(2.2e12, 4.2e12) * share
            out += [{"basDt": d.strftime("%Y%m"), "ctgElbEls": "원금비보장형", "ctgPrplcPsub": how, "presCtg": "발행실적", "amt": iss},
                    {"basDt": d.strftime("%Y%m"), "ctgElbEls": "원금비보장형", "ctgPrplcPsub": how, "presCtg": "상환현황",
                     "amt": iss * rnd.uniform(0.7, 1.3)},
                    {"basDt": d.strftime("%Y%m"), "ctgElbEls": "원금비보장형", "ctgPrplcPsub": how, "presCtg": "미상환잔고",
                     "amt": 3.9e13 * share + k * 1e11},
                    {"basDt": d.strftime("%Y%m"), "ctgElbEls": "원금보장형", "ctgPrplcPsub": how, "presCtg": "발행실적",
                     "amt": rnd.uniform(4e11, 9e11) * share}]
    return out


def demo_fund(rnd, end):
    base = {"주식형": 1.3e14, "혼합주식형": 1.1e13, "혼합채권형": 2.6e13, "채권형": 1.6e14, "단기금융": 2.0e14, "재간접": 9e13,
            "파생상품": 7e13, "부동산": 1.8e14, "특별자산": 1.6e14, "혼합자산": 8e13, "투자계약": 1e11, "PEF": 1.4e14}
    out, d, days = [], end, []
    while len(days) < 30:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    for i, day in enumerate(reversed(days)):
        tot = 0.0
        for c, v in base.items():
            v2 = v * (1 + (0.002 if c in ("주식형", "단기금융", "채권형") else -0.0005) * i + rnd.gauss(0, 0.001))
            tot += v2
            out += [{"basDt": day.strftime("%Y%m%d"), "ctg": c, "tstMthdCtg": "공모", "nPptTotAmt": v2 * 0.45},
                    {"basDt": day.strftime("%Y%m%d"), "ctg": c, "tstMthdCtg": "사모", "nPptTotAmt": v2 * 0.55}]
        out += [{"basDt": day.strftime("%Y%m%d"), "ctg": "합계", "tstMthdCtg": "공모", "nPptTotAmt": tot * 0.45},
                {"basDt": day.strftime("%Y%m%d"), "ctg": "합계", "tstMthdCtg": "사모", "nPptTotAmt": tot * 0.55}]
    return out


def demo_rank(rnd, end):
    comps = ["미래에셋자산운용", "삼성자산운용", "한국투자신탁운용", "KB자산운용", "신한자산운용", "타임폴리오자산운용"]
    kinds = [("주식", "국내", "주식형"), ("주식", "해외", "주식형"), ("채권", "국내", "채권형"), ("혼합", "국내", "혼합채권형"),
             ("대체·기타", "해외", "재간접")]
    pool = []
    for i in range(60):
        g, reg, typ = kinds[i % 5]
        etf = i % 7 == 0
        nm = ["코리아밸류", "글로벌테크", "단기채", "인컴플러스", "글로벌리츠"][i % 5] + str(i) + ("증권상장지수투자신탁[주식]" if etf else "증권투자신탁[" + typ + "]")
        sc = 3 if g == "주식" else 1
        pool.append({"name": nm, "comp": comps[i % 6], "group": g, "region": reg, "type": typ, "etf": etf,
                     "size": rnd.randint(120, 9000), "w1": round(rnd.gauss(0.3, 1.2 * sc), 2), "r1m": round(rnd.gauss(1, 2.5 * sc), 2),
                     "r1y": round(rnd.gauss(8, 9 * sc), 2), "risk": "높은위험", "code": "K5510" + str(i)})
    fl = []
    for i in range(40):
        g, reg, typ = kinds[i % 5]
        etf = i % 3 == 0
        fl.append({"name": ["코리아밸류", "글로벌테크", "단기채", "인컴플러스", "글로벌리츠"][i % 5] + str(i)
                   + ("증권상장지수투자신탁[주식]" if etf else "증권투자신탁"), "comp": comps[i % 6], "code": "K" + str(i),
                   "type": typ, "chg": rnd.choice([1, -1]) * rnd.randint(20, 1500), "orig": rnd.randint(300, 20000), "etf": etf})
    rows = {k: [{"tmpV2": f["comp"], "tmpV3": f["name"], "tmpV4": f["type"], "tmpV7": str(f["chg"]), "tmpV8": str(f["orig"]),
                 "tmpV9": str(f["orig"]), "tmpV10": f["code"]} for f in fl] for k in ("1", "2", "3")}
    fls = funds.flows_from_rows(rows)
    return {"base_date": end.strftime("%Y%m%d"), "flows": fls, "weekly": {"n": 60, "top": funds.tops(pool, "w1")},
            "monthly": {"month": end.strftime("%Y%m"), "n": 60, "r1m": funds.tops(pool, "r1m"), "r1y": funds.tops(pool, "r1y")}}


def demo(cfg, day):
    rnd = random.Random(7)
    end = date.fromisoformat(day)
    bdays, d = [], end
    while len(bdays) < 1300:
        if d.weekday() < 5:
            bdays.append(d.isoformat())
        d -= timedelta(days=1)
    bdays.reverse()
    pc = cfg["products"]
    items = []
    drifts = {"^GSPC": 0.0005, "^KS200": 0.0006, "^STOXX50E": 0.0003, "^N225": 0.0004, "^HSCE": -0.0002}
    for it in pc["underlyings"]:
        path = [100.0]
        for _ in range(len(bdays) - 1):
            path.append(path[-1] * (1 + drifts.get(it["symbol"], 0.0003) + rnd.gauss(0, 0.012)))
        a = analyze(list(zip(bdays, path)), end, pc["vintage_months"])
        a.update({"name": it["name"], "short": it.get("short", it["name"]), "symbol": it["symbol"], "chart": it.get("chart", "")})
        items.append(a)
    corps = ["미래에셋증권", "삼성증권", "NH투자증권", "한국투자증권", "KB증권"]
    ul_sets = [["S&P500 지수", "KOSPI200 지수", "EUROSTOXX50 지수"], ["S&P500 지수", "NIKKEI225 지수", "EUROSTOXX50 지수"],
               ["삼성전자 보통주", "SK하이닉스 보통주"], ["테슬라", "엔비디아"], ["KOSPI200 지수", "HSCEI 지수", "S&P500 지수"]]
    els_items = []
    for i in range(46):
        st = end + timedelta(days=(i % 5) - 2)
        u = ul_sets[i % 5]
        stock = "보통주" in u[0] or u[0] in ("테슬라",)
        els_items.append({"round": str(37800 + i * 3), "name": "", "corp": corps[i % 5], "no": "2026120" + str(800000 + i),
                      "filed": day.replace("-", ""), "underlyings": u,
                      "coupon": round(rnd.uniform(11, 19) if stock else rnd.uniform(6, 9), 2),
                      "barriers": [85, 85, 80, 80, 75] if stock else [90, 90, 85, 85, 80], "maturity_barrier": 65 if stock else 75,
                      "knock_in": (40 if stock else 45) if i % 4 else None, "grade": 1 if stock else 2, "maturity_m": 36, "period_m": 6 if i % 3 else 4,
                      "sub_start": st.isoformat(), "sub_end": (st + timedelta(days=3)).isoformat()})
    dart = {"enabled": True, "begin": (end - timedelta(days=7)).isoformat(), "end": day, "rows": [], "items": els_items}
    return {"generated_at": datetime.fromisoformat(day + "T22:40:00+00:00").isoformat(),
            "els": {"ref": day, "items": items},
            "dart": dart,
            "els_trend": {"enabled": True, "items": demo_els(rnd, end)}, "fund": {"enabled": True, "items": demo_fund(rnd, end)},
            "fund_rank": demo_rank(rnd, end)}


def build(cfg, docs, store, now=None, demo_day=None):
    """store: 마지막 성공 데이터 저장 위치(data/products/latest.json). 실패한 항목은 이전 값을 유지."""
    if demo_day:
        data = demo(cfg, demo_day)
    else:
        data = collect(cfg, now or datetime.now(timezone.utc))
        prev = {}
        if store.exists():
            try:
                prev = json.loads(store.read_text(encoding="utf-8"))
            except ValueError:
                prev = {}
        if not data.get("els") and prev.get("els"):
            data["els"] = prev["els"]
            data["els"]["stale"] = True
        for key in ("dart", "els_trend", "fund"):
            if (data.get(key) or {}).get("error") and (prev.get(key) or {}).get("items"):
                data[key] = dict(prev[key], stale=True)
        try:  # PC가 올린 원자료로 계산 (GitHub에서는 금융투자협회 전자공시 접속이 막혀 있음)
            fr = funds.from_pc(store.parent.parent / "funds")
        except Exception as exc:  # noqa: BLE001
            warn("펀드 상품별", exc)
            fr = {}
        pf = prev.get("fund_rank") or {}
        for k in ("flows", "weekly", "monthly", "base_date"):
            if not fr.get(k) and pf.get(k):
                fr[k] = pf[k]
                fr["stale"] = True
        data["fund_rank"] = fr
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (docs / "els.html").write_text(page_els(data, cfg), encoding="utf-8")
    (docs / "funds.html").write_text(page_funds(data, cfg), encoding="utf-8")
    (docs / "etf.html").write_text(page_etf(data, cfg), encoding="utf-8")
    (docs / "products.html").write_text(REDIRECT, encoding="utf-8")  # 예전 주소로 들어오면 ELS 페이지로
    print("docs/els.html, docs/funds.html 생성 완료")
