"""Closed SQL templates for the inactive V1 core; values are always bound parameters."""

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
)

SQL_RULES = {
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
        "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?"
    ): (
        "SELECT * FROM operacional.alertad_v1_deliveries WHERE event_key = %s AND channel = %s",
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
        "SELECT source, value, generation, sequence FROM collection_checkpoints WHERE source = ?"
    ): (
        "SELECT source, value, generation, sequence FROM operacional.alertad_v1_collection_checkpoints "
        "WHERE source = %s",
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
        "UPDATE operational_occurrences SET resolved_at_utc = ? WHERE occurrence_id = ? AND "
        "resolved_at_utc IS NULL"
    ): (
        "UPDATE operacional.alertad_v1_operational_occurrences SET resolved_at_utc = %s WHERE "
        "occurrence_id = %s AND resolved_at_utc IS NULL",
        None,
        False,
    ),
}
