from contextlib import contextmanager
from contextlib import redirect_stdout
import io
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock,Mock,patch

from scripts.database import rehearse_alertad_v2_web_gateway as proof


WEB='sentinel_alertad_v2_web_20261230_102520_380'
TEMPLATE='sentinel_alertad_v2_runtime_20261229_085130_341'


class ReadCursor:
    def __init__(self,*,owner=None,large=False,active=False):
        self.calls=[]
        self.owner,self.large,self.active=owner,large,active

    def execute(self,sql,params=()):
        self.calls.append((sql,params))
        if sql.startswith('SET '):
            self.result=None
        elif sql.startswith('SELECT current_database()'):
            self.result=(WEB,'sentinel_admin',5433,'E:/Sentinel/PostgreSQL/data')
        elif sql.startswith('SELECT tablename'):
            self.result=[('alertad_v2_fixture_'+str(i),) for i in range(39)]
        elif 'sum(pg_catalog.pg_total_relation_size' in sql:
            self.result=(65*1024*1024 if self.large else 1024,)
        elif sql.startswith('SELECT count(*)'):
            self.result=(1,)
        elif sql.startswith('SELECT version,epoch,owner_pid'):
            self.result=(1,2,self.owner)
        elif sql.startswith('SELECT 1 FROM '):
            self.result=(1,) if self.active else None
        elif 'to_regprocedure' in sql:
            self.result=[(True,)]*5
        elif sql.startswith('SELECT c.relname,a.attname'):
            self.result=[('fixture','id','text',True)]
        else:
            raise AssertionError('Unexpected non-read statement')

    def fetchone(self): return self.result
    def fetchall(self): return self.result


class ResumeTests(unittest.TestCase):
    def test_initial_snapshot_is_readonly_bounded_and_checks_idle_owner(self):
        for changes,rejected in (({},False),({'owner':123},True),({'large':True},True),({'active':True},True)):
            cursor=ReadCursor(**changes)
            @contextmanager
            def factory():
                connection=MagicMock()
                connection.cursor.return_value.__enter__.return_value=cursor
                yield connection
            with self.subTest(changes=changes), patch('scripts.database.postgresql_backup.table_fingerprints',return_value=[{'rows':1}]) as fingerprints:
                if rejected:
                    with self.assertRaises(ValueError): proof.initial_snapshot(WEB,factory)
                    fingerprints.assert_not_called()
                else:
                    self.assertEqual(proof.initial_snapshot(WEB,factory),([('fixture','id','text',True)],[{'rows':1}]))
                self.assertTrue(cursor.calls[0][0].endswith('REPEATABLE READ, READ ONLY'))
                self.assertTrue(all(sql.startswith(('SELECT ','SET ')) for sql,_ in cursor.calls))

    def test_matching_contents_allow_checkpoint_without_opening_collector_or_writing(self):
        factory=Mock()
        with patch.object(proof,'initial_snapshot',side_effect=[('columns','data'),('columns','data')]):
            report=proof.check_initial(WEB,TEMPLATE,factory)
        self.assertTrue(report['estado_integral_confere_com_template'])
        self.assertFalse(report['gravacoes_executadas'])
        factory.assert_not_called()

    def test_divergent_contents_refuse_resume_without_reset(self):
        with patch.object(proof,'initial_snapshot',side_effect=[('columns','changed'),('columns','original')]):
            with self.assertRaises(proof.core.CaptureSQLError) as failure:
                proof.check_initial(WEB,TEMPLATE,Mock())
        self.assertEqual(failure.exception.code,'retomada_recusada')

    def test_production_and_wrong_prefix_never_open_a_connection(self):
        for database,template in (('sentinel',TEMPLATE),(WEB,'sentinel'),(TEMPLATE,TEMPLATE)):
            factory=Mock()
            with self.assertRaises(ValueError): proof.check_initial(database,template,factory)
            factory.assert_not_called()

    def test_empty_password_is_refused_and_whitespace_is_preserved(self):
        with patch.object(proof.getpass,'getpass',return_value=''):
            with self.assertRaises(ValueError): proof.read_admin_password()
        with patch.object(proof.getpass,'getpass',return_value=' synthetic '):
            self.assertEqual(proof.read_admin_password(),' synthetic ')

    def test_connection_categories_do_not_return_raw_error_text(self):
        for text,expected in (
            ('PRIVATE no password supplied','senha_nao_informada'),
            ('PRIVATE password authentication failed','autenticacao_senha_recusada'),
            ('PRIVATE in recovery mode','servidor_indisponivel'),
            ('PRIVATE connection refused','conexao_recusada'),
            ('PRIVATE timeout expired','tempo_conexao_excedido'),
            ('PRIVATE too many clients','limite_de_conexoes'),
            ('PRIVATE unknown','nao_confirmado'),
        ):
            self.assertEqual(proof.connection_failure_code(RuntimeError(text)),expected)

    def test_check_only_does_not_read_collector_secret_or_start_exercise(self):
        connect=Mock()
        def check(database,template,factory,**kwargs):
            factory(database)
            return {'gravacoes_executadas':False}
        output=io.StringIO()
        with patch.dict(sys.modules,{'psycopg':SimpleNamespace(connect=connect)}), \
                patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(proof,'read_admin_password',return_value='PRIVATE_PASSWORD'), \
                patch('services.operational_postgres_credentials.read_collector_password') as secret, \
                patch.object(proof,'check_initial',side_effect=check), \
                patch.object(proof,'exercise') as exercise,redirect_stdout(output):
            self.assertEqual(proof.main(['--database',WEB,'--template-database',TEMPLATE,
                                         '--check-initial','--password-gui']),0)
        secret.assert_not_called()
        exercise.assert_not_called()
        self.assertIn('default_transaction_read_only=on',connect.call_args.kwargs['options'])
        self.assertNotIn('PRIVATE_PASSWORD',output.getvalue())

    def test_refused_resume_never_starts_exercise_or_resets_state(self):
        with patch.dict(sys.modules,{'psycopg':SimpleNamespace(connect=Mock())}), \
                patch('scripts.database.postgresql_backup.runtime_guard'), \
                patch.object(proof,'read_admin_password',return_value='PRIVATE_PASSWORD'), \
                patch('services.operational_postgres_credentials.read_collector_password') as secret, \
                patch.object(proof,'check_initial',side_effect=proof.core.CaptureSQLError('retomada_recusada')), \
                patch.object(proof,'exercise') as exercise,redirect_stdout(io.StringIO()):
            self.assertEqual(proof.main(['--database',WEB,'--template-database',TEMPLATE,'--resume-initial']),1)
        secret.assert_not_called()
        exercise.assert_not_called()


if __name__=='__main__': unittest.main()
