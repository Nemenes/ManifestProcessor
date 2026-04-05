from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import shutil
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque

import requests
from requests.adapters import HTTPAdapter

import techliquidators_live_logger as live_base

# ========================
# GITHUB CONFIG (HARDCODED)
# ========================
GITHUB_REPO = "Nemenes/ManifestProcessor"
GITHUB_TOKEN = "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"

# Single-directory layout (no Newest/Older split):
#
# TechLiquidators Listings/
#   ids.txt                 (main editable list; source of truth)
#   id_list.json            (ids.txt as JSON array)
#   History_All_JSON/All/<category>/<condition>/<ID>/(...jsons...)
#   History_All_JSON/Live/<category>/<condition>/<ID>/...
#   History_All_JSON/Sold/<category>/<condition>/<ID>/...
#   Raw/<scan category>/...  (scan artifacts)
ROOT = Path("TechLiquidators Listings")
IDS_FILE = ROOT / "ids.txt"
ID_LIST_JSON = ROOT / "id_list.json"
PROCESSED_IDS_FILE = ROOT / "processed_ids.txt"
FAILED_IDS_FILE = ROOT / "failed_ids.txt"
MISSING_IDS_FILE = ROOT / "missing_ids.txt"
ID_COMPLETE_FILE = Path("id_complete.txt")
ID_COMPLETE_REPO_PATH = "id_complete.txt"
ID_COMPLETE_CLEAN_SENTINEL = Path(".id_complete_cleanup.done")
DB_TOC_DIR = Path("db_toc")
DB_TOC_REPO_DIR = "db_toc"
DB_TOC_SNAPSHOT_FILE = Path("db_toc.json")
DB_TOC_SNAPSHOT_REPO_PATH = "db_toc.json"
HISTORY_DIR = ROOT / "History_All_JSON"
ALL_DIR = HISTORY_DIR / "All"
LIVE_DIR = HISTORY_DIR / "Live"
SOLD_DIR = HISTORY_DIR / "Sold"
RAW_DIR = ROOT / "Raw"
ARCHIVE_DIR = ROOT / "archives"

# Legacy paths (migrated in-place when present).
OLD_NEWEST_DIR = ROOT / "Newest"
OLD_OLDER_DIR = ROOT / "Older"
OLD_HISTORY_FILE = OLD_NEWEST_DIR / "history_ids.txt"
OLD_WAYBACK_FILE = OLD_OLDER_DIR / "wayback_listings.txt"
LEGACY_NEWEST_DIR = ROOT / "_legacy_Newest"
LEGACY_OLDER_DIR = ROOT / "_legacy_Older"
LEGACY_ALL_DIR = ROOT / "All"

BASE_DETAIL_API = "https://www.techliquidators.com/api/detail/"
BASE_PRIME_URL = "https://www.techliquidators.com/"
GITHUB_DB_PATH = "db"
GITHUB_ARCHIVE_PATH = "archives"

_INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*]+')
_MULTISPACE_RE = re.compile(r"\s+")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/115.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/114.0.5735.199 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/113.0.5672.127 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/112.0.5615.135 Safari/537.36",
]
ACCEPT_LANGUAGE_OPTIONS = [
    "en-US,en;q=0.9",
    "en-US,en;q=0.8",
    "en-US;q=0.7,en;q=0.3",
]


@dataclass
class RequestState:
    timestamps: Deque[float]
    requests_since_prime: int = 0
    prime_threshold: int = random.randint(50, 100)
    rate_threshold: int = random.randint(30, 60)


SESSION_STATE = RequestState(deque())
last_db_sync_time = 0.0
last_db_tree_fetch = 0.0
github_db_tree_cache: set[str] | None = None
last_archive_date = None
changed_files: set[Path] = set()
db_toc_seen_ids: set[str] = set()
db_toc_dirty_files: set[Path] = set()


@dataclass(frozen=True)
class IdItem:
    id: str
    url: str | None = None


def _now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_folder_name(name: str) -> str:
    name = name.strip()
    name = _INVALID_PATH_CHARS_RE.sub("_", name)
    name = _MULTISPACE_RE.sub(" ", name).strip()
    return name or "Unknown"


def _atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding=encoding)
    tmp.replace(path)


def enforce_rate_limit(state: RequestState) -> None:
    now = time.time()
    while state.timestamps and state.timestamps[0] <= now - 60:
        state.timestamps.popleft()
    if len(state.timestamps) >= state.rate_threshold:
        wait = random.uniform(1, 5)
        time.sleep(wait)
        now = time.time()
        while state.timestamps and state.timestamps[0] <= now - 60:
            state.timestamps.popleft()
        state.rate_threshold = random.randint(30, 60)
    state.timestamps.append(now)


def countdown_sleep(duration: float) -> None:
    start = time.time()
    while True:
        elapsed = time.time() - start
        remaining = duration - elapsed
        if remaining <= 0:
            break
        print(f"[IDLE] Next scan in {remaining:5.1f}s", end="\r", flush=True)
        time.sleep(0.5)
    print("\r[IDLE] Next scan in   0.0s")


def _parse_id_line(line: str) -> IdItem | None:
    line = line.strip()
    if not line:
        return None
    if " | " in line:
        listing_id, url = line.split(" | ", 1)
        listing_id = listing_id.strip().upper()
        url = url.strip() or None
        if not listing_id:
            return None
        return IdItem(listing_id, url)
    listing_id = line.strip().upper()
    if not listing_id:
        return None
    return IdItem(listing_id, None)


def load_id_map(path: Path) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_id_line(line)
        if not parsed:
            continue
        if parsed.id not in out or (out[parsed.id] is None and parsed.url):
            out[parsed.id] = parsed.url
    return out


def load_ids_file(path: Path) -> set[str]:
    """
    ids.txt is the main editable file and should be ID-only (one per line).
    For backward compatibility, if a line is "ID | URL", only the ID portion is used.
    """
    if not path.exists():
        return set()
    ids: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_id_line(line)
        if not parsed:
            continue
        if parsed.id:
            ids.add(parsed.id)
    return ids


def write_ids_file(ids: set[str], out_path: Path) -> None:
    lines = sorted({i.strip().upper() for i in ids if i and i.strip()})
    _atomic_write_text(out_path, "\n".join(lines) + ("\n" if lines else ""))


def write_id_list_json(ids: set[str], url_map: dict[str, str], out_path: Path) -> None:
    output = [{"id": listing_id, "url": url_map.get(listing_id)} for listing_id in sorted(ids)]
    _atomic_write_text(out_path, json.dumps(output, indent=2) + "\n", encoding="utf-8")


def compute_new_items(current: dict[str, str], known_ids: set[str]) -> list[IdItem]:
    new: list[IdItem] = []
    for listing_id, url in current.items():
        if listing_id not in known_ids:
            new.append(IdItem(listing_id, url))
    new.sort(key=lambda x: x.id)
    return new


def _load_id_set(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ids: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_id_line(line)
        if not parsed:
            continue
        if parsed.id:
            ids.add(parsed.id)
    return ids


def _append_id_set(path: Path, ids: set[str]) -> None:
    if not ids:
        return
    existing = _load_id_set(path)
    merged = existing | {x.strip().upper() for x in ids if x.strip()}
    _atomic_write_text(path, "\n".join(sorted(merged)) + "\n")


def _default_listing_url(listing_id: str) -> str:
    listing_id = listing_id.strip().upper()
    return f"https://www.techliquidators.com/detail/{listing_id}"


def load_processed_map(path: Path) -> dict[str, str]:
    """
    processed_ids.txt format: "ID | URL" (URL is the listing page, not the API detail URL).
    """
    m: dict[str, str] = {}
    if not path.exists():
        return m
    for line in path.read_text(encoding="utf-8").splitlines():
        parsed = _parse_id_line(line)
        if not parsed:
            continue
        listing_id = parsed.id
        url = parsed.url or ""
        if listing_id and url:
            m[listing_id] = url
        elif listing_id and listing_id not in m:
            # Backward compatibility: if the file ever had ID-only lines, fill with default URL.
            m[listing_id] = _default_listing_url(listing_id)
    return m


def load_processed_ids() -> set[str]:
    if not ALL_DIR.exists():
        return set()
    ids: set[str] = set()
    for d in ALL_DIR.rglob("*"):
        if d.is_dir() and len(d.name) > 5:
            ids.add(d.name.strip().upper())
    return ids


def ensure_dirs() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    ALL_DIR.mkdir(parents=True, exist_ok=True)
    LIVE_DIR.mkdir(parents=True, exist_ok=True)
    SOLD_DIR.mkdir(parents=True, exist_ok=True)
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)


def migrate_old_layout() -> None:
    """
    Remove reliance on Newest/Older going forward, but safely migrate any existing data in-place:
    - Older/All -> All (if All doesn't already exist)
    - Older/Live -> Live
    - Older/Sold -> Sold
    - Merge Newest/history_ids.txt + Older/wayback_listings.txt into ids.txt
    - Rename remaining Newest/Older to _legacy_* (no deletion)
    """
    # Move directories if destination doesn't exist.
    moves = [
        (OLD_OLDER_DIR / "All", ALL_DIR),
        (OLD_OLDER_DIR / "Live", LIVE_DIR),
        (OLD_OLDER_DIR / "Sold", SOLD_DIR),
    ]
    for src, dst in moves:
        try:
            if src.exists() and not dst.exists():
                src.replace(dst)
        except Exception as e:
            print(f"[MIGRATE] could not move {src} -> {dst}: {e}")

    # Merge legacy ID+URL sources into the new layout:
    # - ids.txt is ID-only
    # - processed_ids.txt holds URLs for processed IDs
    ids_set = load_ids_file(IDS_FILE)
    url_map: dict[str, str] = {}

    legacy_ids_file_map = load_id_map(IDS_FILE)
    for listing_id, url in legacy_ids_file_map.items():
        ids_set.add(listing_id)
        if url:
            url_map[listing_id] = url

    legacy_maps = [load_id_map(OLD_HISTORY_FILE), load_id_map(OLD_WAYBACK_FILE), load_processed_map(PROCESSED_IDS_FILE)]
    for m in legacy_maps:
        for listing_id, url in m.items():
            ids_set.add(listing_id)
            if isinstance(url, str) and url.strip():
                url_map[listing_id] = url.strip()

    write_ids_file(ids_set, IDS_FILE)
    write_id_list_json(ids_set, url_map, ID_LIST_JSON)

    if not HISTORY_DIR.exists():
        print("[HISTORY] Initializing history from existing data...")
        if LEGACY_ALL_DIR.exists():
            shutil.copytree(LEGACY_ALL_DIR, HISTORY_DIR, dirs_exist_ok=True)

    # Rename legacy folders out of the way (keeps all data; just removes Old/New wording).
    try:
        if OLD_NEWEST_DIR.exists() and not LEGACY_NEWEST_DIR.exists():
            OLD_NEWEST_DIR.replace(LEGACY_NEWEST_DIR)
    except Exception as e:
        print(f"[MIGRATE] could not rename {OLD_NEWEST_DIR} -> {LEGACY_NEWEST_DIR}: {e}")
    try:
        if OLD_OLDER_DIR.exists() and not LEGACY_OLDER_DIR.exists():
            OLD_OLDER_DIR.replace(LEGACY_OLDER_DIR)
    except Exception as e:
        print(f"[MIGRATE] could not rename {OLD_OLDER_DIR} -> {LEGACY_OLDER_DIR}: {e}")


def mark_changed(path: Path) -> None:
    global changed_files
    try:
        history_root = HISTORY_DIR.resolve()
        target = path.resolve()
    except Exception:
        return
    if history_root not in target.parents and target != history_root:
        return
    if target.is_file():
        changed_files.add(target)
    elif target.is_dir():
        for f in target.rglob("*"):
            if f.is_file():
                changed_files.add(f)


def maybe_init_ids_from_github(timeout_s: int) -> None:
    """
    Optional bootstrap:
    - If TL_GITHUB_IDS_URL is set: download that URL as plain text.
    - Merges the downloaded IDs into ids.txt (deduped).
    """
    raw_url = os.environ.get("TL_GITHUB_IDS_URL", "").strip()
    repo = GITHUB_REPO.strip()
    token = GITHUB_TOKEN.strip()
    if not raw_url and not (repo and token):
        return

    try:
        if raw_url:
            r = requests.get(raw_url, timeout=(min(10, timeout_s), timeout_s))
            try:
                r.raise_for_status()
                text = r.text
            finally:
                r.close()
        else:
            api_path = os.environ.get("TL_GITHUB_IDS_PATH", "").strip()
            if not api_path:
                return
            try:
                resp = github_get_file(api_path)
                if not resp or "content" not in resp:
                    return
                text = base64.b64decode(resp["content"]).decode("utf-8", errors="replace")
            except Exception:
                return
    except Exception as e:
        print(f"[GITHUB INIT] failed: {e}")
        return

    downloaded_ids: set[str] = set()
    downloaded_urls: dict[str, str] = {}
    for line in text.splitlines():
        parsed = _parse_id_line(line)
        if not parsed:
            continue
        downloaded_ids.add(parsed.id)
        if parsed.url:
            downloaded_urls[parsed.id] = parsed.url

    if not downloaded_ids:
        print("[GITHUB INIT] no IDs found")
        return

    local_ids = load_ids_file(IDS_FILE)
    before = len(local_ids)
    local_ids |= downloaded_ids
    write_ids_file(local_ids, IDS_FILE)

    url_map = load_processed_map(PROCESSED_IDS_FILE)
    url_map.update(downloaded_urls)
    write_id_list_json(local_ids, url_map, ID_LIST_JSON)
    print(f"[GITHUB INIT] merged {len(local_ids) - before} IDs into {IDS_FILE}")


def github_api_url(path: str) -> str:
    return f"https://api.github.com/repos/{GITHUB_REPO}/contents/{path}"


def get_default_branch() -> str:
    url = f"https://api.github.com/repos/{GITHUB_REPO}"
    headers = {
        "Authorization": f"token {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }
    r = requests.get(url, headers=headers, timeout=30)
    try:
        r.raise_for_status()
        data = r.json()
        return data.get("default_branch", "main")
    finally:
        r.close()


def github_get_file(path: str):
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return None
    url = github_api_url(path)
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }
    params = {"ref": DEFAULT_BRANCH} if DEFAULT_BRANCH else None
    r = requests.get(url, headers=headers, params=params, timeout=30)
    if r.status_code == 200:
        try:
            return r.json()
        except Exception:
            return None
    return None


def github_upsert_file(path: str, content_bytes: bytes, message: str) -> bool:
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return False
    url = github_api_url(path)
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }
    payload = {
        "message": message,
        "content": base64.b64encode(content_bytes).decode(),
    }
    if DEFAULT_BRANCH:
        payload["branch"] = DEFAULT_BRANCH
    existing = github_get_file(path)
    if existing and isinstance(existing, dict) and existing.get("sha"):
        payload["sha"] = existing["sha"]
    r = requests.put(url, headers=headers, json=payload, timeout=60)
    if r.status_code in (200, 201):
        print(f"[GITHUB] upserted {path}")
        return True
    print(f"[GITHUB] failed {path}: {r.status_code}")
    return False


def fetch_github_db_tree() -> set[str]:
    """
    Return set of repo-relative file paths that already exist under the db/ folder on GitHub.
    Cached briefly to avoid hammering the API.
    """
    global last_db_tree_fetch, github_db_tree_cache
    now = time.time()
    if github_db_tree_cache is not None and now - last_db_tree_fetch < 300:
        return github_db_tree_cache

    repo = GITHUB_REPO.strip()
    token = GITHUB_TOKEN.strip()
    if not repo or not token:
        return set()
    branch = DEFAULT_BRANCH or "main"
    url = f"https://api.github.com/repos/{repo}/git/trees/{branch}"
    params = {"recursive": "1"}
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }
    r = requests.get(url, headers=headers, params=params, timeout=60)
    try:
        if r.status_code != 200:
            return set()
        data = r.json()
        tree = data.get("tree", []) if isinstance(data, dict) else []
        paths: set[str] = set()
        for entry in tree:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") != "blob":
                continue
            path = entry.get("path", "")
            if isinstance(path, str) and path.startswith(f"{GITHUB_DB_PATH}/"):
                paths.add(path)
        github_db_tree_cache = paths
        last_db_tree_fetch = now
        return paths
    finally:
        r.close()


def _utc_date_str() -> str:
    return datetime.utcnow().date().isoformat()


def _get_numeric(d: Any, *keys: str) -> int | float | None:
    cur = d
    for k in keys:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    if isinstance(cur, bool):
        return None
    if isinstance(cur, (int, float)) and cur == cur:  # NaN-safe
        return cur
    return None


def _get_db_toc_target_path() -> Path:
    """
    Append-only JSONL. Rolls over if today's file gets too large for GitHub contents API.
    """
    DB_TOC_DIR.mkdir(parents=True, exist_ok=True)
    base = DB_TOC_DIR / f"{_utc_date_str()}.jsonl"
    if not base.exists():
        return base
    try:
        if base.stat().st_size < 800_000:
            return base
    except Exception:
        return base

    part = 2
    while True:
        candidate = DB_TOC_DIR / f"{_utc_date_str()}_part{part}.jsonl"
        if not candidate.exists():
            return candidate
        try:
            if candidate.stat().st_size < 800_000:
                return candidate
        except Exception:
            return candidate
        part += 1


def _load_db_toc_seen_ids_for_today() -> None:
    """
    Best-effort: avoids duplicate entries on restart by reading today's local JSONL file(s).
    """
    global db_toc_seen_ids
    if db_toc_seen_ids:
        return
    if not DB_TOC_DIR.exists():
        return
    today = _utc_date_str()
    for p in sorted(DB_TOC_DIR.glob(f"{today}*.jsonl")):
        try:
            for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                if isinstance(obj, dict) and obj.get("type") == "listing":
                    lid = obj.get("id")
                    if isinstance(lid, str) and lid.strip():
                        db_toc_seen_ids.add(lid.strip().upper())
        except Exception:
            continue


def build_db_toc_record(
    *,
    listing_id: str,
    detail: dict[str, Any],
    base_dir: Path,
    live_dir: Path | None,
    sold_dir: Path | None,
) -> dict[str, Any]:
    category = extract_category(detail)
    condition = extract_condition(detail)
    active = detail.get("active_auction")

    files: list[str] = []
    for root_dir in [base_dir, live_dir, sold_dir]:
        if not root_dir or not root_dir.exists():
            continue
        for f in sorted(root_dir.glob("*.json")):
            try:
                rel = f.relative_to(HISTORY_DIR)
            except Exception:
                continue
            files.append(f"{GITHUB_DB_PATH}/{rel.as_posix()}")

    auction = detail.get("auction") if isinstance(detail.get("auction"), dict) else {}
    metrics: dict[str, Any] = {}
    for key_path, out_key in [
        (("winning_bid_amount_cents",), "winning_bid_amount_cents"),
        (("current_bid_amount_cents",), "current_bid_amount_cents"),
        (("msrp_amount_cents",), "msrp_amount_cents"),
        (("total_item_count",), "total_item_count"),
        (("quantity",), "quantity"),
    ]:
        val = _get_numeric(auction, *key_path)
        if val is not None:
            metrics[out_key] = val
    # A few common fields sometimes live on the top-level detail payload.
    for key_path, out_key in [
        (("quantity",), "quantity"),
        (("msrp_amount_cents",), "msrp_amount_cents"),
        (("msrp_amount",), "msrp_amount"),
    ]:
        if out_key in metrics:
            continue
        val = _get_numeric(detail, *key_path)
        if val is not None:
            metrics[out_key] = val

    rec: dict[str, Any] = {
        "type": "listing",
        "ts": _now_utc_iso(),
        "id": listing_id.strip().upper(),
        "category": category,
        "condition": condition,
        "active_auction": active if isinstance(active, bool) else None,
        "files": files,
    }
    if metrics:
        rec["metrics"] = metrics
    return rec


def append_db_toc_records(records: list[dict[str, Any]]) -> None:
    global db_toc_dirty_files
    if not records:
        return
    _load_db_toc_seen_ids_for_today()

    out_path = _get_db_toc_target_path()
    lines: list[str] = []
    for rec in records:
        lid = rec.get("id")
        if isinstance(lid, str) and lid.strip():
            lid_norm = lid.strip().upper()
            if lid_norm in db_toc_seen_ids:
                continue
            db_toc_seen_ids.add(lid_norm)
        lines.append(json.dumps(rec, separators=(",", ":"), ensure_ascii=True))

    if not lines:
        return

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("a", encoding="utf-8", newline="\n") as f:
        for line in lines:
            f.write(line + "\n")
    db_toc_dirty_files.add(out_path)


def sync_db_toc_to_github() -> None:
    global db_toc_dirty_files
    if not db_toc_dirty_files:
        return
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return

    for p in sorted(db_toc_dirty_files):
        if not p.exists():
            continue
        if p.resolve() == DB_TOC_SNAPSHOT_FILE.resolve():
            repo_path = DB_TOC_SNAPSHOT_REPO_PATH
        elif p.parent.resolve() == DB_TOC_DIR.resolve():
            repo_path = f"{DB_TOC_REPO_DIR}/{p.name}"
        else:
            # Fallback: keep unknown artifacts in db_toc/
            repo_path = f"{DB_TOC_REPO_DIR}/{p.name}"
        try:
            data = p.read_bytes()
        except Exception as e:
            print(f"[DB_TOC] skip {p}: {e}")
            continue
        if github_upsert_file(repo_path, data, message=f"db_toc {p.name}"):
            print(f"[DB_TOC] synced {p.name}")
    db_toc_dirty_files.clear()


def _parse_dt_maybe(s: Any) -> datetime | None:
    if not isinstance(s, str) or not s.strip():
        return None
    s = s.strip()
    # Handle common "Z" suffix.
    if s.endswith("Z") and "+" not in s and "-" not in s[-6:]:
        s = s[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _extract_auction_ends_at(detail: dict[str, Any]) -> str | None:
    auction = detail.get("auction") if isinstance(detail.get("auction"), dict) else {}
    for k in ("auction_ends_at", "auction_end_at", "ends_at", "end_at"):
        v = auction.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    # Sometimes it's nested or top-level depending on API version.
    for k in ("auction_ends_at", "auction_end_at", "ends_at", "end_at"):
        v = detail.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def generate_db_toc_snapshot() -> None:
    """
    Create a JSON TOC snapshot of the local History_All_JSON DB.

    Output is prettified and deduped:
      - `states` contains sorted ID lists for All/Live/Sold
      - `listings` contains one canonical record per ID (paths + auction_ends_at)\n
    """
    global db_toc_dirty_files

    state_roots: dict[str, Path] = {
        "All": ALL_DIR,
        "Live": LIVE_DIR,
        "Sold": SOLD_DIR,
    }

    # Canonical per-ID record (deduped across All/Live/Sold).
    listings: dict[str, dict[str, Any]] = {}
    state_ids: dict[str, set[str]] = {"All": set(), "Live": set(), "Sold": set()}

    for state, root in state_roots.items():
        if not root.exists():
            continue
        for detail_path in root.rglob("*_detail.json"):
            try:
                rel = detail_path.relative_to(HISTORY_DIR)
            except Exception:
                continue
            parts = rel.as_posix().split("/")
            if len(parts) < 5:
                continue
            # <State>/<Category>/<Condition>/<ID>/<ID>_detail.json
            lid = parts[3].strip().upper()
            if not lid:
                continue
            category = parts[1]
            condition = parts[2]

            try:
                detail = json.loads(detail_path.read_text(encoding="utf-8"))
            except Exception:
                detail = {}

            auction_ends_at = _extract_auction_ends_at(detail) if isinstance(detail, dict) else None
            state_ids[state].add(lid)

            rec = listings.get(lid)
            # Prefer the All record as canonical; otherwise keep the newest mtime.
            prefer = False
            if rec is None:
                prefer = True
            elif rec.get("_canonical_state") != "All" and state == "All":
                prefer = True
            else:
                try:
                    prev_mtime = float(rec.get("_detail_mtime", 0.0))
                except Exception:
                    prev_mtime = 0.0
                try:
                    cur_mtime = detail_path.stat().st_mtime
                except Exception:
                    cur_mtime = 0.0
                if cur_mtime >= prev_mtime:
                    prefer = True

            if prefer:
                prev_paths: dict[str, str] = {}
                if isinstance(rec, dict):
                    maybe_paths = rec.get("paths")
                    if isinstance(maybe_paths, dict):
                        prev_paths = {k: v for k, v in maybe_paths.items() if isinstance(k, str) and isinstance(v, str)}
                listings[lid] = {
                    "id": lid,
                    "category": category,
                    "condition": condition,
                    "auction_ends_at": auction_ends_at,
                    "active_auction": detail.get("active_auction") if isinstance(detail, dict) else None,
                    "paths": prev_paths,
                    "_canonical_state": state,
                    "_detail_mtime": getattr(detail_path.stat(), "st_mtime", 0.0),
                }
                rec = listings[lid]

            # Track per-state directory path for this ID.
            if isinstance(rec, dict):
                paths = rec.setdefault("paths", {})
                if isinstance(paths, dict) and state not in paths:
                    paths[state] = f"{state}/{category}/{condition}/{lid}"

    # Sort state ID lists by auction_ends_at (None last).
    def sort_key(lid: str) -> tuple[int, datetime | None, str]:
        rec = listings.get(lid, {})
        ends = rec.get("auction_ends_at") if isinstance(rec, dict) else None
        dt = _parse_dt_maybe(ends)
        return (1 if dt is None else 0, dt, lid)

    states_sorted: dict[str, list[str]] = {}
    for state in ("All", "Live", "Sold"):
        ids_sorted = sorted(state_ids[state], key=sort_key)
        states_sorted[state] = ids_sorted

    # Remove internal fields from listings for output readability.
    def _dt_sort_value(dt: datetime) -> float:
        try:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).timestamp()
        except Exception:
            return 0.0

    def listing_sort_key_desc(lid: str) -> tuple[int, float, str]:
        rec = listings.get(lid, {})
        ends = rec.get("auction_ends_at") if isinstance(rec, dict) else None
        dt = _parse_dt_maybe(ends)
        if dt is None:
            return (1, 0.0, lid)  # missing dates last
        return (0, -_dt_sort_value(dt), lid)  # most recent first

    out_listings: dict[str, Any] = {}
    for lid in sorted(listings.keys(), key=listing_sort_key_desc):
        rec = listings.get(lid)
        if not isinstance(rec, dict):
            continue
        cleaned = {k: v for k, v in rec.items() if not k.startswith("_")}
        out_listings[lid] = cleaned

    out_obj: dict[str, Any] = {
        "generated_at": _now_utc_iso(),
        "db_root": str(HISTORY_DIR),
        "states": states_sorted,  # ordered All/Live/Sold
        "listings": out_listings,
        "stats": {
            "unique_ids": len(out_listings),
            "by_state_unique_ids": {k: len(v) for k, v in state_ids.items()},
        },
    }

    text = json.dumps(out_obj, indent=2, ensure_ascii=True) + "\n"
    # If prettified output gets too large for GitHub contents API, fall back to compact.
    if len(text.encode("utf-8")) > 900_000:
        out_obj["pretty"] = False
        text = json.dumps(out_obj, separators=(",", ":"), ensure_ascii=True) + "\n"
        print("[DB_TOC] snapshot large; wrote compact JSON")
    else:
        out_obj["pretty"] = True
        text = json.dumps(out_obj, indent=2, ensure_ascii=True) + "\n"

    _atomic_write_text(DB_TOC_SNAPSHOT_FILE, text, encoding="utf-8")
    db_toc_dirty_files.add(DB_TOC_SNAPSHOT_FILE)


def github_put_file(path: str, content_bytes: bytes, message: str) -> bool:
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return False
    url = github_api_url(path)
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }
    existing = github_get_file(path)
    if existing:
        return False
    payload = {
        "message": message,
        "content": base64.b64encode(content_bytes).decode(),
    }
    if DEFAULT_BRANCH:
        payload["branch"] = DEFAULT_BRANCH
    r = requests.put(url, headers=headers, json=payload, timeout=60)
    if r.status_code in (200, 201):
        print(f"[GITHUB] uploaded {path}")
        return True
    print(f"[GITHUB] failed {path}: {r.status_code}")
    return False


def update_id_complete_file(new_ids: set[str], url_lookup: dict[str, str]) -> None:
    """
    Merge remote/local id_complete.txt with provided IDs+URLs and push update.
    Only lines with both ID and URL are kept.
    """
    if not new_ids and not url_lookup:
        return
    existing_remote = github_get_file(ID_COMPLETE_REPO_PATH)
    remote_text = ""
    if existing_remote and "content" in existing_remote:
        try:
            remote_text = base64.b64decode(existing_remote["content"]).decode("utf-8", errors="replace")
        except Exception:
            remote_text = ""

    def _collect(lines: str, out: dict[str, str]) -> None:
        for line in lines.splitlines():
            if "|" not in line:
                continue
            left, right = line.split("|", 1)
            lid = left.strip().upper()
            url = right.strip()
            if not lid or not url:
                continue
            if lid not in out or not out[lid]:
                out[lid] = url

    merged: dict[str, str] = {}
    _collect(remote_text, merged)
    if ID_COMPLETE_FILE.exists():
        _collect(ID_COMPLETE_FILE.read_text(encoding="utf-8"), merged)
    for lid in new_ids:
        lid = lid.strip().upper()
        if not lid:
            continue
        url = url_lookup.get(lid, "")
        if not url:
            continue
        if lid not in merged or not merged[lid]:
            merged[lid] = url

    if not merged:
        return
    content = "\n".join(f"{k} | {v}" for k, v in sorted(merged.items())) + "\n"
    if github_upsert_file(ID_COMPLETE_REPO_PATH, content.encode("utf-8"), message="update id_complete.txt"):
        _atomic_write_text(ID_COMPLETE_FILE, content, encoding="utf-8")


def cleanup_id_complete_once(url_lookup: dict[str, str]) -> None:
    """
    One-time cleanup: strip any lines that are not ID | URL.
    Leaves a sentinel file to avoid re-running.
    """
    if ID_COMPLETE_CLEAN_SENTINEL.exists():
        return
    # Collect from remote and local, keep only valid pairs.
    data: dict[str, str] = {}

    remote = github_get_file(ID_COMPLETE_REPO_PATH)
    sha = None
    remote_text = ""
    if remote and "content" in remote:
        sha = remote.get("sha")
        try:
            remote_text = base64.b64decode(remote["content"]).decode("utf-8", errors="replace")
        except Exception:
            remote_text = ""

    def _collect(text: str) -> None:
        for line in text.splitlines():
            if "|" not in line:
                continue
            left, right = line.split("|", 1)
            lid = left.strip().upper()
            url = right.strip()
            if lid and url:
                if lid not in data or not data[lid]:
                    data[lid] = url

    _collect(remote_text)
    if ID_COMPLETE_FILE.exists():
        _collect(ID_COMPLETE_FILE.read_text(encoding="utf-8"))
    for lid, url in url_lookup.items():
        if lid and url and (lid not in data or not data[lid]):
            data[lid] = url

    content = "\n".join(f"{k} | {v}" for k, v in sorted(data.items()))
    if content:
        content += "\n"
        payload = {
            "message": "one-time cleanup id_complete.txt (ID | URL only)",
            "content": base64.b64encode(content.encode()).decode(),
        }
        if sha:
            payload["sha"] = sha
        if DEFAULT_BRANCH:
            payload["branch"] = DEFAULT_BRANCH
        url = github_api_url(ID_COMPLETE_REPO_PATH)
        headers = {
            "Authorization": f"token {GITHUB_TOKEN}",
            "Accept": "application/vnd.github+json",
        }
        r = requests.put(url, headers=headers, json=payload, timeout=60)
        if r.status_code in (200, 201):
            _atomic_write_text(ID_COMPLETE_FILE, content, encoding="utf-8")
            ID_COMPLETE_CLEAN_SENTINEL.write_text("done\n", encoding="utf-8")
            print("[ID_COMPLETE] one-time cleanup applied")
        else:
            print(f"[ID_COMPLETE] cleanup push failed: {r.status_code}")


def sync_db_to_github() -> set[str]:
    global last_db_sync_time
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return set()
    now = time.time()
    if now - last_db_sync_time < 60:
        return fetch_github_db_tree()
    last_db_sync_time = now
    remote_db_paths = fetch_github_db_tree()

    # Build upload list: anything marked changed, plus any local JSONs that
    # aren't already in GitHub's db/ tree (safety net to backfill misses).
    to_sync: set[Path] = set(changed_files)
    for file_path in HISTORY_DIR.rglob("*.json"):
        try:
            rel = file_path.relative_to(HISTORY_DIR)
        except Exception:
            continue
        repo_path = f"{GITHUB_DB_PATH}/{rel.as_posix()}"
        if repo_path not in remote_db_paths:
            to_sync.add(file_path)

    if not to_sync:
        print("[GITHUB] no changes to sync")
        return remote_db_paths

    uploaded = 0
    print(f"[GITHUB] syncing DB files... candidates={len(to_sync)}")
    for file_path in sorted(to_sync):
        if not file_path.exists() or not file_path.is_file():
            continue
        try:
            rel = file_path.relative_to(HISTORY_DIR)
        except Exception:
            continue
        repo_path = f"{GITHUB_DB_PATH}/{rel.as_posix()}"
        if repo_path in remote_db_paths:
            continue
        try:
            data = file_path.read_bytes()
        except Exception as e:
            print(f"[GITHUB] skip {file_path}: {e}")
            continue
        if github_put_file(repo_path, data, message=f"update {repo_path}"):
            uploaded += 1
            remote_db_paths.add(repo_path)  # avoid duplicate uploads in same run
        time.sleep(1)
    changed_files.clear()
    print(f"[GITHUB] uploaded {uploaded} files")
    return remote_db_paths


def create_daily_archive() -> Path:
    today_str = datetime.utcnow().date().isoformat()
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = ARCHIVE_DIR / f"{today_str}.zip"
    if zip_path.exists():
        print(f"[ARCHIVE] already exists, skipping")
        return zip_path
    base_name = str(zip_path.with_suffix(""))
    shutil.make_archive(base_name, "zip", HISTORY_DIR)
    print(f"[ARCHIVE] created {zip_path.name}")
    return zip_path


def upload_archive_to_github(zip_path: Path) -> None:
    if not zip_path.exists():
        return
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return
    repo_path = f"{GITHUB_ARCHIVE_PATH}/{zip_path.name}"
    if github_get_file(repo_path):
        print("[ARCHIVE] skipped (already uploaded)")
        return
    if github_put_file(repo_path, zip_path.read_bytes(), message=f"archive {zip_path.name}"):
        print(f"[ARCHIVE] uploaded to GitHub")


def scan_live_ids(
    categories: list[dict[str, str]],
    base_url: str,
    timeout_s: int,
    retries: int,
) -> dict[str, str]:
    """
    Returns {id: url} from the live category scans.
    Writes raw/debug artifacts under TechLiquidators Listings/Raw/<Category>/...
    """
    out: dict[str, str] = {}
    for entry in categories:
        category_name = _sanitize_folder_name(entry.get("category", "Category"))
        url = str(entry.get("url", "")).strip()
        if not url:
            continue
        raw_dir = RAW_DIR / category_name
        raw_dir.mkdir(parents=True, exist_ok=True)
        raw_out_all, max_page = live_base.fetch_all_category_pages(
            url,
            raw_dir=raw_dir,
            timeout_s=timeout_s,
            retries=retries,
        )
        listings_out = raw_dir / "category_listings.txt"
        links_out = raw_dir / "category_links.txt"
        links_json_out = raw_dir / "category_links.json"
        pair_count = live_base.analyze_json(raw_out_all, listings_out, links_out, links_json_out, base_url=base_url)
        try:
            links = json.loads(links_json_out.read_text(encoding="utf-8"))
        except Exception:
            links = []
        if isinstance(links, list):
            for it in links:
                if not isinstance(it, dict):
                    continue
                listing_id = it.get("id")
                link = it.get("link")
                if not isinstance(listing_id, str) or not isinstance(link, str):
                    continue
                listing_id = listing_id.strip().upper()
                link = link.strip()
                if not listing_id or not link:
                    continue
                out[listing_id] = live_base._join_base_url(base_url, link)
        print(f"[SCAN] {category_name}: pages=0..{max(0, int(max_page))} pairs={pair_count}")
    return out


def create_detail_session(user_agent: str) -> requests.Session:
    sess = requests.Session()
    adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16, max_retries=0)
    sess.mount("https://", adapter)
    sess.mount("http://", adapter)
    sess.headers.update(
        {
            "User-Agent": user_agent,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "x-requested-with": "XMLHttpRequest",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "apiversion": "5",
            "Connection": "keep-alive",
        }
    )
    return sess


def prime_session(session: requests.Session, timeout_s: int) -> None:
    r = session.get(BASE_PRIME_URL, timeout=(min(10, timeout_s), timeout_s))
    try:
        if r.status_code != 200:
            raise RuntimeError(f"Prime failed: {r.status_code}")
    finally:
        r.close()


def fetch_detail(
    session: requests.Session,
    listing_id: str,
    timeout_s: int,
    retries: int,
    delay_range: tuple[float, float],
    session_state: RequestState | None = None,
) -> dict[str, Any] | None:
    url = BASE_DETAIL_API + listing_id
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            state = session_state or SESSION_STATE
            enforce_rate_limit(state)
            session.headers["User-Agent"] = random.choice(USER_AGENTS)
            session.headers["Accept-Language"] = random.choice(ACCEPT_LANGUAGE_OPTIONS)
            headers = {
                "accept": "application/json",
                "x-requested-with": "XMLHttpRequest",
                "referer": f"https://www.techliquidators.com/detail/{listing_id}",
                "User-Agent": session.headers["User-Agent"],
                "apiversion": "5",
            }
            r = session.get(url, headers=headers, timeout=(min(10, timeout_s), timeout_s))
            try:
                if r.status_code == 200:
                    data = r.json()
                    time.sleep(random.uniform(*delay_range))
                    if random.random() < 0.05:
                        time.sleep(random.uniform(3, 8))
                    return data
                if r.status_code == 404:
                    return None
                if r.status_code == 429:
                    retry_after = r.headers.get("Retry-After") or r.headers.get("retry-after") or "2"
                    try:
                        wait = float(retry_after)
                    except Exception:
                        wait = 2.0
                    wait = min(60.0, max(0.5, wait))
                    print(f"[429] {listing_id} waiting {wait:.1f}s")
                    time.sleep(wait)
                    continue
                if r.status_code in (500, 502, 503, 504):
                    backoff = min(30.0, 1.5 * (2 ** (attempt - 1)))
                    print(f"[HTTP {r.status_code}] {listing_id} backoff {backoff:.1f}s")
                    time.sleep(backoff)
                    continue
                raise RuntimeError(f"HTTP {r.status_code}")
            finally:
                r.close()
        except Exception as e:
            last_exc = e
            backoff = min(30.0, 1.5 * (2 ** (attempt - 1)))
            print(f"[ERROR] {listing_id}: {e} backoff {backoff:.1f}s")
            time.sleep(backoff)
        finally:
            state.requests_since_prime += 1
            if state.requests_since_prime >= state.prime_threshold:
                enforce_rate_limit(state)
                prime_session(session, timeout_s=timeout_s)
                state.requests_since_prime = 0
                state.prime_threshold = random.randint(50, 100)
    raise RuntimeError(f"Detail fetch failed after {retries} attempts for {listing_id}: {last_exc}") from last_exc


def extract_condition(detail: dict[str, Any]) -> str:
    try:
        title = detail["condition_detail"]["title"]
        if isinstance(title, str) and title.strip():
            return _sanitize_folder_name(title.replace("/", "-"))
    except Exception:
        pass
    return "Unknown"


def extract_category(detail: dict[str, Any]) -> str:
    try:
        top = detail.get("top_categories", {})
        if isinstance(top, dict):
            msrp = top.get("msrp")
            if isinstance(msrp, list) and msrp and isinstance(msrp[0], dict):
                name = msrp[0].get("name")
                if isinstance(name, str) and name.strip():
                    return _sanitize_folder_name(name.replace("/", "-"))
            qty = top.get("qty")
            if isinstance(qty, list) and qty and isinstance(qty[0], dict):
                name = qty[0].get("name")
                if isinstance(name, str) and name.strip():
                    return _sanitize_folder_name(name.replace("/", "-"))
    except Exception:
        pass
    return "Unknown"


def write_listing_jsons(listing_id: str, detail: dict[str, Any]) -> tuple[Path, Path | None, Path | None]:
    category = extract_category(detail)
    condition = extract_condition(detail)

    base_dir = ALL_DIR / category / condition / listing_id
    base_dir.mkdir(parents=True, exist_ok=True)

    (base_dir / f"{listing_id}_detail.json").write_text(json.dumps(detail, indent=2) + "\n", encoding="utf-8")

    auction = detail.get("auction")
    if isinstance(auction, dict):
        winbid = auction.get("winning_bid_amount_cents")
        has_winbid = isinstance(winbid, (int, float)) and float(winbid) > 0
        filename = "auction_WINBID.json" if has_winbid else "auction.json"
        (base_dir / filename).write_text(json.dumps(auction, indent=2) + "\n", encoding="utf-8")

    mark_changed(base_dir)

    active = detail.get("active_auction")
    live_dest: Path | None = None
    sold_dest: Path | None = None
    if active is True:
        live_dest = LIVE_DIR / category / condition / listing_id
        shutil.copytree(base_dir, live_dest, dirs_exist_ok=True)
        mark_changed(live_dest)
    elif active is False:
        sold_dest = SOLD_DIR / category / condition / listing_id
        shutil.copytree(base_dir, sold_dest, dirs_exist_ok=True)
        mark_changed(sold_dest)
    return base_dir, live_dest, sold_dest


def ids_to_process(
    *,
    ids_in_file: set[str],
    processed_ids: set[str],
    failed_ids: set[str],
    missing_ids: set[str],
) -> list[str]:
    todo = (ids_in_file | (failed_ids & ids_in_file)) - processed_ids - missing_ids
    return sorted([i for i in todo if i])


def run_loop(args: argparse.Namespace) -> int:
    global last_archive_date
    ensure_dirs()
    migrate_old_layout()
    if args.init_from_github:
        maybe_init_ids_from_github(timeout_s=args.timeout)
    print("[GITHUB] Initial DB sync...")
    sync_db_to_github()
    generate_db_toc_snapshot()
    sync_db_toc_to_github()

    categories: list[dict[str, str]]
    if args.categories_file:
        loaded = json.loads(Path(args.categories_file).read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            raise RuntimeError("--categories-file must be a JSON array")
        categories = [x for x in loaded if isinstance(x, dict)]
    else:
        categories = list(live_base.DEFAULT_CATEGORIES)

    sess = create_detail_session(args.user_agent)
    prime_session(sess, timeout_s=args.timeout)

    processed_ids = load_processed_ids()
    url_map: dict[str, str] = load_processed_map(PROCESSED_IDS_FILE)
    cleanup_id_complete_once(url_map)
    _append_id_set(ID_COMPLETE_FILE, processed_ids)
    update_id_complete_file(processed_ids, url_map)
    failed_ids = _load_id_set(FAILED_IDS_FILE)
    missing_ids = _load_id_set(MISSING_IDS_FILE)
    base_interval = args.scan_interval_s

    while True:
        cycle_started = time.time()
        jitter = random.uniform(-0.2, 0.2) * base_interval
        adjusted_interval = max(5, base_interval + jitter)
        deadline = cycle_started + adjusted_interval

        # 1) Check current ids.txt first (manual edits are immediately respected).
        ids_set = load_ids_file(IDS_FILE)
        write_ids_file(ids_set, IDS_FILE)

        # 2) Scan live categories and append new IDs (deduped by ID) into ids.txt.
        print(f"\n[{_now_utc_iso()}] scan starting")
        live_map = scan_live_ids(categories, base_url=args.base_url, timeout_s=args.timeout, retries=args.retries)
        url_map.update(live_map)
        new_items = compute_new_items(live_map, ids_set)
        if new_items:
            for it in new_items:
                ids_set.add(it.id)
                if it.url:
                    url_map[it.id] = it.url
            write_ids_file(ids_set, IDS_FILE)
            write_id_list_json(ids_set, url_map, ID_LIST_JSON)
            print(f"[IDS] added {len(new_items)} new live IDs to {IDS_FILE}")

        ids_in_file = set(ids_set)
        todo = ids_to_process(
            ids_in_file=ids_in_file,
            processed_ids=processed_ids,
            failed_ids=failed_ids,
            missing_ids=missing_ids,
        )

        if not todo:
            remaining = max(0.0, deadline - time.time())
            print("[DETAIL] nothing to do")
            print("[STATE] No pending IDs. Idle until next scan.")
            countdown_sleep(remaining)
            continue

        total_queue = len(todo)
        print(f"[DETAIL] queue={total_queue}")
        progress_next = time.time()
        current_id = ""
        processed_this_cycle: set[str] = set()
        failed_this_cycle: set[str] = set()
        missing_this_cycle: set[str] = set()
        toc_records_this_cycle: list[dict[str, Any]] = []

        ids_mtime = IDS_FILE.stat().st_mtime if IDS_FILE.exists() else 0.0
        next_reload_check = time.time() + max(0.5, float(args.ids_reload_s))

        for listing_id in todo:
            if time.time() >= deadline:
                break
            listing_id = listing_id.strip().upper()
            if not listing_id:
                continue
            if listing_id in processed_ids:
                print(f"[SKIP] {listing_id} already exists")
                continue
            if listing_id in missing_ids or listing_id in missing_this_cycle:
                continue

            current_id = listing_id
            # Mid-cooldown: if ids.txt changes, reload and extend queue so added IDs get processed immediately.
            if time.time() >= next_reload_check:
                next_reload_check = time.time() + max(0.5, float(args.ids_reload_s))
                try:
                    new_mtime = IDS_FILE.stat().st_mtime
                except Exception:
                    new_mtime = ids_mtime
                if new_mtime != ids_mtime:
                    ids_mtime = new_mtime
                    ids_set = load_ids_file(IDS_FILE)
                    write_ids_file(ids_set, IDS_FILE)
                    write_id_list_json(ids_set, url_map, ID_LIST_JSON)
                    ids_in_file = set(ids_set)
                    extra = ids_to_process(
                        ids_in_file=ids_in_file,
                        processed_ids=processed_ids | processed_this_cycle,
                        failed_ids=failed_ids | failed_this_cycle,
                        missing_ids=missing_ids | missing_this_cycle,
                    )
                    extra = [x for x in extra if x not in todo]
                    if extra:
                        print(f"[IDS] detected edit; adding {len(extra)} IDs to queue")
                        todo.extend(extra)

            try:
                detail = fetch_detail(
                    sess,
                    listing_id,
                    timeout_s=args.timeout,
                    retries=args.detail_retries,
                    delay_range=(args.delay_min_s, args.delay_max_s),
                )
                if detail is None:
                    missing_this_cycle.add(listing_id)
                    continue
                if (ALL_DIR / extract_category(detail) / extract_condition(detail) / listing_id).exists():
                    print(f"[SKIP] {listing_id} already exists")
                    processed_ids.add(listing_id)
                    continue
                base_dir, live_dir, sold_dir = write_listing_jsons(listing_id, detail)
                toc_records_this_cycle.append(
                    build_db_toc_record(
                        listing_id=listing_id,
                        detail=detail,
                        base_dir=base_dir,
                        live_dir=live_dir,
                        sold_dir=sold_dir,
                    )
                )
                processed_this_cycle.add(listing_id)
                if listing_id not in url_map:
                    url_map[listing_id] = _default_listing_url(listing_id)
                if listing_id in failed_ids:
                    failed_ids.discard(listing_id)
            except Exception as e:
                print(f"[DETAIL FAILED] {listing_id}: {e}")
                failed_this_cycle.add(listing_id)

            now = time.time()
            if now >= progress_next:
                completed = (
                    len(processed_this_cycle)
                    + len(failed_this_cycle)
                    + len(missing_this_cycle)
                )
                pct = (completed / total_queue * 100) if total_queue else 100.0
                print(
                    f"\r[PROGRESS] {completed}/{total_queue} ({pct:.1f}%) | current: {current_id}",
                    end="",
                    flush=True,
                )
                progress_next = now + 0.5

        if processed_this_cycle:
            processed_ids |= processed_this_cycle
            _append_id_set(ID_COMPLETE_FILE, processed_this_cycle)
            update_id_complete_file(processed_this_cycle, url_map)
            append_db_toc_records(toc_records_this_cycle)
            sync_db_toc_to_github()

        print(f"\n[DETAIL] completed {total_queue} IDs")
        print("[STATE] All details fetched. Entering idle until next scan.")
        if failed_this_cycle:
            failed_ids |= failed_this_cycle
            _append_id_set(FAILED_IDS_FILE, failed_this_cycle)

        if missing_this_cycle:
            missing_ids |= missing_this_cycle
            _append_id_set(MISSING_IDS_FILE, missing_this_cycle)

        remaining = max(0.0, deadline - time.time())
        if remaining > 0:
            print("[STATE] Cycle complete. Waiting for next scan.")
            countdown_sleep(remaining)

        today = datetime.utcnow().date()
        if today != last_archive_date:
            zip_path = create_daily_archive()
            upload_archive_to_github(zip_path)
            last_archive_date = today

        sync_db_to_github()
        generate_db_toc_snapshot()
        sync_db_toc_to_github()


def main(argv: list[str] | None = None) -> int:
    os.chdir(Path(__file__).resolve().parent)
    if not GITHUB_REPO or not GITHUB_TOKEN:
        raise RuntimeError("GitHub config not set")
    global DEFAULT_BRANCH
    DEFAULT_BRANCH = get_default_branch()
    parser = argparse.ArgumentParser(
        description="Always-on TechLiquidators logger: uses ids.txt as the source of truth, scans live listings, and uses cooldown time to fetch /api/detail JSONs."
    )
    parser.add_argument("--categories-file", default="", help="Optional JSON file: [{\"category\":\"...\",\"url\":\"...\"}, ...].")
    parser.add_argument("--base-url", default="https://www.techliquidators.com")
    parser.add_argument("--timeout", type=int, default=60)
    parser.add_argument("--retries", type=int, default=3, help="Retries for category page fetches.")
    parser.add_argument("--detail-retries", type=int, default=3, help="Retries per /api/detail/{ID} fetch.")
    parser.add_argument("--scan-interval-s", type=int, default=600, help="Seconds between live scans (default: 600).")
    parser.add_argument("--delay-min-s", type=float, default=0.8, help="Min sleep after a successful detail fetch.")
    parser.add_argument("--delay-max-s", type=float, default=2.5, help="Max sleep after a successful detail fetch.")
    parser.add_argument("--ids-reload-s", type=float, default=3.0, help="How often to check for manual edits to ids.txt (seconds).")
    parser.add_argument(
        "--init-from-github",
        action="store_true",
        help="Bootstrap ids.txt from GitHub (uses TL_GITHUB_IDS_URL or TL_GITHUB_IDS_PATH), then continue appending locally.",
    )
    parser.add_argument(
        "--user-agent",
        default="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/146.0.0.0 Safari/537.36",
    )
    args = parser.parse_args(argv)

    if args.delay_min_s < 0 or args.delay_max_s < 0 or args.delay_max_s < args.delay_min_s:
        raise RuntimeError("--delay-min-s/--delay-max-s must be non-negative, and max >= min")
    if args.ids_reload_s < 0:
        raise RuntimeError("--ids-reload-s must be >= 0")

    run_loop(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
