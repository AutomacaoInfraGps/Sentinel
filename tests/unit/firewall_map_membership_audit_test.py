import unittest

from scripts.database.audit_firewall_map_membership import compare


class MembershipAuditTest(unittest.TestCase):
    def test_missing_membership_and_maintenance_are_distinct_without_exporting_devices(self):
        primary = {'REG_PILOT': [{'serial': 'PRIVATE', 'status_disponibilidade': 'offline'}]}
        cached = {'regionais': [{'codigo': 'REG_PILOT', 'em_manutencao': True,
                                'firewalls': [], 'alertas': []}]}
        result = compare(primary, cached, ['REG_PILOT'])['REG_PILOT']
        self.assertEqual(result['publicados_ausentes_cache'], 1)
        self.assertEqual(result['offline_sql'], 1)
        self.assertTrue(result['regional_em_manutencao_cache'])
        self.assertNotIn('PRIVATE', str(result))
        self.assertEqual(cached['regionais'][0]['firewalls'], [])


if __name__ == '__main__':
    unittest.main()
