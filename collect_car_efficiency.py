"""한국에너지공단 자동차 표시연비 API의 전체 목록을 CSV로 저장한다."""
import argparse
import csv
import getpass
import json
import os
from pathlib import Path
import sys
from urllib.parse import unquote, urlencode
from xml.etree import ElementTree

from collect_accident_hotspots import ApiError, download

API = "https://apis.data.go.kr/B553530/CAREFF/CAREFF_LIST"
OUTPUT = (Path(__file__).resolve().parent / "교통 데이터" / "06_차량 연비와 전비"
          / "전국_자동차_공인표시연비_API.csv")


def parse_page(raw):
    # API 오류는 JSON 요청에도 XML로 반환될 수 있다.
    if raw.lstrip().startswith(b"<") or raw.startswith(b"\xef\xbb\xbf<"):
        root = ElementTree.fromstring(raw)
        code = root.findtext(".//resultCode") or root.findtext(".//returnReasonCode")
        check_result(code)
        if str(code) in {"03", "3"}:
            return [], 0
        rows = [{cell.tag: cell.text for cell in item} for item in root.findall(".//items/item")]
        return rows, int(root.findtext(".//totalCount") or 0)

    payload = json.loads(raw)
    response = payload.get("response", payload)
    header = response.get("header", response)
    code = header.get("resultCode")
    check_result(code)
    if str(code) in {"03", "3"}:
        return [], 0
    body = response["body"]
    items = body.get("items") or []
    if isinstance(items, dict):
        items = items.get("item") or []
    if isinstance(items, dict):
        items = [items]
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ApiError("API의 목록 형식이 예상과 다릅니다.")
    return items, int(body["totalCount"])


def check_result(code):
    if str(code) not in {"00", "0", "03", "3"}:
        raise ApiError(f"API 오류 코드 {code or '미확인'}")


def collect(key, page_size):
    rows = []
    page = 1
    expected = None
    previous = None
    while expected is None or len(rows) < expected:
        query = urlencode({
            "serviceKey": key, "pageNo": page, "numOfRows": page_size, "apiType": "json",
        })
        items, total = parse_page(download(f"{API}?{query}"))
        if expected is None:
            expected = total
        if not items or total != expected or items == previous:
            raise ApiError(f"{page}페이지에서 전체 건수 또는 페이지 내용이 일치하지 않습니다.")
        rows.extend(items)
        previous = items
        page += 1
    if len(rows) != expected:
        raise ApiError(f"API 전체 건수 {expected}와 수집 건수 {len(rows)}가 다릅니다.")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--page-size", type=int, default=100)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args()
    if args.page_size < 1:
        parser.error("--page-size는 1 이상이어야 합니다.")
    key = unquote((os.getenv("CAR_EFFICIENCY_API_KEY") or getpass.getpass(
        "공공데이터포털 일반 인증키: "
    )).strip())
    if not key:
        parser.error("인증키를 입력하세요.")
    rows = collect(key, args.page_size)
    fields = list(dict.fromkeys(field for row in rows for field in row))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({
                field: json.dumps(value, ensure_ascii=False)
                if isinstance(value, (dict, list)) else value
                for field, value in row.items()
            })
    temporary.replace(args.output)
    print(f"{len(rows)}행 저장 → {args.output}")


if __name__ == "__main__":
    try:
        main()
    except (ApiError, OSError, ValueError, KeyError, ElementTree.ParseError) as error:
        sys.exit(str(error))

