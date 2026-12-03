from datetime import datetime, timezone
import unittest

from alertad_v2.contracts import Cursor
from alertad_v2.recovery import CoverageGap
from alertad_v2.windows_source import WindowsLog, parse_xml, Scope, NativeReadError


XML = '''<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System>
<EventID>4771</EventID><TimeCreated SystemTime="2026-12-03T12:00:00.1234567Z"/>
<EventRecordID>100</EventRecordID><Channel>Security</Channel><Computer>dc.example.test</Computer>
</System><EventData><Data Name="TargetUserName">service-a</Data><Data Name="TargetSid">S-1-5-21-1-2-3-10</Data>
<Data Name="Status">0x18</Data><Data Name="IpAddress">192.0.2.1</Data></EventData></Event>'''


class Handle:
    def __init__(self, value):
        self.value, self.closed = value, False
    def Close(self):
        self.closed = True


class FakeApi:
    EvtQueryChannelPath = 1
    EvtQueryForwardDirection = 256
    EvtQueryReverseDirection = 512
    EvtOpenChannelPath = 1
    EvtLogCreationTime = 0
    EvtSeekRelativeToBookmark = 4
    EvtSeekStrict = 65536
    EvtRenderEventXml = 1
    EvtRenderBookmark = 2

    def __init__(self):
        self.handles, self.requests = [], []
        self.rows = [(XML, '<BookmarkList><Bookmark Channel="ForwardedEvents" RecordId="10"/></BookmarkList>')]
        self.bad_seek = False
        self.anchor = None

    def handle(self, value):
        result = Handle(value)
        self.handles.append(result)
        return result

    def EvtOpenLog(self, channel, flags, Session):
        assert Session is None
        return self.handle('log')

    def EvtGetLogInfo(self, handle, flag):
        return datetime(2026, 1, 1, tzinfo=timezone.utc), 0

    def EvtQuery(self, channel, flags, query, Session):
        assert channel == 'ForwardedEvents' and Session is None
        self.anchor = None
        return self.handle('query')

    def EvtCreateBookmark(self, value):
        return self.handle(value)

    def EvtSeek(self, query, offset, flags, bookmark, timeout):
        if self.bad_seek:
            raise NativeReadError(1168)
        self.anchor = bookmark.value if offset else None

    def EvtNext(self, query, count, timeout, flags):
        self.requests.append(count)
        if self.anchor:
            return ()
        return tuple(self.handle(row) for row in self.rows[:count])

    def EvtUpdateBookmark(self, bookmark, event):
        bookmark.value = event.value[1]

    def EvtRender(self, handle, mode):
        return handle.value[0] if mode == self.EvtRenderEventXml else handle.value


class WindowsTests(unittest.TestCase):
    def scope(self):
        return Scope({'S-1-5-21-1-2-3-10': 'service-a'}, domains=('example.test',))

    def test_parser_preserves_100ns_identity_and_protocol_fields(self):
        first = parse_xml(XML)
        second = parse_xml(XML.replace('.1234567Z', '.1234568Z'))
        self.assertNotEqual(first.event_key, second.event_key)
        import json
        payload = json.loads(first.payload_json)
        self.assertEqual(payload['account_id'], 'S-1-5-21-1-2-3-10')
        self.assertEqual(payload['status'], '0x18')
        self.assertEqual(payload['outcome'], 'failure')

    def test_capture_parser_has_no_scope_dependency(self):
        import inspect
        self.assertEqual(tuple(inspect.signature(parse_xml).parameters), ('xml',))

    def test_unknown_scope_is_filtered_in_processing_not_during_capture(self):
        import json
        value = parse_xml(XML.replace('S-1-5-21-1-2-3-10', 'S-1-5-21-9-9-9-99'))
        self.assertEqual(json.loads(value.payload_json)['account_id'], 'S-1-5-21-9-9-9-99')

    def test_native_page_caps_31_without_lookahead_and_closes_all_handles(self):
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        page = log.open_range(generation=snapshot.generation, through=snapshot.tail).read_after(None, max_events=500, max_bytes=1048576)
        self.assertEqual(len(page.events), 1)
        self.assertEqual(api.requests, [1, 1, 31])
        self.assertFalse(page.has_more)
        self.assertTrue(all(handle.closed for handle in api.handles))

    def test_missing_bookmark_is_explicit_gap_never_a_silent_reset(self):
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        api.bad_seek = True
        with self.assertRaises(CoverageGap):
            log.open_range(generation=snapshot.generation, through=None).read_after(
                Cursor(snapshot.tail, snapshot.generation, 0), max_events=500, max_bytes=1048576)
        self.assertTrue(all(handle.closed for handle in api.handles))

    def test_last_bookmark_with_no_new_event_is_idle(self):
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        page = log.open_range(generation=snapshot.generation, through=None).read_after(
            Cursor(snapshot.tail, snapshot.generation, 0), max_events=500, max_bytes=1048576)
        self.assertEqual(page.events, ())
        self.assertFalse(page.has_more)

    def test_remote_channels_and_non_scope_input_are_rejected(self):
        with self.assertRaises(ValueError):
            WindowsLog(channel='Security', api=FakeApi())
        with self.assertRaises(ValueError):
            Scope({}, domains=())

    def test_first_retained_bookmark_must_match_persisted_snapshot(self):
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        with self.assertRaises(CoverageGap):
            log.open_range(generation=snapshot.generation, through=snapshot.tail,
                first=snapshot.head.replace('RecordId="10"', 'RecordId="9"')).read_after(None, max_events=31, max_bytes=65536)

    def test_native_timeout_is_unavailable_instead_of_empty_or_gap(self):
        from alertad_v2.capture import SourceUnavailable
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        api.EvtNext = lambda *args: (_ for _ in ()).throw(NativeReadError(1460))
        with self.assertRaises(SourceUnavailable) as result:
            log.open_range(generation=snapshot.generation, through=None).read_after(None, max_events=31, max_bytes=65536)
        self.assertNotIsInstance(result.exception, CoverageGap)

    def test_missing_upper_boundary_prevents_reading_past_a_lost_historical_range(self):
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        api.bad_seek = True
        before = len(api.requests)
        with self.assertRaises(CoverageGap):
            log.open_range(generation=snapshot.generation, through=snapshot.tail).read_after(None, max_events=31, max_bytes=65536)
        self.assertEqual(len(api.requests), before)

    def test_equivalent_upper_bookmark_is_saved_with_the_persisted_boundary_token(self):
        api = FakeApi()
        log = WindowsLog(api=api)
        snapshot = log.snapshot()
        upper = snapshot.tail.replace('Channel="ForwardedEvents" RecordId="10"', 'RecordId="10" Channel="ForwardedEvents"')
        page = log.open_range(generation=snapshot.generation, through=upper).read_after(None, max_events=31, max_bytes=65536)
        self.assertFalse(page.has_more)
        self.assertEqual(page.next_cursor.position, upper)
