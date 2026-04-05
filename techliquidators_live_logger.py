from __future__ import annotations
import argparse
import os
import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional
import time
import requests
from requests.adapters import HTTPAdapter
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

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
    },
    {
        "category": "Routers & Networking",
        "url": "https://www.techliquidators.com/lots/search/?category=Routers%20%26%20Networking&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns"
    }
]

BASE_URL = "https://www.techliquidators.com"

# ===================== SANITIZED + HISTORY =====================
# ===================== GITHUB SYNC =====================
ID_COMPLETE_FILE = Path("id_complete.txt")


import base64

GITHUB_API_URL = os.environ.get("TL_GITHUB_API_URL", "").strip()
GITHUB_TOKEN = os.environ.get("TL_GITHUB_TOKEN", "").strip()

LAST_PUSH_TIME = 0
PUSH_COOLDOWN = 120

def push_to_github(lines:set):
    global LAST_PUSH_TIME
    if not GITHUB_API_URL or not GITHUB_TOKEN:
        print("[GITHUB] No TL_GITHUB_API_URL/TL_GITHUB_TOKEN set — skipping push")
        return
    if time.time() - LAST_PUSH_TIME < PUSH_COOLDOWN:
        print("[GITHUB] Skipping push (cooldown)")
        return
    LAST_PUSH_TIME = time.time()
    content = "\n".join(sorted(lines)) + "\n"
    b64 = base64.b64encode(content.encode()).decode()

    headers = {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    # Get current file SHA (required for update)
    r = requests.get(GITHUB_API_URL, headers=headers)
    sha = None
    if r.status_code == 200:
        sha = r.json().get("sha")

    payload = {
        "message": "auto update ids",
        "content": b64,
    }
    if sha:
        payload["sha"] = sha

    r = requests.put(GITHUB_API_URL, headers=headers, json=payload)
    print("[GITHUB DEBUG]", r.status_code, r.headers.get("X-RateLimit-Remaining"), r.text[:200])
    if r.status_code not in (200, 201):
        print("GitHub push failed:", r.text)
    else:
        print("[GITHUB] id_complete.txt updated via GitHub contents API.")


def write_github_ids(file_path: Path, lines:set):
    file_path.parent.mkdir(parents=True, exist_ok=True)
    sorted_lines = sorted(lines)
    tmp = file_path.with_suffix(".tmp")
    tmp.write_text("\n".join(sorted_lines) + "\n", encoding="utf-8")
    tmp.replace(file_path)

def write_sanitized_pairs(links_json_path: Path, out_path: Path, base_url: str = BASE_URL) -> None:
    raw = json.loads(links_json_path.read_text(encoding="utf-8"))
    seen=set(); lines=[]
    for item in raw:
        i=item.get("id"); u=item.get("link")
        if not i or not u: continue
        full=_join_base_url(base_url,u)
        line=f"{i} | {full}"
        if line not in seen:
            seen.add(line); lines.append(line)
    lines.sort()
    out_path.write_text("\n".join(lines)+"\n", encoding="utf-8")

def load_history(history_file: Path):
    ids=set(); lines=set()
    if history_file.exists():
        for line in history_file.read_text(encoding="utf-8").splitlines():
            parts = line.split(" | ")
            if len(parts) >= 1:
                ids.add(parts[0].strip())
                lines.add(line.strip())
    return ids, lines

def update_history(sanitized_path: Path, ids:set, lines:set):
    new_lines = []
    for line in sanitized_path.read_text().splitlines():
        if " | " not in line:
            continue
        i=line.split(" | ")[0]
        if i not in ids:
            ids.add(i)
            lines.add(line)
            new_lines.append(line)
    return new_lines

def append_history(history_file: Path, new_lines:list):
    if not new_lines:
        return
    with history_file.open("a", encoding="utf-8") as f:
        for line in new_lines:
            f.write(line + "\n")

def dedupe_history_file(history_file: Path):
    if not history_file.exists():
        return

    seen_ids = set()
    unique_lines = []

    for line in history_file.read_text(encoding="utf-8").splitlines():
        if " | " not in line:
            continue

        i = line.split(" | ")[0].strip()

        if i not in seen_ids:
            seen_ids.add(i)
            unique_lines.append(line.strip())

    tmp = history_file.with_suffix(".tmp")
    tmp.write_text("\n".join(unique_lines) + "\n", encoding="utf-8")
    tmp.replace(history_file)



DEFAULT_WORKERS = 8
DEFAULT_RETRIES = 3
DEFAULT_HTTP_TIMEOUT_S = 60
DEFAULT_MAX_INFLIGHT_REQUESTS = 8
_thread_local = threading.local()
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/145.0.0.0 Safari/537.36"
_http_semaphore = threading.BoundedSemaphore(DEFAULT_MAX_INFLIGHT_REQUESTS)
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

def _set_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    query_pairs = [(k, v) for (k, v) in parse_qsl(parsed.query, keep_blank_values=True) if k != key]
    query_pairs.append((key, value))
    new_query = urlencode(query_pairs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))

def _try_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        return int(value)
    except Exception:
        return None

_HTML_PAGE_NUM_RE = re.compile(r'page-link--direct[^>]*>\s*(\d+)\s*<', re.IGNORECASE)
_HTML_DETAIL_HREF_RE = re.compile(r'href=[\"\'](/detail/[^\"\'\\s>]+)[\"\']', re.IGNORECASE)

def _detect_max_page_index(payload_or_html: Any) -> int:
    # TechLiquidators JSON includes "max_page" (0-based last page index). If missing, try an HTML fallback.
    if isinstance(payload_or_html, dict):
        max_page = _try_int(payload_or_html.get("max_page"))
        if max_page is not None:
            return max_page
    if isinstance(payload_or_html, str):
        nums = [int(x) for x in _HTML_PAGE_NUM_RE.findall(payload_or_html)]
        if nums:
            # HTML shows 1-based page numbers, but the site uses 0-based page indexes internally.
            return max(0, max(nums) - 1)
    return 0

def _extract_pairs_from_html(html: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for href in _HTML_DETAIL_HREF_RE.findall(html):
        m = re.search(r"/detail/([^/]+)/", href, re.IGNORECASE)
        if not m:
            continue
        listing_id = m.group(1).upper()
        pairs.append((listing_id, href))
    return pairs

def _join_base_url(base_url: str, href_or_url: str) -> str:
    base_url = base_url.rstrip("/")
    href_or_url = href_or_url.strip()
    if href_or_url.startswith("http://") or href_or_url.startswith("https://"):
        return href_or_url
    if not href_or_url.startswith("/"):
        href_or_url = "/" + href_or_url
    return f"{base_url}{href_or_url}"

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

def fetch_json_value(url: str, timeout_s: int = DEFAULT_HTTP_TIMEOUT_S, retries: int = DEFAULT_RETRIES) -> Any:
    resp = _http_get(url, timeout_s=timeout_s, retries=retries)
    try:
        try:
            return resp.json()
        except Exception:
            return json.loads(resp.text)
    finally:
        resp.close()

def fetch_all_category_pages(
    url: str,
    raw_dir: Path,
    timeout_s: int = DEFAULT_HTTP_TIMEOUT_S,
    retries: int = DEFAULT_RETRIES,
) -> tuple[Path, int]:
    """
    Fetches all pages for a category search and writes a combined JSON file under raw_dir.

    Returns (combined_json_path, max_page_index).
    """
    raw_dir.mkdir(parents=True, exist_ok=True)
    page0_url = _set_query_param(url, "page", "0")
    try:
        page0_text = fetch_url(page0_url, timeout_s=timeout_s, retries=retries)
        used_page0_url = page0_url
    except Exception:
        # Some edge cases return a 406 for explicit page=0 even though the base URL works.
        page0_text = fetch_url(url, timeout_s=timeout_s, retries=retries)
        used_page0_url = url
    (raw_dir / "category_raw.txt").write_text(page0_text, encoding="utf-8")

    # Decide JSON vs HTML path based on the first page.
    is_json = page0_text.lstrip().startswith(("{", "["))
    if is_json:
        page0_payload = json.loads(page0_text)
        max_page_index = _detect_max_page_index(page0_payload)
        effective_max_page = max(0, max_page_index)
        pages: list[Any] = [page0_payload]
        for page_index in range(1, effective_max_page + 1):
            page_url = _set_query_param(used_page0_url, "page", str(page_index))
            payload = fetch_json_value(page_url, timeout_s=timeout_s, retries=retries)
            pages.append(payload)
            (raw_dir / f"category_page_{page_index}.json").write_text(
                json.dumps(payload, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        combined = {"max_page": max_page_index, "pages": pages, "source_url": url}
    else:
        max_page_index = _detect_max_page_index(page0_text)
        effective_max_page = max(0, max_page_index)
        all_pairs: list[tuple[str, str]] = _extract_pairs_from_html(page0_text)
        for page_index in range(1, effective_max_page + 1):
            page_url = _set_query_param(used_page0_url, "page", str(page_index))
            html = fetch_url(page_url, timeout_s=timeout_s, retries=retries)
            (raw_dir / f"category_page_{page_index}.html").write_text(html, encoding="utf-8")
            all_pairs.extend(_extract_pairs_from_html(html))
        combined = {
            "max_page": max_page_index,
            "items": [{"name": n, "path": p} for n, p in all_pairs],
            "source_url": url,
        }

    combined_path = raw_dir / "category_raw_all.json"
    combined_path.write_text(json.dumps(combined, ensure_ascii=False) + "\n", encoding="utf-8")
    return (combined_path, max_page_index)

def download_listing_details_from_links_json(
    links_json_path: Path,
    category_dir: Path,
    base_url: str = BASE_URL,
    timeout_s: int = 60,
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
    fetched_at = datetime.now(timezone.utc).isoformat()
    def _handle_one(item: dict[str, Any]) -> tuple[bool, bool]:
        listing_id = item.get("id")
        listing_url = item.get("link")
        if not isinstance(listing_id, str) or not isinstance(listing_url, str):
            return (False, False)
        listing_id = listing_id.strip()
        listing_url_full = _join_base_url(base_url, listing_url)
        out_json_path = processed_dir / f"{listing_id}.json"
        if out_json_path.exists() and not force:
            return (True, True)
        detail_url = _join_base_url(base_url, f"/api/detail/{listing_id}")
        try:
            detail = fetch_json_value(detail_url, timeout_s=timeout_s, retries=retries)
            _write_json(
                out_json_path,
                {
                    "id": listing_id,
                    "listing_url": listing_url_full,
                    "detail_url": detail_url,
                    "fetched_at": fetched_at,
                    "detail": detail,
                },
            )
            return (True, False)
        except Exception as e:
            _write_json(
                out_json_path,
                {
                    "id": listing_id,
                    "listing_url": listing_url_full,
                    "detail_url": detail_url,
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
# Backward-compatible name (older runs/scripts may still call this).
download_manifests_from_links_json = download_listing_details_from_links_json

def run_live_once(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch TechLiquidators category JSON(s), extract listing links, and download listing details via the /api/detail/{ID} endpoint."
    )
    parser.add_argument(
        "--categories-file",
        default="",
        help="Optional JSON file: [{\"category\":\"...\",\"url\":\"...\"}, ...]. If omitted, uses DEFAULT_CATEGORIES in the script.",
    )
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument(
        "--out-dir",
        default=".",
        help="Parent directory to create 'TechLiquidators Listings' (outputs go into 'TechLiquidators Listings/Newest').",
    )
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help="Threads for listing-detail API downloads per category.")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="Retries per request for 429/5xx/timeouts.")
    parser.add_argument(
        "--max-inflight",
        type=int,
        default=DEFAULT_MAX_INFLIGHT_REQUESTS,
        help="Maximum in-flight HTTP requests across all threads (stabilizes throughput / avoids 429).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Redownload and overwrite any existing listing JSON files.",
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
    args = parser.parse_args(argv)
    t_all0 = time.perf_counter() if args.timing else None
    # Configure global request limiter.
    global _http_semaphore
    _http_semaphore = threading.BoundedSemaphore(max(1, int(args.max_inflight)))
    listings_root = Path(args.out_dir) / "TechLiquidators Listings" / "Newest"
    listings_root.mkdir(parents=True, exist_ok=True)

    history_file = listings_root / "history_ids.txt"

    dedupe_history_file(history_file)
    id_set, line_set = load_history(history_file)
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
    should_push = False
    total_skipped = 0
    total_failed = 0
    for entry in categories:
        category_name = _sanitize_folder_name(entry["category"])
        url = entry["url"]
        category_dir = listings_root / category_name
        category_dir.mkdir(parents=True, exist_ok=True)
        raw_dir = category_dir / "Raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_out_all = raw_dir / "category_raw_all.json"
        listings_out = raw_dir / "category_listings.txt"
        links_out = raw_dir / "category_links.txt"
        links_json_out = raw_dir / "category_links.json"
        try:
            cat_t0 = time.perf_counter() if args.timing else None
            raw_out_all, max_page_index = fetch_all_category_pages(
                url,
                raw_dir=raw_dir,
                timeout_s=args.timeout,
                retries=args.retries,
            )
            pair_count = analyze_json(raw_out_all, listings_out, links_out, links_json_out, base_url=args.base_url)
            print(f"[{category_name}] Pages 0..{max(0, int(max_page_index))} | Wrote {pair_count} name/path pairs to {links_json_out}")

            sanitized_out = category_dir / "sanitized.txt"
            write_sanitized_pairs(links_json_out, sanitized_out, base_url=args.base_url)

            new_lines = update_history(sanitized_out, id_set, line_set)
            append_history(history_file, new_lines)
            write_github_ids(ID_COMPLETE_FILE, line_set)
            if new_lines:
                should_push = True
            print(f"[{category_name}] New IDs added: {len(new_lines)}")
            ok, skipped, failed = download_listing_details_from_links_json(
                links_json_out,
                category_dir,
                base_url=args.base_url,
                timeout_s=args.timeout,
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
    
    if should_push:
        push_to_github(line_set)
    else:
        print("[GITHUB] No changes — skipping push")

    print(f"TOTAL UNIQUE IDs: {len(id_set)}")

    msg = f"Done. Processed {total_processed} listings ({total_skipped} skipped, {total_failed} failed) under {listings_root}"
    if args.timing and t_all0 is not None:
        msg += f" in {time.perf_counter() - t_all0:.2f}s"
    print(msg)
    return 0

def main() -> int:
    return run_live_once()

if __name__ == "__main__":
    while True:
        try:
            run_live_once()
        except Exception as e:
            print("FATAL ERROR:", e)

        print("Sleeping 10 minutes...\n")
        time.sleep(600)
