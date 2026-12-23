"""펀드 상품별 수익률 상위 / 자금 유입·유출 상위 (펀드 페이지).

출처: 금융투자협회 전자공시서비스(dis.kofia.or.kr) 화면이 쓰는 조회 주소(proframeWeb/XMLSERVICES).
공식 오픈 API가 아니라서 화면이 바뀌면 깨질 수 있습니다. 실패하면 마지막으로 받은 값을 그대로 씁니다.

- 주간 수익률: 기준가격등락률(DISFundStdPrcRateSO) 의 '전주대비' 등락률. 공모, 매일.
- 1개월·1년 수익률: 펀드수익률 비교공시(DISFundMngResResSO.fundROPCmp). 월초영업일 기준, 운용규모 100억 이상.
  세부 분류(운용실적 3차분류)별로 받아야 해서 한 달에 한 번만 새로 받고 data/funds/monthly.json 에 보관.
- 순매수·순매도: 주요증감펀드(DISMainFlucFundSO). 공모, 전일·전주말·전월말 대비 설정원본 증감.
"""
import json
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

import sources

KST = timezone(timedelta(hours=9))
URL = "https://dis.kofia.or.kr/proframeWeb/XMLSERVICES/"

# 운용실적 3차분류 (MMF 301·302 제외)
LEAF_CODES = (
    [111, 112, 113, 114, 121, 122, 123, 124, 125, 131, 132, 133, 140, 151, 152, 153, 154, 155,
     161, 162, 163, 164, 165, 166, 170, 181, 185, 182, 183, 184, 190]
    + [211, 212, 213, 214, 221, 222, 223, 224, 225, 231, 232, 233, 240, 251, 252, 253, 254, 255,
       261, 262, 263, 264, 265, 266, 270, 281, 285, 282, 283, 284, 290]
)
GROUPS = ("전체", "주식", "채권", "혼합", "대체·기타")
LEV = re.compile(r"레버리지|인버스|2X|2배|3배|곱버스", re.I)
TOP = 10
BUDGET_SEC = 360  # 펀드 수집 전체에 쓰는 최대 시간(6분). 넘으면 남은 항목은 이전 값 사용
_deadline = [None]


class Unreachable(Exception):
    """사이트가 응답하지 않음(해외 접속 차단 등) → 나머지 요청도 하지 않음."""


def warn(label, exc):
    print("[펀드-경고] " + label + ": " + str(exc)[:200], file=sys.stderr)


def call(svc, fn, dto, fields, timeout=25):
    body = ('<?xml version="1.0" encoding="utf-8"?>\n<message><proframeHeader><pfmAppName>FS-DIS2</pfmAppName>'
            "<pfmSvcName>" + svc + "</pfmSvcName><pfmFnName>" + fn + "</pfmFnName></proframeHeader>"
            "<systemHeader></systemHeader><" + dto + ">"
            + "".join("<" + k + ">" + str(v) + "</" + k + ">" for k, v in fields.items())
            + "</" + dto + "></message>")
    headers = dict(sources.UA)
    headers.update({"Content-Type": "text/xml; charset=utf-8", "Referer": "https://dis.kofia.or.kr/"})
    if _deadline[0] is not None:
        left = _deadline[0] - time.monotonic()
        if left < 5:
            raise Unreachable("펀드 수집 시간 한도(" + str(BUDGET_SEC) + "초) 초과")
        timeout = min(timeout, left)
    req = urllib.request.Request(URL, data=body.encode("utf-8"), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise Unreachable(str(exc)) from exc
    root = ET.fromstring(raw)
    err = root.findtext(".//pfmResponseBasc")
    if err and "error" in err.lower():
        raise ValueError(err.strip()[:150])
    return root


def rows(root, tag):
    return [{c.tag: (c.text or "").strip() for c in el} for el in root.iter(tag)]


def num(v):
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return None


TYPE_BRACKET = re.compile(r"^(.*?[\[(][^\])]*?(?:주식|채권|혼합|파생|재간접|부동산|특별자산|자산|MMF|인프라|원유)[^\])]*[\])])")


def base_name(name):
    """클래스(종류) 표기를 떼어 같은 펀드끼리 묶음. 펀드 유형 괄호([주식], (채권혼합), [WTI원유-파생형] 등)
    뒤에 붙는 ClassA·_Ce·(A)·종류C-P·운용 같은 것은 모두 클래스 표기로 봄."""
    n = re.sub(r"^[┖▷\s]+", "", name).strip()
    m = TYPE_BRACKET.match(n)
    if m:
        return m.group(1).strip()
    n = re.split(r"종류|Class|클래스|\(운용\)|_운용|_(?=[A-Za-z])", n)[0]
    return n.strip()


def group_of_type(t):
    if "단기금융" in t:
        return None
    if t.startswith("혼합") and ("주식" in t or "채권" in t):
        return "혼합"
    if "주식" in t:
        return "주식"
    if "채권" in t:
        return "채권"
    return "대체·기타"


def group_of_code(code):
    head = code % 100 // 10  # 111 → 1(주식), 121 → 2(채권), 131 → 3(혼합)
    return {1: "주식", 2: "채권", 3: "혼합"}.get(head, "대체·기타")


VAL_KEYS = ("w1", "r1m", "r1y")


def dedupe(items, size_key):
    """같은 펀드를 하나로: 클래스 표기를 뗀 이름이 같거나, 같은 운용사에서 이름 앞부분과 수익률이 같으면(UH·H, 자펀드 변형).
    모(母)펀드는 직접 가입하는 상품이 아니라서 뺌. 비정상 수익률(주간 ±50%·1개월 ±200%·1년 ±500% 초과)은 공시 오류로 보고 그 값만 지움."""
    best = {}
    for it in items:
        if "모투자신탁" in it["name"]:
            continue
        it = dict(it)
        for k in VAL_KEYS:  # 청산·분배·공시 오류로 보이는 값은 지움 (주간 ±50%, 1개월 ±200%, 1년 ±500%)
            if it.get(k) is not None and abs(it[k]) > {"w1": 50, "r1m": 200}.get(k, 500):
                it[k] = None
        name = base_name(it["name"])
        val = next((it.get(k) for k in VAL_KEYS if it.get(k) is not None), None)
        keys = [name]
        if val is not None:
            keys.append(it.get("comp", "") + "|" + re.sub(r"[\s\[\(].*$", "", name)[:10] + "|" + format(val, ".2f"))
        hit = next((best[k] for k in keys if k in best), None)
        if hit is None or (it.get(size_key) or 0) > (hit.get(size_key) or 0):
            rec = dict(it, name=name)
            for k in keys:
                best[k] = rec
            if hit is not None:  # 이전 대표를 가리키던 키도 새 대표로
                for k, v in list(best.items()):
                    if v is hit:
                        best[k] = rec
    seen, out = set(), []
    for v in best.values():
        if id(v) not in seen:
            seen.add(id(v))
            out.append(v)
    return out


def tops(items, key):
    """{그룹: {"fund": ETF 제외 상위, "all": ETF 포함 상위, "fund_low"/"all_low": 하위}}."""
    out = {}
    ok = [i for i in items if i.get(key) is not None]
    for g in GROUPS:
        pool = [i for i in ok if g == "전체" or i["group"] == g]
        pool.sort(key=lambda i: -i[key])
        low = pool[::-1]
        pick = {"all": lambda i: True, "fund": lambda i: not i["etf"],
                "etf": lambda i: i["etf"] and not LEV.search(i["name"]), "etf_lev": lambda i: i["etf"]}
        out[g] = {}
        for k, f in pick.items():
            out[g][k] = [i for i in pool if f(i)][:TOP]
            out[g][k + "_low"] = [i for i in low if f(i)][:TOP]
    return out


# ---------------------------------------------------------------- 수집

def latest_date(today):
    """자료가 있는 가장 최근 기준일(주요증감펀드로 확인)."""
    for back in range(0, 10):
        d = today - timedelta(days=back)
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y%m%d")
        try:
            r = call("DISMainFlucFundSO", "select", "DISCondFuncDTO",
                     {"tmpV30": ds, "tmpV3": "", "tmpV5": "", "tmpV4": "", "tmpV7": "1", "tmpV9": "1", "tmpV40": "100000000"})
        except Unreachable:
            raise  # 접속 자체가 안 되면 다른 날짜도 시도하지 않음
        except Exception as exc:  # noqa: BLE001
            warn("기준일 확인 " + ds, exc)
            continue
        if rows(r, "selectMeta"):
            return ds, r
    raise ValueError("최근 10일 안에 자료가 있는 기준일을 찾지 못했습니다")


def flows_from_rows(by_gb):
    """{"1"|"2"|"3": [주요증감펀드 행]} → 순매수·순매도 상위."""
    out = {}
    for gb, raw in by_gb.items():
        items = []
        for x in raw:
            name = x.get("tmpV3", "")
            if not name or name.startswith(("┖", "▷")):
                continue  # 클래스 행은 운용펀드 합계와 겹침
            if "단기금융" in x.get("tmpV4", ""):
                continue  # MMF는 법인 단기자금이라 제외
            items.append({"name": name, "comp": x.get("tmpV2", ""), "type": x.get("tmpV4", ""),
                          "chg": num(x.get("tmpV7")), "orig": num(x.get("tmpV8")), "nav": num(x.get("tmpV9")),
                          "code": x.get("tmpV10", ""), "etf": "상장지수" in name})
        uniq = {}
        for i in items:
            if i["chg"] is None or "모투자신탁" in i["name"]:
                continue  # 모(母)펀드는 자펀드와 같은 돈이 겹쳐 보임
            k = base_name(i["name"])  # 클래스(종류C·C-F)와 운용펀드 합계 행을 하나로: 증감이 가장 큰 행(=합계)을 남김
            if k not in uniq or abs(i["chg"]) > abs(uniq[k]["chg"]):
                uniq[k] = dict(i, name=k)
        items = list(uniq.values())
        ins = sorted([i for i in items if i["chg"] > 0], key=lambda i: -i["chg"])
        outs = sorted([i for i in items if i["chg"] < 0], key=lambda i: i["chg"])
        etf_nolev = lambda i: i["etf"] and not LEV.search(i["name"])  # noqa: E731
        out[str(gb)] = {"in": ins[:TOP], "out": outs[:TOP],
                        "in_f": [i for i in ins if not i["etf"]][:TOP], "out_f": [i for i in outs if not i["etf"]][:TOP],
                        "in_e": [i for i in ins if etf_nolev(i)][:TOP], "out_e": [i for i in outs if etf_nolev(i)][:TOP],
                        "in_el": [i for i in ins if i["etf"]][:TOP], "out_el": [i for i in outs if i["etf"]][:TOP],
                        "n": len(items)}
    return out


def flows(ds, first):
    by = {"1": rows(first, "selectMeta")}
    for gb in ("2", "3"):  # 전주말, 전월말
        by[gb] = rows(call("DISMainFlucFundSO", "select", "DISCondFuncDTO",
                           {"tmpV30": ds, "tmpV3": "", "tmpV5": "", "tmpV4": "", "tmpV7": "1", "tmpV9": gb,
                            "tmpV40": "100000000"}), "selectMeta")
    return flows_from_rows(by)


def weekly(ds):
    r = call("DISFundStdPrcRateSO", "select", "DISCondFuncDTO",
             {"tmpV30": ds, "tmpV3": "", "tmpV4": "", "tmpV5": "", "tmpV7": "1", "tmpV11": "", "tmpV12": "",
              "tmpV50": "", "tmpV51": ""}, timeout=120)
    return weekly_from_rows(rows(r, "selectMeta"))


def weekly_from_rows(raw):
    items = []
    for x in raw:
        size = num(x.get("tmpV5"))  # 설정원본(백만원)
        g = group_of_type(x.get("tmpV3", ""))
        if g is None or size is None or size < 10000:  # 100억 미만 제외
            continue
        name = x.get("tmpV2", "")
        items.append({"name": name, "comp": x.get("tmpV1", ""), "type": x.get("tmpV3", ""), "group": g,
                      "size": round(size / 100), "w1": num(x.get("tmpV10")), "mtd": num(x.get("tmpV12")),
                      "code": x.get("tmpV13", ""), "etf": "상장지수" in name})
    items = dedupe(items, "size")
    return {"n": len(items), "top": tops(items, "w1")}


def monthly_from_rows(month, raw):
    """비교공시 행(각 행에 분류코드 _code 포함) → 1개월·1년 상위."""
    items = []
    for x in raw:
        name = x.get("fundNm", "")
        code = int(x.get("_code") or 0)
        if not name or not code:
            continue
        items.append({"name": name, "comp": x.get("koreanShotNm", ""), "group": group_of_code(code),
                      "region": "국내" if code < 200 else "해외", "size": num(x.get("netAsstotAmt")),
                      "r1m": num(x.get("ropGb1")), "r1y": num(x.get("ropGb5")), "ytd": num(x.get("ropGb10")),
                      "risk": re.sub(r"\(.*\)", "", x.get("riskRate", "")), "code": x.get("standardCd", ""),
                      "etf": "상장지수" in name})
    items = dedupe(items, "size")
    return {"month": month, "n": len(items), "r1m": tops(items, "r1m"), "r1y": tops(items, "r1y")}


def monthly(month):
    items = []
    for code in LEAF_CODES:
        try:
            r = call("DISFundMngResResSO", "fundROPCmp", "DISFundMngResResDTO",
                     {"standardDt": month, "manageResBrnCd": code, "fundGb": "", "mngScl": "Y", "standardCurr": ""},
                     timeout=40)
        except Unreachable:
            raise
        except Exception as exc:  # noqa: BLE001
            warn("수익률 비교공시 " + str(code), exc)
            continue
        for x in rows(r, "DISFundMngResResDTO"):
            name = x.get("fundNm", "")
            if not name:
                continue
            items.append({"name": name, "comp": x.get("koreanShotNm", ""), "group": group_of_code(code),
                          "region": "국내" if code < 200 else "해외", "size": num(x.get("netAsstotAmt")),
                          "r1m": num(x.get("ropGb1")), "r1y": num(x.get("ropGb5")), "ytd": num(x.get("ropGb10")),
                          "risk": re.sub(r"\(.*\)", "", x.get("riskRate", "")), "code": x.get("standardCd", ""),
                          "etf": "상장지수" in name})
        time.sleep(0.3)
    items = dedupe(items, "size")
    return {"month": month, "n": len(items), "r1m": tops(items, "r1m"), "r1y": tops(items, "r1y")}


def from_pc(pc_dir):
    """PC(국내)에서 올린 원자료(data/funds/pc_daily.json, pc_monthly.json)로 순위 계산.
    금융투자협회 전자공시가 해외(GitHub) 접속을 막아서 PC가 대신 받아 올림."""
    out = {}
    daily, mon = pc_dir / "pc_daily.json", pc_dir / "pc_monthly.json"
    if daily.exists():
        try:
            d = json.loads(daily.read_text(encoding="utf-8-sig"))
            out["base_date"] = d.get("base_date", "")
            out["uploaded_at"] = d.get("uploaded_at", "")
            if d.get("flows"):
                out["flows"] = flows_from_rows(d["flows"])
            if d.get("weekly"):
                out["weekly"] = weekly_from_rows(d["weekly"])
        except (ValueError, KeyError, TypeError) as exc:
            warn("PC 일간 자료 읽기", exc)
    if mon.exists():
        try:
            m = json.loads(mon.read_text(encoding="utf-8-sig"))
            if m.get("rows"):
                out["monthly"] = monthly_from_rows(m.get("month", ""), m["rows"])
        except (ValueError, KeyError, TypeError) as exc:
            warn("PC 월간 자료 읽기", exc)
    print("[펀드] PC 자료: 기준일 " + str(out.get("base_date")) + " · 올린 시각 " + str(out.get("uploaded_at"))
          + " · 주간 후보 " + str((out.get("weekly") or {}).get("n")) + " · 월간(" + str((out.get("monthly") or {}).get("month"))
          + ") 후보 " + str((out.get("monthly") or {}).get("n")), file=sys.stderr)
    return out


def collect(store_dir, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(KST)
    out = {"generated_at": now.isoformat(timespec="seconds")}
    _deadline[0] = time.monotonic() + BUDGET_SEC
    try:
        ds, first = latest_date(now.date())
        out["base_date"] = ds
        out["flows"] = flows(ds, first)
    except Unreachable as exc:
        warn("금융투자협회 전자공시 접속 안 됨 — 펀드 순위는 이전 값 사용", exc)
        out["unreachable"] = True
        return out
    except Exception as exc:  # noqa: BLE001
        warn("자금 유출입", exc)
        out["error_flows"] = True
        ds = None
    if ds:
        try:
            out["weekly"] = weekly(ds)
        except Exception as exc:  # noqa: BLE001 (시간 한도 초과 포함)
            warn("주간 수익률", exc)
    # 월간(1개월·1년): 이번 달 자료를 아직 안 받았을 때만
    mfile = store_dir / "monthly.json"
    prev = {}
    if mfile.exists():
        try:
            prev = json.loads(mfile.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
    month = now.strftime("%Y%m")
    if prev.get("month") == month and prev.get("n"):
        out["monthly"] = prev
    elif out.get("unreachable"):
        pass
    else:
        try:
            m = monthly(month)
            if not m["n"]:  # 월초 자료가 아직 없으면 지난달
                last = (now.replace(day=1) - timedelta(days=1)).strftime("%Y%m")
                m = prev if prev.get("month") == last and prev.get("n") else monthly(last)
            if m.get("n"):
                mfile.parent.mkdir(parents=True, exist_ok=True)
                mfile.write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
                out["monthly"] = m
        except Exception as exc:  # noqa: BLE001 (시간 한도 초과 포함)
            warn("월간 수익률", exc)
        if "monthly" not in out and prev.get("n"):
            out["monthly"] = dict(prev, stale=True)
    print("[펀드] 기준일 " + str(out.get("base_date")) + " · 주간 후보 " + str((out.get("weekly") or {}).get("n"))
          + " · 월간(" + str((out.get("monthly") or {}).get("month")) + ") 후보 " + str((out.get("monthly") or {}).get("n")),
          file=sys.stderr)
    return out
