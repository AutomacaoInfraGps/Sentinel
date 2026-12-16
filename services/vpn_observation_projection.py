"""Project only the supplied VPN group using the regional authority in the same transaction."""

from scripts.database.capture_fortimanager_vpns import capture, encode
from scripts.database.import_fortimanager_vpns import build_catalog
from services.regional_structure_repository import READ_SQL, _decode


def prepare_projection(cursor, payload, *, lock_regional=False):
    cursor.execute(READ_SQL + (' FOR SHARE' if lock_regional else ''))
    regions = _decode(cursor.fetchone()).payload
    # Synthetic envelopes contain only this group and this SQL regional snapshot.
    # Their digests never claim to hash the retired JSON or shared operational file.
    return build_catalog(encode(capture(encode({'groups': {'vpns': payload}}), encode(regions))))
