from __future__ import annotations

import argparse
import base64
import json
import re
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable, Optional
from xml.etree import ElementTree as ET
import time

import requests
from requests.adapters import HTTPAdapter


DEFAULT_CATEGORIES = [
    {
        "category": "Computer Accessories",
        "url": "https://www.techliquidators.com/lots/search/?category=Computer%20Accessories&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "PC Gaming Accessories",
        "url": "https://www.techliquidators.com/lots/search/?category=PC%20Gaming%20Accessories&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Tablets",
        "url": "https://www.techliquidators.com/lots/search/?category=Tablets&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Monitors",
        "url": "https://www.techliquidators.com/lots/search/?category=Monitors&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Laptops",
        "url": "https://www.techliquidators.com/lots/search/?category=Laptops&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Printers & Scanners",
        "url": "https://www.techliquidators.com/lots/search/?category=Printers%20%26%20Scanners&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Tablet Accessories",
        "url": "https://www.techliquidators.com/lots/search/?category=Tablet%20Accessories&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Desktops",
        "url": "https://www.techliquidators.com/lots/search/?category=Desktops&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Projectors and Screens",
        "url": "https://www.techliquidators.com/lots/search/?category=Projectors%20and%20Screens&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    },
    {
        "category": "Graphics Cards",
        "url": "https://www.techliquidators.com/lots/search/?category=Graphics%20Cards&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    }
]
BASE_URL = "https://www.techliquidators.com"
DEFAULT_WORKERS = 8
DEFAULT_RETRIES = 3
DEFAULT_HTTP_TIMEOUT_S = 60
DEFAULT_MAX_INFLIGHT_REQUESTS = 8


_thread_local = threading.local()
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
_http_semaphore = threading.BoundedSemaphore(DEFAULT_MAX_INFLIGHT_REQUESTS)

_MANIFEST_ANCHOR_RE = re.compile(
    r"""<a\b[^>]*\bclass\s*=\s*["'][^"']*\blisting-details__download-manifest-link\b[^"']*["'][^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>""",
    re.IGNORECASE,
)
_XLSX_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_INT_RE = re.compile(r"-?\d+")
_FLOAT_RE = re.compile(r"-?\d+\.\d+")
_INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*]+')
_MULTISPACE_RE = re.compile(r"\s+")

try:
    import orjson  # type: ignore
except Exception:  # pragma: no cover
    orjson = None  # type: ignore



def _get_session() -> requests.Session:
    sess = getattr(_thread_local, "session", None)
    if sess is not None:
        return sess

    sess = requests.Session()
    adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32, max_retries=0)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    sess.headers.update({"User-Agent": _UA})
    _thread_local.session = sess
    return sess


def _http_get(url: str, timeout_s: int, retries: int) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with _http_semaphore:
                resp = _get_session().get(url, timeout=timeout_s)
            # Retry on 429/5xx
            if resp.status_code in {429, 500, 502, 503, 504} and attempt < retries:
                retry_after = resp.headers.get("retry-after")
                resp.close()
                if retry_after:
                    try:
                        backoff_s = float(retry_after)
                    except Exception:
                        backoff_s = 0.0
                else:
                    backoff_s = 0.75 * (2**attempt)
                backoff_s = min(10.0, max(0.0, backoff_s))
                time.sleep(backoff_s)
                continue
            resp.raise_for_status()
            return resp
        except Exception as e:
            last_exc = e
            if attempt >= retries:
                break
            backoff_s = min(10.0, 0.75 * (2**attempt))
            time.sleep(backoff_s)
    raise RuntimeError(f"GET failed after {retries + 1} attempts: {url} ({last_exc})") from last_exc


def fetch_url(url: str, timeout_s: int = DEFAULT_HTTP_TIMEOUT_S, retries: int = DEFAULT_RETRIES) -> str:
    resp = _http_get(url, timeout_s=timeout_s, retries=retries)
    try:
        return resp.text
    finally:
        resp.close()


def fetch_bytes(url: str, timeout_s: int = DEFAULT_HTTP_TIMEOUT_S, retries: int = DEFAULT_RETRIES) -> bytes:
    resp = _http_get(url, timeout_s=timeout_s, retries=retries)
    try:
        return resp.content
    finally:
        resp.close()


def _join_base_url(base_url: str, href_or_url: str) -> str:
    base_url = base_url.rstrip("/")
    href_or_url = href_or_url.strip()
    if href_or_url.startswith("http://") or href_or_url.startswith("https://"):
        return href_or_url
    if not href_or_url.startswith("/"):
        href_or_url = "/" + href_or_url
    return f"{base_url}{href_or_url}"


def extract_manifest_href(listing_page_html: str) -> Optional[str]:
    m = _MANIFEST_ANCHOR_RE.search(listing_page_html)
    if not m:
        return None
    return m.group(1).strip()


def _iter_name_path_pairs(value: Any) -> Iterable[tuple[str, str]]:
    if isinstance(value, dict):
        name = value.get("name")
        path = value.get("path")
        if isinstance(name, str) and isinstance(path, str):
            yield (name.strip(), path.strip())
        for v in value.values():
            yield from _iter_name_path_pairs(v)
        return
    if isinstance(value, list):
        for item in value:
            yield from _iter_name_path_pairs(item)


def analyze_json(
    input_path: Path,
    out_json_path: Path,
    out_links_path: Path,
    out_links_json_path: Path,
    base_url: str = BASE_URL,
) -> int:
    raw_text = input_path.read_text(encoding="utf-8")
    data = orjson.loads(raw_text) if orjson is not None else json.loads(raw_text)

    if orjson is not None:
        out_json_path.write_bytes(orjson.dumps(data, option=orjson.OPT_INDENT_2) + b"\n")
    else:
        out_json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for name, path in _iter_name_path_pairs(data):
        if not name or not path:
            continue
        key = (name, path)
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)

    pairs.sort(key=lambda x: (x[0].casefold(), x[1]))
    out_links_path.write_text("".join(f"{n}\t{p}\n" for n, p in pairs), encoding="utf-8")

    base_url = base_url.rstrip("/")
    links_json = [{"id": n, "link": f"{base_url}{p if p.startswith('/') else '/' + p}"} for n, p in pairs]
    if orjson is not None:
        out_links_json_path.write_bytes(orjson.dumps(links_json, option=orjson.OPT_INDENT_2) + b"\n")
    else:
        out_links_json_path.write_text(json.dumps(links_json, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return len(pairs)


def _sanitize_folder_name(name: str) -> str:
    name = name.strip()
    name = _INVALID_PATH_CHARS_RE.sub("_", name)
    name = _MULTISPACE_RE.sub(" ", name).strip()
    return name or "Category"


def download_manifests_from_links_json(
    links_json_path: Path,
    category_dir: Path,
    base_url: str = BASE_URL,
    timeout_s: int = 60,
    embed_base64_on_failure: bool = True,
    workers: int = DEFAULT_WORKERS,
    retries: int = DEFAULT_RETRIES,
    force: bool = False,
    compact_json: bool = False,
) -> tuple[int, int, int]:

    def _dump_json(obj: Any) -> str:
        if orjson is not None:
            opt = 0 if compact_json else orjson.OPT_INDENT_2
            return orjson.dumps(obj, option=opt).decode("utf-8")
        return json.dumps(obj, ensure_ascii=False, indent=None if compact_json else 2)

    def _write_json(path: Path, obj: Any) -> None:
        path.write_text(_dump_json(obj) + "\n", encoding="utf-8")

    raw_text = links_json_path.read_text(encoding="utf-8")
    links = orjson.loads(raw_text) if orjson is not None else json.loads(raw_text)
    if not isinstance(links, list):
        raise RuntimeError(f"Expected a JSON array in {links_json_path}")

    category_dir.mkdir(parents=True, exist_ok=True)
    processed_dir = category_dir / "Processed Manifests"
    processed_dir.mkdir(parents=True, exist_ok=True)
    raw_manifests_dir = category_dir / "Raw Manifests"
    raw_manifests_dir.mkdir(parents=True, exist_ok=True)

    fetched_at = datetime.now(timezone.utc).isoformat()

    def _handle_one(item: dict[str, Any]) -> tuple[bool, bool]:
        listing_id = item.get("id")
        listing_url = item.get("link")
        if not isinstance(listing_id, str) or not isinstance(listing_url, str):
            return (False, False)

        listing_url_full = _join_base_url(base_url, listing_url)
        out_json_path = processed_dir / f"{listing_id}.json"
        if out_json_path.exists() and not force:
            return (True, True)
        try:
            listing_html = fetch_url(listing_url_full, timeout_s=timeout_s, retries=retries)
            manifest_href = extract_manifest_href(listing_html)
            if not manifest_href:
                _write_json(
                    out_json_path,
                    {
                        "id": listing_id,
                        "listing_url": listing_url_full,
                        "fetched_at": fetched_at,
                        "error": "manifest_link_not_found",
                    },
                )
                return (True, False)

            manifest_url = _join_base_url(base_url, manifest_href)

            suffix = ""
            try:
                suffix = Path(manifest_href.split("?", 1)[0]).suffix
            except Exception:
                suffix = ""

            raw_path = raw_manifests_dir / f"{listing_id}{suffix or ''}"
            if raw_path.exists() and not force:
                manifest_bytes = raw_path.read_bytes()
            else:
                manifest_bytes = fetch_bytes(manifest_url, timeout_s=timeout_s, retries=retries)
            raw_path.write_bytes(manifest_bytes)

            record: dict[str, Any] = {
                "id": listing_id,
                "listing_url": listing_url_full,
                "manifest_href": manifest_href,
                "manifest_url": manifest_url,
                "fetched_at": fetched_at,
                "raw_manifest_file": str(raw_path.relative_to(category_dir)),
            }

            converted = convert_manifest_bytes_to_json(manifest_bytes, raw_path.suffix)
            if converted is not None:
                record["manifest_converted"] = converted
            else:
                is_xlsx = raw_path.suffix.lower() in {".xlsx", ".xlsm", ".xltx", ".xltm"}
                if embed_base64_on_failure and not is_xlsx:
                    record["manifest_bytes_base64"] = base64.b64encode(manifest_bytes).decode("ascii")
                else:
                    record["error"] = "manifest_not_json_or_convertible"

            _write_json(out_json_path, record)
            return (True, False)
        except Exception as e:
            _write_json(
                out_json_path,
                {
                    "id": listing_id,
                    "listing_url": listing_url_full,
                    "fetched_at": fetched_at,
                    "error": "exception",
                    "message": str(e),
                },
            )
            return (False, False)

    items = [x for x in links if isinstance(x, dict)]
    if not items:
        return (0, 0, 0)

    max_workers = max(1, min(int(workers), 64, len(items)))
    ok = 0
    skipped = 0
    failed = 0
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = [ex.submit(_handle_one, it) for it in items]
        for fut in as_completed(futures):
            success, was_skipped = fut.result()
            if was_skipped:
                skipped += 1
            elif success:
                ok += 1
            else:
                failed += 1
    return (ok, skipped, failed)


def _rows_to_records(rows: list[list[Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []

    header_row_index = None
    for i, row in enumerate(rows):
        if any(cell not in (None, "") for cell in row):
            header_row_index = i
            break
    if header_row_index is None:
        return []

    headers = [str(h).strip() if h not in (None, "") else f"col_{idx+1}" for idx, h in enumerate(rows[header_row_index])]
    records: list[dict[str, Any]] = []
    for row in rows[header_row_index + 1 :]:
        if not any(cell not in (None, "") for cell in row):
            continue
        rec = {headers[i]: (row[i] if i < len(row) else None) for i in range(len(headers))}
        records.append(rec)
    return records


def convert_manifest_bytes_to_json(content: bytes, suffix: str) -> dict[str, Any] | None:
    suffix = (suffix or "").lower()

    if suffix == ".csv":
        try:
            import csv

            text = content.decode("utf-8-sig", errors="replace")
            reader = csv.reader(text.splitlines())
            rows = [row for row in reader]
            return {"format": "csv", "records": _rows_to_records(rows)}
        except Exception:
            return None

    if suffix in {".xlsx", ".xlsm", ".xltx", ".xltm"}:
        converted = _convert_xlsx_bytes_to_json(content)
        if converted is not None:
            return converted

        # Fallback to openpyxl if available (some xlsx variants are easier to read this way).
        try:
            from openpyxl import load_workbook  # type: ignore
        except Exception:
            return None

        try:
            wb = load_workbook(BytesIO(content), data_only=True, read_only=True)
            out: dict[str, Any] = {"format": "xlsx", "sheets": {}}
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                rows: list[list[Any]] = []
                for row in ws.iter_rows(values_only=True):
                    rows.append(list(row))
                out["sheets"][sheet_name] = {"records": _rows_to_records(rows)}
            return out
        except Exception:
            return None

    # Unknown/binary (often xlsx) or html/pdf/etc.
    return None


def _xlsx_col_to_index(col: str) -> int:
    col = col.upper()
    n = 0
    for ch in col:
        if "A" <= ch <= "Z":
            n = n * 26 + (ord(ch) - ord("A") + 1)
    return max(n - 1, 0)


def _xlsx_try_number(value: str) -> Any:
    v = value.strip()
    if v == "":
        return ""
    try:
        if _INT_RE.fullmatch(v):
            return int(v)
        if _FLOAT_RE.fullmatch(v):
            return float(v)
    except Exception:
        return value
    return value
    return value


def _xml_tag_local(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _convert_xlsx_bytes_to_json(content: bytes) -> dict[str, Any] | None:
    try:
        zbio = BytesIO(content)
    except Exception:
        return None

    try:
        with zipfile.ZipFile(zbio) as zf:
            # shared strings (optional)
            shared_strings: list[str] = []
            try:
                ss_xml = zf.read("xl/sharedStrings.xml")
            except Exception:
                ss_xml = None
            if ss_xml:
                try:
                    root = ET.fromstring(ss_xml)
                    for si in root.iter():
                        if _xml_tag_local(si.tag) != "si":
                            continue
                        parts: list[str] = []
                        for t in si.iter():
                            if _xml_tag_local(t.tag) == "t" and t.text is not None:
                                parts.append(t.text)
                        shared_strings.append("".join(parts))
                except Exception:
                    shared_strings = []

            # map sheet path -> sheet name (best-effort)
            sheet_names_by_path: dict[str, str] = {}
            try:
                wb_xml = zf.read("xl/workbook.xml")
                wb_root = ET.fromstring(wb_xml)
                for sheet in wb_root.iter():
                    if _xml_tag_local(sheet.tag) != "sheet":
                        continue
                    name = sheet.attrib.get("name")
                    sheet_id = sheet.attrib.get("sheetId")
                    if name and sheet_id:
                        sheet_names_by_path[f"xl/worksheets/sheet{sheet_id}.xml"] = name
            except Exception:
                sheet_names_by_path = {}

            out: dict[str, Any] = {"format": "xlsx", "sheets": {}}
            worksheet_paths = [p for p in zf.namelist() if p.startswith("xl/worksheets/") and p.endswith(".xml")]
            for ws_path in sorted(worksheet_paths):
                try:
                    ws_xml = zf.read(ws_path)
                    ws_root = ET.fromstring(ws_xml)
                except Exception:
                    continue

                rows_by_index: dict[int, list[Any]] = {}
                max_col = 0

                for row in ws_root.iter():
                    if _xml_tag_local(row.tag) != "row":
                        continue
                    r_attr = row.attrib.get("r")
                    try:
                        r_idx = int(r_attr) - 1 if r_attr else None
                    except Exception:
                        r_idx = None

                    for c in row:
                        if _xml_tag_local(c.tag) != "c":
                            continue
                        ref = c.attrib.get("r", "")
                        m = _XLSX_CELL_REF_RE.match(ref)
                        if not m:
                            continue
                        col_letters, row_digits = m.group(1), m.group(2)
                        col_idx = _xlsx_col_to_index(col_letters)
                        try:
                            row_idx = int(row_digits) - 1
                        except Exception:
                            if r_idx is None:
                                continue
                            row_idx = r_idx

                        cell_type = c.attrib.get("t")
                        value: Any = ""

                        # Inline strings
                        if cell_type == "inlineStr":
                            for child in c.iter():
                                if _xml_tag_local(child.tag) == "t" and child.text is not None:
                                    value = child.text
                                    break
                        else:
                            v_el = None
                            for child in c:
                                if _xml_tag_local(child.tag) == "v":
                                    v_el = child
                                    break
                            v_text = v_el.text if v_el is not None and v_el.text is not None else ""
                            if cell_type == "s":
                                try:
                                    value = shared_strings[int(v_text)]
                                except Exception:
                                    value = v_text
                            elif cell_type == "b":
                                value = v_text == "1"
                            else:
                                value = _xlsx_try_number(v_text)

                        row_list = rows_by_index.get(row_idx)
                        if row_list is None:
                            row_list = []
                            rows_by_index[row_idx] = row_list
                        if len(row_list) <= col_idx:
                            row_list.extend([None] * (col_idx + 1 - len(row_list)))
                        row_list[col_idx] = value
                        if col_idx > max_col:
                            max_col = col_idx

                if not rows_by_index:
                    continue

                max_row = max(rows_by_index.keys())
                rows: list[list[Any]] = []
                for i in range(max_row + 1):
                    row_list = rows_by_index.get(i, [])
                    if len(row_list) <= max_col:
                        row_list = list(row_list) + [None] * (max_col + 1 - len(row_list))
                    rows.append(row_list)

                sheet_name = sheet_names_by_path.get(ws_path, Path(ws_path).stem)
                out["sheets"][sheet_name] = {"records": _rows_to_records(rows)}

            if not out["sheets"]:
                return None
            return out
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch TechLiquidators category JSON(s), extract listing links, and download manifests."
    )
    parser.add_argument(
        "--categories-file",
        default="",
        help="Optional JSON file: [{\"category\":\"...\",\"url\":\"...\"}, ...]. If omitted, uses DEFAULT_CATEGORIES in the script.",
    )
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument("--out-dir", default=".", help="Parent directory to create 'TechLiquidators Listings'.")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Threads for manifest downloads per category.")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="Retries per request for 429/5xx/timeouts.")
    parser.add_argument(
        "--max-inflight",
        type=int,
        default=DEFAULT_MAX_INFLIGHT_REQUESTS,
        help="Maximum in-flight HTTP requests across all threads (stabilizes throughput / avoids 429).",
    )
    parser.add_argument(
        "--no-base64",
        action="store_true",
        help="If a manifest can't be converted (xlsx/csv/json), don't embed base64 in the listing JSON.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Redownload and overwrite any existing listing JSON / raw manifest files.",
    )
    parser.add_argument(
        "--compact-json",
        action="store_true",
        help="Write JSON without indentation (faster and smaller).",
    )

    parser.add_argument(
        "--timing",
        action="store_true",
        help="Print per-category timing stats.",
    )

    args = parser.parse_args()

    t_all0 = time.perf_counter() if args.timing else None

    # Configure global request limiter.
    global _http_semaphore
    _http_semaphore = threading.BoundedSemaphore(max(1, int(args.max_inflight)))

    listings_root = Path(args.out_dir) / "TechLiquidators Listings"
    listings_root.mkdir(parents=True, exist_ok=True)

    categories: list[dict[str, str]] = []
    if args.categories_file:
        categories_path = Path(args.categories_file)
        loaded = json.loads(categories_path.read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            raise RuntimeError(f"--categories-file must be a JSON array: {categories_path}")
        for item in loaded:
            if not isinstance(item, dict):
                continue
            cat = item.get("category")
            url = item.get("url")
            if isinstance(cat, str) and isinstance(url, str) and cat.strip() and url.strip():
                categories.append({"category": cat.strip(), "url": url.strip()})
        if not categories:
            raise RuntimeError(f"No valid entries found in --categories-file: {categories_path}")
    else:
        categories = list(DEFAULT_CATEGORIES)

    total_ok = 0
    total_skipped = 0
    total_failed = 0
    for entry in categories:
        category_name = _sanitize_folder_name(entry["category"])
        url = entry["url"]
        category_dir = listings_root / category_name
        category_dir.mkdir(parents=True, exist_ok=True)

        raw_dir = category_dir / "Raw"
        raw_dir.mkdir(parents=True, exist_ok=True)

        raw_out = raw_dir / "category_raw.txt"
        listings_out = raw_dir / "category_listings.txt"
        links_out = raw_dir / "category_links.txt"
        links_json_out = raw_dir / "category_links.json"

        try:
            cat_t0 = time.perf_counter() if args.timing else None
            raw = fetch_url(url, timeout_s=args.timeout, retries=args.retries)
            raw_out.write_text(raw, encoding="utf-8")
            if not raw.lstrip().startswith(("{", "[")):
                raise RuntimeError(f"Expected JSON from {url}, but got non-JSON content (saved to {raw_out}).")

            pair_count = analyze_json(raw_out, listings_out, links_out, links_json_out, base_url=args.base_url)
            print(f"[{category_name}] Wrote {pair_count} name/path pairs to {links_json_out}")

            ok, skipped, failed = download_manifests_from_links_json(
                links_json_out,
                category_dir,
                base_url=args.base_url,
                timeout_s=args.timeout,
                embed_base64_on_failure=not args.no_base64,
                workers=args.workers,
                retries=args.retries,
                force=args.force,
                compact_json=args.compact_json,
            )
            processed = ok + skipped + failed
            print(f"[{category_name}] Processed {processed} listings ({skipped} skipped, {failed} failed) under {category_dir}")
            total_ok += ok
            total_skipped += skipped
            total_failed += failed
            if args.timing and cat_t0 is not None:
                print(f"[{category_name}] Time: {time.perf_counter() - cat_t0:.2f}s")
        except Exception as e:
            (raw_dir / "error.json").write_text(
                json.dumps(
                    {
                        "category": entry.get("category"),
                        "url": url,
                        "fetched_at": datetime.now(timezone.utc).isoformat(),
                        "error": str(e),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            print(f"[{category_name}] ERROR: {e}")
            continue

    total_processed = total_ok + total_skipped + total_failed
    msg = f"Done. Processed {total_processed} listings ({total_skipped} skipped, {total_failed} failed) under {listings_root}"
    if args.timing and t_all0 is not None:
        msg += f" in {time.perf_counter() - t_all0:.2f}s"
    print(msg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
