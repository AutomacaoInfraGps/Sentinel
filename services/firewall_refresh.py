"""Decide when the existing sequential map cycle needs a firewall collection."""

from datetime import datetime

from services import firewall_observation_storage


COLLECTION_INTERVAL_SECONDS = 4 * 60


def collection_due():
    """Read confirmed SQL evidence only; never query equipment or start a worker."""
    if not firewall_observation_storage.enabled():
        return False
    payload = firewall_observation_storage.read(firewall_observation_storage.SOURCE_PATH).payload
    try:
        checked_at = datetime.fromisoformat(str(payload.get('atualizado_em') or ''))
        if checked_at.tzinfo is not None:
            checked_at = checked_at.astimezone().replace(tzinfo=None)
        age = (datetime.now() - checked_at).total_seconds()
        return not 0 <= age <= COLLECTION_INTERVAL_SECONDS
    except (ValueError, TypeError):
        return True
