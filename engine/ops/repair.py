"""维护命令：清理故障期间写入的占位评分，使 raw 条目回到未评分状态。"""

from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from pathlib import Path

from engine.config import settings
from engine.store import Store
from engine.timeutil import business_tz, local_naive_now


def _bound(value: str, *, is_until: bool = False) -> str:
    raw = str(value).strip()
    tz = business_tz()
    if len(raw) == 10:
        day = date.fromisoformat(raw)
        if is_until:
            day = day + timedelta(days=1)
        return datetime.combine(day, time.min).isoformat(timespec="seconds")
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is not None:
        dt = dt.astimezone(tz).replace(tzinfo=None)
    return dt.isoformat(timespec="seconds")


def clear_placeholder_scores(
    store: Store,
    domain: str,
    since: str,
    until: str | None = None,
    *,
    apply: bool = False,
    audit_root: Path | None = None,
) -> dict:
    """查找/删除故障期间的占位评分（score=5.0 且 category='uncategorized'）。

    默认 dry-run；只有 apply=True 才在事务中删除并写审计文件。不删 raw_items。
    """
    since_iso = _bound(since)
    until_iso = _bound(until, is_until=True) if until else local_naive_now().isoformat(timespec="seconds")
    rows = store.conn.execute(
        """SELECT s.id, s.raw_id, s.created_at, r.title
           FROM scored_items s LEFT JOIN raw_items r ON s.raw_id = r.id
           WHERE s.domain = ? AND s.score = 5.0 AND s.category = 'uncategorized'
             AND s.created_at >= ? AND s.created_at < ?
           ORDER BY s.id""",
        (domain, since_iso, until_iso),
    ).fetchall()
    ids = [row["id"] for row in rows]
    raw_ids = [row["raw_id"] for row in rows]
    samples = [
        {
            "id": row["id"],
            "raw_id": row["raw_id"],
            "created_at": row["created_at"],
            "title": (row["title"] or "")[:80],
        }
        for row in rows[:5]
    ]
    result = {
        "domain": domain,
        "since": since_iso,
        "until": until_iso,
        "matched": len(ids),
        "deleted": 0,
        "samples": samples,
        "audit_path": None,
    }
    if not apply or not ids:
        return result
    placeholders = ",".join("?" for _ in ids)
    with store._write_lock:
        with store.conn:
            store.conn.execute(
                f"DELETE FROM scored_items WHERE id IN ({placeholders})", ids
            )
    result["deleted"] = len(ids)
    audit_root = audit_root or (settings.project_root / "data" / "repairs")
    audit_root.mkdir(parents=True, exist_ok=True)
    stamp = local_naive_now().strftime("%Y%m%d-%H%M%S")
    audit_path = audit_root / f"clear-placeholder-{stamp}.json"
    audit_payload = {
        "action": "clear-placeholder-scores",
        "executed_at": local_naive_now().isoformat(),
        "domain": domain,
        "since": since_iso,
        "until": until_iso,
        "deleted_count": len(ids),
        "deleted_ids": ids,
        "raw_ids": raw_ids,
    }
    audit_path.write_text(json.dumps(audit_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    result["audit_path"] = str(audit_path)
    return result
