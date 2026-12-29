from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
import json
import unittest
from unittest.mock import Mock

from services.alertad_v2_web_gateway import WebGateway, RPC, panel
from services.alertad_v2_capture_sql import CaptureSQLError
from scripts.database.rehearse_alertad_v2_web_gateway import RoleSession

DATABASE='sentinel_alertad_v2_web_20261229_120000_001'
NOW=datetime(2026,12,29,15,tzinfo=timezone.utc)
SID='S-1-5-21-1-2-3-11'


def snapshot():
    body={'enabled':True,'accounts':[{'account_sid':SID,'account_name':'Synthetic','access_data_available':True}],
          'alerts':[],'health':{},'health_message':'','updated_at_utc':NOW.isoformat()}
    health={name:json.dumps({'status':'running','heartbeat_utc':NOW.isoformat()}) for name in ('runtime','directory','publication')}
    return {'projection_text':json.dumps(body),'accounts':[SID],'scope_revision':1,'health_documents':health}


class Connection:
    def __init__(self, *, role='sentinel_api', failure=None):
        self.role,self.failure=role,failure
        self.statements=[]
        self.response=None

    def __enter__(self):
        return self

    def __exit__(self,*args):
        pass

    @contextmanager
    def cursor(self):
        yield self

    def execute(self,sql,params=()):
        self.statements.append((sql,params))
        if sql.startswith('SET '):
            return
        if sql.startswith('SELECT current_database()'):
            self.response=(DATABASE,self.role,5433)
            return
        if self.failure:
            raise self.failure
        if sql==RPC['snapshot']:
            self.response=(snapshot(),)
        elif sql==RPC['details']:
            self.response=({'authentications':[],'lockouts':[],'offset':params[1],'limit':params[2],'has_more':False},)
        elif sql in (RPC['request'],RPC['status']):
            self.response=({'result':{'id':params[0],'status':'pending','checked':0,'failed':0}},)
        else:
            raise AssertionError('client issued SQL outside the four RPCs')

    def fetchone(self):
        return self.response


class GatewayTests(unittest.TestCase):
    def test_unauthorized_request_never_consults_sql_or_parses_identifiers(self):
        factory=Mock(side_effect=AssertionError('no SQL'))
        gateway=WebGateway(DATABASE,factory)
        for operation in (lambda:gateway.monitor(allowed=False),lambda:gateway.request(allowed=False),
                          lambda:gateway.status('invalid',allowed=False)):
            with self.assertRaises(PermissionError):
                operation()
        self.assertEqual(gateway.notifications(allowed=False),[])
        factory.assert_not_called()

    def test_monitor_and_details_use_bound_rpcs_and_refuse_outside_scope(self):
        connection=Connection()
        gateway=WebGateway(DATABASE,lambda:connection)
        self.assertEqual(len(gateway.monitor(allowed=True,now=NOW)['accounts']),1)
        self.assertEqual(gateway.monitor(allowed=True,now=NOW,sid=SID,offset=1,limit=2)['offset'],1)
        self.assertIn((RPC['details'],(SID,1,2)),connection.statements)
        before=len([sql for sql,args in connection.statements if sql==RPC['details']])
        with self.assertRaises(LookupError):
            gateway.monitor(allowed=True,now=NOW,sid='outside')
        self.assertEqual(len([sql for sql,args in connection.statements if sql==RPC['details']]),before)

    def test_collector_identity_is_refused_instead_of_silently_downgrading(self):
        connection=Connection(role='sentinel_collector')
        with self.assertRaises(CaptureSQLError) as error:
            WebGateway(DATABASE,lambda:connection).monitor(allowed=True,now=NOW)
        self.assertEqual(error.exception.code,'identidade_api_divergente')
        self.assertFalse(any(sql in RPC.values() for sql,args in connection.statements))

    def test_invalid_page_and_manual_identity_never_open_sql(self):
        factory=Mock(side_effect=AssertionError('no SQL'))
        gateway=WebGateway(DATABASE,factory)
        with self.assertRaises(ValueError):
            gateway.monitor(allowed=True,offset=-1)
        with self.assertRaises(ValueError):
            gateway.request(allowed=True,request_id='not-valid')
        factory.assert_not_called()
        with self.assertRaises(CaptureSQLError):
            WebGateway('sentinel',factory)

    def test_component_expiry_and_projection_scope_remain_fail_closed(self):
        result=panel(snapshot(),now=NOW+timedelta(seconds=91))
        self.assertTrue(result['health']['stale'])
        self.assertTrue(result['health']['directory']['stale'])
        self.assertFalse(result['accounts'][0]['access_data_available'])
        wire=snapshot()
        wire['accounts']=[]
        with self.assertRaises(CaptureSQLError):
            panel(wire,now=NOW)

    def test_lost_commit_returns_identifier_for_status_reconciliation_without_automatic_retry(self):
        connection=Connection()
        @contextmanager
        def uncertain():
            yield connection
            raise RuntimeError('private acknowledgement failure')
        gateway=WebGateway(DATABASE,uncertain)
        with self.assertRaises(CaptureSQLError) as error:
            gateway.request(allowed=True,request_id='b'*32)
        self.assertEqual(error.exception.code,'commit_incerto')
        self.assertEqual(error.exception.request_id,'b'*32)
        self.assertEqual(sum(sql==RPC['request'] for sql,args in connection.statements),1)
        self.assertNotIn('private',str(error.exception))

    def test_database_outage_is_not_an_empty_successful_feed(self):
        gateway=WebGateway(DATABASE,lambda:Connection(failure=RuntimeError('private details')))
        with self.assertRaises(CaptureSQLError) as error:
            gateway.notifications(allowed=True,now=NOW)
        self.assertEqual(error.exception.code,'indisponivel')
        self.assertNotIn('private',str(error.exception))

    def test_native_role_proof_selects_role_after_transaction_mode_before_queries(self):
        class Raw(Connection):
            def execute(self,sql,params=()):
                if sql=='SET LOCAL ROLE sentinel_api':
                    self.role='sentinel_api'
                if sql.startswith('SELECT ') and self.role!='sentinel_api':
                    raise AssertionError('data query before selecting API role')
                return super().execute(sql,params)
        raw=Raw(role='sentinel_admin')
        @contextmanager
        def factory():
            yield RoleSession(raw)
        WebGateway(DATABASE,factory).monitor(allowed=True,now=NOW)
        statements=[sql for sql,args in raw.statements]
        self.assertTrue(statements[0].startswith('SET TRANSACTION '))
        self.assertLess(statements.index('SET LOCAL ROLE sentinel_api'),statements.index(RPC['snapshot']))

    def test_rpc_errors_have_fixed_messages_and_do_not_expose_driver_text(self):
        class DriverError(RuntimeError):
            def __init__(self,state):
                self.sqlstate=state
                super().__init__('private SQL and parameters')
        for state,kind in (('22023',ValueError),('P0002',LookupError),('42501',PermissionError),('54000',RuntimeError)):
            gateway=WebGateway(DATABASE,lambda:Connection(failure=DriverError(state)))
            with self.assertRaises(kind) as error:
                gateway.status('b'*32,allowed=True)
            self.assertNotIn('private',str(error.exception))

    def test_refresh_keeps_existing_poll_contract_for_mailbox_unavailability(self):
        class Unavailable(Connection):
            def __init__(self,reason):
                super().__init__()
                self.reason=reason

            def execute(self,sql,params=()):
                super().execute(sql,params)
                if sql==RPC['request']:
                    self.response=({'result':{'status':'unavailable','reason':self.reason}},)
        for reason in ('worker','runtime','directory'):
            result=WebGateway(DATABASE,lambda:Unavailable(reason)).refresh(allowed=True)
            self.assertEqual('poll_timeout_seconds' in result,reason=='worker')


if __name__=='__main__':
    unittest.main()
