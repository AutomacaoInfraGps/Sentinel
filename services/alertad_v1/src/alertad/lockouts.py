from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Callable

from .contracts import DirectoryLockoutReader
from .directory import DirectoryPermanentError, DirectoryTemporaryError, sid_to_bytes
from .persistence import EventStore
from .models import AuthenticationEvent


LOGGER = logging.getLogger(__name__)


class LockoutMonitor:
    """Reconcilia bloqueios confirmados; nunca modifica contas no AD."""

    def __init__(
        self, store: EventStore, reader: DirectoryLockoutReader, scope_file: Path,
    ) -> None:
        self.store = store
        self.reader = reader
        self.scope_file = scope_file
        self.account_sids: set[str] = set()
        self.accounts: dict[str, dict] = {}
        self.aliases: dict[str, set[str]] = {}
        self.domains: set[str] = set()
        self.channels: tuple[str, ...] = ()
        self.refresh_scope()

    def refresh_scope(self) -> None:
        try:
            if self.scope_file.stat().st_size > 5_000_000:
                raise ValueError("Inventário excede o tamanho permitido")
            data = json.loads(self.scope_file.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or data.get("assinatura") != "AlertAD-Autenticacoes":
                raise ValueError("Inventário de outra assinatura")
            accounts = data.get("contas")
            if not isinstance(accounts, list):
                raise ValueError("Inventário sem lista de contas")
            sids = set()
            selected = {}
            aliases = {}
            dns = '.'.join(part.strip()[3:] for part in str(data.get('ouSistemas', '')).split(',')
                           if part.strip().upper().startswith('DC=')).casefold()
            domains = {str(data.get(key) or '').casefold() for key in ('dominioDns', 'dominioNetbios')}
            if dns:
                domains.update((dns, dns.split('.')[0]))
            domains.discard('')
            for account in accounts:
                if not isinstance(account, dict):
                    raise ValueError("Conta inválida no inventário")
                sam = account.get("SamAccountName")
                sid = account.get("SID")
                if not isinstance(sam, str) or not sam.strip() or not isinstance(sid, str):
                    raise ValueError("Conta sem SID ou login")
                sid_to_bytes(sid)
                if not sid.upper().startswith("S-1-5-21-"):
                    raise ValueError("SID fora do domínio")
                if account.get("Enabled") is True and sam.casefold() not in {
                    "logistica01", "logistica02", "logistica03",
                }:
                    sids.add(sid.upper())
                    selected[sid.upper()] = dict(account, SID=sid.upper())
                    names = {sam.strip().casefold()}
                    upn = account.get('UserPrincipalName')
                    if isinstance(upn, str) and upn.strip():
                        names.add(upn.strip().casefold())
                    for name in names:
                        aliases.setdefault(name, set()).add(sid.upper())
            if not sids:
                raise ValueError("Inventário sem contas ativas")
        except (OSError, ValueError, TypeError) as exc:
            raise ValueError("Escopo de contas indisponível ou inválido") from exc
        self.account_sids = sids
        self.accounts = selected
        self.aliases = aliases
        self.domains = domains
        self.store.sync_monitored_accounts(selected.values())

    def resolve_account(self, event: AuthenticationEvent) -> str | None:
        if event.account_sid is not None:
            return event.account_sid if event.account_sid in self.account_sids else None
        name = event.account_name.casefold()
        domain = (event.account_domain or '').casefold()
        if '\\' in name:
            prefix, name = name.split('\\', 1)
            if domain and domain != prefix:
                return None
            domain = prefix
        if '@' in name:
            matches = self.aliases.get(name, set())
            if domain and domain not in self.domains:
                return None
        else:
            if domain:
                if domain not in self.domains:
                    return None
            elif (event.event_id not in {4768, 4771, 4776}
                  or not any('.' in item and event.source_computer.casefold().endswith('.' + item)
                             for item in self.domains)):
                return None
            matches = self.aliases.get(name, set())
        return next(iter(matches)) if len(matches) == 1 else None

    def check_due(self, clock: Callable[[], datetime]) -> int:
        self.refresh_scope()
        completed = 0
        for pending in self.store.due_lockout_checks(clock()):
            if pending["account_sid"] not in self.account_sids:
                completed += self.store.finish_lockout_check(
                    pending, now=clock(), locked_out=None, out_of_scope=True,
                )
                continue
            try:
                state = self.reader.read_lockout(pending["account_sid"])
            except (DirectoryTemporaryError, DirectoryPermanentError):
                completed += self.store.finish_lockout_check(
                    pending, now=clock(), locked_out=None,
                )
                LOGGER.warning("lockout_check_failed reason_code=directory_unavailable")
            else:
                completed += self.store.finish_lockout_check(
                    pending, now=clock(), locked_out=state.locked_out,
                    source_server=state.source_server, locked_at=state.locked_at_utc,
                    channels=self.channels,
                    account_name=self.accounts[pending['account_sid']]['SamAccountName'],
                )
        return completed
