"""Private durable outbox, Graph delivery and previous-calendar-month reporting."""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import html
import json
import os
from pathlib import Path
import sqlite3
import sys
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'services/alertad_v1/src'))


def read_events(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def ingest(db, state, config, *, today=None, monthly=False):
    today = today or date.today()
    db.execute('CREATE TABLE IF NOT EXISTS deliveries (id TEXT PRIMARY KEY, payload TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0)')
    notices = read_events(state / 'outbox.jsonl')
    infra = sorted({address.strip() for address in config['InfraEmails'] if isinstance(address, str) and address.strip()})
    if not infra:
        raise ValueError('Configure InfraEmails antes de preparar ou enviar entregas')
    # V1 routes only to Infra, including deliveries queued before the scope changed.
    for key, raw in db.execute('SELECT id,payload FROM deliveries WHERE sent=0').fetchall():
        notice = json.loads(raw)
        if notice['Kind'].startswith('RegionalResolution/'):
            db.execute('DELETE FROM deliveries WHERE id=? AND sent=0', (key,))
            continue
        notice = dict(notice, To=infra, Cc=[])
        if notice['Channel'] == 'email':
            db.execute('UPDATE deliveries SET payload=? WHERE id=? AND sent=0', (json.dumps(notice), key))
        elif notice['Channel'] == 'teams':
            if db.execute('DELETE FROM deliveries WHERE id=? AND sent=0', (key,)).rowcount == 0:
                continue  # Another dispatcher confirmed this delivery after the pending read.
            for recipient in infra:
                payload = dict(notice, Recipient=recipient)
                destination = f"{notice['Id']}/teams/{recipient}/{notice.get('Part', 1)}"
                db.execute('INSERT OR IGNORE INTO deliveries(id,payload) VALUES (?,?)',
                           (destination, json.dumps(payload)))
        else:
            raise ValueError('Canal invalido na fila')
    if monthly and today.day == 1:
        start = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
        events = [e for e in read_events(state / 'actions.jsonl')
                  if e.get('Action') in ('DisableUser', 'DeleteInactiveComputer')]
        results = [e for e in events if e['Status'] == 'Succeeded' and start.isoformat() <= e['At'][:10] < today.isoformat()]
        intents = [e for e in events if e['Status'] == 'Intent' and start.isoformat() <= e['At'][:10] < today.isoformat()
                   and not any(r['OperationId'] == e['OperationId'] and r['Status'] in ('Succeeded', 'ReconciledNoChange') for r in events)]
        notices.append(dict(Id=f'monthly/{start:%Y-%m}', Kind=f'Relatorio AD {start:%m/%Y}', Preview=False,
                            To=config['InfraEmails'], Cc=[],
                            Items=[f"{e['At']} | {e['Action']} | {e['Name']} | {e['Status']}" for e in results + intents]))
    for notice in notices:
        if notice['Preview']:
            continue
        if notice['Kind'].startswith('RegionalResolution/'):
            continue
        notice = dict(notice, To=infra, Cc=[])
        for channel in config['Channels']:
            if channel not in ('email', 'teams'):
                raise ValueError('Canal invalido')
            # Recipient is part of delivery identity, so Teams retries do not repeat successful recipients.
            recipients = [None] if channel == 'email' else sorted(set(notice['To'] + notice['Cc']))
            for recipient in recipients:
                items = notice['Items']
                chunks = [items[i:i + 40] for i in range(0, len(items), 40)] or [[]]
                for part, chunk in enumerate(chunks, 1):
                    payload = dict(notice, Items=chunk, Channel=channel, Recipient=recipient, Part=part, Parts=len(chunks))
                    key = f"{notice['Id']}/{channel}/{recipient or ''}/{part}"
                    db.execute('INSERT OR IGNORE INTO deliveries(id,payload) VALUES (?,?)', (key, json.dumps(payload)))
    db.commit()


def message(notice):
    intro = ''
    if notice['Kind'].startswith('RegionalPending/'):
        intro = 'Computadores pendentes em Regionais/Computadores. Relatorio destinado somente a Infra para revisao e movimentacao. Essa localizacao nao comprova ausencia de GPO.'
    if notice['Kind'].startswith('UnknownHostname/'):
        intro = 'Computadores com hostname desconhecido na consulta unificada. Revisao solicitada a Infra; nenhuma exclusao por nome desconhecido.'
    if notice['Kind'].startswith('CreationUnknown/'):
        intro = 'Data de criacao AD ausente, invalida ou futura. Exclusao por hostname bloqueada; revisar whenCreated.'
    if notice['Kind'].startswith('ProtectedMicrosoftHostname/'):
        intro = 'Nome Microsoft com mais de seis horas de criacao, mas objeto protegido ou excluido pelas regras de seguranca. Exclusao bloqueada.'
    if notice['Kind'] == 'pager':
        intro = 'Usuarios habilitados com Pager vazio ou contendo somente espacos. O atributo nao e alterado.'
    values = notice['Items'] or ['Nenhuma alteracao realizada no periodo.']
    return f"{notice['Kind']} (parte {notice.get('Part', 1)}/{notice.get('Parts', 1)})\n{intro}\n" + '\n'.join(str(item) for item in values)


def send_notice(notice):
    from alertad.graph import ClientCredentialTokenProvider, DelegatedTokenProvider
    from alertad.notifiers import GraphTeamsRecipientNotifier
    import requests

    text = message(notice)
    if notice['Channel'] == 'teams':
        provider = DelegatedTokenProvider(os.environ.get('M365_TENANT_ID', ''),
                                         os.environ.get('M365_DELEGATED_CLIENT_ID') or os.environ.get('M365_CLIENT_ID', ''),
                                         os.environ.get('M365_SENDER_UPN', ''),
                                         os.environ.get('ALERTAD_TEAMS_CACHE_FILE', str(ROOT / '.auth_cache/teams_token_cache.bin')))
        notifier = GraphTeamsRecipientNotifier(provider, os.environ.get('M365_SENDER_UPN', ''),
                                               notice['Recipient'], requests.Session(), 'teams')
        return notifier.send(None, text).success
    if not notice['To']:
        raise ValueError('Destinatario ausente')
    provider = ClientCredentialTokenProvider(os.environ.get('M365_TENANT_ID', ''), os.environ.get('M365_CLIENT_ID', ''),
                                             os.environ.get('M365_CLIENT_SECRET', ''))
    sender = quote(os.environ['M365_SENDER_UPN'], safe='')
    recipients = lambda addresses: [{'emailAddress': {'address': value}} for value in addresses]
    response = requests.post(f'https://graph.microsoft.com/v1.0/users/{sender}/sendMail',
                             headers={'Authorization': f'Bearer {provider.get_token()}'},
                             json={'message': {'subject': '[Sentinel][AD] ' + notice['Kind'],
                                               'body': {'contentType': 'HTML', 'content': '<pre>' + html.escape(text) + '</pre>'},
                                               'toRecipients': recipients(notice['To']), 'ccRecipients': recipients(notice['Cc'])},
                                   'saveToSentItems': True}, timeout=60)
    return response.status_code == 202


def dispatch(db, sender=send_notice):
    # Transaction excludes concurrent dispatchers. Accepted-but-unacknowledged Graph calls can still duplicate.
    db.execute('BEGIN IMMEDIATE')
    failed = 0
    try:
        for key, raw in db.execute('SELECT id,payload FROM deliveries WHERE sent=0').fetchall():
            try:
                success = sender(json.loads(raw))
            except Exception:
                success = False  # Do not persist token-bearing transport exceptions.
            if success:
                db.execute('UPDATE deliveries SET sent=1 WHERE id=?', (key,))
            else:
                failed += 1
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return failed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--state', type=Path, required=True)
    parser.add_argument('--environment', type=Path)
    parser.add_argument('--monthly', action='store_true')
    parser.add_argument('--send', action='store_true')
    args = parser.parse_args()
    if not args.state.is_dir():
        parser.error('Diretorio privado de estado inexistente')
    config = json.loads(args.config.read_text(encoding='utf-8-sig'))
    if args.environment:
        from alertad.sentinel_environment import load_sentinel_graph_environment
        load_sentinel_graph_environment(args.environment)
    with sqlite3.connect(args.state / 'deliveries.sqlite3', timeout=5) as db:
        ingest(db, args.state, config, monthly=args.monthly)
        if args.send:
            failed = dispatch(db)
            print(json.dumps({'pending_failures': failed}))
            return int(failed > 0)
        print(json.dumps({'pending': db.execute('SELECT count(*) FROM deliveries WHERE sent=0').fetchone()[0]}))
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f'Falha na notificacao: {type(exc).__name__}', file=sys.stderr)
        raise SystemExit(1)
