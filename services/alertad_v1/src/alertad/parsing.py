from __future__ import annotations

from datetime import datetime, timezone
from xml.etree import ElementTree

from .models import (ADGroupEvent, AccountLockoutEvent, AuthenticationEvent,
                     EVENT_DEFINITIONS, LOCKOUT_EVENT_IDS, AUTHENTICATION_EVENT_IDS)


MAX_EVENT_XML_CHARACTERS = 1_000_000
SECURITY_PROVIDER = "Microsoft-Windows-Security-Auditing"

class EventParseError(ValueError):
    """XML ausente, inválido ou sem campos obrigatórios."""


class UnsupportedEventError(EventParseError):
    """Event ID fora do contrato atual."""


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(parent: ElementTree.Element, name: str) -> ElementTree.Element | None:
    return next((item for item in parent if _local_name(item.tag) == name), None)


def _text(element: ElementTree.Element | None) -> str | None:
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value if value and value != "-" else None


def _required(value: str | None, field_name: str) -> str:
    if value is None:
        raise EventParseError(f"Campo obrigatório ausente: {field_name}")
    return value


def _parse_timestamp(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise EventParseError("System/TimeCreated/@SystemTime inválido") from exc
    if parsed.tzinfo is None:
        raise EventParseError("System/TimeCreated/@SystemTime deve possuir fuso horário")
    return parsed.astimezone(timezone.utc)


def parse_windows_event(
    xml_text: str, *, include_lockouts: bool = False, include_authentication: bool = False,
) -> ADGroupEvent | AccountLockoutEvent | AuthenticationEvent:
    if not isinstance(xml_text, str) or not xml_text.strip():
        raise EventParseError("XML do evento não pode ser vazio")
    if len(xml_text) > MAX_EVENT_XML_CHARACTERS:
        raise EventParseError("XML do evento excede o tamanho máximo permitido")
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as exc:
        raise EventParseError("XML do evento inválido") from exc

    if _local_name(root.tag) != "Event":
        raise EventParseError("Elemento raiz deve ser Event")

    system = _child(root, "System")
    event_data = _child(root, "EventData")
    if system is None or event_data is None:
        raise EventParseError("XML deve conter System e EventData")

    provider = _child(system, "Provider")
    provider_name = provider.get("Name") if provider is not None else None
    if provider_name != SECURITY_PROVIDER:
        raise EventParseError("System/Provider não corresponde à auditoria de segurança")

    event_id_text = _required(_text(_child(system, "EventID")), "System/EventID")
    try:
        event_id = int(event_id_text)
    except ValueError as exc:
        raise EventParseError("System/EventID deve ser numérico") from exc

    definition = EVENT_DEFINITIONS.get(event_id)
    if (definition is None and not (include_lockouts and event_id in LOCKOUT_EVENT_IDS)
            and not (include_authentication and event_id in AUTHENTICATION_EVENT_IDS)):
        raise UnsupportedEventError(f"Event ID não suportado: {event_id}")

    record_id_text = _required(
        _text(_child(system, "EventRecordID")),
        "System/EventRecordID",
    )
    try:
        event_record_id = int(record_id_text)
    except ValueError as exc:
        raise EventParseError("System/EventRecordID deve ser numérico") from exc
    if event_record_id < 1:
        raise EventParseError("System/EventRecordID deve ser positivo")

    time_created = _child(system, "TimeCreated")
    timestamp_text = time_created.get("SystemTime") if time_created is not None else None
    timestamp = _parse_timestamp(
        _required(timestamp_text, "System/TimeCreated/@SystemTime")
    )

    values: dict[str, str | None] = {}
    for item in event_data:
        if _local_name(item.tag) == "Data" and item.get("Name"):
            name = item.get("Name", "")
            if name in values:
                raise EventParseError(f"Campo EventData duplicado: {name}")
            values[name] = _text(item)

    if event_id in AUTHENTICATION_EVENT_IDS:
        from .directory import sid_to_bytes

        sid = values.get('TargetSid') or values.get('TargetUserSid')
        if sid and sid.upper() != 'S-1-0-0':
            try:
                sid_to_bytes(sid)
            except ValueError as exc:
                raise EventParseError('SID da conta inválido') from exc
            sid = sid.upper()
        else:
            sid = None
        status = values.get('Status')
        substatus = values.get('SubStatus')
        for field, value in (('Status', status), ('SubStatus', substatus)):
            if value is not None:
                try:
                    number = int(value, 16)
                    if not 0 <= number <= 0xFFFFFFFF:
                        raise ValueError()
                except ValueError as exc:
                    raise EventParseError(f'{field} inválido') from exc
        if event_id in {4768, 4771, 4776} and status is None:
            raise EventParseError('Evento sem código de resultado')
        success = event_id == 4624 or (
            event_id in {4768, 4776} and int(status, 16) == 0)
        # 0x19 é negociação de pré-autenticação, não uma senha incorreta.
        outcome = ('success' if success else 'negotiation'
                   if event_id in {4768, 4771} and status and int(status, 16) == 0x19
                   else 'failure')
        return AuthenticationEvent(
            event_id, timestamp, event_record_id,
            _required(_text(_child(system, 'Channel')), 'System/Channel'),
            _required(_text(_child(system, 'Computer')), 'System/Computer'),
            timestamp_text, sid,
            _required(values.get('TargetUserName'), 'EventData/TargetUserName'),
            values.get('TargetDomainName'), outcome, status, substatus,
            values.get('IpAddress'), values.get('WorkstationName') or values.get('Workstation'),
            values.get('LogonType'), values.get('AuthenticationPackageName') or values.get('PackageName'),
        )

    if event_id in LOCKOUT_EVENT_IDS:
        from .directory import sid_to_bytes

        sid = values.get("TargetSid") or values.get("TargetUserSid")
        sid = _required(sid, "EventData/TargetSid").upper()
        try:
            sid_to_bytes(sid)
        except ValueError as exc:
            raise EventParseError("SID da conta inválido") from exc
        if not sid.startswith("S-1-5-21-"):
            raise EventParseError("SID da conta deve identificar uma conta de domínio")
        return AccountLockoutEvent(
            event_id=event_id, account_sid=sid, time_created_utc=timestamp,
            event_record_id=event_record_id,
            channel=_required(_text(_child(system, "Channel")), "System/Channel"),
            source_computer=_required(_text(_child(system, "Computer")), "System/Computer"),
            time_created_raw=timestamp_text,
        )

    return ADGroupEvent(
        event_id=event_id,
        action=definition.action,
        group_scope=definition.group_scope,
        time_created_utc=timestamp,
        event_record_id=event_record_id,
        channel=_required(_text(_child(system, "Channel")), "System/Channel"),
        source_computer=_required(_text(_child(system, "Computer")), "System/Computer"),
        member_name=values.get("MemberName"),
        member_sid=_required(values.get("MemberSid"), "EventData/MemberSid"),
        target_user_name=_required(
            values.get("TargetUserName"),
            "EventData/TargetUserName",
        ),
        target_domain_name=values.get("TargetDomainName"),
        target_sid=values.get("TargetSid"),
        subject_user_sid=values.get("SubjectUserSid"),
        subject_user_name=values.get("SubjectUserName"),
        subject_domain_name=values.get("SubjectDomainName"),
        subject_logon_id=values.get("SubjectLogonId"),
        raw_xml=xml_text,
        time_created_raw=timestamp_text,
    )

