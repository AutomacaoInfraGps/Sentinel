"""Generated V2 schema contract; imports no worker and opens no database."""

STORES = {'capture': {'application_id': 1094997554,
             'version': 3,
             'filename': 'capture.db',
             'tables': {'capture_events': {'columns': (('ingress_id', 'INTEGER', False, None, 1),
                                                       ('event_key', 'TEXT', True, None, 0),
                                                       ('occurred_at_utc', 'TEXT', True, None, 0),
                                                       ('payload_json', 'TEXT', True, None, 0),
                                                       ('digest', 'TEXT', True, None, 0),
                                                       ('captured_at_utc', 'TEXT', True, None, 0)),
                                           'foreign_keys': (),
                                           'sql': 'CREATE TABLE capture_events(\n'
                                                  '                ingress_id INTEGER PRIMARY KEY AUTOINCREMENT,\n'
                                                  '                event_key TEXT NOT NULL UNIQUE, '
                                                  'occurred_at_utc TEXT NOT NULL,\n'
                                                  '                payload_json TEXT NOT NULL, digest TEXT NOT '
                                                  'NULL, captured_at_utc TEXT NOT NULL)',
                                           'indexes': ()},
                        'capture_checkpoints': {'columns': (('source', 'TEXT', True, None, 1),
                                                            ('lane', 'TEXT', True, None, 2),
                                                            ('position', 'TEXT', True, None, 0),
                                                            ('generation', 'TEXT', True, None, 0),
                                                            ('sequence', 'INTEGER', True, None, 0),
                                                            ('updated_at_utc', 'TEXT', True, None, 0),
                                                            ('batch_digest', 'TEXT', True, None, 0)),
                                                'foreign_keys': (),
                                                'sql': 'CREATE TABLE capture_checkpoints(\n'
                                                       '                source TEXT NOT NULL, lane TEXT NOT NULL '
                                                       "CHECK(lane IN ('recent','recovery')),\n"
                                                       '                position TEXT NOT NULL, generation TEXT '
                                                       'NOT NULL, sequence INTEGER NOT NULL,\n'
                                                       '                updated_at_utc TEXT NOT NULL, '
                                                       'batch_digest TEXT NOT NULL, PRIMARY KEY(source,lane))',
                                                'indexes': ()},
                        'work_items': {'columns': (('event_key', 'TEXT', False, None, 1),
                                                   ('ingress_id', 'INTEGER', True, None, 0),
                                                   ('lane', 'TEXT', True, None, 0),
                                                   ('done', 'INTEGER', True, None, 0)),
                                       'foreign_keys': ((0,
                                                         0,
                                                         'capture_events',
                                                         'event_key',
                                                         'event_key',
                                                         'NO ACTION',
                                                         'NO ACTION',
                                                         'NONE'),),
                                       'sql': 'CREATE TABLE work_items(\n'
                                              '                event_key TEXT PRIMARY KEY REFERENCES '
                                              'capture_events(event_key),\n'
                                              '                ingress_id INTEGER NOT NULL, lane TEXT NOT NULL '
                                              "CHECK(lane IN ('recent','recovery')),\n"
                                              '                done INTEGER NOT NULL CHECK(done IN (0,1)))',
                                       'indexes': (('idx_work_pending',
                                                    'CREATE INDEX idx_work_pending ON '
                                                    'work_items(lane,done,ingress_id)'),)},
                        'queue_counters': {'columns': (('lane', 'TEXT', False, None, 1),
                                                       ('pending', 'INTEGER', True, None, 0)),
                                           'foreign_keys': (),
                                           'sql': 'CREATE TABLE queue_counters(lane TEXT PRIMARY KEY, pending '
                                                  'INTEGER NOT NULL CHECK(pending>=0))',
                                           'indexes': ()},
                        'capture_streams': {'columns': (('stream_id', 'TEXT', False, None, 1),
                                                        ('source', 'TEXT', True, None, 0),
                                                        ('lane', 'TEXT', True, None, 0),
                                                        ('lower_position', 'TEXT', False, None, 0),
                                                        ('upper_position', 'TEXT', False, None, 0),
                                                        ('generation', 'TEXT', True, None, 0),
                                                        ('status', 'TEXT', True, None, 0),
                                                        ('ordinal', 'INTEGER', True, None, 0),
                                                        ('first_position', 'TEXT', False, None, 0)),
                                            'foreign_keys': (),
                                            'sql': 'CREATE TABLE capture_streams(stream_id TEXT PRIMARY '
                                                   'KEY,source TEXT NOT NULL,\n'
                                                   '                lane TEXT NOT NULL CHECK(lane IN '
                                                   "('recent','recovery')),lower_position TEXT,\n"
                                                   '                upper_position TEXT,generation TEXT NOT '
                                                   'NULL,status TEXT NOT NULL,\n'
                                                   '                ordinal INTEGER NOT NULL '
                                                   'UNIQUE,first_position TEXT)',
                                            'indexes': ()},
                        'coverage_gaps': {'columns': (('gap_id', 'INTEGER', False, None, 1),
                                                      ('source', 'TEXT', True, None, 0),
                                                      ('stream_id', 'TEXT', True, None, 0),
                                                      ('reason', 'TEXT', True, None, 0),
                                                      ('created_at_utc', 'TEXT', True, None, 0)),
                                          'foreign_keys': (),
                                          'sql': 'CREATE TABLE coverage_gaps(gap_id INTEGER PRIMARY KEY,source '
                                                 'TEXT NOT NULL,\n'
                                                 '                stream_id TEXT NOT NULL UNIQUE,reason TEXT NOT '
                                                 'NULL,created_at_utc TEXT NOT NULL)',
                                          'indexes': ()}}},
 'effects': {'application_id': 1094993202,
             'version': 2,
             'filename': 'effects.db',
             'tables': {'metadata': {'columns': (('key', 'TEXT', False, None, 1),
                                                 ('value', 'TEXT', True, None, 0)),
                                     'foreign_keys': (),
                                     'sql': 'CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)',
                                     'indexes': ()},
                        'exceptions': {'columns': (('name', 'TEXT', False, None, 1),),
                                       'foreign_keys': (),
                                       'sql': 'CREATE TABLE exceptions(name TEXT PRIMARY KEY)',
                                       'indexes': ()},
                        'processed': {'columns': (('event_key', 'TEXT', False, None, 1),
                                                  ('digest', 'TEXT', True, None, 0),
                                                  ('disposition', 'TEXT', True, None, 0)),
                                      'foreign_keys': (),
                                      'sql': 'CREATE TABLE processed(event_key TEXT PRIMARY KEY,digest TEXT NOT '
                                             'NULL,disposition TEXT NOT NULL)',
                                      'indexes': ()},
                        'quarantine': {'columns': (('event_key', 'TEXT', False, None, 1),
                                                   ('reason', 'TEXT', True, None, 0)),
                                       'foreign_keys': (),
                                       'sql': 'CREATE TABLE quarantine(event_key TEXT PRIMARY KEY,reason TEXT NOT '
                                              'NULL)',
                                       'indexes': ()},
                        'accounts': {'columns': (('account_id', 'TEXT', False, None, 1),
                                                 ('name', 'TEXT', True, None, 0),
                                                 ('failures_hour', 'INTEGER', True, '0', 0),
                                                 ('level', 'INTEGER', True, '0', 0),
                                                 ('successes_total', 'INTEGER', True, '0', 0),
                                                 ('failures_total', 'INTEGER', True, '0', 0),
                                                 ('locked', 'INTEGER', False, None, 0),
                                                 ('lock_at', 'TEXT', False, None, 0),
                                                 ('lock_key', 'TEXT', False, None, 0)),
                                     'foreign_keys': (),
                                     'sql': 'CREATE TABLE accounts(account_id TEXT PRIMARY KEY,name TEXT NOT '
                                            'NULL,\n'
                                            '                failures_hour INTEGER NOT NULL DEFAULT 0,level '
                                            'INTEGER NOT NULL DEFAULT 0,\n'
                                            '                successes_total INTEGER NOT NULL DEFAULT '
                                            '0,failures_total INTEGER NOT NULL DEFAULT 0,\n'
                                            '                locked INTEGER,lock_at TEXT,lock_key TEXT)',
                                     'indexes': ()},
                        'window_entries': {'columns': (('event_key', 'TEXT', False, None, 1),
                                                       ('account_id', 'TEXT', True, None, 0),
                                                       ('protocol', 'INTEGER', True, None, 0),
                                                       ('occurred_at', 'TEXT', True, None, 0)),
                                           'foreign_keys': (),
                                           'sql': 'CREATE TABLE window_entries(event_key TEXT PRIMARY '
                                                  'KEY,account_id TEXT NOT NULL,\n'
                                                  '                protocol INTEGER NOT NULL,occurred_at TEXT NOT '
                                                  'NULL)',
                                           'indexes': (('idx_window_account',
                                                        'CREATE INDEX idx_window_account ON '
                                                        'window_entries(account_id,occurred_at)'),
                                                       ('idx_window_expire',
                                                        'CREATE INDEX idx_window_expire ON '
                                                        'window_entries(occurred_at)'))},
                        'window_counts': {'columns': (('account_id', 'TEXT', True, None, 1),
                                                      ('protocol', 'INTEGER', True, None, 2),
                                                      ('total', 'INTEGER', True, None, 0)),
                                          'foreign_keys': (),
                                          'sql': 'CREATE TABLE window_counts(account_id TEXT NOT NULL,protocol '
                                                 'INTEGER NOT NULL,\n'
                                                 '                total INTEGER NOT NULL CHECK(total>=0),PRIMARY '
                                                 'KEY(account_id,protocol))',
                                          'indexes': ()},
                        'alerts': {'columns': (('alert_id', 'TEXT', False, None, 1),
                                               ('account_id', 'TEXT', True, None, 0),
                                               ('kind', 'TEXT', True, None, 0),
                                               ('occurred_at', 'TEXT', True, None, 0),
                                               ('created_at', 'TEXT', True, None, 0),
                                               ('failure_count', 'INTEGER', True, None, 0),
                                               ('context_complete', 'INTEGER', True, '0', 0)),
                                   'foreign_keys': (),
                                   'sql': 'CREATE TABLE alerts(alert_id TEXT PRIMARY KEY,account_id TEXT NOT '
                                          'NULL,kind TEXT NOT NULL,\n'
                                          '                occurred_at TEXT NOT NULL,created_at TEXT NOT '
                                          'NULL,failure_count INTEGER NOT NULL,\n'
                                          '                context_complete INTEGER NOT NULL DEFAULT 0)',
                                   'indexes': (('idx_alert_cooldown',
                                                'CREATE INDEX idx_alert_cooldown ON '
                                                'alerts(account_id,kind,created_at)'),
                                               ('idx_alerts_month',
                                                'CREATE INDEX idx_alerts_month ON '
                                                'alerts(occurred_at,account_id,kind)'))},
                        'outbox': {'columns': (('alert_id', 'TEXT', False, None, 1),
                                               ('channel', 'TEXT', True, None, 0),
                                               ('status', 'TEXT', True, None, 0)),
                                   'foreign_keys': ((0,
                                                     0,
                                                     'alerts',
                                                     'alert_id',
                                                     'alert_id',
                                                     'NO ACTION',
                                                     'NO ACTION',
                                                     'NONE'),),
                                   'sql': 'CREATE TABLE outbox(alert_id TEXT PRIMARY KEY REFERENCES '
                                          'alerts(alert_id),\n'
                                          "                channel TEXT NOT NULL CHECK(channel='internal'),status "
                                          "TEXT NOT NULL CHECK(status='pending'))",
                                   'indexes': ()},
                        'daily_counts': {'columns': (('account_id', 'TEXT', True, None, 1),
                                                     ('day', 'TEXT', True, None, 2),
                                                     ('successes', 'INTEGER', True, None, 0),
                                                     ('failures', 'INTEGER', True, None, 0),
                                                     ('negotiations', 'INTEGER', True, None, 0),
                                                     ('after_lockout', 'INTEGER', True, None, 0)),
                                         'foreign_keys': (),
                                         'sql': 'CREATE TABLE daily_counts(account_id TEXT NOT NULL,day TEXT NOT '
                                                'NULL,\n'
                                                '                successes INTEGER NOT NULL,failures INTEGER NOT '
                                                'NULL,negotiations INTEGER NOT NULL,after_lockout INTEGER NOT '
                                                'NULL,PRIMARY KEY(account_id,day))',
                                         'indexes': ()},
                        'event_details': {'columns': (('event_key', 'TEXT', False, None, 1),
                                                      ('account_id', 'TEXT', True, None, 0),
                                                      ('kind', 'TEXT', True, None, 0),
                                                      ('occurred_at', 'TEXT', True, None, 0),
                                                      ('event_id', 'INTEGER', True, None, 0),
                                                      ('outcome', 'TEXT', False, None, 0),
                                                      ('fields_json', 'TEXT', True, None, 0),
                                                      ('day', 'TEXT', True, None, 0),
                                                      ('after_lockout', 'INTEGER', True, None, 0),
                                                      ('explicit_blocked', 'INTEGER', True, None, 0)),
                                          'foreign_keys': (),
                                          'sql': 'CREATE TABLE event_details(event_key TEXT PRIMARY '
                                                 'KEY,account_id TEXT NOT NULL,\n'
                                                 '                kind TEXT NOT NULL,occurred_at TEXT NOT '
                                                 'NULL,event_id INTEGER NOT NULL,outcome TEXT,fields_json TEXT '
                                                 'NOT NULL,\n'
                                                 '                day TEXT NOT NULL,after_lockout INTEGER NOT '
                                                 'NULL,explicit_blocked INTEGER NOT NULL)',
                                          'indexes': (('idx_details_account',
                                                       'CREATE INDEX idx_details_account ON '
                                                       'event_details(account_id,kind,occurred_at,event_key)'),)},
                        'latest_activity': {'columns': (('account_id', 'TEXT', False, None, 1),
                                                        ('occurred_at', 'TEXT', True, None, 0),
                                                        ('origin', 'TEXT', False, None, 0)),
                                            'foreign_keys': (),
                                            'sql': 'CREATE TABLE latest_activity(account_id TEXT PRIMARY '
                                                   'KEY,occurred_at TEXT NOT NULL,\n'
                                                   '                origin TEXT)',
                                            'indexes': ()}}},
 'directory': {'application_id': 1094997042,
               'version': 2,
               'filename': 'directory.db',
               'tables': {'scope': {'columns': (('account', 'TEXT', False, None, 1),
                                                ('enabled', 'INTEGER', True, None, 0)),
                                    'foreign_keys': (),
                                    'sql': 'CREATE TABLE scope(account TEXT PRIMARY KEY,enabled INTEGER NOT NULL)',
                                    'indexes': ()},
                          'passwords': {'columns': (('account', 'TEXT', False, None, 1),
                                                    ('state_json', 'TEXT', True, None, 0)),
                                        'foreign_keys': (),
                                        'sql': 'CREATE TABLE passwords(account TEXT PRIMARY KEY,state_json TEXT '
                                               'NOT NULL)',
                                        'indexes': ()},
                          'jobs': {'columns': (('job_id', 'TEXT', False, None, 1),
                                               ('account', 'TEXT', True, None, 0),
                                               ('kind', 'TEXT', True, None, 0),
                                               ('day', 'TEXT', False, None, 0),
                                               ('request_id', 'TEXT', False, None, 0),
                                               ('revision', 'TEXT', False, None, 0),
                                               ('step', 'INTEGER', True, None, 0),
                                               ('due', 'TEXT', True, None, 0),
                                               ('status', 'TEXT', True, None, 0),
                                               ('token', 'TEXT', False, None, 0)),
                                   'foreign_keys': (),
                                   'sql': 'CREATE TABLE jobs(job_id TEXT PRIMARY KEY,account TEXT NOT NULL,kind '
                                          'TEXT NOT NULL,\n'
                                          '                day TEXT,request_id TEXT,revision TEXT,step INTEGER '
                                          'NOT NULL,due TEXT NOT NULL,\n'
                                          '                status TEXT NOT NULL,token TEXT)',
                                   'indexes': (('idx_jobs_due',
                                                'CREATE INDEX idx_jobs_due ON jobs(status,due)'),)},
                          'requests': {'columns': (('request_id', 'TEXT', False, None, 1),
                                                   ('digest', 'TEXT', True, None, 0)),
                                       'foreign_keys': (),
                                       'sql': 'CREATE TABLE requests(request_id TEXT PRIMARY KEY,digest TEXT NOT '
                                              'NULL)',
                                       'indexes': ()},
                          'lockouts': {'columns': (('account', 'TEXT', False, None, 1),
                                                   ('revision', 'TEXT', True, None, 0),
                                                   ('at', 'TEXT', True, None, 0),
                                                   ('locked', 'INTEGER', True, None, 0),
                                                   ('checked_at', 'TEXT', False, None, 0),
                                                   ('error', 'TEXT', False, None, 0)),
                                       'foreign_keys': (),
                                       'sql': 'CREATE TABLE lockouts(account TEXT PRIMARY KEY,revision TEXT NOT '
                                              'NULL,at TEXT NOT NULL,locked INTEGER NOT NULL,checked_at '
                                              'TEXT,error TEXT)',
                                       'indexes': ()},
                          'lock_events': {'columns': (('event_key', 'TEXT', False, None, 1),
                                                      ('digest', 'TEXT', True, None, 0)),
                                          'foreign_keys': (),
                                          'sql': 'CREATE TABLE lock_events(event_key TEXT PRIMARY KEY,digest TEXT '
                                                 'NOT NULL)',
                                          'indexes': ()},
                          'email_cycles': {'columns': (('cycle', 'TEXT', False, None, 1),),
                                           'foreign_keys': (),
                                           'sql': 'CREATE TABLE email_cycles(cycle TEXT PRIMARY KEY)',
                                           'indexes': ()},
                          'notices': {'columns': (('notice_id', 'TEXT', False, None, 1),
                                                  ('account', 'TEXT', True, None, 0),
                                                  ('kind', 'TEXT', True, None, 0),
                                                  ('channel', 'TEXT', True, None, 0),
                                                  ('day', 'TEXT', True, None, 0),
                                                  ('cycle', 'TEXT', True, None, 0),
                                                  ('days', 'INTEGER', False, None, 0),
                                                  ('payload_json', 'TEXT', True, None, 0)),
                                      'foreign_keys': (),
                                      'sql': 'CREATE TABLE notices(notice_id TEXT PRIMARY KEY,account TEXT NOT '
                                             'NULL,kind TEXT NOT NULL,\n'
                                             '                channel TEXT NOT NULL CHECK(channel IN '
                                             "('teams','email')),day TEXT NOT NULL,\n"
                                             '                cycle TEXT NOT NULL,days INTEGER,payload_json TEXT '
                                             'NOT NULL)',
                                      'indexes': ()},
                          'query_audit': {'columns': (('job_id', 'TEXT', False, None, 1),
                                                      ('account', 'TEXT', True, None, 0),
                                                      ('kind', 'TEXT', True, None, 0),
                                                      ('started_at', 'TEXT', True, None, 0),
                                                      ('finished_at', 'TEXT', True, None, 0),
                                                      ('result', 'TEXT', True, None, 0)),
                                          'foreign_keys': (),
                                          'sql': 'CREATE TABLE query_audit(job_id TEXT PRIMARY KEY,account TEXT '
                                                 'NOT NULL,\n'
                                                 '                kind TEXT NOT NULL,started_at TEXT NOT '
                                                 'NULL,finished_at TEXT NOT NULL,result TEXT NOT NULL)',
                                          'indexes': (('idx_query_account',
                                                       'CREATE INDEX idx_query_account ON '
                                                       'query_audit(account,kind,finished_at)'),)}}},
 'commands': {'application_id': 1094992690,
              'version': 1,
              'filename': 'web_commands/commands.db',
              'tables': {'worker': {'columns': (('account', 'TEXT', False, None, 1),
                                                ('heartbeat', 'TEXT', True, None, 0)),
                                    'foreign_keys': (),
                                    'sql': 'CREATE TABLE worker(account TEXT PRIMARY KEY,heartbeat TEXT NOT NULL)',
                                    'indexes': ()},
                         'commands': {'columns': (('id', 'TEXT', False, None, 1),
                                                  ('digest', 'TEXT', True, None, 0),
                                                  ('targets', 'TEXT', True, None, 0),
                                                  ('status', 'TEXT', True, None, 0),
                                                  ('created_at', 'TEXT', True, None, 0),
                                                  ('updated_at', 'TEXT', True, None, 0),
                                                  ('checked', 'INTEGER', True, None, 0),
                                                  ('failed', 'INTEGER', True, None, 0)),
                                      'foreign_keys': (),
                                      'sql': 'CREATE TABLE commands(id TEXT PRIMARY KEY,digest TEXT NOT '
                                             'NULL,targets TEXT NOT NULL,\n'
                                             '                status TEXT NOT NULL,created_at TEXT NOT '
                                             'NULL,updated_at TEXT NOT NULL,checked INTEGER NOT NULL,failed '
                                             'INTEGER NOT NULL)',
                                      'indexes': (('idx_commands_pending',
                                                   'CREATE INDEX idx_commands_pending ON '
                                                   'commands(status,created_at)'),)}}}}
