"""Generated closed effects statements; regenerate with build_alertad_v2_effect_queries.py."""

QUERIES = {
    'DELETE FROM exceptions': (
        'DELETE FROM operacional.alertad_v2_effects_exceptions',
        None),
    'DELETE FROM window_entries WHERE occurred_at<=?': (
        'DELETE FROM operacional.alertad_v2_effects_window_entries WHERE occurred_at<=%s',
        None),
    'INSERT INTO daily_counts VALUES(?,?,?,?,?,?) ON CONFLICT(account_id,day) DO UPDATE SET successes=successes+excluded.successes,failures=failures+excluded.failures, negotiations=negotiations+excluded.negotiations,after_lockout=after_lockout+excluded.after_lockout': (
        'INSERT INTO operacional.alertad_v2_effects_daily_counts AS current_row (source_order,account_id,day,successes,failures,negotiations,after_lockout) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(account_id,day) DO UPDATE SET successes=current_row.successes+excluded.successes,failures=current_row.failures+excluded.failures, negotiations=current_row.negotiations+excluded.negotiations,after_lockout=current_row.after_lockout+excluded.after_lockout',
        'daily_counts'),
    'INSERT INTO event_details VALUES(?,?,?,?,?,?,?,?,?,?)': (
        'INSERT INTO operacional.alertad_v2_effects_event_details AS current_row (source_order,event_key,account_id,kind,occurred_at,event_id,outcome,fields_json,day,after_lockout,explicit_blocked) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
        'event_details'),
    'INSERT INTO latest_activity VALUES(?,?,?) ON CONFLICT(account_id) DO UPDATE SET occurred_at=excluded.occurred_at,origin=excluded.origin WHERE excluded.occurred_at>=latest_activity.occurred_at': (
        'INSERT INTO operacional.alertad_v2_effects_latest_activity AS current_row (source_order,account_id,occurred_at,origin) VALUES (%s,%s,%s,%s) ON CONFLICT(account_id) DO UPDATE SET occurred_at=excluded.occurred_at,origin=excluded.origin WHERE excluded.occurred_at>=current_row.occurred_at',
        'latest_activity'),
    "INSERT INTO metadata VALUES('clock',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value": (
        "INSERT INTO operacional.alertad_v2_effects_metadata AS current_row (source_order,key,value) VALUES (%s,'clock',%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        'metadata'),
    "INSERT INTO outbox VALUES(?,'internal','pending')": (
        "INSERT INTO operacional.alertad_v2_effects_outbox AS current_row (source_order,alert_id,channel,status) VALUES (%s,%s,'internal','pending')",
        'outbox'),
    'INSERT INTO processed VALUES(?,?,?)': (
        'INSERT INTO operacional.alertad_v2_effects_processed AS current_row (source_order,event_key,digest,disposition) VALUES (%s,%s,%s,%s)',
        'processed'),
    'INSERT INTO quarantine VALUES(?,?)': (
        'INSERT INTO operacional.alertad_v2_effects_quarantine AS current_row (source_order,event_key,reason) VALUES (%s,%s,%s)',
        'quarantine'),
    'INSERT INTO window_counts VALUES(?,?,1) ON CONFLICT(account_id,protocol) DO UPDATE SET total=total+1': (
        'INSERT INTO operacional.alertad_v2_effects_window_counts AS current_row (source_order,account_id,protocol,total) VALUES (%s,%s,%s,1) ON CONFLICT(account_id,protocol) DO UPDATE SET total=current_row.total+1',
        'window_counts'),
    'INSERT INTO window_entries VALUES(?,?,?,?)': (
        'INSERT INTO operacional.alertad_v2_effects_window_entries AS current_row (source_order,event_key,account_id,protocol,occurred_at) VALUES (%s,%s,%s,%s,%s)',
        'window_entries'),
    'INSERT OR IGNORE INTO accounts(account_id,name) VALUES(?,?)': (
        'INSERT INTO operacional.alertad_v2_effects_accounts AS current_row (source_order,account_id,name) VALUES (%s,%s,%s) ON CONFLICT(account_id) DO NOTHING',
        'accounts'),
    'INSERT OR IGNORE INTO alerts VALUES(?,?,?,?,?,?,0)': (
        'INSERT INTO operacional.alertad_v2_effects_alerts AS current_row (source_order,alert_id,account_id,kind,occurred_at,created_at,failure_count,context_complete) VALUES (%s,%s,%s,%s,%s,%s,%s,0) ON CONFLICT(alert_id) DO NOTHING',
        'alerts'),
    'INSERT OR IGNORE INTO exceptions VALUES(?)': (
        'INSERT INTO operacional.alertad_v2_effects_exceptions AS current_row (source_order,name) VALUES (%s,%s) ON CONFLICT(name) DO NOTHING',
        'exceptions'),
    'SELECT * FROM accounts WHERE account_id=?': (
        'SELECT * FROM operacional.alertad_v2_effects_accounts WHERE account_id=%s',
        None),
    'SELECT * FROM alerts ORDER BY rowid': (
        'SELECT * FROM operacional.alertad_v2_effects_alerts ORDER BY source_order',
        None),
    'SELECT * FROM outbox ORDER BY rowid': (
        'SELECT * FROM operacional.alertad_v2_effects_outbox ORDER BY source_order',
        None),
    "SELECT 1 FROM alerts WHERE account_id=? AND kind='after_lockout' AND created_at>? LIMIT 1": (
        "SELECT 1 FROM operacional.alertad_v2_effects_alerts WHERE account_id=%s AND kind='after_lockout' AND created_at>%s LIMIT 1",
        None),
    "SELECT 1 FROM event_details WHERE account_id=? AND kind='lockout' AND occurred_at=? AND event_id=4767": (
        "SELECT 1 FROM operacional.alertad_v2_effects_event_details WHERE account_id=%s AND kind='lockout' AND occurred_at=%s AND event_id=4767",
        None),
    'SELECT 1 FROM exceptions WHERE name=?': (
        'SELECT 1 FROM operacional.alertad_v2_effects_exceptions WHERE name=%s',
        None),
    'SELECT COALESCE(MAX(total),0) FROM window_counts WHERE account_id=?': (
        'SELECT COALESCE(MAX(total),0) FROM operacional.alertad_v2_effects_window_counts WHERE account_id=%s',
        None),
    'SELECT COUNT(*) FROM quarantine': (
        'SELECT COUNT(*) FROM operacional.alertad_v2_effects_quarantine',
        None),
    "SELECT MIN(occurred_at) FROM event_details WHERE account_id=? AND kind='lockout' AND occurred_at>?": (
        "SELECT MIN(occurred_at) FROM operacional.alertad_v2_effects_event_details WHERE account_id=%s AND kind='lockout' AND occurred_at>%s",
        None),
    'SELECT account_id,protocol,COUNT(*) AS n FROM window_entries WHERE occurred_at<=? GROUP BY account_id,protocol': (
        'SELECT account_id,protocol,COUNT(*) AS n FROM operacional.alertad_v2_effects_window_entries WHERE occurred_at<=%s GROUP BY account_id,protocol',
        None),
    "SELECT day,SUM(CASE WHEN explicit_blocked=1 OR ?=1 THEN 1 ELSE 0 END-after_lockout) AS delta FROM event_details WHERE account_id=? AND kind='authentication' AND outcome='failure' AND occurred_at>=? AND occurred_at<? GROUP BY day": (
        "SELECT day,SUM(CASE WHEN explicit_blocked=1 OR %s=1 THEN 1 ELSE 0 END-after_lockout) AS delta FROM operacional.alertad_v2_effects_event_details WHERE account_id=%s AND kind='authentication' AND outcome='failure' AND occurred_at>=%s AND occurred_at<%s GROUP BY day",
        None),
    'SELECT digest FROM processed WHERE event_key=?': (
        'SELECT digest FROM operacional.alertad_v2_effects_processed WHERE event_key=%s',
        None),
    "SELECT event_id FROM event_details WHERE account_id=? AND kind='lockout' AND occurred_at<=? ORDER BY occurred_at DESC,CASE WHEN event_id=4767 THEN 0 ELSE 1 END LIMIT 1": (
        "SELECT event_id FROM operacional.alertad_v2_effects_event_details WHERE account_id=%s AND kind='lockout' AND occurred_at<=%s ORDER BY occurred_at DESC,CASE WHEN event_id=4767 THEN 0 ELSE 1 END LIMIT 1",
        None),
    'SELECT event_key,occurred_at FROM window_entries WHERE account_id=? AND occurred_at>=? ORDER BY occurred_at LIMIT 1': (
        'SELECT event_key,occurred_at FROM operacional.alertad_v2_effects_window_entries WHERE account_id=%s AND occurred_at>=%s ORDER BY occurred_at LIMIT 1',
        None),
    "SELECT value FROM metadata WHERE key='clock'": (
        "SELECT value FROM operacional.alertad_v2_effects_metadata WHERE key='clock'",
        None),
    'UPDATE accounts SET failures_hour=?,level=? WHERE account_id=?': (
        'UPDATE operacional.alertad_v2_effects_accounts SET failures_hour=%s,level=%s WHERE account_id=%s',
        None),
    'UPDATE accounts SET failures_total=failures_total+1 WHERE account_id=?': (
        'UPDATE operacional.alertad_v2_effects_accounts SET failures_total=failures_total+1 WHERE account_id=%s',
        None),
    'UPDATE accounts SET locked=?,lock_at=?,lock_key=? WHERE account_id=?': (
        'UPDATE operacional.alertad_v2_effects_accounts SET locked=%s,lock_at=%s,lock_key=%s WHERE account_id=%s',
        None),
    'UPDATE accounts SET successes_total=successes_total+1 WHERE account_id=?': (
        'UPDATE operacional.alertad_v2_effects_accounts SET successes_total=successes_total+1 WHERE account_id=%s',
        None),
    'UPDATE daily_counts SET after_lockout=after_lockout+? WHERE account_id=? AND day=?': (
        'UPDATE operacional.alertad_v2_effects_daily_counts SET after_lockout=after_lockout+%s WHERE account_id=%s AND day=%s',
        None),
    "UPDATE event_details SET after_lockout=CASE WHEN explicit_blocked=1 OR ?=1 THEN 1 ELSE 0 END WHERE account_id=? AND kind='authentication' AND outcome='failure' AND occurred_at>=? AND occurred_at<?": (
        "UPDATE operacional.alertad_v2_effects_event_details SET after_lockout=CASE WHEN explicit_blocked=1 OR %s=1 THEN 1 ELSE 0 END WHERE account_id=%s AND kind='authentication' AND outcome='failure' AND occurred_at>=%s AND occurred_at<%s",
        None),
    'UPDATE window_counts SET total=total-? WHERE account_id=? AND protocol=?': (
        'UPDATE operacional.alertad_v2_effects_window_counts SET total=total-%s WHERE account_id=%s AND protocol=%s',
        None),
}
