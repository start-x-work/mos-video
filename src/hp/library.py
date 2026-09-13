"""素材ライブラリ（library_index.csv）の登録・検索（FR-16）。"""

from __future__ import annotations

import csv
import shutil
from dataclasses import dataclass, fields
from pathlib import Path

INDEX_COLUMNS = ["lib_id", "filename", "tags", "added_date", "used_count", "last_used"]


@dataclass
class LibraryEntry:
    lib_id: str
    filename: str
    tags: str
    added_date: str
    used_count: int
    last_used: str

    @classmethod
    def from_row(cls, row: dict) -> "LibraryEntry":
        return cls(
            lib_id=row["lib_id"],
            filename=row["filename"],
            tags=row["tags"],
            added_date=row["added_date"],
            used_count=int(row["used_count"] or 0),
            last_used=row["last_used"],
        )

    def to_row(self) -> dict:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _index_path(library_dir: Path) -> Path:
    return library_dir / "library_index.csv"


def load_index(library_dir: Path) -> list[LibraryEntry]:
    path = _index_path(library_dir)
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8", newline="") as f:
        return [LibraryEntry.from_row(row) for row in csv.DictReader(f)]


def save_index(library_dir: Path, entries: list[LibraryEntry]) -> None:
    path = _index_path(library_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=INDEX_COLUMNS)
        writer.writeheader()
        for e in entries:
            writer.writerow(e.to_row())


def _next_lib_id(entries: list[LibraryEntry]) -> str:
    max_n = 0
    for e in entries:
        try:
            max_n = max(max_n, int(e.lib_id.replace("LIB", "")))
        except ValueError:
            continue
    return f"LIB{max_n + 1:04d}"


def add_to_library(
    library_dir: Path, src_path: Path, tags: list[str], added_date: str
) -> LibraryEntry:
    """画像を assets/library にコピーし library_index.csv に登録する（hp libadd）。"""
    library_dir.mkdir(parents=True, exist_ok=True)
    entries = load_index(library_dir)
    lib_id = _next_lib_id(entries)
    dest = library_dir / src_path.name
    if dest.resolve() != src_path.resolve():
        shutil.copy2(src_path, dest)
    entry = LibraryEntry(
        lib_id=lib_id,
        filename=dest.name,
        tags=" ".join(tags),
        added_date=added_date,
        used_count=0,
        last_used="",
    )
    entries.append(entry)
    save_index(library_dir, entries)
    return entry


def search(library_dir: Path, query: str) -> LibraryEntry | None:
    """タグの全語部分一致 → used_count昇順 → 最新追加優先で1件選ぶ（FR-16）。"""
    words = [w for w in query.strip().split() if w]
    if not words:
        return None
    entries = load_index(library_dir)
    matches = [e for e in entries if all(w in e.tags for w in words)]
    if not matches:
        return None
    # 安定ソートを2段階に分けて「used_count昇順→(同率内)最新追加優先」を実現する。
    matches.sort(key=lambda e: e.added_date, reverse=True)
    matches.sort(key=lambda e: e.used_count)
    return matches[0]


def mark_used(library_dir: Path, lib_id: str, used_date: str) -> None:
    entries = load_index(library_dir)
    for e in entries:
        if e.lib_id == lib_id:
            e.used_count += 1
            e.last_used = used_date
            break
    save_index(library_dir, entries)
