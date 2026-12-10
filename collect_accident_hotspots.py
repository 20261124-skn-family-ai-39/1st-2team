"""공공데이터포털 지자체별 사고다발지역 REST API를 전국 단위로 수집한다."""
import argparse
import csv
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode
from urllib.request import urlopen
from xml.etree import ElementTree

API = "https://apis.data.go.kr/B552061/frequentzoneLg/getRestFrequentzoneLg"
DOCUMENTATION = "https://opendata.koroad.or.kr/api/selectLgDataSet.do"
HISTORICAL_CODES = (
    "https://raw.githubusercontent.com/lowalab/KoreanRegionCodeGenerator/master/"
    + quote("법정동코드 전체자료.txt")
)
RECENT_CODES = (
    "https://raw.githubusercontent.com/iubns/korea-administrative-district/main/"
    "korea-legal-dong-codes-20260630.csv"
)
DEFAULT_OUTPUT = (
    Path(__file__).resolve().parent / "교통 데이터" / "01_지역 교통안전"
    / "전국_지자체별_교통사고다발지역_API.csv"
)
REQUEST_FIELDS = ["search_year", "request_sido", "request_gugun"]
ITEM_FIELDS = (
    "afos_fid afos_id bjd_cd spot_cd sido_sgg_nm spot_nm occrrnc_cnt caslt_cnt "
    "dth_dnv_cnt se_dnv_cnt sl_dnv_cnt wnd_dnv_cnt lo_crd la_crd geom_json"
).split()


class ApiError(Exception):
    pass


def download(url):
    for attempt in range(3):
        try:
            with urlopen(url, timeout=25) as response:
                return response.read()
        except HTTPError as error:
            if error.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise ApiError(f"HTTP {error.code}") from None
        except (URLError, TimeoutError, OSError):
            if attempt == 2:
                raise ApiError("네트워크 연결 실패") from None
        time.sleep(2 ** attempt)


def decode(raw):
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp949")


def district_codes(paths):
    sources = [path.read_bytes() for path in paths] if paths else [
        download(HISTORICAL_CODES), download(RECENT_CODES)
    ]
    codes = set()
    for raw in sources:
        for line in decode(raw).splitlines():
            match = re.match(r'^\s*"?(\d{5})00000"?[,\t]', line)
            if match and match[1][2:] != "000":
                codes.add(match[1])
    if not codes:
        raise ApiError("코드표에서 10자리 시군구 법정동 코드를 찾지 못했습니다.")
    return sorted(codes)


def published_years():
    html = decode(download(DOCUMENTATION))
    plain = re.sub(r"<[^>]*>", " ", html)
    found = re.search(r"데이터\s*제공기간\s*(\d{4})\s*[~～–-]\s*(\d{4})", plain)
    if not found:
        raise ApiError("공식 제공 기간을 읽지 못했습니다. --start-year와 --end-year를 지정하세요.")
    return tuple(map(int, found.groups()))


def fetch_page(key, year, code, page):
    query = urlencode({
        "serviceKey": key, "searchYearCd": year, "siDo": code[:2],
        "guGun": code[2:], "type": "json", "numOfRows": 10, "pageNo": page,
    })
    raw = download(f"{API}?{query}")
    try:
        response = json.loads(raw)
    except ValueError:
        try:
            xml = ElementTree.fromstring(raw)
        except ElementTree.ParseError:
            raise ApiError("응답 형식 오류") from None
        error_code = xml.findtext(".//returnReasonCode") or xml.findtext(".//resultCode")
        if error_code in {"03", "3"}:
            return [], 0
        if error_code not in {"00", "0"}:
            raise ApiError(f"API 오류 코드 {error_code or '미확인'}")
        items = [
            {field.tag: field.text for field in item}
            for item in xml.findall(".//items/item")
        ]
        return items, int(xml.findtext(".//totalCount") or len(items))

    response = response.get("response", response)
    header = response.get("header", response)
    result_code = str(header.get("resultCode", ""))
    if result_code in {"03", "3"}:
        return [], 0
    if result_code not in {"00", "0"}:
        raise ApiError(f"API 오류 코드 {result_code or '미확인'}")
    body = response.get("body", response)
    items = body.get("items") or []
    if isinstance(items, dict):
        items = items.get("item") or []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or any(not isinstance(row, dict) for row in items):
        raise ApiError("지점 목록 형식 오류")
    return items, int(body.get("totalCount", len(items)))


def fetch_district(key, year, code):
    page = 1
    records = []
    while True:
        items, total = fetch_page(key, year, code, page)
        records.extend(items)
        if len(records) >= total:
            return records
        if not items:
            raise ApiError("응답 건수가 totalCount와 일치하지 않습니다.")
        page += 1


def write_csv(path, rows, fields):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                field: json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list)) else value
                for field, value in row.items()
            })
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-year", type=int)
    parser.add_argument("--end-year", type=int)
    parser.add_argument("--code-file", action="append", type=Path, default=[],
                        help="법정동코드가 첫 열에 있는 CSV/TXT. 여러 번 지정 가능")
    parser.add_argument("--district", action="append", help="테스트용 5자리 시군구 코드")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.district and any(not re.fullmatch(r"\d{5}", code) for code in args.district):
        parser.error("--district에는 5자리 시군구 코드를 넣으세요.")
    if args.start_year is None or args.end_year is None:
        first, last = published_years()
    else:
        first, last = args.start_year, args.end_year
    first = args.start_year if args.start_year is not None else first
    last = args.end_year if args.end_year is not None else last
    if first > last:
        parser.error("시작 연도는 종료 연도 이하여야 합니다.")
    codes = sorted(set(args.district)) if args.district else district_codes(args.code_file)
    key = unquote((os.getenv("ROAD_ACCIDENT_API_KEY") or getpass.getpass(
        "공공데이터포털 일반 인증키: "
    )).strip())
    if not key:
        parser.error("인증키를 입력하세요.")

    output = args.output
    output.parent.mkdir(parents=True, exist_ok=True)
    # 중단되면 이미 성공한 조합부터 재호출하지 않도록 응답을 기록한다.
    run_id = hashlib.sha256(",".join(codes).encode()).hexdigest()[:12]
    journal = output.with_name(f"{output.stem}_{first}-{last}_{run_id}.jsonl")
    completed = {}
    if journal.exists():
        lines = journal.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            try:
                saved = json.loads(line)
            except json.JSONDecodeError:
                if index != len(lines) - 1:
                    raise
                journal.write_text("".join(line + "\n" for line in lines[:index]),
                                   encoding="utf-8")
                break
            completed[saved["year"], saved["code"]] = saved["items"]
    failures = []
    with journal.open("a", encoding="utf-8") as stream:
        for year in range(first, last + 1):
            for code in codes:
                if (year, code) in completed:
                    continue
                try:
                    items = fetch_district(key, year, code)
                except (ApiError, ValueError) as error:
                    failures.append(dict(zip(REQUEST_FIELDS, (year, code[:2], code[2:])))
                                         | {"error": str(error)})
                    if str(error) in {
                        "HTTP 401", "HTTP 403", "HTTP 429", "API 오류 코드 20",
                        "API 오류 코드 22", "API 오류 코드 30", "API 오류 코드 31",
                        "API 오류 코드 32",
                    }:
                        raise ApiError(f"{error}. 인증키·승인 상태·호출 한도를 확인하세요.")
                else:
                    stream.write(json.dumps({"year": year, "code": code, "items": items},
                                            ensure_ascii=False) + "\n")
                    stream.flush()
                    completed[year, code] = items
                time.sleep(0.12)
            print(f"{year}년 조회 완료", flush=True)

    if failures:
        failure_path = output.with_name(f"{output.stem}_실패.csv")
        write_csv(failure_path, failures, REQUEST_FIELDS + ["error"])
        raise ApiError(f"{len(failures)}개 요청 실패. {failure_path} 확인 후 재실행하세요.")
    rows = [
        item | dict(zip(REQUEST_FIELDS, (year, code[:2], code[2:])))
        for (year, code), items in sorted(completed.items()) for item in items
    ]
    if not rows:
        raise ApiError("조회 범위에서 사고다발지점 응답이 한 건도 없었습니다.")
    extra_fields = sorted({field for row in rows for field in row}
                          - set(REQUEST_FIELDS + ITEM_FIELDS))
    write_csv(output, rows, REQUEST_FIELDS + ITEM_FIELDS + extra_fields)
    print(f"{first}~{last}년 / 지역 코드 {len(codes)}개 / 지점 {len(rows)}행 → {output}")


if __name__ == "__main__":
    try:
        main()
    except (ApiError, OSError, UnicodeError) as error:
        sys.exit(str(error))

