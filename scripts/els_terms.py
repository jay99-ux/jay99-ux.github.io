"""DART 일괄신고추가서류(ELS) 원문에서 회차별 조건을 뽑아냅니다.

공시 원문 형식은 증권사마다 조금씩 달라서, 자주 쓰이는 문구를 기준으로 '찾을 수 있는 만큼' 찾습니다.
못 찾은 항목은 비워 두고, 화면에서는 원문 링크로 확인하도록 합니다.
"""
import io
import re
import zipfile
from html import unescape

CELL_END = re.compile(r"</(TD|TH|TE|TU)\s*>", re.I)
ROW_END = re.compile(r"</(TR|P|TITLE|SECTION-\d|LIBRARY)\s*>|<BR\s*/?>", re.I)
TAG = re.compile(r"<[^>]+>")


def xml_to_text(raw):
    s = CELL_END.sub(" | ", raw)
    s = ROW_END.sub("\n", s)
    s = TAG.sub(" ", s)
    s = unescape(s).replace("\xa0", " ").replace("［", "[").replace("］", "]")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    return "\n".join(line.strip() for line in s.split("\n") if line.strip())


def zip_to_text(blob):
    """DART document.xml 응답(zip) → 본문 텍스트. 파일이 여러 개면 가장 큰 것(본문)을 씀."""
    zf = zipfile.ZipFile(io.BytesIO(blob))
    names = sorted(zf.namelist(), key=lambda n: zf.getinfo(n).file_size, reverse=True)
    if not names:
        raise ValueError("빈 문서")
    data = zf.read(names[0])
    for enc in ("utf-8", "cp949"):
        try:
            return xml_to_text(data.decode(enc))
        except UnicodeDecodeError:
            continue
    return xml_to_text(data.decode("utf-8", errors="replace"))


NAME = re.compile(r"종목명\s*\|[\s|]*([^|\n]*?제\s?(\d{1,6})\s?회[^|\n]*)")
ROUND = re.compile(r"제\s?(\d{1,6})\s?회")
DATE = r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일"


def _date(m):
    return m.group(1) + "-" + m.group(2).zfill(2) + "-" + m.group(3).zfill(2) if m else ""


def segments(text, rounds):
    """회차별 텍스트 묶음: 회차 이름이 나온 곳부터 다른 회차 이름이 나올 때까지를 그 회차 몫으로 모음."""
    marks = [(m.start(), m.group(1)) for m in ROUND.finditer(text) if m.group(1) in rounds]
    seg = {r: [] for r in rounds}
    for i, (pos, r) in enumerate(marks):
        end = next((p for p, r2 in marks[i + 1:] if r2 != r), len(text))
        if end > pos:
            seg[r].append(text[pos:end])
    return {r: "\n".join(v) for r, v in seg.items()}


def _num(s):
    return float(s) if "." in s else int(s)


BAD_UL = ("발행가액", "모집총액", "회 차", "회차", "내 용", "내용", "항 목", "기초자산의", "에 관한", "단위")


def split_ul(v):
    v = re.sub(r"(지수|보통주|\))(?=[A-Za-z가-힣0-9])", r"\1 / ", v)  # 'KOSPI200 지수S&P500 지수' → 나눔
    return [u.strip() for u in re.split(r"\s*/\s*|\s*,\s*", v) if u.strip()][:4]


def _d(m, i=1):
    return m.group(i) + "-" + m.group(i + 1).zfill(2) + "-" + m.group(i + 2).zfill(2)


def _months(a, b):
    """ISO 날짜 두 개 사이 개월 수(반올림)."""
    y1, m1, d1 = map(int, a.split("-"))
    y2, m2, d2 = map(int, b.split("-"))
    return round((y2 - y1) * 12 + (m2 - m1) + (d2 - d1) / 30)


def parse_terms(seg):
    t = {}
    flat = seg.replace("\n", " ")  # 표 칸 안의 줄바꿈 때문에 '1차'와 조건이 다른 줄로 갈라지는 경우 대비
    for m in re.finditer(r"기초자산\s*\|[\s|]*([^|\n]+)", seg):
        v = m.group(1).strip()
        if len(v) >= 2 and not any(b in v for b in BAD_UL):
            t["underlyings"] = split_ul(v)
            break
    t["sub_start"] = _date(re.search(r"청약시작일[\s|]*" + DATE, seg))
    t["sub_end"] = _date(re.search(r"청약종료일[\s|]*" + DATE, seg))
    if not t["sub_end"]:
        m = re.search(r"청약\s*(?:기간|일)[^\n\d]{0,30}" + DATE + r"[^\n\d]{0,20}~\s*(?:" + DATE + ")?", flat)
        if m:
            t["sub_start"] = _d(m, 1)
            t["sub_end"] = _d(m, 4) if m.group(4) else t["sub_start"]
    m = re.search(r"\(\s*(\d)\s*등급\s*\)|상품위험등급\s*:?\s*(\d)\s*등급|(\d)\s*등급\s*\(", seg)
    if m:
        t["grade"] = int(next(g for g in m.groups() if g))
    m = re.search(r"연\s*\[?\s*(\d{1,2}\.\d{1,3})\s*\]?\s*%", seg)
    if m:
        t["coupon"] = float(m.group(1))
    # 조기상환 기준: "N차 ... 최초기준가격의 85% 이상" / "[최초기준가격×85%]" (다음 'N차' 전까지만 봄)
    bars = {}
    pat = (r"(\d{1,2})\s*차(?:(?!\d{1,2}\s*차).){0,200}?최초기준가격\s*(?:의|×|x|X|\*)?\s*\[?\s*"
           r"(\d{2,3}(?:\.\d+)?)\s*%")
    for m in re.finditer(pat, flat):
        n = int(m.group(1))
        if 1 <= n <= 12 and n not in bars:
            bars[n] = _num(m.group(2))
    if bars:
        t["barriers"] = [bars[k] for k in range(1, max(bars) + 1) if k in bars]
    m = re.search(r"만기평가가격이(?:(?!\d{1,2}\s*차).){0,100}?최초기준가격\s*(?:의|×|x|X|\*)?\s*\[?\s*(\d{2,3})\s*%\s*\]?\s*이상", flat)
    if m:
        t["maturity_barrier"] = int(m.group(1))
    m = re.search(r"(\d{2})\s*%\s*\]?\s*미만으로\s*하락한\s*적", flat)
    if m:
        t["knock_in"] = int(m.group(1))
    elif re.search(r"노\s*낙인|No[\s-]*Knock[\s-]*In|낙인\s*(?:조건\s*)?없|하락한계가격\s*(?:조건\s*)?없", flat, re.I):
        t["knock_in"] = None  # 원문에 노낙인이라고 적힌 경우만 노낙인으로 표시 (못 찾으면 '원문 확인')
    m = re.search(r"모집총액[\s|]*([\d,]{9,})", seg)
    if m:
        t["amount"] = int(m.group(1).replace(",", ""))
    # 만기와 평가 주기
    m = re.search(r"(\d)\s*차\s*\(\s*(\d{1,2})\s*개월\s*\)", flat)
    if m and m.group(1) == "1":
        t["period_m"] = int(m.group(2))
    evals = {}
    for m in re.finditer(r"(\d{1,2})\s*차\s*\|?\s*" + DATE, flat):
        evals.setdefault(int(m.group(1)), _d(m, 2))
    base = re.search(r"최초기준가격\s*평가일\s*[:：|]?\s*" + DATE, flat)
    mat = re.search(r"만기\s*평가일\s*[:：|]?\s*" + DATE, flat)
    base = _d(base) if base else ""
    mat = _d(mat) if mat else ""
    if not t.get("period_m"):
        if 1 in evals and 2 in evals:
            t["period_m"] = _months(evals[1], evals[2])
        elif 1 in evals and base:
            t["period_m"] = _months(base, evals[1])
    if base and mat:
        t["maturity_m"] = _months(base, mat)
    elif t.get("period_m") and t.get("barriers"):
        t["maturity_m"] = t["period_m"] * (len(t["barriers"]) + 1)
    if t.get("period_m") is not None and not (1 <= t["period_m"] <= 12):
        t.pop("period_m")
    if t.get("maturity_m") is not None and not (3 <= t["maturity_m"] <= 72):
        t.pop("maturity_m")
    return t


SUMMARY = re.compile(r"주가연계증권\s*\|\s*(?:제\s*)?(\d{1,6})\s*(?:회)?\s*\|\s*([\d,]{7,})\s*\|\s*([^|\n]+?)\s*\|")


def extract(text, max_rounds=60):
    """원문 텍스트 → [{round, name, ...조건}] (원문에 나온 순서)."""
    seen, order, summary = {}, [], {}
    for m in NAME.finditer(text):
        r = m.group(2)
        if r not in seen:
            seen[r] = " ".join(m.group(1).split())
            order.append(r)
    # 종목명 표가 없는 서식(삼성증권 등): 맨 앞 '모집 또는 매출에 관한 사항의 요약' 표에서 회차를 찾음
    for m in SUMMARY.finditer(text):
        r = m.group(1)
        summary[r] = {"amount": int(m.group(2).replace(",", "")),
                      "underlyings": split_ul(m.group(3))}
        if r not in seen:
            seen[r] = "제" + r + "회 주가연계증권"
            order.append(r)
    order = order[:max_rounds]
    segs = segments(text, set(order))
    out = []
    for r in order:
        name = seen[r]
        if "주가연계" not in name and "ELS" not in name.upper():
            continue  # ELB·DLS 등은 제외
        if "파생결합사채" in name:
            continue
        item = {"round": r, "name": name}
        item.update(parse_terms(segs.get(r, "")))
        for k, v in summary.get(r, {}).items():
            if k == "underlyings" and not any(b in "".join(v) for b in BAD_UL):
                item[k] = v  # 요약표의 기초자산이 더 정확함
            else:
                item.setdefault(k, v)
        out.append(item)
    return out
