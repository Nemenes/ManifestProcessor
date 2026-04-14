from __future__ import annotations

import argparse
import base64
import json
import os
import random
import re
import shutil
import time
import zipfile
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Deque
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import requests
from requests.adapters import HTTPAdapter

# ========================
# GITHUB CONFIG
# ========================
GITHUB_REPO = os.environ.get("TL_GITHUB_REPO", "Nemenes/ManifestProcessor").strip()
GITHUB_TOKEN = os.environ.get("TL_GITHUB_TOKEN", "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").strip()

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
ERROR_IDS_FILE = ROOT / "error_ids.txt"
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
IDS_REPO_PATH = f"{ROOT.as_posix()}/ids.txt"
ID_LIST_REPO_PATH = f"{ROOT.as_posix()}/id_list.json"
PROCESSED_IDS_REPO_PATH = f"{ROOT.as_posix()}/processed_ids.txt"
FAILED_IDS_REPO_PATH = f"{ROOT.as_posix()}/failed_ids.txt"
MISSING_IDS_REPO_PATH = f"{ROOT.as_posix()}/missing_ids.txt"
ERROR_IDS_REPO_PATH = f"{ROOT.as_posix()}/error_ids.txt"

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

DEFAULT_CATEGORIES = [
    {
        "category": "Computer Accessories",
        "url": "https://www.techliquidators.com/lots/search/?category=Computer%20Accessories&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "PC Gaming Accessories",
        "url": "https://www.techliquidators.com/lots/search/?category=PC%20Gaming%20Accessories&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Tablets",
        "url": "https://www.techliquidators.com/lots/search/?category=Tablets&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Monitors",
        "url": "https://www.techliquidators.com/lots/search/?category=Monitors&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Laptops",
        "url": "https://www.techliquidators.com/lots/search/?category=Laptops&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Printers & Scanners",
        "url": "https://www.techliquidators.com/lots/search/?category=Printers%20%26%20Scanners&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Tablet Accessories",
        "url": "https://www.techliquidators.com/lots/search/?category=Tablet%20Accessories&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Desktops",
        "url": "https://www.techliquidators.com/lots/search/?category=Desktops&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Projectors and Screens",
        "url": "https://www.techliquidators.com/lots/search/?category=Projectors%20and%20Screens&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Graphics Cards",
        "url": "https://www.techliquidators.com/lots/search/?category=Graphics%20Cards&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
    {
        "category": "Routers & Networking",
        "url": "https://www.techliquidators.com/lots/search/?category=Routers%20%26%20Networking&sort_field=auction_ends_at&sort_direction=asc&condition%5B%5D=Uninspected%20Returns",
    },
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
DEFAULT_BRANCH = "main"

github_cycle_stats: dict[str, int] = {}
github_session_stats: dict[str, int] = {}


def _reset_github_cycle_stats() -> None:
    global github_cycle_stats
    github_cycle_stats = {}


def _github_stat_add(key: str, value: int = 1) -> None:
    github_cycle_stats[key] = int(github_cycle_stats.get(key, 0)) + int(value)
    github_session_stats[key] = int(github_session_stats.get(key, 0)) + int(value)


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


def parse_id_set_text(text: str) -> set[str]:
    ids: set[str] = set()
    for line in text.splitlines():
        parsed = _parse_id_line(line)
        if not parsed:
            continue
        if parsed.id:
            ids.add(parsed.id)
    return ids


def parse_id_url_map_text(text: str) -> dict[str, str]:
    m: dict[str, str] = {}
    for line in text.splitlines():
        if "|" not in line:
            continue
        left, right = line.split("|", 1)
        lid = left.strip().upper()
        url = right.strip()
        if lid and url and (lid not in m or not m[lid]):
            m[lid] = url
    return m


def merge_id_url_maps(preferred: dict[str, str], fallback: dict[str, str]) -> dict[str, str]:
    """
    Merge two ID->URL maps while preserving URLs from `preferred`.
    """
    merged: dict[str, str] = {}
    for lid, url in preferred.items():
        lid_norm = lid.strip().upper()
        if lid_norm and isinstance(url, str) and url.strip():
            merged[lid_norm] = url.strip()
    for lid, url in fallback.items():
        lid_norm = lid.strip().upper()
        if lid_norm and isinstance(url, str) and url.strip() and lid_norm not in merged:
            merged[lid_norm] = url.strip()
    return merged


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
    """
    Return IDs that have a saved detail JSON in the All/ DB.

    Uses the on-disk layout:
      History_All_JSON/All/<category>/<condition>/<ID>/<ID>_detail.json
    """
    if not ALL_DIR.exists():
        return set()
    ids: set[str] = set()
    for detail_path in ALL_DIR.rglob("*_detail.json"):
        try:
            rel = detail_path.relative_to(HISTORY_DIR)
            parts = rel.as_posix().split("/")
            if len(parts) >= 4:
                lid = parts[3].strip().upper()
                if lid:
                    ids.add(lid)
        except Exception:
            continue
    return ids


def load_local_listing_state_map() -> dict[str, bool | None]:
    """
    Return current local listing state by ID from All/*_detail.json.
    Values: True (live), False (sold), None (unknown/malformed).
    """
    out: dict[str, bool | None] = {}
    if not ALL_DIR.exists():
        return out
    for detail_path in ALL_DIR.rglob("*_detail.json"):
        try:
            rel = detail_path.relative_to(HISTORY_DIR)
            parts = rel.as_posix().split("/")
            if len(parts) < 5:
                continue
            listing_id = parts[3].strip().upper()
            if not listing_id:
                continue
            detail = json.loads(detail_path.read_text(encoding="utf-8"))
            active = detail.get("active_auction") if isinstance(detail, dict) else None
            out[listing_id] = active if isinstance(active, bool) else None
        except Exception:
            continue
    return out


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


def bootstrap_lists_from_github(timeout_s: int) -> dict[str, str]:
    """
    Pull ID/list metadata from GitHub and merge into local files.

    GitHub is treated as the primary storage; merge is append-only (no removals).
    Returns an updated URL map (ID -> URL) merged from processed_ids sources.
    """
    local_url_map = load_processed_map(PROCESSED_IDS_FILE)
    url_map: dict[str, str] = dict(local_url_map)

    # ids.txt
    remote_ids_text = github_get_file_text(IDS_REPO_PATH)
    if remote_ids_text:
        remote_ids = parse_id_set_text(remote_ids_text)
        if remote_ids:
            local_ids = load_ids_file(IDS_FILE)
            merged = local_ids | remote_ids
            if merged != local_ids:
                write_ids_file(merged, IDS_FILE)

    # processed_ids.txt (ID | URL)
    remote_processed_text = github_get_file_text(PROCESSED_IDS_REPO_PATH)
    if remote_processed_text:
        remote_map = parse_id_url_map_text(remote_processed_text)
        if remote_map:
            merged_map = merge_id_url_maps(remote_map, url_map)
            if merged_map != url_map:
                url_map = merged_map
                content = "\n".join(f"{k} | {v}" for k, v in sorted(url_map.items()) if k and v) + "\n"
                _atomic_write_text(PROCESSED_IDS_FILE, content, encoding="utf-8")

    # id_complete.txt (remote source of truth for completed IDs)
    remote_complete_text = github_get_file_text(ID_COMPLETE_REPO_PATH)
    if remote_complete_text:
        complete_map = parse_id_url_map_text(remote_complete_text)
        if complete_map:
            ids_set = load_ids_file(IDS_FILE)
            merged_ids = ids_set | set(complete_map.keys())
            if merged_ids != ids_set:
                write_ids_file(merged_ids, IDS_FILE)
            # Prefer remote URL mappings where present.
            url_map = merge_id_url_maps(complete_map, url_map)

    # failed/missing/error lists (ID-only; tolerate "ID | ..." too)
    for local_path, repo_path in (
        (FAILED_IDS_FILE, FAILED_IDS_REPO_PATH),
        (MISSING_IDS_FILE, MISSING_IDS_REPO_PATH),
        (ERROR_IDS_FILE, ERROR_IDS_REPO_PATH),
    ):
        remote_text = github_get_file_text(repo_path)
        if not remote_text:
            continue
        remote_ids = parse_id_set_text(remote_text)
        if remote_ids:
            _append_id_set(local_path, remote_ids)

    # Keep id_list.json locally consistent with ids.txt + url_map.
    ids_set = load_ids_file(IDS_FILE)
    if ids_set:
        write_id_list_json(ids_set, url_map, ID_LIST_JSON)

    _ = timeout_s  # reserved; github_* currently uses fixed timeouts
    return url_map


def write_processed_ids_file(processed_ids: set[str], url_map: dict[str, str]) -> None:
    lines: list[str] = []
    for lid in sorted({x.strip().upper() for x in processed_ids if x and x.strip()}):
        url = url_map.get(lid) or _default_listing_url(lid)
        if url:
            lines.append(f"{lid} | {url}")
    _atomic_write_text(PROCESSED_IDS_FILE, ("\n".join(lines) + ("\n" if lines else "")), encoding="utf-8")


def sync_lists_to_github(*, url_map: dict[str, str], processed_ids: set[str] | None = None) -> None:
    """
    Push list files to GitHub using append-only merges.
    Remote content is never deleted; local content is merged in.
    """
    ids_local = load_ids_file(IDS_FILE)
    ids_remote = parse_id_set_text(github_get_file_text(IDS_REPO_PATH) or "")
    ids_merged = ids_local | ids_remote
    if ids_merged:
        write_ids_file(ids_merged, IDS_FILE)
        github_upsert_file(IDS_REPO_PATH, IDS_FILE.read_bytes(), message="sync ids.txt (append-only)")

    processed_remote_map = parse_id_url_map_text(github_get_file_text(PROCESSED_IDS_REPO_PATH) or "")
    local_processed_map = load_processed_map(PROCESSED_IDS_FILE)
    if processed_ids is not None:
        for lid in processed_ids:
            lid_norm = lid.strip().upper()
            if not lid_norm:
                continue
            url = url_map.get(lid_norm) or local_processed_map.get(lid_norm) or _default_listing_url(lid_norm)
            local_processed_map[lid_norm] = url
    processed_merged_map = merge_id_url_maps(processed_remote_map, local_processed_map)
    if processed_merged_map:
        content = "\n".join(f"{k} | {v}" for k, v in sorted(processed_merged_map.items())) + "\n"
        _atomic_write_text(PROCESSED_IDS_FILE, content, encoding="utf-8")
        github_upsert_file(PROCESSED_IDS_REPO_PATH, PROCESSED_IDS_FILE.read_bytes(), message="sync processed_ids.txt (append-only)")

    # Keep id_list.json aligned to the merged ids + merged URL map.
    final_map = merge_id_url_maps(processed_merged_map, url_map)
    if ids_merged:
        write_id_list_json(ids_merged, final_map, ID_LIST_JSON)
        github_upsert_file(ID_LIST_REPO_PATH, ID_LIST_JSON.read_bytes(), message="sync id_list.json")

    for local_path, repo_path, label in (
        (FAILED_IDS_FILE, FAILED_IDS_REPO_PATH, "failed_ids"),
        (MISSING_IDS_FILE, MISSING_IDS_REPO_PATH, "missing_ids"),
        (ERROR_IDS_FILE, ERROR_IDS_REPO_PATH, "error_ids"),
    ):
        local_ids = _load_id_set(local_path)
        remote_ids = parse_id_set_text(github_get_file_text(repo_path) or "")
        merged_ids = local_ids | remote_ids
        if not merged_ids:
            continue
        _atomic_write_text(local_path, "\n".join(sorted(merged_ids)) + "\n", encoding="utf-8")
        github_upsert_file(repo_path, local_path.read_bytes(), message=f"sync {label}.txt (append-only)")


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
            api_path = os.environ.get("TL_GITHUB_IDS_PATH", "").strip() or IDS_REPO_PATH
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


def github_get_file_text(path: str) -> str | None:
    resp = github_get_file(path)
    if not (isinstance(resp, dict) and "content" in resp):
        return None
    try:
        return base64.b64decode(resp["content"]).decode("utf-8", errors="replace")
    except Exception:
        return None


def github_upsert_file(path: str, content_bytes: bytes, message: str) -> bool:
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return False
    _github_stat_add("github_upsert_attempts", 1)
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
        _github_stat_add("github_upsert_success", 1)
        return True
    print(f"[GITHUB] failed {path}: {r.status_code}")
    _github_stat_add("github_upsert_failed", 1)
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
            _github_stat_add("db_toc_synced", 1)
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


def _format_bytes(n: int) -> str:
    try:
        n = int(n)
    except Exception:
        return "0 B"
    if n < 0:
        n = 0
    units = ["B", "KB", "MB", "GB", "TB"]
    value = float(n)
    unit = units[0]
    for u in units[1:]:
        if value < 1024.0:
            break
        value /= 1024.0
        unit = u
    if unit == "B":
        return f"{int(value)} {unit}"
    return f"{value:.1f} {unit}"


def _collect_db_id_set() -> set[str]:
    state_roots: dict[str, Path] = {
        "All": ALL_DIR,
        "Live": LIVE_DIR,
        "Sold": SOLD_DIR,
    }
    ids: set[str] = set()
    for root in state_roots.values():
        if not root.exists():
            continue
        for detail_path in root.rglob("*_detail.json"):
            try:
                rel = detail_path.relative_to(HISTORY_DIR)
                parts = rel.as_posix().split("/")
                if len(parts) >= 4:
                    lid = parts[3].strip().upper()
                    if lid:
                        ids.add(lid)
            except Exception:
                continue
    return ids


def collect_db_stats() -> dict[str, Any]:
    """
    Lightweight DB statistics for console output (does not parse JSON contents).

    Counts only `*_detail.json` files and extracts IDs from the folder layout:
      <State>/<Category>/<Condition>/<ID>/<ID>_detail.json
    """
    state_roots: dict[str, Path] = {
        "All": ALL_DIR,
        "Live": LIVE_DIR,
        "Sold": SOLD_DIR,
    }

    state_ids: dict[str, set[str]] = {"All": set(), "Live": set(), "Sold": set()}
    state_detail_files: dict[str, int] = {"All": 0, "Live": 0, "Sold": 0}
    total_detail_bytes = 0

    for state, root in state_roots.items():
        if not root.exists():
            continue
        for detail_path in root.rglob("*_detail.json"):
            state_detail_files[state] = state_detail_files.get(state, 0) + 1
            try:
                total_detail_bytes += detail_path.stat().st_size
            except Exception:
                pass
            try:
                rel = detail_path.relative_to(HISTORY_DIR)
                parts = rel.as_posix().split("/")
                if len(parts) >= 4:
                    lid = parts[3].strip().upper()
                    if lid:
                        state_ids[state].add(lid)
            except Exception:
                continue

    union_ids: set[str] = set()
    for s in ("All", "Live", "Sold"):
        union_ids |= state_ids.get(s, set())

    return {
        "unique_ids": len(union_ids),
        "by_state_unique_ids": {k: len(v) for k, v in state_ids.items()},
        "detail_files": dict(state_detail_files),
        "detail_bytes": int(total_detail_bytes),
        "state_ids": state_ids,
        "generated_at": _now_utc_iso(),
    }


def print_db_stats() -> None:
    stats = collect_db_stats()
    remote_complete_text = github_get_file_text(ID_COMPLETE_REPO_PATH) or ""
    complete_ids = parse_id_set_text(remote_complete_text) if remote_complete_text else _load_id_set(ID_COMPLETE_FILE)
    error_ids = _load_id_set(ERROR_IDS_FILE)
    missing_ids = _load_id_set(MISSING_IDS_FILE)
    by_state = stats.get("by_state_unique_ids") if isinstance(stats, dict) else {}
    detail_files = stats.get("detail_files") if isinstance(stats, dict) else {}
    state_ids = stats.get("state_ids") if isinstance(stats, dict) else {}
    try:
        unique_ids = int(stats.get("unique_ids", 0)) if isinstance(stats, dict) else 0
    except Exception:
        unique_ids = 0
    bytes_s = _format_bytes(int(stats.get("detail_bytes", 0))) if isinstance(stats, dict) else "0 B"
    a = by_state.get("All", 0) if isinstance(by_state, dict) else 0
    l = by_state.get("Live", 0) if isinstance(by_state, dict) else 0
    s = by_state.get("Sold", 0) if isinstance(by_state, dict) else 0
    af = detail_files.get("All", 0) if isinstance(detail_files, dict) else 0
    lf = detail_files.get("Live", 0) if isinstance(detail_files, dict) else 0
    sf = detail_files.get("Sold", 0) if isinstance(detail_files, dict) else 0
    all_ids = state_ids.get("All", set()) if isinstance(state_ids, dict) else set()
    live_ids = state_ids.get("Live", set()) if isinstance(state_ids, dict) else set()
    sold_ids = state_ids.get("Sold", set()) if isinstance(state_ids, dict) else set()
    if not isinstance(all_ids, set):
        all_ids = set()
    if not isinstance(live_ids, set):
        live_ids = set()
    if not isinstance(sold_ids, set):
        sold_ids = set()

    overlap_live_sold = len(live_ids & sold_ids)
    complete_in_db = len(complete_ids & all_ids)
    complete_not_in_db = len(complete_ids - all_ids)
    missing_unresolved = len(missing_ids - all_ids - complete_ids)
    missing_now_in_db = len(missing_ids & all_ids)
    error_unresolved = len(error_ids - all_ids - complete_ids)
    error_now_in_db = len(error_ids & all_ids)

    print(
        f"[DB] unique_ids={unique_ids} | by_state(All/Live/Sold)={a}/{l}/{s} | overlap_live_and_sold={overlap_live_sold} | detail_files(All/Live/Sold)={af}/{lf}/{sf} | detail_size={bytes_s}"
    )
    print(
        f"[DB LISTS] complete(remote)={len(complete_ids)} | complete_in_db={complete_in_db} | complete_not_in_db={complete_not_in_db}"
    )
    print(
        f"[DB LISTS] missing(total)={len(missing_ids)} | missing_unresolved={missing_unresolved} | missing_now_in_db={missing_now_in_db}"
    )
    print(
        f"[DB LISTS] error(total)={len(error_ids)} | error_unresolved={error_unresolved} | error_now_in_db={error_now_in_db}"
    )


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
    _github_stat_add("github_put_attempts", 1)
    url = github_api_url(path)
    headers = {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
    }
    existing = github_get_file(path)
    if existing:
        _github_stat_add("github_put_skipped_exists", 1)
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
        _github_stat_add("github_put_success", 1)
        return True
    print(f"[GITHUB] failed {path}: {r.status_code}")
    _github_stat_add("github_put_failed", 1)
    return False


def update_id_complete_file(new_ids: set[str], url_lookup: dict[str, str]) -> None:
    """
    Append-only merge into GitHub id_complete.txt.
    GitHub content is source-of-truth; local can only add missing ID|URL pairs.
    """
    if not new_ids:
        return
    remote_text = github_get_file_text(ID_COMPLETE_REPO_PATH) or ""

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
    for lid in new_ids:
        lid = lid.strip().upper()
        if not lid:
            continue
        url = (url_lookup.get(lid) or "").strip()
        if not url and ID_COMPLETE_FILE.exists():
            local_map = load_id_map(ID_COMPLETE_FILE)
            maybe_local = local_map.get(lid)
            if isinstance(maybe_local, str):
                url = maybe_local.strip()
        if not url:
            url = _default_listing_url(lid)
        if not url:
            continue
        if lid not in merged or not merged[lid]:
            merged[lid] = url

    if not merged:
        return
    content = "\n".join(f"{k} | {v}" for k, v in sorted(merged.items())) + "\n"
    if github_upsert_file(ID_COMPLETE_REPO_PATH, content.encode("utf-8"), message="append id_complete.txt"):
        _atomic_write_text(ID_COMPLETE_FILE, content, encoding="utf-8")


def reconcile_orphan_id_complete_ids(url_lookup: dict[str, str]) -> set[str]:
    """
    If id_complete.txt contains IDs that have no corresponding DB detail JSON,
    treat them as errors:
      - add to error_ids.txt (keeps IDs, noted as not working)
      - add to missing_ids.txt (skip future processing)
      - remove from id_complete.txt (so it doesn't count as "complete")

    Returns the set of IDs moved.
    """
    db_ids = _collect_db_id_set()

    # Prefer remote id_complete, fall back to local.
    remote_text = ""
    remote = github_get_file(ID_COMPLETE_REPO_PATH)
    if isinstance(remote, dict) and "content" in remote:
        try:
            remote_text = base64.b64decode(remote["content"]).decode("utf-8", errors="replace")
        except Exception:
            remote_text = ""

    complete_map = parse_id_url_map_text(remote_text) if remote_text else load_id_map(ID_COMPLETE_FILE)
    complete_ids = set(complete_map.keys())
    orphan_ids = {lid for lid in complete_ids if lid not in db_ids}
    if not orphan_ids:
        return set()

    _append_id_set(ERROR_IDS_FILE, orphan_ids)
    _append_id_set(MISSING_IDS_FILE, orphan_ids)

    # Rewrite id_complete without orphans (local + GitHub).
    kept_lines = [f"{lid} | {url}" for lid, url in sorted(complete_map.items()) if lid not in orphan_ids and url]
    new_text = ("\n".join(kept_lines) + "\n") if kept_lines else ""
    _atomic_write_text(ID_COMPLETE_FILE, new_text, encoding="utf-8")
    github_upsert_file(ID_COMPLETE_REPO_PATH, new_text.encode("utf-8"), message="prune id_complete.txt (move orphan IDs to error_ids.txt)")

    # Push the updated error/missing lists too (append-only sets).
    github_upsert_file(
        ERROR_IDS_REPO_PATH,
        ("\n".join(sorted(_load_id_set(ERROR_IDS_FILE))) + "\n").encode("utf-8"),
        message="update error_ids.txt",
    )
    github_upsert_file(
        MISSING_IDS_REPO_PATH,
        ("\n".join(sorted(_load_id_set(MISSING_IDS_FILE))) + "\n").encode("utf-8"),
        message="update missing_ids.txt",
    )

    # Seed URL lookup with any URLs we still have on hand.
    for lid in orphan_ids:
        url = complete_map.get(lid) or ""
        if url and lid not in url_lookup:
            url_lookup[lid] = url

    print(f"[ID_COMPLETE] moved {len(orphan_ids)} IDs to error_ids.txt (not in DB)")
    return orphan_ids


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
    _github_stat_add("db_sync_candidates", len(to_sync))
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
    _github_stat_add("db_files_uploaded", uploaded)
    return remote_db_paths


def sync_db_from_github(max_downloads: int | None = None) -> int:
    """
    Append-only pull from GitHub: download any remote db/ JSONs missing locally.

    Does not overwrite existing local files.
    """
    token = GITHUB_TOKEN.strip()
    repo = GITHUB_REPO.strip()
    if not token or not repo:
        return 0

    remote_db_paths = fetch_github_db_tree()
    missing: list[str] = []
    for repo_path in sorted(remote_db_paths):
        if not repo_path.startswith(f"{GITHUB_DB_PATH}/"):
            continue
        if not repo_path.endswith(".json"):
            continue
        rel = repo_path[len(f"{GITHUB_DB_PATH}/") :]
        local_path = HISTORY_DIR / Path(rel)
        if not local_path.exists():
            missing.append(repo_path)

    if not missing:
        return 0

    _github_stat_add("db_files_missing_local", len(missing))
    downloaded = 0
    for repo_path in missing:
        if max_downloads is not None and downloaded >= max_downloads:
            break
        resp = github_get_file(repo_path)
        if not (isinstance(resp, dict) and "content" in resp):
            continue
        try:
            data = base64.b64decode(resp["content"])
        except Exception:
            continue
        rel = repo_path[len(f"{GITHUB_DB_PATH}/") :]
        local_path = HISTORY_DIR / Path(rel)
        try:
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(data)
            downloaded += 1
            _github_stat_add("db_files_downloaded", 1)
        except Exception as e:
            print(f"[GITHUB] download failed {repo_path}: {e}")

    if downloaded:
        print(f"[GITHUB] downloaded {downloaded} missing DB files")
    if max_downloads is not None and downloaded < len(missing) and downloaded >= max_downloads:
        print(f"[GITHUB] download capped at {max_downloads}; remaining={len(missing) - downloaded}")
    return downloaded


def create_daily_archive() -> Path:
    today_str = datetime.utcnow().date().isoformat()
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    zip_path = ARCHIVE_DIR / f"{today_str}.zip"
    if zip_path.exists():
        print(f"[ARCHIVE] already exists, skipping")
        return zip_path

    with zipfile.ZipFile(zip_path, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        if HISTORY_DIR.exists():
            for p in HISTORY_DIR.rglob("*"):
                if p.is_file():
                    arcname = Path("History_All_JSON") / p.relative_to(HISTORY_DIR)
                    zf.write(p, arcname.as_posix())
        if DB_TOC_DIR.exists():
            for p in DB_TOC_DIR.rglob("*"):
                if p.is_file():
                    arcname = Path("db_toc") / p.relative_to(DB_TOC_DIR)
                    zf.write(p, arcname.as_posix())
        if DB_TOC_SNAPSHOT_FILE.exists() and DB_TOC_SNAPSHOT_FILE.is_file():
            zf.write(DB_TOC_SNAPSHOT_FILE, DB_TOC_SNAPSHOT_FILE.name)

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
        _github_stat_add("archives_upload_skipped_exists", 1)
        return
    if github_put_file(repo_path, zip_path.read_bytes(), message=f"archive {zip_path.name}"):
        print(f"[ARCHIVE] uploaded to GitHub")
        _github_stat_add("archives_uploaded", 1)


def fetch_github_prefix_tree(prefix: str) -> set[str]:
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
        out: set[str] = set()
        prefix_norm = prefix.rstrip("/") + "/"
        for entry in tree:
            if not isinstance(entry, dict):
                continue
            if entry.get("type") != "blob":
                continue
            path = entry.get("path")
            if isinstance(path, str) and path.startswith(prefix_norm):
                out.add(path)
        return out
    finally:
        r.close()


def sync_archives_from_github() -> int:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    remote_paths = fetch_github_prefix_tree(GITHUB_ARCHIVE_PATH)
    downloaded = 0
    for repo_path in sorted(remote_paths):
        rel = repo_path[len(f"{GITHUB_ARCHIVE_PATH}/") :]
        local_path = ARCHIVE_DIR / rel
        if local_path.exists():
            continue
        resp = github_get_file(repo_path)
        if not (isinstance(resp, dict) and "content" in resp):
            continue
        try:
            data = base64.b64decode(resp["content"])
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_bytes(data)
            downloaded += 1
            _github_stat_add("archives_downloaded", 1)
        except Exception:
            continue
    if downloaded:
        print(f"[ARCHIVE] downloaded {downloaded} missing archive(s) from GitHub")
    return downloaded


def sync_archives_to_github() -> int:
    ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    remote_paths = fetch_github_prefix_tree(GITHUB_ARCHIVE_PATH)
    uploaded = 0
    for local_path in sorted(ARCHIVE_DIR.rglob("*.zip")):
        rel = local_path.relative_to(ARCHIVE_DIR).as_posix()
        repo_path = f"{GITHUB_ARCHIVE_PATH}/{rel}"
        if repo_path in remote_paths:
            continue
        if github_put_file(repo_path, local_path.read_bytes(), message=f"archive {local_path.name}"):
            uploaded += 1
            _github_stat_add("archives_uploaded", 1)
    if uploaded:
        print(f"[ARCHIVE] uploaded {uploaded} archive(s) to GitHub")
    return uploaded


def sync_archives_bidirectional() -> None:
    sync_archives_from_github()
    sync_archives_to_github()


_HTML_PAGE_NUM_RE = re.compile(r'page-link--direct[^>]*>\s*(\d+)\s*<', re.IGNORECASE)
_HTML_DETAIL_HREF_RE = re.compile(r'href=[\"\'](/detail/[^\"\'\\s>]+)[\"\']', re.IGNORECASE)


def _join_base_url(base_url: str, href_or_url: str) -> str:
    base_url = base_url.rstrip("/")
    href_or_url = href_or_url.strip()
    if href_or_url.startswith("http://") or href_or_url.startswith("https://"):
        return href_or_url
    if not href_or_url.startswith("/"):
        href_or_url = "/" + href_or_url
    return f"{base_url}{href_or_url}"


def _set_query_param(url: str, key: str, value: str) -> str:
    parsed = urlparse(url)
    query_pairs = [(k, v) for (k, v) in parse_qsl(parsed.query, keep_blank_values=True) if k != key]
    query_pairs.append((key, value))
    new_query = urlencode(query_pairs, doseq=True)
    return urlunparse(parsed._replace(query=new_query))


def _try_int(value: Any) -> int | None:
    try:
        if value is None or isinstance(value, bool):
            return None
        return int(value)
    except Exception:
        return None


def _detect_max_page_index(payload_or_html: Any) -> int:
    if isinstance(payload_or_html, dict):
        max_page = _try_int(payload_or_html.get("max_page"))
        if max_page is not None:
            return max_page
    if isinstance(payload_or_html, str):
        nums = [int(x) for x in _HTML_PAGE_NUM_RE.findall(payload_or_html)]
        if nums:
            return max(0, max(nums) - 1)
    return 0


def _extract_pairs_from_html(html: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for href in _HTML_DETAIL_HREF_RE.findall(html):
        m = re.search(r"/detail/([^/]+)/", href, re.IGNORECASE)
        if not m:
            continue
        listing_id = m.group(1).strip().upper()
        if listing_id:
            pairs.append((listing_id, href))
    return pairs


def _iter_name_path_pairs(value: Any):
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


def fetch_url(url: str, timeout_s: int, retries: int) -> str:
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, timeout=(min(10, timeout_s), timeout_s))
            try:
                if r.status_code in (429, 500, 502, 503, 504):
                    if attempt < retries:
                        retry_after = r.headers.get("Retry-After") or r.headers.get("retry-after") or ""
                        try:
                            wait = float(retry_after) if retry_after else (0.75 * (2 ** (attempt - 1)))
                        except Exception:
                            wait = 0.75 * (2 ** (attempt - 1))
                        time.sleep(min(10.0, max(0.25, wait)))
                        continue
                r.raise_for_status()
                return r.text
            finally:
                r.close()
        except Exception as e:
            last_exc = e
            if attempt >= retries:
                break
            time.sleep(min(10.0, 0.75 * (2 ** (attempt - 1))))
    raise RuntimeError(f"GET failed after {retries} attempts: {url} ({last_exc})") from last_exc


def fetch_all_category_pages(url: str, raw_dir: Path, timeout_s: int, retries: int) -> tuple[Path, int]:
    raw_dir.mkdir(parents=True, exist_ok=True)
    page0_url = _set_query_param(url, "page", "0")
    try:
        page0_text = fetch_url(page0_url, timeout_s=timeout_s, retries=retries)
        used_page0_url = page0_url
    except Exception:
        page0_text = fetch_url(url, timeout_s=timeout_s, retries=retries)
        used_page0_url = url

    (raw_dir / "category_raw.txt").write_text(page0_text, encoding="utf-8")
    is_json = page0_text.lstrip().startswith(("{", "["))

    if is_json:
        page0_payload = json.loads(page0_text)
        max_page_index = _detect_max_page_index(page0_payload)
        pages: list[Any] = [page0_payload]
        for page_index in range(1, max(0, max_page_index) + 1):
            page_url = _set_query_param(used_page0_url, "page", str(page_index))
            payload = json.loads(fetch_url(page_url, timeout_s=timeout_s, retries=retries))
            pages.append(payload)
            (raw_dir / f"category_page_{page_index}.json").write_text(
                json.dumps(payload, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
        combined = {"max_page": max_page_index, "pages": pages, "source_url": url}
    else:
        max_page_index = _detect_max_page_index(page0_text)
        all_pairs = _extract_pairs_from_html(page0_text)
        for page_index in range(1, max(0, max_page_index) + 1):
            page_url = _set_query_param(used_page0_url, "page", str(page_index))
            html = fetch_url(page_url, timeout_s=timeout_s, retries=retries)
            (raw_dir / f"category_page_{page_index}.html").write_text(html, encoding="utf-8")
            all_pairs.extend(_extract_pairs_from_html(html))
        combined = {
            "max_page": max_page_index,
            "items": [{"name": listing_id, "path": href} for listing_id, href in all_pairs],
            "source_url": url,
        }

    combined_path = raw_dir / "category_raw_all.json"
    combined_path.write_text(json.dumps(combined, ensure_ascii=False) + "\n", encoding="utf-8")
    return combined_path, max_page_index


def analyze_category_json(
    input_path: Path,
    out_json_path: Path,
    out_links_path: Path,
    out_links_json_path: Path,
    base_url: str,
) -> int:
    data = json.loads(input_path.read_text(encoding="utf-8"))
    out_json_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    seen: set[tuple[str, str]] = set()
    pairs: list[tuple[str, str]] = []
    for name, path in _iter_name_path_pairs(data):
        if not name or not path:
            continue
        key = (name.strip().upper(), path.strip())
        if key in seen:
            continue
        seen.add(key)
        pairs.append(key)
    pairs.sort(key=lambda x: (x[0], x[1]))

    out_links_path.write_text("".join(f"{listing_id}\t{path}\n" for listing_id, path in pairs), encoding="utf-8")
    links_json = [{"id": listing_id, "link": _join_base_url(base_url, path)} for listing_id, path in pairs]
    out_links_json_path.write_text(json.dumps(links_json, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(pairs)


def scan_live_ids(
    categories: list[dict[str, str]],
    base_url: str,
    timeout_s: int,
    retries: int,
) -> dict[str, str]:
    """
    Returns {id: url} from category scans.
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
        raw_out_all, max_page = fetch_all_category_pages(
            url=url,
            raw_dir=raw_dir,
            timeout_s=timeout_s,
            retries=retries,
        )
        listings_out = raw_dir / "category_listings.txt"
        links_out = raw_dir / "category_links.txt"
        links_json_out = raw_dir / "category_links.json"
        pair_count = analyze_category_json(raw_out_all, listings_out, links_out, links_json_out, base_url=base_url)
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
                if listing_id and link:
                    out[listing_id] = _join_base_url(base_url, link)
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
            print(f"[FETCH] {listing_id} attempt={attempt}/{retries}")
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
                    if isinstance(data, dict) and isinstance(data.get("auction"), dict):
                        print(f"[OK] {listing_id} detail+auction")
                    else:
                        print(f"[WARN] {listing_id} detail without auction payload")
                    time.sleep(random.uniform(*delay_range))
                    if random.random() < 0.05:
                        time.sleep(random.uniform(3, 8))
                    return data
                if r.status_code == 404:
                    print(f"[WARN] {listing_id} not found (404)")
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


def _remove_listing_state_dirs(root: Path, listing_id: str) -> None:
    if not root.exists():
        return
    for p in root.rglob(listing_id):
        if not p.is_dir():
            continue
        try:
            shutil.rmtree(p)
            mark_changed(root)
        except Exception:
            continue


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
        _remove_listing_state_dirs(SOLD_DIR, listing_id)
    elif active is False:
        sold_dest = SOLD_DIR / category / condition / listing_id
        shutil.copytree(base_dir, sold_dest, dirs_exist_ok=True)
        mark_changed(sold_dest)
        _remove_listing_state_dirs(LIVE_DIR, listing_id)
    return base_dir, live_dest, sold_dest


def ids_to_process(
    *,
    ids_in_file: set[str],
    complete_ids: set[str],
    local_state: dict[str, bool | None],
    live_ids: set[str],
    failed_ids: set[str],
    missing_ids: set[str],
) -> list[str]:
    todo: set[str] = set()
    for listing_id in ids_in_file:
        lid = listing_id.strip().upper()
        if not lid:
            continue
        if lid in live_ids:
            # Always refresh currently live auctions.
            todo.add(lid)
            continue
        if lid in missing_ids:
            continue
        known_state = local_state.get(lid)
        if known_state is False:
            # Sold listings are fetched once and then left unchanged.
            continue
        if lid in failed_ids:
            todo.add(lid)
            continue
        if lid not in complete_ids:
            # Not marked complete by GitHub source-of-truth yet.
            todo.add(lid)
            continue
        if known_state is True:
            # Previously-live entries are refreshed until they settle.
            todo.add(lid)
    return sorted(todo)


def run_loop(args: argparse.Namespace) -> int:
    global last_archive_date
    ensure_dirs()
    migrate_old_layout()
    session_stats: dict[str, int] = {
        "cycles": 0,
        "live_seen": 0,
        "queue_total": 0,
        "processed_ok": 0,
        "failed": 0,
        "missing": 0,
        "live_refreshed": 0,
        "sold_written": 0,
    }

    # GitHub is the primary storage: pull current lists first, then keep them in sync.
    url_map: dict[str, str] = {}
    try:
        url_map = bootstrap_lists_from_github(timeout_s=args.timeout)
    except Exception as e:
        print(f"[GITHUB] bootstrap lists failed: {e}")
        url_map = load_processed_map(PROCESSED_IDS_FILE)

    if args.init_from_github:
        maybe_init_ids_from_github(timeout_s=args.timeout)
        # Ensure derived JSON stays in sync after URL-based init.
        ids_set = load_ids_file(IDS_FILE)
        if ids_set:
            write_id_list_json(ids_set, url_map, ID_LIST_JSON)

    print("[GITHUB] Initial DB sync...")
    sync_db_from_github()
    sync_db_to_github()
    generate_db_toc_snapshot()
    sync_db_toc_to_github()
    sync_archives_bidirectional()

    categories: list[dict[str, str]]
    if args.categories_file:
        loaded = json.loads(Path(args.categories_file).read_text(encoding="utf-8"))
        if not isinstance(loaded, list):
            raise RuntimeError("--categories-file must be a JSON array")
        categories = [x for x in loaded if isinstance(x, dict)]
    else:
        categories = list(DEFAULT_CATEGORIES)

    sess = create_detail_session(args.user_agent)
    prime_session(sess, timeout_s=args.timeout)

    processed_ids = load_processed_ids()
    local_state = load_local_listing_state_map()
    id_complete_map = parse_id_url_map_text(github_get_file_text(ID_COMPLETE_REPO_PATH) or "")
    complete_ids = set(id_complete_map.keys())
    # Refresh URL map (bootstrap may have merged remote state), then write + sync list files.
    url_map = merge_id_url_maps(id_complete_map, merge_id_url_maps(load_processed_map(PROCESSED_IDS_FILE), url_map))
    write_processed_ids_file(processed_ids, url_map)
    update_id_complete_file(processed_ids, url_map)
    sync_lists_to_github(url_map=url_map, processed_ids=processed_ids)
    failed_ids = _load_id_set(FAILED_IDS_FILE)
    missing_ids = _load_id_set(MISSING_IDS_FILE)
    base_interval = args.scan_interval_s

    while True:
        _reset_github_cycle_stats()
        session_stats["cycles"] += 1
        cycle_started = time.time()
        jitter = random.uniform(-0.2, 0.2) * base_interval
        adjusted_interval = max(5, base_interval + jitter)
        deadline = cycle_started + adjusted_interval

        # 0) Pull any list changes from GitHub (multi-environment friendliness).
        try:
            downloaded = sync_db_from_github()
            if downloaded:
                local_state = load_local_listing_state_map()
            boot_map = bootstrap_lists_from_github(timeout_s=args.timeout)
            for lid, url in boot_map.items():
                if lid not in url_map or not url_map[lid]:
                    url_map[lid] = url
            id_complete_map = parse_id_url_map_text(github_get_file_text(ID_COMPLETE_REPO_PATH) or "")
            complete_ids = set(id_complete_map.keys())
            url_map = merge_id_url_maps(id_complete_map, url_map)
        except Exception as e:
            print(f"[GITHUB] refresh lists failed: {e}")

        # 1) Check current ids.txt first (manual edits are immediately respected).
        ids_set = load_ids_file(IDS_FILE)
        write_ids_file(ids_set, IDS_FILE)

        # 2) Scan live categories and append new IDs (deduped by ID) into ids.txt.
        print(f"\n[{_now_utc_iso()}] scan starting")
        print_db_stats()
        live_map = scan_live_ids(categories, base_url=args.base_url, timeout_s=args.timeout, retries=args.retries)
        url_map.update(live_map)
        live_ids = set(live_map.keys())
        session_stats["live_seen"] += len(live_ids)
        new_items = compute_new_items(live_map, ids_set)
        if new_items:
            for it in new_items:
                ids_set.add(it.id)
                if it.url:
                    url_map[it.id] = it.url
            write_ids_file(ids_set, IDS_FILE)
            write_id_list_json(ids_set, url_map, ID_LIST_JSON)
            print(f"[IDS] added {len(new_items)} new live IDs to {IDS_FILE}")
            sync_lists_to_github(url_map=url_map, processed_ids=processed_ids)

        ids_in_file = set(ids_set)
        todo = ids_to_process(
            ids_in_file=ids_in_file,
            complete_ids=complete_ids,
            local_state=local_state,
            live_ids=live_ids,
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
        session_stats["queue_total"] += total_queue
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
            listing_id = listing_id.strip().upper()
            if not listing_id:
                continue
            listing_known_state = local_state.get(listing_id)
            refresh_live = listing_id in live_ids or listing_known_state is True
            if listing_id in missing_ids and not refresh_live:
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
                        complete_ids=complete_ids | processed_this_cycle,
                        local_state=local_state,
                        live_ids=live_ids,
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
                if listing_id in live_ids:
                    session_stats["live_refreshed"] += 1
                detail_active = detail.get("active_auction")
                local_state[listing_id] = detail_active if isinstance(detail_active, bool) else None
                if detail_active is False:
                    session_stats["sold_written"] += 1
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
            update_id_complete_file(processed_this_cycle, url_map)
            complete_ids |= processed_this_cycle
            write_processed_ids_file(processed_ids, url_map)
            github_upsert_file(PROCESSED_IDS_REPO_PATH, PROCESSED_IDS_FILE.read_bytes(), message="sync processed_ids.txt")
            append_db_toc_records(toc_records_this_cycle)
            sync_db_toc_to_github()

        print(f"\n[DETAIL] completed {total_queue} IDs")
        print("[STATE] All details fetched. Entering idle until next scan.")
        session_stats["processed_ok"] += len(processed_this_cycle)
        if failed_this_cycle:
            failed_ids |= failed_this_cycle
            _append_id_set(FAILED_IDS_FILE, failed_this_cycle)
            github_upsert_file(FAILED_IDS_REPO_PATH, FAILED_IDS_FILE.read_bytes(), message="sync failed_ids.txt")
            session_stats["failed"] += len(failed_this_cycle)

        if missing_this_cycle:
            missing_ids |= missing_this_cycle
            _append_id_set(MISSING_IDS_FILE, missing_this_cycle)
            github_upsert_file(MISSING_IDS_REPO_PATH, MISSING_IDS_FILE.read_bytes(), message="sync missing_ids.txt")
            session_stats["missing"] += len(missing_this_cycle)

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
        sync_archives_bidirectional()
        print(
            "[GITHUB CYCLE] "
            f"upsert_ok={github_cycle_stats.get('github_upsert_success', 0)} "
            f"upsert_fail={github_cycle_stats.get('github_upsert_failed', 0)} "
            f"put_ok={github_cycle_stats.get('github_put_success', 0)} "
            f"db_dl={github_cycle_stats.get('db_files_downloaded', 0)} "
            f"db_ul={github_cycle_stats.get('db_files_uploaded', 0)} "
            f"toc_synced={github_cycle_stats.get('db_toc_synced', 0)} "
            f"archives_dl={github_cycle_stats.get('archives_downloaded', 0)} "
            f"archives_ul={github_cycle_stats.get('archives_uploaded', 0)}"
        )
        print(
            "[SESSION] "
            f"cycles={session_stats['cycles']} "
            f"live_seen={session_stats['live_seen']} "
            f"queue={session_stats['queue_total']} "
            f"ok={session_stats['processed_ok']} "
            f"failed={session_stats['failed']} "
            f"missing={session_stats['missing']} "
            f"live_refreshed={session_stats['live_refreshed']} "
            f"sold_written={session_stats['sold_written']}"
        )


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
