"""Local ForwardedEvents adapter. Importing this module never opens Windows APIs."""
from datetime import datetime, timezone
import hashlib
import json
import os
import re
import xml.etree.ElementTree as ET

from .capture import SourceUnavailable
from .contracts import Cursor, Envelope, MAX_EVENT_BYTES, SourcePage, nonempty
from .recovery import CoverageGap, SourceSnapshot


NAMESPACE = {'e': 'http://schemas.microsoft.com/win/2004/08/events/event'}
QUERY = '*[System[(EventID=4624 or EventID=4625 or EventID=4768 or EventID=4771 or EventID=4776 or EventID=4740 or EventID=4767)]]'


class NativeReadError(RuntimeError):
    def __init__(self, code):
        self.winerror = code
        super().__init__('native event log operation failed')


def error_code(exc):
    value = getattr(exc, 'winerror', None)
    return value if type(value) is int else exc.args[0] if exc.args and type(exc.args[0]) is int else None


def safe_xml(xml):
    if not isinstance(xml, str) or len(xml.encode('utf-8')) > MAX_EVENT_BYTES or '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ValueError('unsafe or oversized event XML')
    return ET.fromstring(xml)


class Scope:
    def __init__(self, accounts, *, domains):
        if not isinstance(accounts, dict) or not 1 <= len(accounts) <= 10000:
            raise ValueError('bounded account scope required')
        self.accounts, self.names = {}, {}
        for sid, name in accounts.items():
            if not isinstance(sid, str) or not re.fullmatch(r'S-1-5-21-(?:\d+-){3}\d+', sid.upper()):
                raise ValueError('domain SID required')
            nonempty(name, 'account name', 256)
            self.accounts[sid.upper()] = name
            self.names.setdefault(name.casefold(), set()).add(sid.upper())
        self.domains = set()
        for domain in domains:
            nonempty(domain, 'domain', 253)
            self.domains.add(domain.casefold())
        if not self.domains:
            raise ValueError('trusted domain names required')

    def resolve(self, sid, name, domain, computer):
        if sid and sid not in {'-', 'S-1-0-0'}:
            return sid.upper() if sid.upper() in self.accounts else None
        name, domain, computer = name.casefold(), domain.casefold(), computer.casefold()
        if '\\' in name:
            prefix, name = name.split('\\', 1)
            if domain and domain != prefix:
                return None
            domain = prefix
        if '@' in name:
            name, suffix = name.rsplit('@', 1)
            if suffix not in self.domains:
                return None
            domain = suffix
        if domain and domain not in self.domains:
            return None
        if not domain and not any('.' in item and computer.endswith('.' + item) for item in self.domains):
            return None
        matches = self.names.get(name, ())
        return next(iter(matches)) if len(matches) == 1 else None


def parse_xml(xml):
    root = safe_xml(xml)
    def system(name):
        node = root.find('e:System/e:' + name, NAMESPACE)
        if node is None:
            raise ValueError('missing system field')
        return node
    code = int(system('EventID').text)
    raw_time = system('TimeCreated').attrib['SystemTime']
    occurred = datetime.fromisoformat(raw_time.replace('Z', '+00:00'))
    if occurred.utcoffset() is None:
        raise ValueError('timezone required')
    computer, channel, record = (system(name).text for name in ('Computer', 'Channel', 'EventRecordID'))
    for value in (computer, channel, record, raw_time):
        nonempty(value, 'event identity', 512)
    key = hashlib.sha256(json.dumps([computer.casefold(), channel.casefold(), record, code, raw_time],
                                     separators=(',', ':')).encode()).hexdigest()
    fields = {}
    for data in root.findall('e:EventData/e:Data', NAMESPACE):
        name = data.attrib.get('Name')
        if name in fields:
            raise ValueError('ambiguous event data')
        fields[name] = data.text or ''
    raw_sid = fields.get('TargetUserSid') or fields.get('TargetSid')
    raw_name = fields.get('TargetUserName') or '-'
    raw_domain = fields.get('TargetDomainName') or ''
    account = raw_sid if raw_sid and raw_sid not in {'-', 'S-1-0-0'} else 'unresolved-' + hashlib.sha256(
        json.dumps([raw_name.casefold(), raw_domain.casefold()], separators=(',', ':')).encode()).hexdigest()
    payload = {'account_id': account, 'account_name': fields.get('TargetUserName') or '-',
               'event_id': code, 'source_computer': computer,
               'source_channel': channel, 'source_record_id': record, 'source_time_raw': raw_time,
               'status': fields.get('Status') or None, 'substatus': fields.get('SubStatus') or None,
               'ip_address': fields.get('IpAddress') or None,
               'workstation': fields.get('WorkstationName') or fields.get('Workstation') or None,
               'logon_type': fields.get('LogonType') or None,
               'authentication_package': fields.get('AuthenticationPackageName') or None}
    if code in {4740, 4767}:
        payload['kind'] = 'lockout'
    else:
        if code not in {4624, 4625, 4768, 4771, 4776}:
            raise ValueError('unsupported event')
        status = fields.get('Status')
        if code in {4768, 4776} and not status:
            raise ValueError('outcome requires status')
        payload['kind'] = 'authentication'
        payload['outcome'] = ('success' if code == 4624 or (code in {4768, 4776} and int(status, 16) == 0) else 'failure')
    payload.update(identity_source='windows_xml', raw_target_sid=raw_sid,
                   raw_target_name=raw_name, raw_target_domain=raw_domain)
    return Envelope(key, occurred, json.dumps(payload, ensure_ascii=False))


def bookmark_identity(xml):
    root = safe_xml(xml)
    values = sorted((node.attrib.get('Channel', '').casefold(), node.attrib.get('RecordId', ''))
                    for node in root.iter() if node.tag.rsplit('}', 1)[-1] == 'Bookmark')
    if not values or any(not channel or not record for channel, record in values):
        raise ValueError('invalid source bookmark')
    return tuple(values)


class WindowsLog:
    def __init__(self, *, channel='ForwardedEvents', api=None):
        if channel != 'ForwardedEvents':
            raise ValueError('only local ForwardedEvents is supported')
        self.channel, self._api = channel, api

    def _load(self):
        if self._api is None:
            if os.name != 'nt':
                raise SourceUnavailable('windows_required')
            try:
                import win32evtlog
            except ImportError as exc:
                raise SourceUnavailable('pywin32_required') from exc
            self._api = win32evtlog
        return self._api

    @staticmethod
    def _close(handles):
        for handle in reversed(handles):
            handle.Close()

    def _generation(self):
        api = self._load()
        handle = api.EvtOpenLog(self.channel, api.EvtOpenChannelPath, Session=None)
        try:
            created, _ = api.EvtGetLogInfo(handle, api.EvtLogCreationTime)
            value = created.isoformat() if hasattr(created, 'isoformat') else str(created)
            return hashlib.sha256((self.channel + '|' + value).encode()).hexdigest()
        finally:
            handle.Close()

    def _bookmark(self, api, event, handles):
        bookmark = api.EvtCreateBookmark(None)
        handles.append(bookmark)
        api.EvtUpdateBookmark(bookmark, event)
        return str(api.EvtRender(bookmark, api.EvtRenderBookmark))

    def snapshot(self):
        handles = []
        api = self._load()
        try:
            generation = self._generation()
            result = api.EvtQuery(self.channel, api.EvtQueryChannelPath | api.EvtQueryReverseDirection, QUERY, Session=None)
            handles.append(result)
            try:
                events = tuple(api.EvtNext(result, 1, 1000, 0))
            except Exception as exc:
                if error_code(exc) != 259:
                    raise
                events = ()
            handles.extend(events)
            tail = self._bookmark(api, events[0], handles) if events else None
            head = None
            if tail is not None:
                forward = api.EvtQuery(self.channel, api.EvtQueryChannelPath | api.EvtQueryForwardDirection, QUERY, Session=None)
                handles.append(forward)
                oldest = tuple(api.EvtNext(forward, 1, 1000, 0))
                handles.extend(oldest)
                head = self._bookmark(api, oldest[0], handles) if oldest else None
                if head is None:
                    raise CoverageGap('source changed during snapshot')
            if generation != self._generation():
                raise CoverageGap('generation changed during snapshot')
            return SourceSnapshot(generation, tail, head)
        except SourceUnavailable:
            raise
        except Exception as exc:
            raise SourceUnavailable('snapshot_failed_' + str(error_code(exc) or 'unknown')) from exc
        finally:
            self._close(handles)

    def open_range(self, *, generation, through, first=None):
        parent = self
        class Range:
            def read_after(self, cursor, *, max_events, max_bytes):
                return parent.read_range(generation=generation, through=through, cursor=cursor, first=first,
                                         max_events=max_events, max_bytes=max_bytes)
        return Range()

    def read_range(self, *, generation, through, cursor, max_events, max_bytes, first=None):
        if type(max_events) is not int or not 1 <= max_events <= 500 or type(max_bytes) is not int or max_bytes < MAX_EVENT_BYTES:
            raise ValueError('invalid native page budget')
        handles = []
        api = self._load()
        try:
            if self._generation() != generation or (cursor and cursor.generation != generation):
                raise CoverageGap('generation changed')
            if through is not None:
                upper_result = api.EvtQuery(self.channel, api.EvtQueryChannelPath | api.EvtQueryForwardDirection, QUERY, Session=None)
                handles.append(upper_result)
                upper_bookmark = api.EvtCreateBookmark(through)
                handles.append(upper_bookmark)
                try:
                    api.EvtSeek(upper_result, 0, api.EvtSeekRelativeToBookmark | api.EvtSeekStrict, upper_bookmark, 0)
                except Exception as exc:
                    if error_code(exc) in {13, 1168, 15008, 15011}:
                        raise CoverageGap('upper_bookmark_not_retained') from exc
                    raise
            result = api.EvtQuery(self.channel, api.EvtQueryChannelPath | api.EvtQueryForwardDirection, QUERY, Session=None)
            handles.append(result)
            if cursor:
                bookmark = api.EvtCreateBookmark(cursor.position)
                handles.append(bookmark)
                flags = api.EvtSeekRelativeToBookmark | api.EvtSeekStrict
                try:
                    api.EvtSeek(result, 0, flags, bookmark, 0)
                except Exception as exc:
                    if error_code(exc) in {13, 1168, 15008, 15011}:
                        raise CoverageGap('bookmark_not_retained') from exc
                    raise
                try:
                    api.EvtSeek(result, 1, flags, bookmark, 0)
                except Exception as exc:
                    if error_code(exc) == 1168:
                        try:
                            api.EvtSeek(result, 0, flags, bookmark, 0)
                        except Exception as validation_error:
                            if error_code(validation_error) in {13, 1168, 15008, 15011}:
                                raise CoverageGap('bookmark_evicted_during_seek') from validation_error
                            raise
                        return SourcePage((), cursor, False)
                    raise
            count = min(max_events, 31)
            try:
                events = tuple(api.EvtNext(result, count, 1000, 0))
            except Exception as exc:
                if error_code(exc) != 259:
                    raise
                events = ()
            handles.extend(events)
            rows, size, position = [], 0, cursor
            reached = False
            for event in events:
                xml = str(api.EvtRender(event, api.EvtRenderEventXml))
                try:
                    envelope = parse_xml(xml)
                except (ValueError, KeyError, TypeError, ET.ParseError):
                    digest = hashlib.sha256(xml.encode('utf-8')).hexdigest()
                    envelope = Envelope(digest, datetime(1970, 1, 1, tzinfo=timezone.utc),
                        json.dumps({'kind': 'invalid', 'reason': 'invalid_windows_xml', 'evidence_sha256': digest,
                                    'evidence_excerpt': xml[:4096]}))
                if size + envelope.byte_size > max_bytes:
                    break
                bookmark = self._bookmark(api, event, handles)
                if cursor is None and not rows and first is not None and bookmark_identity(bookmark) != bookmark_identity(first):
                    raise CoverageGap('first retained position changed')
                rows.append(envelope)
                size += envelope.byte_size
                position = Cursor(bookmark, generation, (position.sequence if position else 0) + 1)
                if through is not None and bookmark_identity(bookmark) == bookmark_identity(through):
                    # Preserve the exact durable boundary token even if native
                    # XML serialization differs in attribute order/spacing.
                    position = Cursor(through, generation, position.sequence)
                    reached = True
                    break
            return SourcePage(tuple(rows), position, not reached and (len(events) == count or len(rows) < len(events)))
        except SourceUnavailable:
            raise
        except Exception as exc:
            # The caller receives a code, never XML, account or native message.
            raise SourceUnavailable('native_read_failed_' + str(error_code(exc) or 'unknown')) from exc
        finally:
            self._close(handles)
