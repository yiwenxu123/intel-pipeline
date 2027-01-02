"""SQLite 在线备份与保留期清理。"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path

from engine.config import settings
from engine.timeutil import business_now


def _resolve_db_path(db_path: Path | str | None) -> Path:
    if db_path is not None:
        return Path(db_path)
    return settings.project_root / settings.db_path


def _cleanup_old_backups(output_dir: Path, domain: str, retention_days: int, now: datetime) -> list[Path]:
    cutoff_ts = now.timestamp() - retention_days * 86400
    removed: list[Path] = []
    for path in output_dir.glob(f"intel-{domain}-*.db"):
        try:
            if path.stat().st_mtime < cutoff_ts:
                path.unlink()
                removed.append(path)
        except OSError:
            continue
    return removed


def backup_database(
    *,
    domain: str | None = None,
    db_path: Path | str | None = None,
    output_dir: Path | str | None = None,
    retention_days: int = 14,
    now: datetime | None = None,
) -> tuple[Path, str, list[Path]]:
    """在线备份 SQLite 数据库并校验完整性；不调用会触发迁移的 Store。"""
    domain = domain or settings.domain
    source_path = _resolve_db_path(db_path)
    if not source_path.exists():
        raise FileNotFoundError(f"数据库不存在: {source_path}")
    target_dir = Path(output_dir) if output_dir else settings.project_root / "data" / "backups"
    target_dir.mkdir(parents=True, exist_ok=True)
    moment = now or business_now()
    stamp = moment.strftime("%Y%m%d-%H%M%S")
    target = target_dir / f"intel-{domain}-{stamp}.db"
    if target.exists():
        target = target_dir / f"intel-{domain}-{stamp}-{os.getpid()}.db"
    tmp = target.with_name(target.name + ".tmp")
    src = sqlite3.connect(str(source_path))
    dst = sqlite3.connect(str(tmp))
    try:
        src.backup(dst)
        integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"备份完整性检查失败: {integrity}")
        dst.commit()
    except Exception:
        dst.close()
        src.close()
        if tmp.exists():
            tmp.unlink()
        raise
    dst.close()
    src.close()
    os.replace(tmp, target)
    removed = _cleanup_old_backups(target_dir, domain, retention_days, moment)
    return target, str(integrity), removed
