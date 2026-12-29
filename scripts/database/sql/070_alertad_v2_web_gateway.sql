\set ON_ERROR_STOP on
BEGIN;
SET LOCAL lock_timeout='3s';
SET LOCAL statement_timeout='30s';
DO $$
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR current_user<>'sentinel_admin' OR inet_server_port() IS DISTINCT FROM 5433
       OR replace(current_setting('data_directory'),chr(92),'/')<>'E:/Sentinel/PostgreSQL/data'
    THEN RAISE EXCEPTION 'Gateway V2 permitido somente na nova copia isolada Sentinel.'; END IF;
    IF EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='sentinel_api'
              AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls))
       OR pg_catalog.pg_has_role('sentinel_api','sentinel_owner','SET')
       OR pg_catalog.pg_has_role('sentinel_api','sentinel_owner','USAGE')
       OR pg_catalog.pg_has_role('sentinel_api','sentinel_collector','SET')
       OR pg_catalog.pg_has_role('sentinel_api','sentinel_collector','USAGE')
       OR EXISTS(SELECT 1 FROM pg_catalog.pg_roles r WHERE r.rolname IN
           ('pg_read_all_data','pg_write_all_data','pg_read_server_files','pg_write_server_files','pg_execute_server_program','pg_signal_backend')
           AND (pg_catalog.pg_has_role('sentinel_api'::name,r.oid,'SET') OR pg_catalog.pg_has_role('sentinel_api'::name,r.oid,'USAGE')))
    THEN RAISE EXCEPTION 'Role API possui privilegios amplos; nenhuma membership sera alterada.'; END IF;
END $$;
SET LOCAL ROLE sentinel_owner;

CREATE FUNCTION operacional.alertad_v2_web_snapshot() RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE scope_id bigint; snapshot_id bigint; body text; accounts text[]; actual text[]; documents jsonb;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433
    THEN RAISE EXCEPTION 'destino_divergente'; END IF;
    SELECT revision INTO scope_id FROM operacional.alertad_v2_scope_head WHERE singleton=1;
    SELECT scope_revision,payload_text INTO snapshot_id,body FROM operacional.alertad_v2_panel_projection WHERE singleton=1;
    IF scope_id IS NULL OR snapshot_id IS DISTINCT FROM scope_id OR body IS NULL
    THEN RAISE EXCEPTION 'projecao_nao_confirmada'; END IF;
    SELECT array_agg(account_sid ORDER BY source_order) INTO accounts
      FROM operacional.alertad_v2_scope_accounts WHERE revision=scope_id;
    SELECT array_agg(item->>'account_sid' ORDER BY ordinal) INTO actual
      FROM json_array_elements(body::json->'accounts') WITH ORDINALITY AS entries(item,ordinal);
    IF actual IS DISTINCT FROM accounts THEN RAISE EXCEPTION 'escopo_divergente'; END IF;
    SELECT jsonb_object_agg(component,payload_text) INTO documents FROM operacional.alertad_v2_component_health;
    RETURN jsonb_build_object('scope_revision',scope_id,'accounts',accounts,'projection_text',body,
                             'health_documents',coalesce(documents,'{}'::jsonb));
END $$;

CREATE FUNCTION operacional.alertad_v2_web_details(p_sid text,p_offset integer,p_limit integer) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE scope_id bigint; result jsonb;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433 THEN RAISE EXCEPTION 'destino_divergente'; END IF;
    IF p_offset IS NULL OR p_offset NOT BETWEEN 0 AND 10000 OR p_limit IS NULL OR p_limit NOT BETWEEN 1 AND 100
       OR p_sid IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='pagina_invalida'; END IF;
    SELECT revision INTO scope_id FROM operacional.alertad_v2_scope_head WHERE singleton=1;
    IF NOT EXISTS(SELECT 1 FROM operacional.alertad_v2_scope_accounts WHERE revision=scope_id AND account_sid=p_sid)
    THEN RAISE EXCEPTION USING ERRCODE='42501',MESSAGE='conta_fora_do_escopo'; END IF;
    WITH auth AS (
        SELECT fields_json::jsonb || jsonb_build_object('event_id',event_id,'outcome',outcome,
               'occurred_at_utc',occurred_at,'kind',event_id::text) AS item,
               row_number() OVER(ORDER BY occurred_at DESC,event_key DESC) AS ordinal
        FROM operacional.alertad_v2_effects_event_details WHERE account_id=p_sid AND kind='authentication'
        ORDER BY occurred_at DESC,event_key DESC LIMIT p_limit+1 OFFSET p_offset
    ), locks AS (
        SELECT fields_json::jsonb || jsonb_build_object('event_id',event_id,'outcome',outcome,
               'occurred_at_utc',occurred_at,'kind',event_id::text) AS item,occurred_at,
               row_number() OVER(ORDER BY occurred_at DESC,event_key DESC) AS ordinal
        FROM operacional.alertad_v2_effects_event_details WHERE account_id=p_sid AND kind='lockout'
        ORDER BY occurred_at DESC,event_key DESC LIMIT p_offset+p_limit+1
    ), queries AS (
        SELECT jsonb_build_object('occurred_at_utc',finished_at,'source_server',NULL,
               'kind',CASE result WHEN 'locked' THEN 'ad_locked' WHEN 'unlocked' THEN 'ad_unlocked' ELSE 'ad_unavailable' END) AS item,
               finished_at AS occurred_at,row_number() OVER(ORDER BY finished_at DESC,source_order DESC) AS ordinal
        FROM operacional.alertad_v2_directory_query_audit WHERE account=p_sid AND kind='lockout'
        ORDER BY finished_at DESC,source_order DESC LIMIT p_offset+p_limit+1
    ), combined AS (
        SELECT item,occurred_at,0 AS source,ordinal FROM locks
        UNION ALL SELECT item,occurred_at,1 AS source,ordinal FROM queries
    ) SELECT jsonb_build_object(
        'authentications',coalesce((SELECT jsonb_agg(item ORDER BY ordinal) FROM (SELECT item,ordinal FROM auth ORDER BY ordinal LIMIT p_limit) selected),'[]'::jsonb),
        'lockouts',coalesce((SELECT jsonb_agg(item ORDER BY occurred_at DESC,source,ordinal) FROM
            (SELECT * FROM combined ORDER BY occurred_at DESC,source,ordinal LIMIT p_limit OFFSET p_offset) selected),'[]'::jsonb),
        'has_more',(SELECT count(*)>p_limit FROM auth) OR (SELECT count(*)>p_offset+p_limit FROM combined),
        'offset',p_offset,'limit',p_limit) INTO result;
    RETURN result;
END $$;

CREATE FUNCTION operacional.alertad_v2_web_status_internal(p_id text,p_now timestamptz) RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE command record;
BEGIN
    IF p_id IS NULL OR p_id !~ '^[a-f0-9]{32}$'
    THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='identidade_invalida'; END IF;
    SELECT id,status,created_at,updated_at,checked,failed INTO command
        FROM operacional.alertad_v2_commands_commands WHERE id=p_id;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='P0002',MESSAGE='pedido_nao_encontrado'; END IF;
    RETURN jsonb_build_object('id',command.id,'status',CASE
        WHEN command.status IN ('pending','running') AND p_now-command.created_at::timestamptz>=interval '15 minutes'
        THEN 'expired' ELSE command.status END,'created_at',command.created_at,'updated_at',command.updated_at,
        'checked',command.checked,'failed',command.failed);
END $$;

CREATE FUNCTION operacional.alertad_v2_web_status(p_id text) RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE instant timestamptz:=clock_timestamp();
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433 THEN RAISE EXCEPTION 'destino_divergente'; END IF;
    RETURN jsonb_build_object('result',operacional.alertad_v2_web_status_internal(p_id,instant),
        'evaluated_at_utc',to_char(instant AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
END $$;

CREATE FUNCTION operacional.alertad_v2_web_request(p_id text) RETURNS jsonb
LANGUAGE plpgsql VOLATILE SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE instant timestamptz:=clock_timestamp(); stamp text; scope_id bigint; count_accounts bigint;
    body text; request_digest text; existing text; next_order bigint; snapshot jsonb;
    root_health json; directory_health json; worker_pid integer; worker_scope bigint;
BEGIN
    IF current_database() !~ '^sentinel_alertad_v2_web_[0-9]{8}_[0-9]{6}_[0-9]{3}$'
       OR inet_server_port() IS DISTINCT FROM 5433 THEN RAISE EXCEPTION 'destino_divergente'; END IF;
    IF p_id IS NULL OR p_id !~ '^[a-f0-9]{32}$'
    THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='identidade_invalida'; END IF;
    SELECT revision INTO scope_id FROM operacional.alertad_v2_scope_head WHERE singleton=1 FOR SHARE;
    -- Same order as the worker: scope before command admission.
    PERFORM pg_advisory_xact_lock(1094992690,1);
    snapshot:=operacional.alertad_v2_web_snapshot();
    IF (snapshot->>'scope_revision')::bigint IS DISTINCT FROM scope_id
    THEN RAISE EXCEPTION 'conflito_escopo'; END IF;
    root_health:=(snapshot->'health_documents'->>'runtime')::json;
    directory_health:=(snapshot->'health_documents'->>'directory')::json;
    IF coalesce(root_health->>'status','') NOT IN ('running','capturing','capturing_with_gaps','recovering')
       OR root_health->>'heartbeat_utc' IS NULL
       OR (snapshot->>'projection_text')::json->>'updated_at_utc' IS NULL
       OR extract(epoch FROM instant-(root_health->>'heartbeat_utc')::timestamptz) NOT BETWEEN -5 AND 90
       OR extract(epoch FROM instant-((snapshot->>'projection_text')::json->>'updated_at_utc')::timestamptz) NOT BETWEEN -5 AND 90
    THEN RETURN jsonb_build_object('result',jsonb_build_object('status','unavailable','reason','runtime')); END IF;
    IF coalesce(directory_health->>'status','') IN ('failed','stopped','health_unavailable','heartbeat_expired')
       OR directory_health->>'heartbeat_utc' IS NULL
       OR extract(epoch FROM instant-(directory_health->>'heartbeat_utc')::timestamptz) NOT BETWEEN -5 AND 90
    THEN RETURN jsonb_build_object('result',jsonb_build_object('status','unavailable','reason','directory')); END IF;
    SELECT owner_pid,scope_revision INTO worker_pid,worker_scope FROM operacional.alertad_v2_worker_fence WHERE id=1;
    IF worker_scope IS DISTINCT FROM scope_id OR worker_pid IS NULL OR NOT EXISTS(
        SELECT 1 FROM pg_catalog.pg_locks WHERE locktype='advisory' AND pid=worker_pid AND classid=4281906::oid
        AND objid=7::oid AND objsubid=2 AND granted
        AND database=(SELECT oid FROM pg_catalog.pg_database WHERE datname=current_database()))
    THEN RETURN jsonb_build_object('result',jsonb_build_object('status','unavailable','reason','worker')); END IF;
    SELECT count(*),'['||string_agg(to_json(account_sid)::text,',' ORDER BY account_sid)||']'
        INTO count_accounts,body FROM operacional.alertad_v2_scope_accounts WHERE revision=scope_id;
    IF count_accounts NOT BETWEEN 1 AND 500 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='escopo_manual_invalido'; END IF;
    IF (SELECT count(*) FROM operacional.alertad_v2_commands_worker)<>count_accounts OR EXISTS(
        SELECT 1 FROM operacional.alertad_v2_commands_worker w WHERE NOT EXISTS(
            SELECT 1 FROM operacional.alertad_v2_scope_accounts a WHERE a.revision=scope_id AND a.account_sid=w.account)
        OR extract(epoch FROM instant-w.heartbeat::timestamptz) NOT BETWEEN -5 AND 90)
    THEN RETURN jsonb_build_object('result',jsonb_build_object('status','unavailable','reason','worker')); END IF;
    request_digest:=encode(sha256(convert_to(body,'UTF8')),'hex');
    SELECT c.digest INTO existing FROM operacional.alertad_v2_commands_commands c WHERE c.id=p_id;
    IF FOUND THEN
        IF existing<>request_digest THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='conflito_identidade'; END IF;
        RETURN jsonb_build_object('result',operacional.alertad_v2_web_status_internal(p_id,instant),
            'evaluated_at_utc',to_char(instant AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
    END IF;
    SELECT c.id INTO existing FROM operacional.alertad_v2_commands_commands c WHERE c.digest=request_digest
        AND c.status IN ('pending','running') AND c.created_at>(to_char((instant-interval '15 minutes') AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00')
        ORDER BY c.created_at DESC,c.source_order LIMIT 1;
    IF FOUND THEN
        RETURN jsonb_build_object('result',operacional.alertad_v2_web_status_internal(existing,instant)||jsonb_build_object('reused',true),
            'evaluated_at_utc',to_char(instant AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00');
    END IF;
    IF (SELECT count(*) FROM operacional.alertad_v2_commands_commands WHERE status IN ('pending','running'))>=128
    THEN RAISE EXCEPTION USING ERRCODE='54000',MESSAGE='fila_manual_cheia'; END IF;
    UPDATE operacional.alertad_v2_table_control SET source_highwater=source_highwater+1
        WHERE store_kind='commands' AND table_name='commands' AND source_highwater<9223372036854775807 RETURNING source_highwater INTO next_order;
    IF NOT FOUND THEN RAISE EXCEPTION 'contador_nao_confirmado'; END IF;
    stamp:=to_char(instant AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US')||'+00:00';
    INSERT INTO operacional.alertad_v2_commands_commands VALUES(next_order,p_id,request_digest,body,'pending',stamp,stamp,0,0);
    RETURN jsonb_build_object('result',operacional.alertad_v2_web_status_internal(p_id,instant),'evaluated_at_utc',stamp);
END $$;

REVOKE ALL ON FUNCTION operacional.alertad_v2_web_snapshot(),operacional.alertad_v2_web_details(text,integer,integer),
    operacional.alertad_v2_web_status_internal(text,timestamptz),operacional.alertad_v2_web_status(text),operacional.alertad_v2_web_request(text) FROM PUBLIC,sentinel_reader;
REVOKE ALL ON FUNCTION operacional.alertad_v2_web_status_internal(text,timestamptz) FROM sentinel_api;
GRANT USAGE ON SCHEMA operacional TO sentinel_api;
GRANT EXECUTE ON FUNCTION operacional.alertad_v2_web_snapshot(),operacional.alertad_v2_web_details(text,integer,integer),
    operacional.alertad_v2_web_status(text),operacional.alertad_v2_web_request(text) TO sentinel_api;
COMMIT;
