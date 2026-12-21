"""AP, configured WLAN and native RF projections inside the primary transaction."""

from datetime import datetime, timezone
import json

from scripts.database.import_ap_catalog import AP_COLUMNS, SITE_COLUMNS
from scripts.database.import_wlan_catalog import COLUMNS as WLAN_COLUMNS
from services import operational_ap_postgres as aps, operational_wlan_postgres as wlans
from scripts.database import capture_ap_radio_catalog as rf_capture, import_ap_radio_catalog as rf_import
from scripts.database import sync_ap_radio_catalog as rf_sync
from services.regional_structure_repository import READ_SQL, _decode


def _require(condition):
    if not condition:
        from services.unifi_observation_repository import UniFiObservationError
        raise UniFiObservationError('conflito')


def prepare(cursor, payload, *, read_only=False, published=None):
    cursor.execute(READ_SQL if read_only else READ_SQL + ' FOR SHARE')
    regions = _decode(cursor.fetchone()).payload
    published = published or datetime.now(timezone.utc)
    ap_snapshot = aps.prepare_ap_snapshot(payload, regions, published)
    wlan_snapshot = wlans.prepare_wlan_snapshot(payload, regions, published)
    # This is an in-memory canonical artifact, not a claim to hash live-file bytes.
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True, allow_nan=False).encode()
    radio_catalog = rf_import.build_catalog(rf_capture._encode(rf_capture.capture_payload(raw, published)))
    return ap_snapshot, wlan_snapshot, radio_catalog


def verify_aps(cursor, snapshot):
    for row in snapshot.sites:
        cursor.execute('SELECT ' + ','.join((*SITE_COLUMNS, 'coletado_em')) +
            ' FROM operacional.sites_unifi WHERE controladora_id=%s AND id_origem=%s', row[:2])
        _require(cursor.fetchone() == row)
    fields = ','.join('host(ip)' if name == 'ip' else name for name in AP_COLUMNS)
    for row in snapshot.catalog.aps:
        cursor.execute('SELECT ' + fields +
            ' FROM operacional.aps_unifi WHERE controladora_id=%s AND mac=%s', row[:2])
        _require(cursor.fetchone() == row)
        cursor.execute(aps.MARKER_SQL, row[:2])
        _require(cursor.fetchone() == (row[11], aps._row_digest(snapshot, row)))


def verify_wlans(cursor, snapshot):
    for row in snapshot.catalog.rows:
        cursor.execute('SELECT ' + ','.join(WLAN_COLUMNS) +
            ' FROM operacional.wlans_unifi WHERE controladora_id=%s AND site_id=%s AND id_origem=%s', row[:3])
        actual = cursor.fetchone()
        _require(actual is not None)
        actual = (*actual[:6], tuple(actual[6]), *actual[7:])
        _require(actual == row)
        cursor.execute(wlans.MARKER_SQL, row[:3])
        _require(cursor.fetchone() == (row[7], wlans._row_digest(snapshot, row)))


def project(cursor, payload, *, bootstrap):
    ap_snapshot, wlan_snapshot, radio_catalog = prepare(cursor, payload)
    _require(aps.write_ap_snapshot_in_transaction(cursor, ap_snapshot) in {'sincronizado', 'sem_alteracoes'})
    _require(wlans.write_wlan_snapshot_in_transaction(cursor, wlan_snapshot) in {'sincronizado', 'sem_alteracoes'})
    _require(rf_sync.write_catalog_in_transaction(cursor, radio_catalog, primary_bootstrap=bootstrap)
             in {'sincronizado', 'ja_sincronizado'})
    verify_aps(cursor, ap_snapshot)
    verify_wlans(cursor, wlan_snapshot)
    report = rf_sync._report(rf_sync._state(cursor), radio_catalog,
                            rf_capture.destination_status(cursor, radio_catalog.payload))
    _require(report['conteudo_ja_sincronizado'] and report['destino_compativel'])


def verify(cursor, payload):
    """Check every mirror in the caller's read-only SQL snapshot, without writes."""
    state = rf_sync._state(cursor)
    _require(state[1] is not None)
    ap_snapshot, wlan_snapshot, radio_catalog = prepare(cursor, payload,
        read_only=True, published=state[1][0])
    verify_aps(cursor, ap_snapshot)
    verify_wlans(cursor, wlan_snapshot)
    report = rf_sync._report(state, radio_catalog, rf_capture.destination_status(cursor, radio_catalog.payload))
    _require(report['conteudo_ja_sincronizado'] and report['destino_compativel'])
