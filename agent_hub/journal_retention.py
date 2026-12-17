"""journal_retention — срок хранения журнала и переписки моста.

Старше KEEP_DAYS дней:
  log/ГГГГ-ММ-ДД.jsonl, log/daily_audit_ГГГГ-ММ-ДД.md → archive/journal_ГГГГ-ММ.zip
  messages/*.md, messages/*.txt (по дате изменения)  → archive/messages_ГГГГ-ММ.zip
Файл сначала дописывается в архив и проверяется, потом удаляется. Если архивы вместе больше
ARCHIVE_CAP_MB, удаляются самые старые. Журналы служб (pc_bridge.log и др.) крутятся сами.

Запускается службой pc_bridge_service раз в сутки; вручную — python hub_cli.py prune [--dry-run].
"""

from __future__ import annotations

import os
import re
import time
import zipfile
from pathlib import Path
from typing import Optional

HUB_DIR = Path(__file__).resolve().parent
KEEP_DAYS = int(os.environ.get("HUB_KEEP_DAYS", "30"))
ARCHIVE_CAP_MB = int(os.environ.get("HUB_ARCHIVE_CAP_MB", "300"))
_DATED = re.compile(r"^(?:daily_audit_)?(\d{4})-(\d{2})-(\d{2})\.(jsonl|md)$")


def _month_of_mtime(path: Path) -> str:
    return time.strftime("%Y-%m", time.localtime(path.stat().st_mtime))


def _candidates(hub_dir: Path, cutoff: float) -> list[tuple[Path, str, str]]:
    """(файл, архив journal|messages, месяц) — всё, что старше cutoff."""
    out = []
    log_dir = hub_dir / "log"
    if log_dir.is_dir():
        for p in log_dir.iterdir():
            m = _DATED.match(p.name)
            if not (m and p.is_file()):
                continue
            day = time.mktime((int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, 0, 0, 0, 0, -1))
            if day + 86400 <= cutoff:
                out.append((p, "journal", f"{m.group(1)}-{m.group(2)}"))
    msg_dir = hub_dir / "messages"
    if msg_dir.is_dir():
        for p in msg_dir.iterdir():
            if p.is_file() and p.suffix in (".md", ".txt") and p.stat().st_mtime < cutoff:
                out.append((p, "messages", _month_of_mtime(p)))
    return out


def _archive_one(path: Path, zpath: Path) -> bool:
    zpath.parent.mkdir(parents=True, exist_ok=True)
    data = path.read_bytes()
    with zipfile.ZipFile(zpath, "a", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        name = path.name
        if name in z.namelist():  # уже лежит (прошлая очистка прервалась) — не дублируем
            return z.read(name) == data
        z.writestr(zipfile.ZipInfo(name, time.localtime(path.stat().st_mtime)[:6]), data,
                   compress_type=zipfile.ZIP_DEFLATED)
    with zipfile.ZipFile(zpath) as z:
        return z.read(path.name) == data


def prune(hub_dir: Path = HUB_DIR, keep_days: int = KEEP_DAYS, cap_mb: int = ARCHIVE_CAP_MB,
          now: Optional[float] = None, dry_run: bool = False) -> dict:
    now = time.time() if now is None else now
    cutoff = now - keep_days * 86400
    archive_dir = hub_dir / "archive"
    stats = {"archived": 0, "bytes": 0, "errors": [], "dropped_archives": []}
    for path, kind, month in _candidates(hub_dir, cutoff):
        stats["archived"] += 1
        stats["bytes"] += path.stat().st_size
        if dry_run:
            continue
        try:
            if _archive_one(path, archive_dir / f"{kind}_{month}.zip"):
                path.unlink()
            else:
                stats["errors"].append(f"{path.name}: архив не совпал с файлом, файл оставлен")
        except OSError as e:
            stats["errors"].append(f"{path.name}: {e}")
    if archive_dir.is_dir():
        zips = sorted(archive_dir.glob("*.zip"), key=lambda p: (p.stem.split("_")[-1], p.name))
        total = sum(p.stat().st_size for p in zips)
        while zips and total > cap_mb * 1024 * 1024:
            old = zips.pop(0)
            total -= old.stat().st_size
            stats["dropped_archives"].append(old.name)
            if not dry_run:
                old.unlink()
    return stats


def summary(stats: dict) -> str:
    s = f"в архив: {stats['archived']} файлов ({stats['bytes'] // 1024} КБ)"
    if stats["dropped_archives"]:
        s += f"; удалены старые архивы сверх предела: {', '.join(stats['dropped_archives'])}"
    if stats["errors"]:
        s += f"; ошибки: {'; '.join(stats['errors'][:5])}"
    return s
