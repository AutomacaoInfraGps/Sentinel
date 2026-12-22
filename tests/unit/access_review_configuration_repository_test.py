from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from services import access_review_configuration_repository as repository
from tests.unit.regional_access_repository_test import Model


def sample():
    return {'auditorias':{'areas':['firewalls','linux','windows','admanager'], 'tentativas':2},
            'linux':{'zabbix_url':'https://PRIVATE_ZABBIX/path','grafana_url':'https://PRIVATE_GRAFANA',
                     'verify_tls':False, 'allow_http':True, 'browser_channel':'msedge',
                     'timeout_seconds':40, 'viewport':{'width':1920,'height':1080}},
            'admanager':{'admanager_url':'http://PRIVATE_ADMANAGER','verify_tls':True,'allow_http':True},
            'firewalls':{'fortimanager_url':'https://PRIVATE_MANAGER', 'fortianalyzer_url':'https://PRIVATE_ANALYZER',
                         'fortimanager_adom':'PRIVATE_ADOM', 'fortianalyzer_adom':'PRIVATE_ADOM',
                         'verify_tls':False, 'allow_http':True},
            'notifications':{'sino_habilitado':True}, 'sharepoint':None}


class ConfigurationRepositoryTest(unittest.TestCase):
    def setUp(self):
        # Shared transactional SQL model only; patch its SELECT identifier to
        # exercise the new repository's statements against the same contract.
        self.query = patch('tests.unit.regional_access_repository_test.repository.READ_SQL', repository.READ_SQL)
        self.query.start()
        self.addCleanup(self.query.stop)
        self.model = Model()
        self.repo = repository.AccessReviewConfigurationRepository(connection_factory=self.model.connection)

    def test_initialize_read_and_cas_save_preserve_absence_values_and_order(self):
        payload = sample()
        first = self.repo.initialize(payload)
        self.assertEqual((first.revision,first.payload),(1,payload))
        first.payload['linux']['verify_tls'] = True
        self.assertFalse(self.repo.read().payload['linux']['verify_tls'])
        second = self.repo.save(payload, expected_revision=1)
        self.assertEqual(second.revision,2)
        self.assertEqual(self.repo.read().payload, payload)
        self.assertIsNone(second.payload['sharepoint'])
        self.assertNotIn('timeout_seconds',second.payload['auditorias'])
        self.assertIn(True,self.model.reads)

    def test_competing_revision_and_duplicate_initialize_do_not_replace_data(self):
        self.repo.initialize(sample())
        before = deepcopy(self.model.row)
        for action in (lambda:self.repo.initialize(sample()), lambda:self.repo.save(sample(),expected_revision=9)):
            with self.assertRaises(repository.ConfigurationStoreError) as raised:
                action()
            self.assertEqual(raised.exception.code,'conflito')
            self.assertEqual(self.model.row,before)

    def test_source_changed_rolls_back_initialization(self):
        with self.assertRaises(repository.ConfigurationStoreError):
            self.repo.initialize(sample(),verify_source=lambda:False)
        self.assertIsNone(self.model.row)

    def test_identity_failure_and_commit_failure_are_sanitized(self):
        self.model.identity = ('other','other',5432)
        with self.assertRaises(repository.ConfigurationStoreError) as raised:
            self.repo.initialize(sample())
        self.assertNotIn('PRIVATE',str(raised.exception))
        self.assertIsNone(self.model.row)
        self.model.identity = ('sentinel','sentinel_collector',5433)
        self.model.fail_commit = True
        with self.assertRaises(repository.ConfigurationStoreError):
            self.repo.initialize(sample())
        self.assertIsNone(self.model.row)

    def test_partial_row_corrupt_return_and_invalid_revisions_are_rejected(self):
        with self.assertRaises(repository.ConfigurationStoreError) as raised:
            self.repo.read()
        self.assertEqual(raised.exception.code,'nao_inicializado')
        self.model.corrupt_return = True
        with self.assertRaises(repository.ConfigurationStoreError):
            self.repo.initialize(sample())
        self.assertIsNone(self.model.row)
        for value in (True,0,-1,2**63):
            with self.assertRaises(repository.ConfigurationStoreError):
                self.repo.save(sample(),expected_revision=value)


class ConfigurationValidationTest(unittest.TestCase):
    def test_unknown_fields_credentials_signed_urls_and_bad_types_are_rejected(self):
        changes = [lambda p:p['linux'].update(password='PRIVATE_SECRET'),
                   lambda p:p['linux'].update(zabbix_url='https://user:PRIVATE_SECRET@host'),
                   lambda p:p['linux'].update(zabbix_url='https://host?sig=PRIVATE_SECRET'),
                   lambda p:p['linux'].update(viewport={'width':True,'height':1080}),
                   lambda p:p['auditorias'].update(tentativas=True),
                   lambda p:p['auditorias'].update(areas=[]),
                   lambda p:p['auditorias'].update(areas=['PRIVATE_AREA']),
                   lambda p:p['notifications'].update(sino_habilitado='yes'),
                   lambda p:p['admanager'].update(allow_http=False)]
        for change in changes:
            payload=sample(); change(payload)
            with self.assertRaises(repository.ConfigurationStoreError) as raised:
                repository.validate(payload)
            self.assertNotIn('PRIVATE',str(raised.exception))

    def test_absent_empty_false_are_distinct_and_defaults_not_injected(self):
        for value in (None, {}, {'sino_habilitado':False}):
            payload=sample(); payload['notifications']=value
            self.assertEqual(repository.validate(payload),payload)
        payload=sample(); payload['auditorias']={}
        self.assertEqual(repository.validate(payload)['auditorias'],{})

    def test_sharepoint_destination_is_validated_but_not_normalized(self):
        payload=sample()
        payload['sharepoint']={'enabled':True,'site_url':'https://example.sharepoint.com/sites/Review/',
                               'folder_path':'Documentos Compartilhados/Revisoes'}
        self.assertEqual(repository.validate(payload),payload)
        payload['sharepoint']['folder_path']='../PRIVATE_PATH'
        with self.assertRaises(repository.ConfigurationStoreError):
            repository.validate(payload)

    def test_public_digest_omits_urls_adoms_and_destination_but_tracks_safe_parameters(self):
        payload=sample(); changed=deepcopy(payload)
        changed['linux']['zabbix_url']='https://OTHER_HOST/path'
        changed['firewalls']['fortimanager_adom']='OTHER_ADOM'
        self.assertEqual(repository.public_digest(payload),repository.public_digest(changed))
        changed['auditorias']['tentativas']=3
        self.assertNotEqual(repository.public_digest(payload),repository.public_digest(changed))
        self.assertNotIn('PRIVATE',repr(repository.ConfigurationSnapshot(1,payload)))


if __name__ == '__main__':
    unittest.main()
