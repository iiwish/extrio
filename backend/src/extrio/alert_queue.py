"""Transactional alert outbox shared by the API and worker processes."""

import logging
from datetime import UTC, datetime, timedelta

from extrio.schedule_state import overdue_before


def enqueue(store, conn, event, key=None):
    """An outbox write failure must not roll back a safety pause or proxy health update."""
    conn.execute("SAVEPOINT alert_enqueue")
    try:
        _enqueue(store, conn, event, key)
    except Exception as exc:
        conn.execute("ROLLBACK TO SAVEPOINT alert_enqueue")
        logging.getLogger(__name__).warning("Alert enqueue failed event=%s type=%s", event, type(exc).__name__)
    finally:
        conn.execute("RELEASE SAVEPOINT alert_enqueue")


def _enqueue(store, conn, event, key):
    """Coalesce repeated transitions, including periodic scans of overdue schedules."""
    now = datetime.now(UTC)
    stamp = now.isoformat().replace("+00:00", "Z")
    if event == "schedule_overdue":
        lifecycle = store.dialect.json_extract_text("c.data", "lifecycle")
        sources = f"""SELECT ?,?,s.collector_id,? FROM collector_schedules s JOIN collectors c ON s.collector_id=c.id
            WHERE s.enabled AND RTRIM(s.next_run_at,'Z')<? AND COALESCE({lifecycle},'active')='active'
            AND NOT EXISTS (SELECT 1 FROM deleted_collectors d WHERE d.id=c.id)"""
        values = (stamp, overdue_before(now))
    else:
        sources = "VALUES (?,?,?,?)"
        values = (key, stamp)
    channels = conn.execute("SELECT id,events_json,cooldown_minutes FROM ops_alert_channels WHERE enabled ORDER BY id")
    for channel in channels.fetchall():
        if event not in store.dialect.decode_json(channel["events_json"]):
            continue
        cutoff = (now - timedelta(minutes=channel["cooldown_minutes"])).replace(tzinfo=None).isoformat()
        conn.execute(f"""INSERT INTO ops_alert_dedup(channel_id,event_type,dedup_key,pending_at) {sources}
            ON CONFLICT(channel_id,event_type,dedup_key) DO UPDATE SET pending_at=excluded.pending_at
            WHERE ops_alert_dedup.pending_at IS NULL
              AND (ops_alert_dedup.last_sent_at IS NULL OR RTRIM(ops_alert_dedup.last_sent_at,'Z')<=?)""",
            (channel["id"], event, *values, cutoff))


def scan_overdue(store):
    with store.transaction() as conn:
        enqueue(store, conn, "schedule_overdue")


def claim(store, limit=4):
    """At most one attempt per cooldown, even on failure or worker restart."""
    with store.transaction() as conn:
        rows = conn.execute("""SELECT d.*,c.url,c.secret_encrypted,c.updated_at,c.enabled,c.events_json
            FROM ops_alert_dedup d JOIN ops_alert_channels c ON c.id=d.channel_id
            WHERE d.pending_at IS NOT NULL ORDER BY d.pending_at,d.channel_id,d.dedup_key LIMIT ?"""
            + store.dialect.row_lock_clause(), (limit,)).fetchall()
        claimed = []
        now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        for row in rows:
            active = row["enabled"] and row["event_type"] in store.dialect.decode_json(row["events_json"])
            key = (row["channel_id"], row["event_type"], row["dedup_key"])
            if not active and row["last_sent_at"] is None:
                # An enqueue can commit after the channel edit discarded its pending rows.
                conn.execute("DELETE FROM ops_alert_dedup WHERE channel_id=? AND event_type=? AND dedup_key=?", key)
                continue
            conn.execute("""UPDATE ops_alert_dedup SET pending_at=NULL,last_sent_at=?
                WHERE channel_id=? AND event_type=? AND dedup_key=?""",
                (now if active else row["last_sent_at"], *key))
            if active:
                claimed.append(dict(row))
        return claimed
