"""Correlação experimental de falhas. Não altera ingestão, alertas ou eventos.

Sem identificador comum, grupos são estimativas, nunca prova de login único.
Cada grupo tem no máximo um 4625 e uma validação do mesmo protocolo.
"""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress


VERSION = 'strict_failure_pairs_v1'
NT_REASONS = {
    0xC000006A:'bad_password', 0xC0000064:'unknown_account',
    0xC0000071:'password_expired', 0xC0000072:'account_disabled',
    0xC0000193:'account_expired', 0xC0000224:'password_must_change',
    0xC0000234:'account_locked',
}


def _text(value):
    value = str(value or '').strip().casefold().rstrip('.')
    return '' if value in {'','-','::','0.0.0.0'} else value


def _ip(value):
    value = _text(value)
    if not value:
        return ''
    try:
        address = ipaddress.ip_address(value)
        if isinstance(address, ipaddress.IPv6Address):
            address = address.ipv4_mapped or address
        return '' if address.is_unspecified else str(address)
    except ValueError:
        # Capturas anonimizadas usam aliases consistentes, sem consultas DNS.
        return value if value.startswith('ip.') else ''


def _code(value):
    try:
        return int(str(value),16)
    except (ValueError,TypeError):
        return None


@dataclass(frozen=True)
class Observation:
    key: str
    account: str
    at: datetime
    event_id: int
    ip: str
    station: str
    source: str
    protocol: str
    reason: str
    logon_type: str

    @classmethod
    def from_record(cls, row):
        at = datetime.fromisoformat(row['occurred_at_utc'])
        if at.tzinfo is None:
            raise ValueError('Timestamp sem fuso horario')
        event_id = int(row['event_id'])
        package = _text(row.get('authentication_package'))
        protocol = ('ntlm' if event_id==4776 else 'kerberos' if event_id==4771 else
                    'ntlm' if package in {'ntlm','microsoft_authentication_package_v1_0'} else
                    'kerberos' if package=='kerberos' else '')
        reason = ('bad_password' if _code(row.get('status'))==0x18 else '') if event_id==4771 else NT_REASONS.get(
            _code(row.get('substatus')) or _code(row.get('status')),'')
        key = str(row.get('event_key') or '')
        account = _text(row.get('account_sid') or row.get('account'))
        if not key or not account:
            raise ValueError('Identidade de evento/conta ausente')
        return cls(key,account,at.astimezone(timezone.utc),event_id,
                   _ip(row.get('ip_address') or row.get('ip')),
                   _text(row.get('workstation')),
                   _text(row.get('source_computer') or row.get('source_host')),protocol,reason,
                   str(row.get('logon_type') or ''))

    def origins(self):
        result = []
        if self.ip:
            # Loopback só identifica a própria máquina; não é origem compartilhada.
            try:
                loopback = ipaddress.ip_address(self.ip).is_loopback
            except ValueError:
                loopback = False
            if not loopback:
                result.append(('ip',self.ip))
        if self.station:
            result.append(('station',self.station))
        return result


def compatible(left, right):
    if left.ip and right.ip and left.ip!=right.ip:
        return False
    if left.station and right.station and left.station!=right.station:
        return False
    return bool(set(left.origins()) & set(right.origins()))


def correlate_failures(records, *, window_ms=10):
    if isinstance(window_ms,bool) or not isinstance(window_ms,int) or not 1<=window_ms<=1000:
        raise ValueError('Janela deve estar entre 1 e 1000 ms')
    unique = {}
    input_failures = 0
    for row in records:
        if row.get('outcome')!='failure' or int(row['event_id']) not in {4625,4771,4776}:
            continue
        input_failures += 1
        event = Observation.from_record(row)
        if event.key in unique and unique[event.key]!=event:
            raise ValueError('Mesmo event_key com campos conflitantes')
        unique[event.key] = event
    events = sorted(unique.values(),key=lambda event:(event.at,event.key))
    buckets = defaultdict(lambda:([],[]))
    for event in events:
        if not event.protocol or not event.reason:
            continue
        if event.event_id==4625 and event.logon_type!='3':
            continue
        for kind, value in event.origins():
            bucket = (event.account,event.protocol,event.reason,kind,value)
            buckets[bucket][0 if event.event_id==4625 else 1].append(event)
    neighbours = defaultdict(set)
    dense = set()
    delta = timedelta(milliseconds=window_ms)
    for anchors, validations in buckets.values():
        if not anchors or not validations:
            continue
        times = [event.at for event in validations]
        ranges = [(bisect_left(times,event.at-delta),bisect_right(times,event.at+delta)) for event in anchors]
        # Alta densidade não autoriza escolher o parceiro mais próximo.
        # Recusar o bucket inteiro limita custo e evita falsos pares por truncamento.
        if any(end-start>64 for start,end in ranges):
            dense.update(event.key for event in anchors+validations)
            continue
        for anchor,(start,end) in zip(anchors,ranges):
            for validation in validations[start:end]:
                if not compatible(anchor,validation):
                    continue
                if len(neighbours[anchor.key])<2:
                    neighbours[anchor.key].add(validation.key)
                if len(neighbours[validation.key])<2:
                    neighbours[validation.key].add(anchor.key)
    pairs = []
    paired = set()
    for anchor in events:
        candidates = neighbours.get(anchor.key,set())
        if anchor.event_id!=4625 or anchor.key in dense or len(candidates)!=1:
            continue
        partner = next(iter(candidates))
        if partner in dense or neighbours[partner]!={anchor.key}:
            continue
        validation = unique[partner]
        pairs.append(dict(anchor=anchor.key,validation=partner,account=anchor.account,
                          at=anchor.at.isoformat(),protocol=anchor.protocol,reason=anchor.reason,
                          shared_origins=sorted(set(anchor.origins()) & set(validation.origins())),
                          delta_ms=abs((anchor.at-validation.at).total_seconds()*1000)))
        paired.update((anchor.key,partner))
    groups = []
    for pair in pairs:
        keys = sorted((pair['anchor'],pair['validation']))
        identity = hashlib.sha256((VERSION+'|'+str(window_ms)+'|'+'|'.join(keys)).encode()).hexdigest()
        groups.append(dict(group_id=identity,event_keys=keys,**pair))
    return dict(method=VERSION,experimental=True,guaranteed_unique_logins=False,window_ms=window_ms,
                input_failure_records=input_failures,distinct_failure_events=len(events),
                exact_duplicates=input_failures-len(events),paired_groups=len(pairs),
                estimated_failure_attempts=len(events)-len(pairs),
                unpaired_events=len(events)-len(paired),
                ambiguous_events=sum(event.key in dense or len(neighbours.get(event.key,()))>1 or
                    any(key in dense or len(neighbours[key])>1 for key in neighbours.get(event.key,()))
                    for event in events),
                dense_events=len(dense),groups=groups)
