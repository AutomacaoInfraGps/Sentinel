"""Generated closed directory/mailbox statements; see build_alertad_v2_directory_queries.py."""

DIRECTORY = {
    'INSERT INTO email_cycles VALUES(?)': (
        'INSERT INTO operacional.alertad_v2_directory_email_cycles AS current_row (source_order,cycle) VALUES (%s,%s)',
        'email_cycles'),
    'INSERT INTO lock_events VALUES(?,?)': (
        'INSERT INTO operacional.alertad_v2_directory_lock_events AS current_row (source_order,event_key,digest) VALUES (%s,%s,%s)',
        'lock_events'),
    'INSERT INTO lockouts VALUES(?,?,?,?,NULL,NULL) ON CONFLICT(account) DO UPDATE SET revision=excluded.revision,at=excluded.at,locked=excluded.locked,checked_at=NULL,error=NULL': (
        'INSERT INTO operacional.alertad_v2_directory_lockouts AS current_row (source_order,account,revision,at,locked,checked_at,error) VALUES (%s,%s,%s,%s,%s,NULL,NULL) ON CONFLICT(account) DO UPDATE SET revision=excluded.revision,at=excluded.at,locked=excluded.locked,checked_at=NULL,error=NULL',
        'lockouts'),
    'INSERT INTO passwords VALUES(?,?) ON CONFLICT(account) DO UPDATE SET state_json=excluded.state_json': (
        'INSERT INTO operacional.alertad_v2_directory_passwords AS current_row (source_order,account,state_json) VALUES (%s,%s,%s) ON CONFLICT(account) DO UPDATE SET state_json=excluded.state_json',
        'passwords'),
    'INSERT INTO requests VALUES(?,?)': (
        'INSERT INTO operacional.alertad_v2_directory_requests AS current_row (source_order,request_id,digest) VALUES (%s,%s,%s)',
        'requests'),
    'INSERT INTO scope VALUES(?,1) ON CONFLICT(account) DO UPDATE SET enabled=1': (
        'INSERT INTO operacional.alertad_v2_directory_scope AS current_row (source_order,account,enabled) VALUES (%s,%s,1) ON CONFLICT(account) DO UPDATE SET enabled=1',
        'scope'),
    'INSERT OR IGNORE INTO email_cycles VALUES(?)': (
        'INSERT INTO operacional.alertad_v2_directory_email_cycles AS current_row (source_order,cycle) VALUES (%s,%s) ON CONFLICT(cycle) DO NOTHING',
        'email_cycles'),
    'INSERT OR IGNORE INTO jobs VALUES(?,?,?,?,?,?,?,?,?,NULL)': (
        'INSERT INTO operacional.alertad_v2_directory_jobs AS current_row (source_order,job_id,account,kind,day,request_id,revision,step,due,status,token) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NULL) ON CONFLICT(job_id) DO NOTHING',
        'jobs'),
    'INSERT OR IGNORE INTO notices VALUES(?,?,?,?,?,?,?,?)': (
        'INSERT INTO operacional.alertad_v2_directory_notices AS current_row (source_order,notice_id,account,kind,channel,day,cycle,days,payload_json) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(notice_id) DO NOTHING',
        'notices'),
    'INSERT OR IGNORE INTO query_audit VALUES(?,?,?,?,?,?)': (
        'INSERT INTO operacional.alertad_v2_directory_query_audit AS current_row (source_order,job_id,account,kind,started_at,finished_at,result) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(job_id) DO NOTHING',
        'query_audit'),
    "SELECT * FROM jobs WHERE status='running'": (
        "SELECT * FROM operacional.alertad_v2_directory_jobs WHERE status='running' ORDER BY source_order",
        None),
    'SELECT * FROM lockouts WHERE account=?': (
        'SELECT * FROM operacional.alertad_v2_directory_lockouts WHERE account=%s',
        None),
    'SELECT * FROM notices ORDER BY rowid': (
        'SELECT * FROM operacional.alertad_v2_directory_notices ORDER BY source_order',
        None),
    'SELECT 1 FROM email_cycles WHERE cycle=?': (
        'SELECT 1 FROM operacional.alertad_v2_directory_email_cycles WHERE cycle=%s',
        None),
    "SELECT 1 FROM jobs WHERE job_id=? AND token=? AND status='running'": (
        "SELECT 1 FROM operacional.alertad_v2_directory_jobs WHERE job_id=%s AND token=%s AND status='running'",
        None),
    "SELECT 1 FROM jobs WHERE kind='password' AND request_id IS NULL AND day=? AND status IN ('pending','running') LIMIT 1": (
        "SELECT 1 FROM operacional.alertad_v2_directory_jobs WHERE kind='password' AND request_id IS NULL AND day=%s AND status IN ('pending','running') LIMIT 1",
        None),
    'SELECT 1 FROM scope WHERE account=? AND enabled=1': (
        'SELECT 1 FROM operacional.alertad_v2_directory_scope WHERE account=%s AND enabled=1',
        None),
    'SELECT account FROM scope WHERE enabled=1': (
        'SELECT account FROM operacional.alertad_v2_directory_scope WHERE enabled=1 ORDER BY source_order',
        None),
    'SELECT digest FROM lock_events WHERE event_key=?': (
        'SELECT digest FROM operacional.alertad_v2_directory_lock_events WHERE event_key=%s',
        None),
    'SELECT digest FROM requests WHERE request_id=?': (
        'SELECT digest FROM operacional.alertad_v2_directory_requests WHERE request_id=%s',
        None),
    "SELECT j.* FROM jobs j JOIN scope s ON s.account=j.account WHERE j.status='pending' AND s.enabled=1 AND j.due<=? ORDER BY j.due,j.job_id LIMIT 1": (
        "SELECT j.* FROM operacional.alertad_v2_directory_jobs j JOIN operacional.alertad_v2_directory_scope s ON s.account=j.account WHERE j.status='pending' AND s.enabled=1 AND j.due<=%s ORDER BY j.due,j.job_id LIMIT 1",
        None),
    'SELECT state_json FROM passwords WHERE account=?': (
        'SELECT state_json FROM operacional.alertad_v2_directory_passwords WHERE account=%s',
        None),
    'SELECT status,COUNT(*) FROM jobs WHERE request_id=? GROUP BY status': (
        'SELECT status,COUNT(*) FROM operacional.alertad_v2_directory_jobs WHERE request_id=%s GROUP BY status',
        None),
    "UPDATE jobs SET status='cancelled' WHERE account=? AND kind='lockout' AND status='pending'": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status='cancelled' WHERE account=%s AND kind='lockout' AND status='pending'",
        None),
    "UPDATE jobs SET status='cancelled' WHERE job_id=?": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status='cancelled' WHERE job_id=%s",
        None),
    "UPDATE jobs SET status='cancelled' WHERE kind='password' AND request_id IS NULL AND status='pending' AND day<?": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status='cancelled' WHERE kind='password' AND request_id IS NULL AND status='pending' AND day<%s",
        None),
    "UPDATE jobs SET status='cancelled' WHERE request_id=? AND status='pending'": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status='cancelled' WHERE request_id=%s AND status='pending'",
        None),
    "UPDATE jobs SET status='cancelled' WHERE status='pending' AND account IN (SELECT account FROM scope WHERE enabled=0)": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status='cancelled' WHERE status='pending' AND account IN (SELECT account FROM operacional.alertad_v2_directory_scope WHERE enabled=0)",
        None),
    "UPDATE jobs SET status='running',token=? WHERE job_id=?": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status='running',token=%s WHERE job_id=%s",
        None),
    'UPDATE jobs SET status=? WHERE job_id=?': (
        'UPDATE operacional.alertad_v2_directory_jobs SET status=%s WHERE job_id=%s',
        None),
    "UPDATE jobs SET status=CASE WHEN kind='lockout' THEN 'pending' ELSE 'failed' END,token=NULL WHERE status='running'": (
        "UPDATE operacional.alertad_v2_directory_jobs SET status=CASE WHEN kind='lockout' THEN 'pending' ELSE 'failed' END,token=NULL WHERE status='running'",
        None),
    'UPDATE lockouts SET checked_at=?,locked=?,error=? WHERE account=?': (
        'UPDATE operacional.alertad_v2_directory_lockouts SET checked_at=%s,locked=%s,error=%s WHERE account=%s',
        None),
    'UPDATE scope SET enabled=0': (
        'UPDATE operacional.alertad_v2_directory_scope SET enabled=0',
        None),
}

COMMANDS = {
    'DELETE FROM worker': (
        'DELETE FROM operacional.alertad_v2_commands_worker',
        None),
    'INSERT INTO commands VALUES(?,?,?,?,?,?,0,0)': (
        'INSERT INTO operacional.alertad_v2_commands_commands AS current_row (source_order,id,digest,targets,status,created_at,updated_at,checked,failed) VALUES (%s,%s,%s,%s,%s,%s,%s,0,0)',
        'commands'),
    'INSERT INTO worker VALUES(?,?)': (
        'INSERT INTO operacional.alertad_v2_commands_worker AS current_row (source_order,account,heartbeat) VALUES (%s,%s,%s)',
        'worker'),
    "SELECT COUNT(*) FROM commands WHERE status IN ('pending','running')": (
        "SELECT COUNT(*) FROM operacional.alertad_v2_commands_commands WHERE status IN ('pending','running')",
        None),
    'SELECT account,heartbeat FROM worker': (
        'SELECT account,heartbeat FROM operacional.alertad_v2_commands_worker',
        None),
    'SELECT digest FROM commands WHERE id=?': (
        'SELECT digest FROM operacional.alertad_v2_commands_commands WHERE id=%s',
        None),
    "SELECT id FROM commands WHERE digest=? AND status IN ('pending','running') AND created_at>? ORDER BY created_at DESC LIMIT 1": (
        "SELECT id FROM operacional.alertad_v2_commands_commands WHERE digest=%s AND status IN ('pending','running') AND created_at>%s ORDER BY created_at DESC LIMIT 1",
        None),
    'SELECT id,status,created_at,updated_at,checked,failed FROM commands WHERE id=?': (
        'SELECT id,status,created_at,updated_at,checked,failed FROM operacional.alertad_v2_commands_commands WHERE id=%s',
        None),
    "SELECT id,targets,created_at FROM commands WHERE status IN ('pending','running') ORDER BY created_at LIMIT 4": (
        "SELECT id,targets,created_at FROM operacional.alertad_v2_commands_commands WHERE status IN ('pending','running') ORDER BY created_at,source_order LIMIT 4",
        None),
    "UPDATE commands SET status='expired',updated_at=? WHERE id=?": (
        "UPDATE operacional.alertad_v2_commands_commands SET status='expired',updated_at=%s WHERE id=%s",
        None),
    "UPDATE commands SET status='failed',failed=1,updated_at=? WHERE id=?": (
        "UPDATE operacional.alertad_v2_commands_commands SET status='failed',failed=1,updated_at=%s WHERE id=%s",
        None),
    'UPDATE commands SET status=?,checked=?,failed=?,updated_at=? WHERE id=?': (
        'UPDATE operacional.alertad_v2_commands_commands SET status=%s,checked=%s,failed=%s,updated_at=%s WHERE id=%s',
        None),
}
