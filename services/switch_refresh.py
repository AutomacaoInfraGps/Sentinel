"""Private Zabbix batch collector: do not publish an incomplete API response."""

from gerenciar_switches import GerenciadorSwitches
from services.switch_observation_repository import SwitchObservationError


class ZabbixSwitchRefresh(GerenciadorSwitches):
    def _carregar_switches_api_unlocked(self):
        self._refresh_api_failed = False
        return super()._carregar_switches_api_unlocked()

    def _call_api(self, method, params):
        response = super()._call_api(method, params)
        if (not isinstance(response, dict) or 'error' in response
                or not isinstance(response.get('result'), list)):
            self._refresh_api_failed = True
            raise SwitchObservationError()
        return response

    def _salvar_status_cache(self, cache, **kwargs):
        # Some legacy optional collectors catch network exceptions. Remember
        # their API failure until the publication boundary instead of turning
        # missing problems/maintenance into a successful healthy snapshot.
        if getattr(self, '_refresh_api_failed', False):
            raise SwitchObservationError()
        return super()._salvar_status_cache(cache, **kwargs)
