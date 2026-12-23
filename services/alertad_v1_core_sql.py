"""Generated closed SQL registry. Rebuild with tools/manual/build_alertad_v1_core_sql.py."""

METHODS = (
    'add_event',
    '_resolve_event_identity',
    '_advance_checkpoint',
    'get_checkpoint',
    'advance_checkpoint',
    'get_event_snapshot',
    'claim_delivery_attempt',
    'complete_delivery_attempt',
    'abandon_delivery_claim',
    'recover_abandoned_claims',
    'finalize_exhausted_uncertain',
    'pending_deliveries',
    'blocked_deliveries',
    'event_count',
    'record_occurrence',
    '_insert_occurrence',
    'occurrence_count',
    'resolve_occurrence',
    'list_occurrences',
    'sync_monitored_accounts',
    '_add_account_alert',
    'add_authentication_event',
    'add_lockout_event',
    '_reconcile_lockout_attempts',
    'due_lockout_checks',
    'get_lockout_state',
    'finish_lockout_check',
    'status_counts',
    'operational_status',
    'record_delivery_attempt',
    'attention_report_rows',
)

SQL_RULES = {
    (
        "DELETE FROM runtime_metadata WHERE key=?"
    ): (
        "DELETE FROM operacional.alertad_v1_runtime_metadata WHERE key=%s",
        None,
        False,
    ),
    (
        "INSERT INTO account_alerts VALUES (?, ?, ?, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_account_alerts (source_order, "
        "\"event_key\",\"kind\",\"severity\",\"failure_count\") VALUES (%s, %s, %s, %s, %s)",
        'account_alerts',
        False,
    ),
    (
        "INSERT INTO account_lockouts ( account_sid, locked_out, locked_at_utc, state_at_utc, "
        "next_check_at_utc, checked_at_utc, check_error, source_server, revision ) VALUES (?, ?, ?, ?, "
        "?, NULL, NULL, ?, ?) ON CONFLICT(account_sid) DO UPDATE SET locked_out=excluded.locked_out, "
        "locked_at_utc=excluded.locked_at_utc, state_at_utc=excluded.state_at_utc, "
        "next_check_at_utc=excluded.next_check_at_utc, checked_at_utc=NULL, check_error=NULL, "
        "source_server=excluded.source_server, revision=excluded.revision WHERE excluded.state_at_utc > "
        "account_lockouts.state_at_utc OR (excluded.state_at_utc = account_lockouts.state_at_utc AND "
        "excluded.locked_out = 0 AND account_lockouts.locked_out = 1)"
    ): (
        "INSERT INTO operacional.alertad_v1_account_lockouts (source_order,  account_sid, locked_out, "
        "locked_at_utc, state_at_utc, next_check_at_utc, checked_at_utc, check_error, source_server, "
        "revision ) VALUES (%s, %s, %s, %s, %s, %s, NULL, NULL, %s, %s) ON CONFLICT(account_sid) DO "
        "UPDATE SET locked_out=excluded.locked_out, locked_at_utc=excluded.locked_at_utc, "
        "state_at_utc=excluded.state_at_utc, next_check_at_utc=excluded.next_check_at_utc, "
        "checked_at_utc=NULL, check_error=NULL, source_server=excluded.source_server, "
        "revision=excluded.revision WHERE excluded.state_at_utc > "
        "alertad_v1_account_lockouts.state_at_utc OR (excluded.state_at_utc = "
        "alertad_v1_account_lockouts.state_at_utc AND excluded.locked_out = 0 AND "
        "alertad_v1_account_lockouts.locked_out = 1)",
        'account_lockouts',
        False,
    ),
    (
        "INSERT INTO authentication_state VALUES (?, ?, ?) ON CONFLICT(account_sid) DO UPDATE SET "
        "evaluated_at_utc=excluded.evaluated_at_utc, level=excluded.level"
    ): (
        "INSERT INTO operacional.alertad_v1_authentication_state (source_order, "
        "\"account_sid\",\"evaluated_at_utc\",\"level\") VALUES (%s, %s, %s, %s) ON CONFLICT(account_sid) DO "
        "UPDATE SET evaluated_at_utc=excluded.evaluated_at_utc, level=excluded.level",
        'authentication_state',
        False,
    ),
    (
        "INSERT INTO collection_checkpoints ( source, value, updated_at_utc, generation, sequence ) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(source) DO NOTHING"
    ): (
        "INSERT INTO operacional.alertad_v1_collection_checkpoints (source_order,  source, value, "
        "updated_at_utc, generation, sequence ) VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT(source) DO "
        "NOTHING",
        'collection_checkpoints',
        False,
    ),
    (
        "INSERT INTO deliveries ( event_key, channel, status, attempts, updated_at_utc ) VALUES (?, ?, "
        "'pending', 0, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_deliveries (source_order,  event_key, channel, status, "
        "attempts, updated_at_utc ) VALUES (%s, %s, %s, 'pending', 0, %s)",
        'deliveries',
        False,
    ),
    (
        "INSERT INTO deliveries ( event_key, channel, status, attempts, updated_at_utc) VALUES (?, ?, "
        "'pending', 0, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_deliveries (source_order,  event_key, channel, status, "
        "attempts, updated_at_utc) VALUES (%s, %s, %s, 'pending', 0, %s)",
        'deliveries',
        False,
    ),
    (
        "INSERT INTO event_identity_aliases (alias_key, event_key, key_version) VALUES (?, ?, 2)"
    ): (
        "INSERT INTO operacional.alertad_v1_event_identity_aliases (source_order, alias_key, event_key, "
        "key_version) VALUES (%s, %s, %s, 2)",
        'event_identity_aliases',
        False,
    ),
    (
        "INSERT INTO event_identity_aliases (alias_key, event_key, key_version) VALUES (?, ?, 2) ON "
        "CONFLICT(alias_key) DO NOTHING"
    ): (
        "INSERT INTO operacional.alertad_v1_event_identity_aliases (source_order, alias_key, event_key, "
        "key_version) VALUES (%s, %s, %s, 2) ON CONFLICT(alias_key) DO NOTHING",
        'event_identity_aliases',
        False,
    ),
    (
        "INSERT INTO events ( event_key, event_key_version, event_id, action, group_scope, "
        "event_record_id, source_computer, channel, time_created_utc, time_created_raw, "
        "target_user_name, target_domain_name, target_sid, member_sid, member_name, subject_user_sid, "
        "subject_user_name, subject_domain_name, subject_logon_id, attentions_json, alert_message, "
        "snapshot_version, directory_resolution_status, directory_account_name, directory_domain_name, "
        "directory_display_name, directory_object_type, directory_error_code, collection_source, "
        "collection_checkpoint, collection_generation, collection_sequence, received_at_utc ) VALUES ( "
        ":event_key, :event_key_version, :event_id, :action, :group_scope, :event_record_id, "
        ":source_computer, :channel, :time_created_utc, :time_created_raw, :target_user_name, "
        ":target_domain_name, :target_sid, :member_sid, :member_name, :subject_user_sid, "
        ":subject_user_name, :subject_domain_name, :subject_logon_id, :attentions_json, :alert_message, "
        ":snapshot_version, :directory_resolution_status, :directory_account_name, "
        ":directory_domain_name, :directory_display_name, :directory_object_type, :directory_error_code, "
        ":collection_source, :collection_checkpoint, :collection_generation, :collection_sequence, "
        ":received_at_utc )"
    ): (
        "INSERT INTO operacional.alertad_v1_events (source_order,  event_key, event_key_version, "
        "event_id, action, group_scope, event_record_id, source_computer, channel, time_created_utc, "
        "time_created_raw, target_user_name, target_domain_name, target_sid, member_sid, member_name, "
        "subject_user_sid, subject_user_name, subject_domain_name, subject_logon_id, attentions_json, "
        "alert_message, snapshot_version, directory_resolution_status, directory_account_name, "
        "directory_domain_name, directory_display_name, directory_object_type, directory_error_code, "
        "collection_source, collection_checkpoint, collection_generation, collection_sequence, "
        "received_at_utc ) VALUES (%(_source_order)s,  %(event_key)s, %(event_key_version)s, "
        "%(event_id)s, %(action)s, %(group_scope)s, %(event_record_id)s, %(source_computer)s, "
        "%(channel)s, %(time_created_utc)s, %(time_created_raw)s, %(target_user_name)s, "
        "%(target_domain_name)s, %(target_sid)s, %(member_sid)s, %(member_name)s, %(subject_user_sid)s, "
        "%(subject_user_name)s, %(subject_domain_name)s, %(subject_logon_id)s, %(attentions_json)s, "
        "%(alert_message)s, %(snapshot_version)s, %(directory_resolution_status)s, "
        "%(directory_account_name)s, %(directory_domain_name)s, %(directory_display_name)s, "
        "%(directory_object_type)s, %(directory_error_code)s, %(collection_source)s, "
        "%(collection_checkpoint)s, %(collection_generation)s, %(collection_sequence)s, "
        "%(received_at_utc)s )",
        'events',
        True,
    ),
    (
        "INSERT INTO lockout_history VALUES (?, ?, ?, ?, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_lockout_history (source_order, "
        "\"entry_key\",\"account_sid\",\"occurred_at_utc\",\"kind\",\"source_server\") VALUES (%s, %s, %s, %s, %s, "
        "%s)",
        'lockout_history',
        False,
    ),
    (
        "INSERT INTO monitored_accounts VALUES (?, ?, ?, 1) ON CONFLICT(account_sid) DO UPDATE SET "
        "account_name=excluded.account_name, user_principal_name=excluded.user_principal_name, enabled=1"
    ): (
        "INSERT INTO operacional.alertad_v1_monitored_accounts (source_order, "
        "\"account_sid\",\"account_name\",\"user_principal_name\",\"enabled\") VALUES (%s, %s, %s, %s, 1) ON "
        "CONFLICT(account_sid) DO UPDATE SET account_name=excluded.account_name, "
        "user_principal_name=excluded.user_principal_name, enabled=1",
        'monitored_accounts',
        False,
    ),
    (
        "INSERT INTO operational_occurrences ( category, component, reason_code, fingerprint, "
        "occurred_at_utc, source, created_at_utc ) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(category, "
        "fingerprint) DO NOTHING"
    ): (
        "INSERT INTO operacional.alertad_v1_operational_occurrences (source_order, occurrence_id, "
        "category, component, reason_code, fingerprint, occurred_at_utc, source, created_at_utc ) VALUES "
        "(%s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT(category, fingerprint) DO NOTHING",
        'operational_occurrences',
        False,
    ),
    (
        "INSERT INTO runtime_metadata (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET "
        "value=excluded.value"
    ): (
        "INSERT INTO operacional.alertad_v1_runtime_metadata (source_order, key, value) VALUES (%s, %s, "
        "%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        'runtime_metadata',
        False,
    ),
    (
        "INSERT INTO runtime_metadata(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET "
        "value=excluded.value"
    ): (
        "INSERT INTO operacional.alertad_v1_runtime_metadata(source_order, key,value) VALUES (%s, %s,%s) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        'runtime_metadata',
        False,
    ),
    (
        "INSERT OR IGNORE INTO authentication_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
        "?, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_authentication_events (source_order, "
        "\"event_key\",\"account_sid\",\"event_id\",\"occurred_at_utc\",\"received_at_utc\",\"event_record_id\",\"source_computer\",\"outcome\",\"status\",\"substatus\",\"ip_address\",\"workstation\",\"logon_type\",\"authentication_package\",\"after_lockout\",\"signals_json\") "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO "
        "NOTHING",
        'authentication_events',
        False,
    ),
    (
        "INSERT OR IGNORE INTO events ( event_key, event_key_version, event_id, event_record_id, "
        "source_computer, channel, time_created_utc, target_user_name, member_sid, member_name, "
        "attentions_json, received_at_utc, action, alert_message, snapshot_version ) VALUES (?, 2, ?, ?, "
        "?, 'Security', ?, ?, ?, ?, '[]', ?, 'authentication', ?, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_events (source_order,  event_key, event_key_version, "
        "event_id, event_record_id, source_computer, channel, time_created_utc, target_user_name, "
        "member_sid, member_name, attentions_json, received_at_utc, action, alert_message, "
        "snapshot_version ) VALUES (%s, %s, 2, %s, %s, %s, 'Security', %s, %s, %s, %s, '[]', %s, "
        "'authentication', %s, %s) ON CONFLICT DO NOTHING",
        'events',
        False,
    ),
    (
        "INSERT OR IGNORE INTO lockout_history VALUES (?, ?, ?, ?, ?)"
    ): (
        "INSERT INTO operacional.alertad_v1_lockout_history (source_order, "
        "\"entry_key\",\"account_sid\",\"occurred_at_utc\",\"kind\",\"source_server\") VALUES (%s, %s, %s, %s, %s, "
        "%s) ON CONFLICT DO NOTHING",
        'lockout_history',
        False,
    ),
    (
        "SELECT (SELECT count(*) FROM events) AS events, (SELECT count(*) FROM deliveries WHERE status = "
        "'pending') AS pending_deliveries, (SELECT count(*) FROM deliveries WHERE status = 'failed') AS "
        "failed_deliveries, (SELECT count(*) FROM operational_occurrences WHERE resolved_at_utc IS NULL) "
        "AS open_occurrences, (SELECT max(updated_at_utc) FROM collection_checkpoints) AS "
        "latest_checkpoint_at_utc"
    ): (
        "SELECT (SELECT count(*) FROM operacional.alertad_v1_events) AS events, (SELECT count(*) FROM "
        "operacional.alertad_v1_deliveries WHERE status = 'pending') AS pending_deliveries, (SELECT "
        "count(*) FROM operacional.alertad_v1_deliveries WHERE status = 'failed') AS failed_deliveries, "
        "(SELECT count(*) FROM operacional.alertad_v1_operational_occurrences WHERE resolved_at_utc IS "
        "NULL) AS open_occurrences, (SELECT max(updated_at_utc) FROM "
        "operacional.alertad_v1_collection_checkpoints) AS latest_checkpoint_at_utc",
        None,
        False,
    ),
    (
        "SELECT * FROM account_lockouts WHERE account_sid = ?"
    ): (
        "SELECT * FROM operacional.alertad_v1_account_lockouts WHERE account_sid = %s",
        None,
        False,
    ),
    (
        "SELECT * FROM account_lockouts WHERE next_check_at_utc IS NOT NULL AND next_check_at_utc <= ? "
        "ORDER BY next_check_at_utc LIMIT ?"
    ): (
        "SELECT * FROM operacional.alertad_v1_account_lockouts WHERE next_check_at_utc IS NOT NULL AND "
        "next_check_at_utc <= %s ORDER BY next_check_at_utc LIMIT %s",
        None,
        False,
    ),
    (
        "SELECT * FROM authentication_events WHERE (? IS NULL OR account_sid=?) ORDER BY occurred_at_utc "
        "DESC, event_key DESC LIMIT ? OFFSET ?"
    ): (
        "SELECT * FROM operacional.alertad_v1_authentication_events WHERE (CAST(%s AS text) IS NULL OR "
        "account_sid=%s) ORDER BY occurred_at_utc DESC, event_key DESC LIMIT %s OFFSET %s",
        None,
        False,
    ),
    (
        "SELECT * FROM authentication_state WHERE account_sid=?"
    ): (
        "SELECT * FROM operacional.alertad_v1_authentication_state WHERE account_sid=%s",
        None,
        False,
    ),
    (
        "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?"
    ): (
        "SELECT * FROM operacional.alertad_v1_deliveries WHERE event_key = %s AND channel = %s",
        None,
        False,
    ),
    (
        "SELECT * FROM lockout_history WHERE (? IS NULL OR account_sid=?) ORDER BY occurred_at_utc DESC, "
        "entry_key DESC LIMIT ? OFFSET ?"
    ): (
        "SELECT * FROM operacional.alertad_v1_lockout_history WHERE (CAST(%s AS text) IS NULL OR "
        "account_sid=%s) ORDER BY occurred_at_utc DESC, entry_key DESC LIMIT %s OFFSET %s",
        None,
        False,
    ),
    (
        "SELECT 1 FROM account_alerts a JOIN events e ON e.event_key=a.event_key WHERE e.member_sid=? "
        "AND a.kind=? AND e.time_created_utc>? LIMIT 1"
    ): (
        "SELECT 1 FROM operacional.alertad_v1_account_alerts a JOIN operacional.alertad_v1_events e ON "
        "e.event_key=a.event_key WHERE e.member_sid=%s AND a.kind=%s AND e.time_created_utc>%s LIMIT 1",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) AS total FROM events"
    ): (
        "SELECT COUNT(*) AS total FROM operacional.alertad_v1_events",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) AS total FROM operational_occurrences"
    ): (
        "SELECT COUNT(*) AS total FROM operacional.alertad_v1_operational_occurrences",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) AS total, COUNT(next_check_at_utc) AS scheduled, COALESCE(SUM(CASE WHEN "
        "check_error='ad_unavailable' THEN 1 ELSE 0 END), 0) AS unconfirmed FROM account_lockouts"
    ): (
        "SELECT COUNT(*) AS total, COUNT(next_check_at_utc) AS scheduled, COALESCE(SUM(CASE WHEN "
        "check_error='ad_unavailable' THEN 1 ELSE 0 END), 0) AS unconfirmed FROM "
        "operacional.alertad_v1_account_lockouts",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM ( SELECT DISTINCT COALESCE(ip_address, workstation) FROM "
        "authentication_events WHERE account_sid=? AND outcome='failure' AND occurred_at_utc>? AND "
        "occurred_at_utc<=? AND COALESCE(ip_address, workstation) IS NOT NULL LIMIT 3 )"
    ): (
        "SELECT COUNT(*) FROM ( SELECT DISTINCT COALESCE(ip_address, workstation) FROM "
        "operacional.alertad_v1_authentication_events WHERE account_sid=%s AND outcome='failure' AND "
        "occurred_at_utc>%s AND occurred_at_utc<=%s AND COALESCE(ip_address, workstation) IS NOT NULL "
        "LIMIT 3 ) AS limited_auth_origins",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM authentication_events"
    ): (
        "SELECT COUNT(*) FROM operacional.alertad_v1_authentication_events",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM authentication_events WHERE account_sid=? AND outcome='failure' AND "
        "occurred_at_utc>? AND occurred_at_utc<=?"
    ): (
        "SELECT COUNT(*) FROM operacional.alertad_v1_authentication_events WHERE account_sid=%s AND "
        "outcome='failure' AND occurred_at_utc>%s AND occurred_at_utc<=%s",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM deliveries WHERE claim_token IS NOT NULL"
    ): (
        "SELECT COUNT(*) FROM operacional.alertad_v1_deliveries WHERE claim_token IS NOT NULL",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM events"
    ): (
        "SELECT COUNT(*) FROM operacional.alertad_v1_events",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM monitored_accounts WHERE enabled=1"
    ): (
        "SELECT COUNT(*) FROM operacional.alertad_v1_monitored_accounts WHERE enabled=1",
        None,
        False,
    ),
    (
        "SELECT COUNT(*) FROM operational_occurrences WHERE resolved_at_utc IS NULL"
    ): (
        "SELECT COUNT(*) FROM operacional.alertad_v1_operational_occurrences WHERE resolved_at_utc IS "
        "NULL",
        None,
        False,
    ),
    (
        "SELECT DISTINCT signals_json FROM authentication_events WHERE account_sid=? AND "
        "occurred_at_utc>=? AND occurred_at_utc<=?"
    ): (
        "SELECT DISTINCT signals_json FROM operacional.alertad_v1_authentication_events WHERE "
        "account_sid=%s AND occurred_at_utc>=%s AND occurred_at_utc<=%s",
        None,
        False,
    ),
    (
        "SELECT MAX(occurred_at_utc) FROM authentication_events WHERE account_sid=? AND "
        "occurred_at_utc<=?"
    ): (
        "SELECT MAX(occurred_at_utc) FROM operacional.alertad_v1_authentication_events WHERE "
        "account_sid=%s AND occurred_at_utc<=%s",
        None,
        False,
    ),
    (
        "SELECT MIN(occurred_at_utc), MAX(occurred_at_utc) FROM authentication_events WHERE "
        "occurred_at_utc<=?"
    ): (
        "SELECT MIN(occurred_at_utc), MAX(occurred_at_utc) FROM "
        "operacional.alertad_v1_authentication_events WHERE occurred_at_utc<=%s",
        None,
        False,
    ),
    (
        "SELECT a.*, l.locked_out, l.state_at_utc AS lockout_state_at_utc, l.next_check_at_utc, "
        "l.checked_at_utc, l.check_error FROM monitored_accounts a LEFT JOIN account_lockouts l USING "
        "(account_sid) WHERE a.enabled=1 ORDER BY a.account_name COLLATE NOCASE, a.account_sid LIMIT ? "
        "OFFSET ?"
    ): (
        "SELECT a.*, l.locked_out, l.state_at_utc AS lockout_state_at_utc, l.next_check_at_utc, "
        "l.checked_at_utc, l.check_error FROM operacional.alertad_v1_monitored_accounts a LEFT JOIN "
        "operacional.alertad_v1_account_lockouts l USING (account_sid) WHERE a.enabled=1 ORDER BY "
        "translate(a.account_name,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz') COLLATE "
        "\"C\", a.account_sid LIMIT %s OFFSET %s",
        None,
        False,
    ),
    (
        "SELECT a.account_sid, a.account_name, m.value FROM monitored_accounts a JOIN runtime_metadata m "
        "ON m.key=? || a.account_sid WHERE a.enabled=1"
    ): (
        "SELECT a.account_sid, a.account_name, m.value FROM operacional.alertad_v1_monitored_accounts a "
        "JOIN operacional.alertad_v1_runtime_metadata m ON m.key=%s || a.account_sid WHERE a.enabled=1",
        None,
        False,
    ),
    (
        "SELECT a.alias_key, a.event_key, a.key_version, e.* FROM event_identity_aliases AS a JOIN "
        "events AS e ON e.event_key = a.event_key WHERE a.alias_key IN (?, ?)"
    ): (
        "SELECT a.alias_key, a.event_key, a.key_version, e.* FROM "
        "operacional.alertad_v1_event_identity_aliases AS a JOIN operacional.alertad_v1_events AS e ON "
        "e.event_key = a.event_key WHERE a.alias_key IN (%s, %s)",
        None,
        False,
    ),
    (
        "SELECT d.*, e.alert_message, e.snapshot_version FROM deliveries AS d JOIN events AS e ON "
        "e.event_key = d.event_key WHERE d.status = 'pending' AND ( e.snapshot_version <> ? OR "
        "e.alert_message IS NULL OR trim(e.alert_message) = '' ) ORDER BY d.updated_at_utc, d.event_key, "
        "d.channel LIMIT ?"
    ): (
        "SELECT d.*, e.alert_message, e.snapshot_version FROM operacional.alertad_v1_deliveries AS d "
        "JOIN operacional.alertad_v1_events AS e ON e.event_key = d.event_key WHERE d.status = 'pending' "
        "AND ( e.snapshot_version <> %s OR e.alert_message IS NULL OR trim(e.alert_message) = '' ) ORDER "
        "BY d.updated_at_utc, d.event_key, d.channel LIMIT %s",
        None,
        False,
    ),
    (
        "SELECT d.*, e.alert_message, e.snapshot_version FROM deliveries AS d JOIN events AS e ON "
        "e.event_key = d.event_key WHERE d.status = 'pending' AND d.claim_token IS NULL AND "
        "e.snapshot_version = ? AND e.alert_message IS NOT NULL AND trim(e.alert_message) <> '' AND ( "
        "d.next_attempt_at_utc IS NULL OR d.next_attempt_at_utc <= ? ) ORDER BY "
        "COALESCE(d.next_attempt_at_utc, d.updated_at_utc), d.event_key, d.channel LIMIT ?"
    ): (
        "SELECT d.*, e.alert_message, e.snapshot_version FROM operacional.alertad_v1_deliveries AS d "
        "JOIN operacional.alertad_v1_events AS e ON e.event_key = d.event_key WHERE d.status = 'pending' "
        "AND d.claim_token IS NULL AND e.snapshot_version = %s AND e.alert_message IS NOT NULL AND "
        "trim(e.alert_message) <> '' AND ( d.next_attempt_at_utc IS NULL OR d.next_attempt_at_utc <= %s "
        ") ORDER BY COALESCE(d.next_attempt_at_utc, d.updated_at_utc), d.event_key, d.channel LIMIT %s",
        None,
        False,
    ),
    (
        "SELECT e.* FROM events AS e LEFT JOIN event_identity_aliases AS a ON a.event_key = e.event_key "
        "WHERE e.event_key = ? OR a.alias_key = ? LIMIT 1"
    ): (
        "SELECT e.* FROM operacional.alertad_v1_events AS e LEFT JOIN "
        "operacional.alertad_v1_event_identity_aliases AS a ON a.event_key = e.event_key WHERE "
        "e.event_key = %s OR a.alias_key = %s LIMIT 1",
        None,
        False,
    ),
    (
        "SELECT e.event_key FROM events AS e LEFT JOIN event_identity_aliases AS a ON a.event_key = "
        "e.event_key WHERE e.event_key = ? OR a.alias_key = ? LIMIT 1"
    ): (
        "SELECT e.event_key FROM operacional.alertad_v1_events AS e LEFT JOIN "
        "operacional.alertad_v1_event_identity_aliases AS a ON a.event_key = e.event_key WHERE "
        "e.event_key = %s OR a.alias_key = %s LIMIT 1",
        None,
        False,
    ),
    (
        "SELECT e.event_key, e.after_lockout, e.signals_json, (SELECT kind FROM lockout_history h WHERE "
        "h.account_sid=e.account_sid AND h.occurred_at_utc<=e.occurred_at_utc AND kind IN ('4740', "
        "'4767', 'ad_unlocked', 'ad_locked') ORDER BY h.occurred_at_utc DESC, CASE WHEN kind IN ('4767', "
        "'ad_unlocked') THEN 0 ELSE 1 END LIMIT 1) AS lock_kind FROM authentication_events e WHERE "
        "e.account_sid=? AND e.outcome='failure'"
    ): (
        "SELECT e.event_key, e.after_lockout, e.signals_json, (SELECT kind FROM "
        "operacional.alertad_v1_lockout_history h WHERE h.account_sid=e.account_sid AND "
        "h.occurred_at_utc<=e.occurred_at_utc AND kind IN ('4740', '4767', 'ad_unlocked', 'ad_locked') "
        "ORDER BY h.occurred_at_utc DESC, CASE WHEN kind IN ('4767', 'ad_unlocked') THEN 0 ELSE 1 END "
        "LIMIT 1) AS lock_kind FROM operacional.alertad_v1_authentication_events e WHERE "
        "e.account_sid=%s AND e.outcome='failure'",
        None,
        False,
    ),
    (
        "SELECT e.time_created_utc, a.kind, m.account_name FROM account_alerts a JOIN events e "
        "USING(event_key) JOIN monitored_accounts m ON m.account_sid=e.member_sid WHERE m.enabled=1 AND "
        "e.time_created_utc>=? AND e.time_created_utc<=? AND a.kind IN "
        "('preventive','critical','after_lockout','public_origin','locked','password_expired')"
    ): (
        "SELECT e.time_created_utc, a.kind, m.account_name FROM operacional.alertad_v1_account_alerts a "
        "JOIN operacional.alertad_v1_events e USING(event_key) JOIN "
        "operacional.alertad_v1_monitored_accounts m ON m.account_sid=e.member_sid WHERE m.enabled=1 AND "
        "e.time_created_utc>=%s AND e.time_created_utc<=%s AND a.kind IN "
        "('preventive','critical','after_lockout','public_origin','locked','password_expired')",
        None,
        False,
    ),
    (
        "SELECT event_id, COUNT(*) AS total FROM authentication_events WHERE account_sid=? AND "
        "outcome='failure' AND occurred_at_utc>? AND occurred_at_utc<=? GROUP BY event_id"
    ): (
        "SELECT event_id, COUNT(*) AS total FROM operacional.alertad_v1_authentication_events WHERE "
        "account_sid=%s AND outcome='failure' AND occurred_at_utc>%s AND occurred_at_utc<=%s GROUP BY "
        "event_id",
        None,
        False,
    ),
    (
        "SELECT event_id, outcome, COUNT(*) AS total, SUM(CASE WHEN occurred_at_utc>? THEN 1 ELSE 0 END) "
        "AS recent FROM authentication_events WHERE account_sid=? AND occurred_at_utc>=? AND "
        "occurred_at_utc<=? GROUP BY event_id, outcome"
    ): (
        "SELECT event_id, outcome, COUNT(*) AS total, SUM(CASE WHEN occurred_at_utc>%s THEN 1 ELSE 0 "
        "END) AS recent FROM operacional.alertad_v1_authentication_events WHERE account_sid=%s AND "
        "occurred_at_utc>=%s AND occurred_at_utc<=%s GROUP BY event_id, outcome",
        None,
        False,
    ),
    (
        "SELECT event_key, event_id, action, event_record_id, source_computer, time_created_utc, "
        "target_user_name, member_sid, member_name, subject_user_sid, subject_user_name, "
        "subject_domain_name, alert_message, directory_account_name, directory_domain_name, "
        "received_at_utc, a.kind AS account_alert_kind, a.severity AS account_alert_severity FROM events "
        "LEFT JOIN account_alerts a USING (event_key) WHERE snapshot_version = ? AND alert_message IS "
        "NOT NULL AND trim(alert_message) <> '' AND (a.kind IS NULL OR a.kind NOT LIKE 'password_%') "
        "ORDER BY time_created_utc DESC, event_key DESC LIMIT ? OFFSET ?"
    ): (
        "SELECT event_key, event_id, action, event_record_id, source_computer, time_created_utc, "
        "target_user_name, member_sid, member_name, subject_user_sid, subject_user_name, "
        "subject_domain_name, alert_message, directory_account_name, directory_domain_name, "
        "received_at_utc, a.kind AS account_alert_kind, a.severity AS account_alert_severity FROM "
        "operacional.alertad_v1_events LEFT JOIN operacional.alertad_v1_account_alerts a USING "
        "(event_key) WHERE snapshot_version = %s AND alert_message IS NOT NULL AND trim(alert_message) "
        "<> '' AND (a.kind IS NULL OR a.kind NOT LIKE 'password_%%') ORDER BY time_created_utc DESC, "
        "event_key DESC LIMIT %s OFFSET %s",
        None,
        False,
    ),
    (
        "SELECT event_key, event_id, event_record_id, source_computer, time_created_utc, "
        "target_user_name, member_sid, attentions_json FROM events WHERE attentions_json <> '[]' ORDER "
        "BY time_created_utc"
    ): (
        "SELECT event_key, event_id, event_record_id, source_computer, time_created_utc, "
        "target_user_name, member_sid, attentions_json FROM operacional.alertad_v1_events WHERE "
        "attentions_json <> '[]' ORDER BY time_created_utc",
        None,
        False,
    ),
    (
        "SELECT ip_address, workstation, source_computer FROM authentication_events WHERE account_sid=? "
        "AND occurred_at_utc<=? ORDER BY occurred_at_utc DESC, event_key DESC LIMIT 1"
    ): (
        "SELECT ip_address, workstation, source_computer FROM "
        "operacional.alertad_v1_authentication_events WHERE account_sid=%s AND occurred_at_utc<=%s ORDER "
        "BY occurred_at_utc DESC, event_key DESC LIMIT 1",
        None,
        False,
    ),
    (
        "SELECT kind FROM lockout_history WHERE account_sid=? AND occurred_at_utc<=? AND kind IN "
        "('4740', '4767', 'ad_unlocked', 'ad_locked') ORDER BY occurred_at_utc DESC, CASE WHEN kind IN "
        "('4767', 'ad_unlocked') THEN 0 ELSE 1 END LIMIT 1"
    ): (
        "SELECT kind FROM operacional.alertad_v1_lockout_history WHERE account_sid=%s AND "
        "occurred_at_utc<=%s AND kind IN ('4740', '4767', 'ad_unlocked', 'ad_locked') ORDER BY "
        "occurred_at_utc DESC, CASE WHEN kind IN ('4767', 'ad_unlocked') THEN 0 ELSE 1 END LIMIT 1",
        None,
        False,
    ),
    (
        "SELECT occurrence_id, category, component, reason_code, fingerprint, occurred_at_utc, source, "
        "resolved_at_utc FROM operational_occurrences ORDER BY occurred_at_utc, occurrence_id LIMIT ?"
    ): (
        "SELECT occurrence_id, category, component, reason_code, fingerprint, occurred_at_utc, source, "
        "resolved_at_utc FROM operacional.alertad_v1_operational_occurrences ORDER BY occurred_at_utc, "
        "occurrence_id LIMIT %s",
        None,
        False,
    ),
    (
        "SELECT occurrence_id, category, component, reason_code, fingerprint, occurred_at_utc, source, "
        "resolved_at_utc FROM operational_occurrences WHERE resolved_at_utc IS NULL ORDER BY "
        "occurred_at_utc, occurrence_id LIMIT ?"
    ): (
        "SELECT occurrence_id, category, component, reason_code, fingerprint, occurred_at_utc, source, "
        "resolved_at_utc FROM operacional.alertad_v1_operational_occurrences WHERE resolved_at_utc IS "
        "NULL ORDER BY occurred_at_utc, occurrence_id LIMIT %s",
        None,
        False,
    ),
    (
        "SELECT outcome, event_id, COUNT(*) AS total, SUM(after_lockout) AS after_lockout FROM "
        "authentication_events WHERE account_sid=? AND occurred_at_utc>=? AND occurred_at_utc<=? GROUP "
        "BY outcome, event_id"
    ): (
        "SELECT outcome, event_id, COUNT(*) AS total, CAST(SUM(after_lockout) AS bigint) AS "
        "after_lockout FROM operacional.alertad_v1_authentication_events WHERE account_sid=%s AND "
        "occurred_at_utc>=%s AND occurred_at_utc<=%s GROUP BY outcome, event_id",
        None,
        False,
    ),
    (
        "SELECT source, generation, sequence, updated_at_utc FROM collection_checkpoints ORDER BY source"
    ): (
        "SELECT source, generation, sequence, updated_at_utc FROM "
        "operacional.alertad_v1_collection_checkpoints ORDER BY source",
        None,
        False,
    ),
    (
        "SELECT source, value, generation, sequence FROM collection_checkpoints WHERE source = ?"
    ): (
        "SELECT source, value, generation, sequence FROM operacional.alertad_v1_collection_checkpoints "
        "WHERE source = %s",
        None,
        False,
    ),
    (
        "SELECT status, COUNT(*) AS total FROM deliveries GROUP BY status"
    ): (
        "SELECT status, COUNT(*) AS total FROM operacional.alertad_v1_deliveries GROUP BY status",
        None,
        False,
    ),
    (
        "SELECT value FROM runtime_metadata WHERE key = 'database_mode'"
    ): (
        "SELECT value FROM operacional.alertad_v1_runtime_metadata WHERE key = 'database_mode'",
        None,
        False,
    ),
    (
        "SELECT value FROM runtime_metadata WHERE key=?"
    ): (
        "SELECT value FROM operacional.alertad_v1_runtime_metadata WHERE key=%s",
        None,
        False,
    ),
    (
        "UPDATE account_lockouts SET locked_out=?, locked_at_utc=?, state_at_utc=?, next_check_at_utc=?, "
        "checked_at_utc=?, check_error=?, source_server=?, revision=? WHERE account_sid=? AND revision=?"
    ): (
        "UPDATE operacional.alertad_v1_account_lockouts SET locked_out=%s, locked_at_utc=%s, "
        "state_at_utc=%s, next_check_at_utc=%s, checked_at_utc=%s, check_error=%s, source_server=%s, "
        "revision=%s WHERE account_sid=%s AND revision=%s",
        None,
        False,
    ),
    (
        "UPDATE authentication_events SET after_lockout=?, signals_json=? WHERE event_key=?"
    ): (
        "UPDATE operacional.alertad_v1_authentication_events SET after_lockout=%s, signals_json=%s WHERE "
        "event_key=%s",
        None,
        False,
    ),
    (
        "UPDATE authentication_events SET signals_json=? WHERE event_key=?"
    ): (
        "UPDATE operacional.alertad_v1_authentication_events SET signals_json=%s WHERE event_key=%s",
        None,
        False,
    ),
    (
        "UPDATE collection_checkpoints SET value = ?, updated_at_utc = ?, generation = ?, sequence = ? "
        "WHERE source = ? AND value = ? AND generation = ? AND sequence = ?"
    ): (
        "UPDATE operacional.alertad_v1_collection_checkpoints SET value = %s, updated_at_utc = %s, "
        "generation = %s, sequence = %s WHERE source = %s AND value = %s AND generation = %s AND "
        "sequence = %s",
        None,
        False,
    ),
    (
        "UPDATE deliveries SET attempts = attempts + 1, last_error = 'Resultado externo ainda não "
        "confirmado', next_attempt_at_utc = ?, failure_kind = 'uncertain', claim_token = ?, "
        "updated_at_utc = ? WHERE event_key = ? AND channel = ? AND status = 'pending' AND attempts = ? "
        "AND claim_token IS NULL AND ( next_attempt_at_utc IS NULL OR next_attempt_at_utc <= ? )"
    ): (
        "UPDATE operacional.alertad_v1_deliveries SET attempts = attempts + 1, last_error = 'Resultado "
        "externo ainda não confirmado', next_attempt_at_utc = %s, failure_kind = 'uncertain', "
        "claim_token = %s, updated_at_utc = %s WHERE event_key = %s AND channel = %s AND status = "
        "'pending' AND attempts = %s AND claim_token IS NULL AND ( next_attempt_at_utc IS NULL OR "
        "next_attempt_at_utc <= %s )",
        None,
        False,
    ),
    (
        "UPDATE deliveries SET claim_token = NULL WHERE event_key = ? AND channel = ? AND status = "
        "'pending' AND attempts = ? AND claim_token = ?"
    ): (
        "UPDATE operacional.alertad_v1_deliveries SET claim_token = NULL WHERE event_key = %s AND "
        "channel = %s AND status = 'pending' AND attempts = %s AND claim_token = %s",
        None,
        False,
    ),
    (
        "UPDATE deliveries SET claim_token = NULL WHERE status = 'pending' AND claim_token IS NOT NULL"
    ): (
        "UPDATE operacional.alertad_v1_deliveries SET claim_token = NULL WHERE status = 'pending' AND "
        "claim_token IS NOT NULL",
        None,
        False,
    ),
    (
        "UPDATE deliveries SET status = 'failed', last_error = 'Resultado da última tentativa não foi "
        "confirmado', next_attempt_at_utc = NULL, failure_kind = 'uncertain', updated_at_utc = ? WHERE "
        "event_key = ? AND channel = ? AND status = 'pending' AND attempts = ? AND claim_token IS NULL"
    ): (
        "UPDATE operacional.alertad_v1_deliveries SET status = 'failed', last_error = 'Resultado da "
        "última tentativa não foi confirmado', next_attempt_at_utc = NULL, failure_kind = 'uncertain', "
        "updated_at_utc = %s WHERE event_key = %s AND channel = %s AND status = 'pending' AND attempts = "
        "%s AND claim_token IS NULL",
        None,
        False,
    ),
    (
        "UPDATE deliveries SET status = ?, attempts = attempts + 1, last_error = ?, next_attempt_at_utc "
        "= ?, failure_kind = ?, updated_at_utc = ? WHERE event_key = ? AND channel = ? AND status = "
        "'pending'"
    ): (
        "UPDATE operacional.alertad_v1_deliveries SET status = %s, attempts = attempts + 1, last_error = "
        "%s, next_attempt_at_utc = %s, failure_kind = %s, updated_at_utc = %s WHERE event_key = %s AND "
        "channel = %s AND status = 'pending'",
        None,
        False,
    ),
    (
        "UPDATE deliveries SET status = ?, last_error = ?, next_attempt_at_utc = ?, failure_kind = ?, "
        "claim_token = NULL, updated_at_utc = ? WHERE event_key = ? AND channel = ? AND status = "
        "'pending' AND attempts = ? AND claim_token = ?"
    ): (
        "UPDATE operacional.alertad_v1_deliveries SET status = %s, last_error = %s, next_attempt_at_utc "
        "= %s, failure_kind = %s, claim_token = NULL, updated_at_utc = %s WHERE event_key = %s AND "
        "channel = %s AND status = 'pending' AND attempts = %s AND claim_token = %s",
        None,
        False,
    ),
    (
        "UPDATE events SET action = :action, group_scope = :group_scope, member_name = :member_name, "
        "target_domain_name = :target_domain_name, target_sid = :target_sid, subject_user_sid = "
        ":subject_user_sid, subject_user_name = :subject_user_name, subject_domain_name = "
        ":subject_domain_name, subject_logon_id = :subject_logon_id, attentions_json = :attentions_json, "
        "alert_message = :alert_message, snapshot_version = :snapshot_version, "
        "directory_resolution_status = :directory_resolution_status, directory_account_name = "
        ":directory_account_name, directory_domain_name = :directory_domain_name, directory_display_name "
        "= :directory_display_name, directory_object_type = :directory_object_type, directory_error_code "
        "= :directory_error_code WHERE event_key = :event_key AND snapshot_version = 0"
    ): (
        "UPDATE operacional.alertad_v1_events SET action = %(action)s, group_scope = %(group_scope)s, "
        "member_name = %(member_name)s, target_domain_name = %(target_domain_name)s, target_sid = "
        "%(target_sid)s, subject_user_sid = %(subject_user_sid)s, subject_user_name = "
        "%(subject_user_name)s, subject_domain_name = %(subject_domain_name)s, subject_logon_id = "
        "%(subject_logon_id)s, attentions_json = %(attentions_json)s, alert_message = %(alert_message)s, "
        "snapshot_version = %(snapshot_version)s, directory_resolution_status = "
        "%(directory_resolution_status)s, directory_account_name = %(directory_account_name)s, "
        "directory_domain_name = %(directory_domain_name)s, directory_display_name = "
        "%(directory_display_name)s, directory_object_type = %(directory_object_type)s, "
        "directory_error_code = %(directory_error_code)s WHERE event_key = %(event_key)s AND "
        "snapshot_version = 0",
        None,
        True,
    ),
    (
        "UPDATE monitored_accounts SET enabled=0 WHERE enabled=1"
    ): (
        "UPDATE operacional.alertad_v1_monitored_accounts SET enabled=0 WHERE enabled=1",
        None,
        False,
    ),
    (
        "UPDATE operational_occurrences SET resolved_at_utc = ? WHERE occurrence_id = ? AND "
        "resolved_at_utc IS NULL"
    ): (
        "UPDATE operacional.alertad_v1_operational_occurrences SET resolved_at_utc = %s WHERE "
        "occurrence_id = %s AND resolved_at_utc IS NULL",
        None,
        False,
    ),
}
