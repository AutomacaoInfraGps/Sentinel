from __future__ import annotations

from .access_policy import ACCESS_ALERT_KINDS, access_alerts_exempt

import ctypes
import json
import ipaddress
import os
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from .contracts import (
    CheckpointAdvance,
    DirectoryResolution,
    EventCheckpoint,
    OperationalOccurrence,
)
from .formatting import event_attentions, format_alert, _brasilia_timezone
from .logging_setup import sanitize_text
from .models import (ADGroupEvent, AccountLockoutEvent, AuthenticationEvent,
                     AccountNotification, ACCOUNT_ALERT_TITLES, Action, GroupScope)


CURRENT_SCHEMA_VERSION = 7
CURRENT_SNAPSHOT_VERSION = 1
MAX_DELIVERY_QUERY_LIMIT = 500
DATABASE_MODES = frozenset({"production", "dry_run"})


def _has_multiple_authentication_origins(
    connection: sqlite3.Connection, account_sid: str, start: str, end: str,
) -> bool:
    # The signal needs only "three or more", not the full number of origins.
    # COUNT(DISTINCT ...) ignores NULL, so exclude it before applying LIMIT.
    count = connection.execute('''SELECT COUNT(*) FROM (
        SELECT DISTINCT COALESCE(ip_address, workstation)
        FROM authentication_events
        WHERE account_sid=? AND outcome='failure'
          AND occurred_at_utc>? AND occurred_at_utc<=?
          AND COALESCE(ip_address, workstation) IS NOT NULL
        LIMIT 3
    )''', (account_sid, start, end)).fetchone()[0]
    return count >= 3


class CheckpointConflictError(RuntimeError):
    """O progresso persistido mudou desde a leitura feita pelo coletor."""


class DeliveryConflictError(RuntimeError):
    """A entrega foi reservada ou concluída por outro executor."""


class EventIdentityConflictError(RuntimeError):
    """Uma identidade legada é ambígua ou contradiz o snapshot persistido."""


@dataclass(frozen=True)
class Delivery:
    event_key: str
    channel: str
    status: str
    attempts: int
    last_error: str | None
    next_attempt_at_utc: datetime | None = None
    failure_kind: str | None = None
    alert_message: str | None = None
    snapshot_version: int = 0
    claim_token: str | None = None


@dataclass(frozen=True)
class AlertSnapshot:
    event_key: str
    message: str | None
    snapshot_version: int
    event_key_version: int
    event_id: int
    action: str | None
    group_scope: str | None
    event_record_id: int
    source_computer: str
    channel: str
    time_created_utc: datetime
    time_created_raw: str | None
    target_user_name: str
    target_domain_name: str | None
    target_sid: str | None
    member_sid: str
    member_name: str | None
    subject_user_sid: str | None
    subject_user_name: str | None
    subject_domain_name: str | None
    subject_logon_id: str | None
    directory_resolution_status: str | None
    directory_account_name: str | None
    directory_domain_name: str | None
    directory_display_name: str | None
    directory_object_type: str | None

    @property
    def complete(self) -> bool:
        return (
            self.snapshot_version == CURRENT_SNAPSHOT_VERSION
            and self.message is not None
            and bool(self.message.strip())
        )

    def to_event(self) -> ADGroupEvent | AccountNotification:
        if self.action == 'authentication':
            return AccountNotification(self.event_id, self.target_user_name)
        if self.action is None or self.group_scope is None:
            raise RuntimeError("Snapshot legado não permite reconstruir o evento")
        return ADGroupEvent(
            event_id=self.event_id,
            action=Action(self.action),
            group_scope=GroupScope(self.group_scope),
            time_created_utc=self.time_created_utc,
            event_record_id=self.event_record_id,
            channel=self.channel,
            source_computer=self.source_computer,
            member_name=self.member_name,
            member_sid=self.member_sid,
            target_user_name=self.target_user_name,
            target_domain_name=self.target_domain_name,
            target_sid=self.target_sid,
            subject_user_sid=self.subject_user_sid,
            subject_user_name=self.subject_user_name,
            subject_domain_name=self.subject_domain_name,
            subject_logon_id=self.subject_logon_id,
            raw_xml="",
            time_created_raw=self.time_created_raw,
        )


@dataclass(frozen=True)
class StoredOccurrence:
    occurrence_id: int
    category: str
    component: str
    reason_code: str
    fingerprint: str
    occurred_at_utc: datetime
    source: str | None
    resolved_at_utc: datetime | None


@dataclass(frozen=True)
class PurgeResult:
    events: int = 0
    occurrences: int = 0


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Data persistida deve possuir fuso horário")
    return value.astimezone(timezone.utc).isoformat()


def _optional_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    return datetime.fromisoformat(str(value)).astimezone(timezone.utc)


def _ensure_local_database_path(path: Path) -> None:
    raw_path = os.fspath(path)
    if raw_path.startswith(("\\\\", "//")):
        raise ValueError("O banco SQLite deve usar um caminho local, não um compartilhamento de rede")

    if os.name != "nt":
        return

    resolved = path.resolve(strict=False)
    root = resolved.anchor
    if not root:
        return
    # GetDriveTypeW apenas classifica a unidade local; não abre arquivos nem acessa servidores.
    drive_type = ctypes.windll.kernel32.GetDriveTypeW(root)  # type: ignore[attr-defined]
    if drive_type in {0, 1}:  # DRIVE_UNKNOWN / DRIVE_NO_ROOT_DIR
        raise ValueError("Não foi possível confirmar que o banco SQLite usa armazenamento local")
    if drive_type == 4:  # DRIVE_REMOTE
        raise ValueError("O banco SQLite não pode ficar em uma unidade de rede mapeada")


class EventStore:
    def __init__(
        self,
        database_path: str | Path,
        *,
        max_delivery_attempts: int = 6,
        database_mode: str = "production",
    ) -> None:
        if isinstance(max_delivery_attempts, bool) or not isinstance(max_delivery_attempts, int):
            raise ValueError("max_delivery_attempts deve ser um número inteiro")
        if max_delivery_attempts != 6:
            raise ValueError(
                "max_delivery_attempts deve ser 6: envio inicial e cinco retentativas"
            )
        normalized_mode = database_mode.strip().casefold()
        if normalized_mode not in DATABASE_MODES:
            raise ValueError("database_mode deve ser production ou dry_run")
        self.database_path = Path(database_path).resolve(strict=False)
        self.max_delivery_attempts = max_delivery_attempts
        self.database_mode = normalized_mode
        _ensure_local_database_path(self.database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()
        self._reject_hard_linked_database()

    def _reject_hard_linked_database(self) -> None:
        try:
            links = int(self.database_path.stat().st_nlink)
        except OSError as exc:
            raise ValueError("Não foi possível validar a identidade física do banco") from exc
        if links != 1:
            raise ValueError(
                "O banco SQLite não pode possuir hard links; use um único caminho físico"
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    @contextmanager
    def _connection(self, *, immediate: bool = False):
        connection = self._connect()
        try:
            if immediate:
                connection.execute("BEGIN IMMEDIATE")
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            version = int(connection.execute("PRAGMA user_version").fetchone()[0])
            if version > CURRENT_SCHEMA_VERSION:
                raise RuntimeError(
                    f"Banco usa esquema {version}, superior ao suportado "
                    f"({CURRENT_SCHEMA_VERSION})"
                )
            created_schema = False
            if version < 1:
                user_tables = {
                    str(row["name"])
                    for row in connection.execute(
                        """
                        SELECT name FROM sqlite_master
                        WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                        """
                    )
                }
                if user_tables:
                    if not {"events", "deliveries"}.issubset(user_tables):
                        raise RuntimeError(
                            "Banco sem versão contém esquema legado incompleto; "
                            "events e deliveries são obrigatórias"
                        )
                else:
                    self._migrate_to_v1(connection)
                    created_schema = True
                self._validate_v1_schema(connection)
                connection.execute("PRAGMA user_version = 1")
                version = 1
            if version < 2:
                self._validate_v1_schema(connection)
                self._migrate_to_v2(connection)
                connection.execute("PRAGMA user_version = 2")
                version = 2
            if version < 3:
                self._validate_v2_schema(connection)
                self._migrate_to_v3(connection)
                connection.execute("PRAGMA user_version = 3")
                version = 3
            if version < 4:
                self._migrate_to_v4(
                    connection,
                    self.database_mode if created_schema else "production",
                )
                connection.execute("PRAGMA user_version = 4")
                version = 4
            if version < 5:
                self._migrate_to_v5(connection)
                connection.execute("PRAGMA user_version = 5")
                version = 5
            if version < 6:
                connection.execute("""
                    CREATE TABLE account_lockouts (
                        account_sid TEXT PRIMARY KEY, locked_out INTEGER NOT NULL,
                        locked_at_utc TEXT, state_at_utc TEXT NOT NULL,
                        next_check_at_utc TEXT, checked_at_utc TEXT,
                        check_error TEXT, source_server TEXT, revision TEXT NOT NULL
                    )
                """)
                connection.execute("""
                    CREATE INDEX idx_lockouts_due ON account_lockouts(next_check_at_utc)
                """)
                connection.execute("""
                    CREATE TABLE lockout_history (
                        entry_key TEXT PRIMARY KEY, account_sid TEXT NOT NULL,
                        occurred_at_utc TEXT NOT NULL, kind TEXT NOT NULL,
                        source_server TEXT
                    )
                """)
                connection.execute("PRAGMA user_version = 6")
                version = 6
            if version < 7:
                self._migrate_to_v7(connection)
                connection.execute('PRAGMA user_version = 7')
            self._validate_schema(connection)
            persisted_mode = connection.execute(
                "SELECT value FROM runtime_metadata WHERE key = 'database_mode'"
            ).fetchone()
            if persisted_mode is None or str(persisted_mode["value"]) != self.database_mode:
                raise RuntimeError(
                    "Modo do banco incompatível: não reutilize banco de produção em "
                    "dry-run nem banco de dry-run em produção"
                )
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _migrate_to_v7(connection: sqlite3.Connection) -> None:
        connection.execute('''CREATE INDEX IF NOT EXISTS idx_lockout_history_account_time
            ON lockout_history(account_sid, occurred_at_utc)''')
        connection.execute('''CREATE TABLE IF NOT EXISTS monitored_accounts (
            account_sid TEXT PRIMARY KEY, account_name TEXT NOT NULL,
            user_principal_name TEXT, enabled INTEGER NOT NULL)''')
        connection.execute('''CREATE TABLE IF NOT EXISTS authentication_events (
            event_key TEXT PRIMARY KEY, account_sid TEXT NOT NULL, event_id INTEGER NOT NULL,
            occurred_at_utc TEXT NOT NULL, received_at_utc TEXT NOT NULL,
            event_record_id INTEGER NOT NULL, source_computer TEXT NOT NULL,
            outcome TEXT NOT NULL, status TEXT, substatus TEXT, ip_address TEXT,
            workstation TEXT, logon_type TEXT, authentication_package TEXT,
            after_lockout INTEGER NOT NULL, signals_json TEXT NOT NULL)''')
        connection.execute('''CREATE INDEX IF NOT EXISTS idx_auth_account_time
            ON authentication_events(account_sid, occurred_at_utc)''')
        connection.execute('''CREATE TABLE IF NOT EXISTS authentication_state (
            account_sid TEXT PRIMARY KEY, evaluated_at_utc TEXT NOT NULL,
            level INTEGER NOT NULL)''')
        connection.execute('''CREATE TABLE IF NOT EXISTS account_alerts (
            event_key TEXT PRIMARY KEY REFERENCES events(event_key),
            kind TEXT NOT NULL, severity TEXT NOT NULL, failure_count INTEGER NOT NULL)''')

    @staticmethod
    def _migrate_to_v1(connection: sqlite3.Connection) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                event_key TEXT PRIMARY KEY,
                event_id INTEGER NOT NULL,
                event_record_id INTEGER NOT NULL,
                source_computer TEXT NOT NULL,
                channel TEXT NOT NULL,
                time_created_utc TEXT NOT NULL,
                target_user_name TEXT NOT NULL,
                member_sid TEXT NOT NULL,
                attentions_json TEXT NOT NULL,
                received_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS deliveries (
                event_key TEXT NOT NULL,
                channel TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending', 'sent', 'failed')),
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                updated_at_utc TEXT NOT NULL,
                PRIMARY KEY (event_key, channel),
                FOREIGN KEY (event_key) REFERENCES events(event_key)
            )
            """
        )

    @staticmethod
    def _column_names(connection: sqlite3.Connection, table: str) -> set[str]:
        return {str(row["name"]) for row in connection.execute(f"PRAGMA table_info({table})")}

    @staticmethod
    def _table_info(
        connection: sqlite3.Connection,
        table: str,
    ) -> dict[str, sqlite3.Row]:
        return {
            str(row["name"]): row
            for row in connection.execute(f"PRAGMA table_info({table})")
        }

    @classmethod
    def _require_columns(
        cls,
        connection: sqlite3.Connection,
        table: str,
        expected: dict[str, tuple[str, bool]],
    ) -> None:
        info = cls._table_info(connection, table)
        missing = set(expected) - set(info)
        if missing:
            raise RuntimeError(
                f"Esquema SQLite inválido em {table}; colunas ausentes: "
                + ", ".join(sorted(missing))
            )
        for name, (declared_type, required) in expected.items():
            row = info[name]
            if str(row["type"]).casefold() != declared_type.casefold():
                raise RuntimeError(
                    f"Esquema SQLite inválido em {table}.{name}; tipo incompatível"
                )
            if required and not bool(row["notnull"]) and not bool(row["pk"]):
                raise RuntimeError(
                    f"Esquema SQLite inválido em {table}.{name}; NOT NULL ausente"
                )

    @classmethod
    def _require_primary_key(
        cls,
        connection: sqlite3.Connection,
        table: str,
        expected: tuple[str, ...],
    ) -> None:
        actual = tuple(
            name
            for _, name in sorted(
                (
                    (int(row["pk"]), str(row["name"]))
                    for row in cls._table_info(connection, table).values()
                    if int(row["pk"]) > 0
                )
            )
        )
        if actual != expected:
            raise RuntimeError(
                f"Esquema SQLite inválido em {table}; chave primária esperada: "
                + ", ".join(expected)
            )

    @staticmethod
    def _require_foreign_key(
        connection: sqlite3.Connection,
        table: str,
        *,
        from_column: str,
        target_table: str,
        target_column: str,
    ) -> None:
        found = any(
            str(row["from"]) == from_column
            and str(row["table"]) == target_table
            and str(row["to"]) == target_column
            for row in connection.execute(f"PRAGMA foreign_key_list({table})")
        )
        if not found:
            raise RuntimeError(
                f"Esquema SQLite inválido em {table}; foreign key obrigatória ausente"
            )

    @staticmethod
    def _require_unique_columns(
        connection: sqlite3.Connection,
        table: str,
        expected: tuple[str, ...],
    ) -> None:
        for index in connection.execute(f"PRAGMA index_list({table})"):
            if not bool(index["unique"]):
                continue
            columns = tuple(
                str(row["name"])
                for row in connection.execute(
                    f"PRAGMA index_info({str(index['name'])})"
                )
            )
            if columns == expected:
                return
        raise RuntimeError(
            f"Esquema SQLite inválido em {table}; unicidade obrigatória ausente"
        )

    @staticmethod
    def _require_delivery_status_check(connection: sqlite3.Connection) -> None:
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'deliveries'"
        ).fetchone()
        normalized = "".join(str(row["sql"] if row else "").casefold().split())
        if "check(statusin('pending','sent','failed'))" not in normalized:
            raise RuntimeError(
                "Esquema SQLite inválido em deliveries; constraint de status ausente"
            )

    @staticmethod
    def _require_index(
        connection: sqlite3.Connection,
        name: str,
        table: str,
        expected_columns: tuple[str, ...],
    ) -> None:
        row = connection.execute(
            "SELECT tbl_name FROM sqlite_master WHERE type = 'index' AND name = ?",
            (name,),
        ).fetchone()
        if row is None or str(row["tbl_name"]) != table:
            raise RuntimeError(f"Esquema SQLite inválido; índice ausente: {name}")
        columns = tuple(
            str(item["name"])
            for item in connection.execute(f"PRAGMA index_info({name})")
        )
        if columns != expected_columns:
            raise RuntimeError(f"Esquema SQLite inválido; índice incompatível: {name}")

    @classmethod
    def _validate_v1_schema(cls, connection: sqlite3.Connection) -> None:
        cls._require_columns(
            connection,
            "events",
            {
                "event_key": ("TEXT", False),
                "event_id": ("INTEGER", True),
                "event_record_id": ("INTEGER", True),
                "source_computer": ("TEXT", True),
                "channel": ("TEXT", True),
                "time_created_utc": ("TEXT", True),
                "target_user_name": ("TEXT", True),
                "member_sid": ("TEXT", True),
                "attentions_json": ("TEXT", True),
                "received_at_utc": ("TEXT", True),
            },
        )
        cls._require_columns(
            connection,
            "deliveries",
            {
                "event_key": ("TEXT", True),
                "channel": ("TEXT", True),
                "status": ("TEXT", True),
                "attempts": ("INTEGER", True),
                "last_error": ("TEXT", False),
                "updated_at_utc": ("TEXT", True),
            },
        )
        cls._require_primary_key(connection, "events", ("event_key",))
        cls._require_primary_key(
            connection,
            "deliveries",
            ("event_key", "channel"),
        )
        cls._require_foreign_key(
            connection,
            "deliveries",
            from_column="event_key",
            target_table="events",
            target_column="event_key",
        )
        cls._require_delivery_status_check(connection)

    @classmethod
    def _add_column(
        cls,
        connection: sqlite3.Connection,
        table: str,
        name: str,
        definition: str,
    ) -> None:
        if name not in cls._column_names(connection, table):
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    @classmethod
    def _migrate_to_v2(cls, connection: sqlite3.Connection) -> None:
        event_columns = {
            "action": "TEXT",
            "group_scope": "TEXT",
            "member_name": "TEXT",
            "target_domain_name": "TEXT",
            "target_sid": "TEXT",
            "subject_user_sid": "TEXT",
            "subject_user_name": "TEXT",
            "subject_domain_name": "TEXT",
            "subject_logon_id": "TEXT",
            "alert_message": "TEXT",
            # Zero identifica linhas legadas cujos dados ausentes não podem ser inventados.
            "snapshot_version": "INTEGER NOT NULL DEFAULT 0",
            "directory_resolution_status": "TEXT",
            "directory_account_name": "TEXT",
            "directory_domain_name": "TEXT",
            "directory_display_name": "TEXT",
            "directory_object_type": "TEXT",
            "directory_error_code": "TEXT",
            "collection_source": "TEXT",
            "collection_checkpoint": "TEXT",
        }
        for name, definition in event_columns.items():
            cls._add_column(connection, "events", name, definition)

        cls._add_column(connection, "deliveries", "next_attempt_at_utc", "TEXT")
        cls._add_column(connection, "deliveries", "failure_kind", "TEXT")

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS collection_checkpoints (
                source TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS operational_occurrences (
                occurrence_id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                component TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                occurred_at_utc TEXT NOT NULL,
                source TEXT,
                resolved_at_utc TEXT,
                created_at_utc TEXT NOT NULL,
                UNIQUE (category, fingerprint)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_deliveries_pending
            ON deliveries(status, next_attempt_at_utc, updated_at_utc)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_events_received
            ON events(received_at_utc)
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_occurrences_open
            ON operational_occurrences(category, resolved_at_utc, occurred_at_utc)
            """
        )

    @classmethod
    def _migrate_to_v3(cls, connection: sqlite3.Connection) -> None:
        cls._add_column(
            connection,
            "events",
            "event_key_version",
            "INTEGER NOT NULL DEFAULT 1",
        )
        cls._add_column(connection, "events", "time_created_raw", "TEXT")
        cls._add_column(connection, "events", "collection_generation", "TEXT")
        cls._add_column(connection, "events", "collection_sequence", "INTEGER")
        cls._add_column(
            connection,
            "collection_checkpoints",
            "generation",
            "TEXT NOT NULL DEFAULT 'legacy'",
        )
        cls._add_column(
            connection,
            "collection_checkpoints",
            "sequence",
            "INTEGER NOT NULL DEFAULT 0",
        )

        checkpoint_rows = connection.execute(
            "SELECT source FROM collection_checkpoints"
        ).fetchall()
        canonical_sources: dict[str, str] = {}
        for row in checkpoint_rows:
            original = str(row["source"])
            canonical = original.strip().casefold()
            if not canonical:
                raise RuntimeError("Checkpoint legado possui source vazia")
            previous = canonical_sources.get(canonical)
            if previous is not None and previous != original:
                raise RuntimeError(
                    "Checkpoints legados possuem fontes equivalentes com valores distintos"
                )
            canonical_sources[canonical] = original
        for canonical, original in canonical_sources.items():
            if canonical != original:
                connection.execute(
                    "UPDATE collection_checkpoints SET source = ? WHERE source = ?",
                    (canonical, original),
                )
        event_sources = connection.execute(
            """
            SELECT event_key, collection_source
            FROM events
            WHERE collection_source IS NOT NULL
            """
        ).fetchall()
        for row in event_sources:
            canonical = str(row["collection_source"]).strip().casefold()
            if not canonical:
                raise RuntimeError("Evento legado possui collection_source vazia")
            connection.execute(
                "UPDATE events SET collection_source = ? WHERE event_key = ?",
                (canonical, str(row["event_key"])),
            )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS event_identity_aliases (
                alias_key TEXT PRIMARY KEY,
                event_key TEXT NOT NULL,
                key_version INTEGER NOT NULL CHECK(key_version IN (1, 2)),
                FOREIGN KEY (event_key) REFERENCES events(event_key)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO event_identity_aliases (alias_key, event_key, key_version)
            SELECT event_key, event_key, event_key_version
            FROM events
            WHERE true
            ON CONFLICT(alias_key) DO NOTHING
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_event_alias_target
            ON event_identity_aliases(event_key)
            """
        )

    @staticmethod
    def _migrate_to_v4(connection: sqlite3.Connection, database_mode: str) -> None:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS runtime_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        connection.execute(
            """
            INSERT INTO runtime_metadata (key, value)
            VALUES ('database_mode', ?)
            ON CONFLICT(key) DO NOTHING
            """,
            (database_mode,),
        )

    @classmethod
    def _migrate_to_v5(cls, connection: sqlite3.Connection) -> None:
        # O token diferencia uma chamada externa ainda ativa de uma tentativa
        # incerta deixada por um processo que terminou. Claims v4 não possuíam
        # proprietário persistido e chegam como livres nesta migração.
        cls._add_column(connection, "deliveries", "claim_token", "TEXT")

    @classmethod
    def _validate_v2_schema(cls, connection: sqlite3.Connection) -> None:
        cls._validate_v1_schema(connection)
        cls._require_columns(
            connection,
            "events",
            {
                "action": ("TEXT", False),
                "group_scope": ("TEXT", False),
                "member_name": ("TEXT", False),
                "target_domain_name": ("TEXT", False),
                "target_sid": ("TEXT", False),
                "subject_user_sid": ("TEXT", False),
                "subject_user_name": ("TEXT", False),
                "subject_domain_name": ("TEXT", False),
                "subject_logon_id": ("TEXT", False),
                "alert_message": ("TEXT", False),
                "snapshot_version": ("INTEGER", True),
                "directory_resolution_status": ("TEXT", False),
                "directory_account_name": ("TEXT", False),
                "directory_domain_name": ("TEXT", False),
                "directory_display_name": ("TEXT", False),
                "directory_object_type": ("TEXT", False),
                "directory_error_code": ("TEXT", False),
                "collection_source": ("TEXT", False),
                "collection_checkpoint": ("TEXT", False),
            },
        )
        cls._require_columns(
            connection,
            "deliveries",
            {
                "next_attempt_at_utc": ("TEXT", False),
                "failure_kind": ("TEXT", False),
            },
        )
        cls._require_columns(
            connection,
            "collection_checkpoints",
            {
                "source": ("TEXT", False),
                "value": ("TEXT", True),
                "updated_at_utc": ("TEXT", True),
            },
        )
        cls._require_primary_key(connection, "collection_checkpoints", ("source",))
        cls._require_columns(
            connection,
            "operational_occurrences",
            {
                "occurrence_id": ("INTEGER", False),
                "category": ("TEXT", True),
                "component": ("TEXT", True),
                "reason_code": ("TEXT", True),
                "fingerprint": ("TEXT", True),
                "occurred_at_utc": ("TEXT", True),
                "source": ("TEXT", False),
                "resolved_at_utc": ("TEXT", False),
                "created_at_utc": ("TEXT", True),
            },
        )
        cls._require_primary_key(
            connection,
            "operational_occurrences",
            ("occurrence_id",),
        )
        cls._require_unique_columns(
            connection,
            "operational_occurrences",
            ("category", "fingerprint"),
        )
        cls._require_index(
            connection,
            "idx_deliveries_pending",
            "deliveries",
            ("status", "next_attempt_at_utc", "updated_at_utc"),
        )
        cls._require_index(
            connection,
            "idx_events_received",
            "events",
            ("received_at_utc",),
        )
        cls._require_index(
            connection,
            "idx_occurrences_open",
            "operational_occurrences",
            ("category", "resolved_at_utc", "occurred_at_utc"),
        )

    @classmethod
    def _validate_schema(cls, connection: sqlite3.Connection) -> None:
        version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        if version != CURRENT_SCHEMA_VERSION:
            raise RuntimeError(
                f"Versão do esquema SQLite inválida: {version}; "
                f"esperada: {CURRENT_SCHEMA_VERSION}"
            )
        cls._validate_v2_schema(connection)
        cls._require_columns(connection, 'authentication_events', {
            'event_key': ('TEXT', False), 'account_sid': ('TEXT', True),
            'event_id': ('INTEGER', True), 'occurred_at_utc': ('TEXT', True),
            'received_at_utc': ('TEXT', True), 'event_record_id': ('INTEGER', True),
            'source_computer': ('TEXT', True), 'outcome': ('TEXT', True),
            'status': ('TEXT', False), 'substatus': ('TEXT', False),
            'ip_address': ('TEXT', False), 'workstation': ('TEXT', False),
            'logon_type': ('TEXT', False), 'authentication_package': ('TEXT', False),
            'after_lockout': ('INTEGER', True), 'signals_json': ('TEXT', True),
        })
        cls._require_primary_key(connection, 'authentication_events', ('event_key',))
        cls._require_index(connection, 'idx_auth_account_time', 'authentication_events',
                           ('account_sid', 'occurred_at_utc'))
        cls._require_columns(connection, 'monitored_accounts', {
            'account_sid': ('TEXT', False), 'account_name': ('TEXT', True),
            'user_principal_name': ('TEXT', False), 'enabled': ('INTEGER', True),
        })
        cls._require_primary_key(connection, 'monitored_accounts', ('account_sid',))
        cls._require_columns(connection, 'authentication_state', {
            'account_sid': ('TEXT', False), 'evaluated_at_utc': ('TEXT', True),
            'level': ('INTEGER', True),
        })
        cls._require_primary_key(connection, 'authentication_state', ('account_sid',))
        cls._require_columns(connection, 'account_alerts', {
            'event_key': ('TEXT', False), 'kind': ('TEXT', True),
            'severity': ('TEXT', True), 'failure_count': ('INTEGER', True),
        })
        cls._require_primary_key(connection, 'account_alerts', ('event_key',))
        cls._require_index(connection, 'idx_lockout_history_account_time', 'lockout_history',
                           ('account_sid', 'occurred_at_utc'))
        cls._require_columns(connection, "account_lockouts", {
            "account_sid": ("TEXT", False), "locked_out": ("INTEGER", True),
            "locked_at_utc": ("TEXT", False), "state_at_utc": ("TEXT", True),
            "next_check_at_utc": ("TEXT", False), "checked_at_utc": ("TEXT", False),
            "check_error": ("TEXT", False), "source_server": ("TEXT", False),
            "revision": ("TEXT", True),
        })
        cls._require_primary_key(connection, "account_lockouts", ("account_sid",))
        cls._require_columns(connection, "lockout_history", {
            "entry_key": ("TEXT", False), "account_sid": ("TEXT", True),
            "occurred_at_utc": ("TEXT", True), "kind": ("TEXT", True),
            "source_server": ("TEXT", False),
        })
        cls._require_primary_key(connection, "lockout_history", ("entry_key",))
        cls._require_index(connection, "idx_lockouts_due", "account_lockouts", ("next_check_at_utc",))
        cls._require_columns(
            connection,
            "events",
            {
                "event_key_version": ("INTEGER", True),
                "time_created_raw": ("TEXT", False),
                "collection_generation": ("TEXT", False),
                "collection_sequence": ("INTEGER", False),
            },
        )
        cls._require_columns(
            connection,
            "collection_checkpoints",
            {
                "generation": ("TEXT", True),
                "sequence": ("INTEGER", True),
            },
        )
        cls._require_columns(
            connection,
            "event_identity_aliases",
            {
                "alias_key": ("TEXT", False),
                "event_key": ("TEXT", True),
                "key_version": ("INTEGER", True),
            },
        )
        cls._require_primary_key(
            connection,
            "event_identity_aliases",
            ("alias_key",),
        )
        cls._require_foreign_key(
            connection,
            "event_identity_aliases",
            from_column="event_key",
            target_table="events",
            target_column="event_key",
        )
        cls._require_index(
            connection,
            "idx_event_alias_target",
            "event_identity_aliases",
            ("event_key",),
        )
        cls._require_columns(
            connection,
            "runtime_metadata",
            {
                "key": ("TEXT", False),
                "value": ("TEXT", True),
            },
        )
        cls._require_primary_key(connection, "runtime_metadata", ("key",))
        cls._require_columns(
            connection,
            "deliveries",
            {"claim_token": ("TEXT", False)},
        )
        mode = connection.execute(
            "SELECT value FROM runtime_metadata WHERE key = 'database_mode'"
        ).fetchone()
        if mode is None or str(mode["value"]) not in DATABASE_MODES:
            raise RuntimeError("Banco SQLite não possui modo de execução válido")

        invalid_version = connection.execute(
            """
            SELECT 1 FROM events
            WHERE snapshot_version NOT IN (0, ?)
               OR event_key_version NOT IN (1, 2)
            LIMIT 1
            """,
            (CURRENT_SNAPSHOT_VERSION,),
        ).fetchone()
        if invalid_version is not None:
            raise RuntimeError("Banco SQLite possui versão lógica de evento inválida")
        invalid_checkpoint = connection.execute(
            """
            SELECT 1 FROM collection_checkpoints
            WHERE sequence < 0 OR trim(source) = '' OR trim(generation) = ''
            LIMIT 1
            """
        ).fetchone()
        if invalid_checkpoint is not None:
            raise RuntimeError("Banco SQLite possui checkpoint logicamente inválido")
        for row in connection.execute("SELECT source FROM collection_checkpoints"):
            source = str(row["source"])
            if source != source.strip().casefold():
                raise RuntimeError("Banco SQLite possui source de checkpoint não canônica")
        missing_alias = connection.execute(
            """
            SELECT 1
            FROM events AS e
            LEFT JOIN event_identity_aliases AS a
              ON a.alias_key = e.event_key AND a.event_key = e.event_key
            WHERE a.alias_key IS NULL
            LIMIT 1
            """
        ).fetchone()
        if missing_alias is not None:
            raise RuntimeError("Banco SQLite possui evento sem alias de identidade")

        foreign_key_error = connection.execute("PRAGMA foreign_key_check").fetchone()
        if foreign_key_error is not None:
            raise RuntimeError("Banco SQLite possui violação de integridade referencial")
        integrity = connection.execute("PRAGMA quick_check(1)").fetchone()
        if integrity is None or str(integrity[0]).casefold() != "ok":
            raise RuntimeError("Falha na verificação de integridade do banco SQLite")

    def schema_version(self) -> int:
        with self._connection() as connection:
            return int(connection.execute("PRAGMA user_version").fetchone()[0])

    @staticmethod
    def _resolution_values(
        resolution: DirectoryResolution | None,
    ) -> dict[str, str | None]:
        if resolution is None:
            return {
                "directory_resolution_status": None,
                "directory_account_name": None,
                "directory_domain_name": None,
                "directory_display_name": None,
                "directory_object_type": None,
                "directory_error_code": None,
            }
        directory_object = resolution.directory_object
        return {
            "directory_resolution_status": resolution.status.value,
            "directory_account_name": (
                directory_object.account_name if directory_object is not None else None
            ),
            "directory_domain_name": (
                directory_object.domain_name if directory_object is not None else None
            ),
            "directory_display_name": (
                directory_object.display_name if directory_object is not None else None
            ),
            "directory_object_type": (
                directory_object.object_type if directory_object is not None else None
            ),
            "directory_error_code": resolution.error_code,
        }

    @staticmethod
    def _persisted_event_matches(
        row: sqlite3.Row,
        event: ADGroupEvent,
        *,
        require_precise_time: bool,
    ) -> bool:
        """Compara apenas dados imutáveis disponíveis no registro persistido."""
        raw_time = row["time_created_raw"]
        if require_precise_time and (
            raw_time is None
            or event.time_created_raw is None
            or str(raw_time) != event.time_created_raw
        ):
            return False
        required = (
            int(row["event_id"]) == event.event_id,
            int(row["event_record_id"]) == event.event_record_id,
            str(row["source_computer"]).casefold() == event.source_computer.casefold(),
            str(row["channel"]).casefold() == event.channel.casefold(),
            str(row["target_user_name"]) == event.target_user_name,
            str(row["member_sid"]).casefold() == event.member_sid.casefold(),
        )
        if not all(required):
            return False
        optional = (
            ("member_name", event.member_name),
            ("target_domain_name", event.target_domain_name),
            ("target_sid", event.target_sid),
            ("subject_user_sid", event.subject_user_sid),
            ("subject_user_name", event.subject_user_name),
            ("subject_domain_name", event.subject_domain_name),
            ("subject_logon_id", event.subject_logon_id),
        )
        return all(
            row[name] is None or str(row[name]) == incoming
            for name, incoming in optional
        )

    @classmethod
    def _resolve_event_identity(
        cls,
        connection: sqlite3.Connection,
        event: ADGroupEvent,
    ) -> tuple[str, bool]:
        rows = connection.execute(
            """
            SELECT a.alias_key, a.event_key, a.key_version, e.*
            FROM event_identity_aliases AS a
            JOIN events AS e ON e.event_key = a.event_key
            WHERE a.alias_key IN (?, ?)
            """,
            (event.event_key, event.legacy_event_key),
        ).fetchall()
        by_alias = {str(row["alias_key"]): row for row in rows}
        exact = by_alias.get(event.event_key)
        legacy = by_alias.get(event.legacy_event_key)
        targets = {str(row["event_key"]) for row in rows}
        if len(targets) > 1:
            raise EventIdentityConflictError(
                "Aliases de identidade apontam para eventos distintos"
            )
        if exact is not None:
            if not cls._persisted_event_matches(
                exact,
                event,
                require_precise_time=True,
            ):
                raise EventIdentityConflictError(
                    "A identidade atual contradiz o snapshot persistido"
                )
            return str(exact["event_key"]), True
        if legacy is not None:
            if not cls._persisted_event_matches(
                legacy,
                event,
                require_precise_time=True,
            ):
                raise EventIdentityConflictError(
                    "Alias legado ambíguo; equivalência precisa não pôde ser comprovada"
                )
            stored_event_key = str(legacy["event_key"])
            connection.execute(
                """
                INSERT INTO event_identity_aliases (alias_key, event_key, key_version)
                VALUES (?, ?, 2)
                """,
                (event.event_key, stored_event_key),
            )
            return stored_event_key, True
        return event.event_key, False

    @staticmethod
    def _advance_checkpoint(
        connection: sqlite3.Connection,
        advance: CheckpointAdvance,
        now: str,
    ) -> None:
        next_checkpoint = advance.next
        if advance.expected is None:
            cursor = connection.execute(
                """
                INSERT INTO collection_checkpoints (
                    source, value, updated_at_utc, generation, sequence
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source) DO NOTHING
                """,
                (
                    next_checkpoint.source,
                    next_checkpoint.value,
                    now,
                    next_checkpoint.generation,
                    next_checkpoint.sequence,
                ),
            )
        else:
            expected = advance.expected
            cursor = connection.execute(
                """
                UPDATE collection_checkpoints
                SET value = ?, updated_at_utc = ?, generation = ?, sequence = ?
                WHERE source = ? AND value = ? AND generation = ? AND sequence = ?
                """,
                (
                    next_checkpoint.value,
                    now,
                    next_checkpoint.generation,
                    next_checkpoint.sequence,
                    expected.source,
                    expected.value,
                    expected.generation,
                    expected.sequence,
                ),
            )
        if cursor.rowcount != 1:
            raise CheckpointConflictError(
                "Checkpoint foi alterado ou já existe; releia a posição persistida"
            )

    def add_event(
        self,
        event: ADGroupEvent,
        channels: Iterable[str] = ("teams", "email"),
        *,
        message: str | None = None,
        checkpoint_advance: CheckpointAdvance | None = None,
        directory_resolution: DirectoryResolution | None = None,
        enqueue_deliveries: bool = True,
    ) -> bool:
        # O snapshot é preparado antes da transação: uma falha de formatação não
        # pode deixar evento/entregas irrecuperáveis no banco.
        alert_message = (
            message
            if message is not None
            else format_alert(event, directory_resolution)
        )
        if not alert_message.strip():
            raise ValueError("A mensagem persistida não pode ser vazia")

        normalized_channels = tuple(
            dict.fromkeys(channel.strip().casefold() for channel in channels)
        )
        if enqueue_deliveries and (
            not normalized_channels or any(not channel for channel in normalized_channels)
        ):
            raise ValueError("Informe ao menos um canal válido")
        if not enqueue_deliveries and self.database_mode != "dry_run":
            raise ValueError("Somente banco dry_run pode persistir sem entregas")

        now = datetime.now(timezone.utc).isoformat()
        next_checkpoint = (
            checkpoint_advance.next if checkpoint_advance is not None else None
        )
        values: dict[str, object] = {
            "event_key": event.event_key,
            "event_key_version": 2,
            "event_id": event.event_id,
            "action": event.action.value,
            "group_scope": event.group_scope.value,
            "event_record_id": event.event_record_id,
            "source_computer": event.source_computer,
            "channel": event.channel,
            "time_created_utc": _utc_iso(event.time_created_utc),
            "time_created_raw": event.time_created_raw,
            "target_user_name": event.target_user_name,
            "target_domain_name": event.target_domain_name,
            "target_sid": event.target_sid,
            "member_sid": event.member_sid,
            "member_name": event.member_name,
            "subject_user_sid": event.subject_user_sid,
            "subject_user_name": event.subject_user_name,
            "subject_domain_name": event.subject_domain_name,
            "subject_logon_id": event.subject_logon_id,
            "attentions_json": json.dumps(
                event_attentions(event, directory_resolution),
                ensure_ascii=False,
            ),
            "alert_message": alert_message,
            "snapshot_version": CURRENT_SNAPSHOT_VERSION,
            "collection_source": (
                next_checkpoint.source if next_checkpoint is not None else None
            ),
            "collection_checkpoint": (
                next_checkpoint.value if next_checkpoint is not None else None
            ),
            "collection_generation": (
                next_checkpoint.generation if next_checkpoint is not None else None
            ),
            "collection_sequence": (
                next_checkpoint.sequence if next_checkpoint is not None else None
            ),
            "received_at_utc": now,
        }
        values.update(self._resolution_values(directory_resolution))

        with self._connection(immediate=True) as connection:
            stored_event_key, identity_exists = self._resolve_event_identity(
                connection,
                event,
            )
            values["event_key"] = stored_event_key

            if identity_exists:
                inserted = False
            else:
                cursor = connection.execute(
                    """
                    INSERT INTO events (
                        event_key, event_key_version, event_id, action, group_scope,
                        event_record_id, source_computer, channel, time_created_utc,
                        time_created_raw, target_user_name, target_domain_name,
                        target_sid, member_sid, member_name, subject_user_sid,
                        subject_user_name, subject_domain_name, subject_logon_id,
                        attentions_json, alert_message, snapshot_version,
                        directory_resolution_status, directory_account_name,
                        directory_domain_name, directory_display_name,
                        directory_object_type, directory_error_code,
                        collection_source, collection_checkpoint,
                        collection_generation, collection_sequence, received_at_utc
                    ) VALUES (
                        :event_key, :event_key_version, :event_id, :action, :group_scope,
                        :event_record_id, :source_computer, :channel, :time_created_utc,
                        :time_created_raw, :target_user_name, :target_domain_name,
                        :target_sid, :member_sid, :member_name, :subject_user_sid,
                        :subject_user_name, :subject_domain_name, :subject_logon_id,
                        :attentions_json, :alert_message, :snapshot_version,
                        :directory_resolution_status, :directory_account_name,
                        :directory_domain_name, :directory_display_name,
                        :directory_object_type, :directory_error_code,
                        :collection_source, :collection_checkpoint,
                        :collection_generation, :collection_sequence, :received_at_utc
                    )
                    """,
                    values,
                )
                inserted = cursor.rowcount == 1

            connection.execute(
                """
                INSERT INTO event_identity_aliases (alias_key, event_key, key_version)
                VALUES (?, ?, 2)
                ON CONFLICT(alias_key) DO NOTHING
                """,
                (event.event_key, stored_event_key),
            )
            if self.database_mode == "dry_run":
                enqueue_deliveries = False
            if inserted and enqueue_deliveries:
                connection.executemany(
                    """
                    INSERT INTO deliveries (
                        event_key, channel, status, attempts, updated_at_utc
                    ) VALUES (?, ?, 'pending', 0, ?)
                    """,
                    ((stored_event_key, channel, now) for channel in normalized_channels),
                )
            else:
                # Um banco legado não possui dados suficientes para reconstruir a
                # mensagem. Se o mesmo XML reaparecer, preenchemos o snapshot sem
                # duplicar o evento ou suas entregas.
                connection.execute(
                    """
                    UPDATE events
                    SET action = :action,
                        group_scope = :group_scope,
                        member_name = :member_name,
                        target_domain_name = :target_domain_name,
                        target_sid = :target_sid,
                        subject_user_sid = :subject_user_sid,
                        subject_user_name = :subject_user_name,
                        subject_domain_name = :subject_domain_name,
                        subject_logon_id = :subject_logon_id,
                        attentions_json = :attentions_json,
                        alert_message = :alert_message,
                        snapshot_version = :snapshot_version,
                        directory_resolution_status = :directory_resolution_status,
                        directory_account_name = :directory_account_name,
                        directory_domain_name = :directory_domain_name,
                        directory_display_name = :directory_display_name,
                        directory_object_type = :directory_object_type,
                        directory_error_code = :directory_error_code
                    WHERE event_key = :event_key AND snapshot_version = 0
                    """,
                    values,
                )

            if checkpoint_advance is not None:
                self._advance_checkpoint(connection, checkpoint_advance, now)
            return inserted

    def sync_monitored_accounts(self, accounts: Iterable[dict]) -> None:
        with self._connection(immediate=True) as connection:
            connection.execute('UPDATE monitored_accounts SET enabled=0 WHERE enabled=1')
            connection.executemany('''INSERT INTO monitored_accounts VALUES (?, ?, ?, 1)
                ON CONFLICT(account_sid) DO UPDATE SET account_name=excluded.account_name,
                    user_principal_name=excluded.user_principal_name, enabled=1''',
                ((item['SID'], item['SamAccountName'], item.get('UserPrincipalName')) for item in accounts))

    def _add_account_alert(
        self, connection: sqlite3.Connection, *, key: str, sid: str, name: str,
        kind: str, severity: str, at: datetime, source: str, channels: Iterable[str],
        event_id: int = 0, record_id: int = 0, failure_count: int = 0,
        details: str = '',
    ) -> None:
        if kind in ACCESS_ALERT_KINDS and access_alerts_exempt(name):
            return
        message = '\n'.join((
            'SENTINEL | MONITORAMENTO DE CONTAS PRIVILEGIADAS',
            ACCOUNT_ALERT_TITLES[kind], f'Conta: {sanitize_text(name)}',
            f'Severidade: {severity}',
            f'Data/hora: {at.astimezone(_brasilia_timezone()):%d/%m/%Y %H:%M:%S} (Brasília)',
            f'Origem: {sanitize_text(source)}', details,
        ))
        now = _utc_iso(datetime.now(timezone.utc))
        inserted = connection.execute('''INSERT OR IGNORE INTO events (
            event_key, event_key_version, event_id, event_record_id, source_computer,
            channel, time_created_utc, target_user_name, member_sid, member_name,
            attentions_json, received_at_utc, action, alert_message, snapshot_version
            ) VALUES (?, 2, ?, ?, ?, 'Security', ?, ?, ?, ?, '[]', ?,
                      'authentication', ?, ?)''',
            (key, event_id, record_id, source, _utc_iso(at), name, sid, name,
             now, message, CURRENT_SNAPSHOT_VERSION)).rowcount == 1
        if not inserted:
            return
        connection.execute('''INSERT INTO event_identity_aliases (alias_key, event_key, key_version)
            VALUES (?, ?, 2)''', (key, key))
        connection.execute('INSERT INTO account_alerts VALUES (?, ?, ?, ?)',
                           (key, kind, severity, failure_count))
        if self.database_mode != 'dry_run':
            connection.executemany('''INSERT INTO deliveries (
                event_key, channel, status, attempts, updated_at_utc)
                VALUES (?, ?, 'pending', 0, ?)''',
                ((key, channel, now) for channel in dict.fromkeys(channels)))

    def add_authentication_event(
        self, event: AuthenticationEvent, *, account_sid: str, account_name: str,
        channels: Iterable[str], checkpoint_advance: CheckpointAdvance, now: datetime,
    ) -> bool:
        at = event.time_created_utc
        timestamp = _utc_iso(at)
        if at > now + timedelta(minutes=5):
            raise ValueError('Evento de autenticação com horário futuro')
        start = _utc_iso(at - timedelta(hours=1))
        with self._connection(immediate=True) as connection:
            history = connection.execute('''SELECT kind FROM lockout_history
                WHERE account_sid=? AND occurred_at_utc<=?
                  AND kind IN ('4740', '4767', 'ad_unlocked', 'ad_locked')
                ORDER BY occurred_at_utc DESC,
                         CASE WHEN kind IN ('4767', 'ad_unlocked') THEN 0 ELSE 1 END
                LIMIT 1''', (account_sid, timestamp)).fetchone()
            blocked_response = any(value and int(value, 16) == 0xC0000234
                                   for value in (event.status, event.substatus))
            after_lockout = event.outcome == 'failure' and (
                blocked_response or (history is not None and history['kind'] in {'4740', 'ad_locked'}))
            signals = []
            if blocked_response:
                signals.append('rejeitada_por_bloqueio')
            ip = event.ip_address
            if ip:
                try:
                    parsed_ip = ipaddress.ip_address(ip)
                    if isinstance(parsed_ip, ipaddress.IPv6Address) and parsed_ip.ipv4_mapped:
                        parsed_ip = parsed_ip.ipv4_mapped
                    ip = str(parsed_ip)
                    if parsed_ip.is_global:
                        signals.append('origem_publica')
                except ValueError:
                    ip = None
            inserted = connection.execute('''INSERT OR IGNORE INTO authentication_events
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''', (
                    event.event_key, account_sid, event.event_id, timestamp, _utc_iso(now),
                    event.event_record_id, event.source_computer, event.outcome,
                    event.status, event.substatus, ip, event.workstation, event.logon_type,
                    event.authentication_package, int(after_lockout), json.dumps(signals),
                )).rowcount == 1
            if inserted:
                previous = connection.execute('SELECT * FROM authentication_state WHERE account_sid=?',
                                              (account_sid,)).fetchone()
                current = previous is None or timestamp >= previous['evaluated_at_utc']
                # Reavaliar eventos atrasados na janela mais recente da conta,
                # sem voltar seu marco temporal ao horário do evento recebido.
                evaluated_at = (at if current else
                                datetime.fromisoformat(previous['evaluated_at_utc']))
                evaluated_timestamp = _utc_iso(evaluated_at)
                evaluation_start = _utc_iso(evaluated_at - timedelta(hours=1))
                counts = connection.execute('''SELECT event_id, COUNT(*) AS total
                    FROM authentication_events WHERE account_sid=? AND outcome='failure'
                      AND occurred_at_utc>? AND occurred_at_utc<=? GROUP BY event_id''',
                    (account_sid, evaluation_start, evaluated_timestamp)).fetchall()
                # Sem identificador comum entre protocolos, somar IDs inflaria a contagem.
                failure_count = max((row['total'] for row in counts), default=0)
                if _has_multiple_authentication_origins(connection, account_sid, start, timestamp):
                    signals.append('multiplas_origens')
                if after_lockout:
                    signals.append('tentativa_com_conta_bloqueada')
                connection.execute('UPDATE authentication_events SET signals_json=? WHERE event_key=?',
                                   (json.dumps(signals), event.event_key))
                level = min(failure_count, 3)
                # Fora da janela, o evento fica somente no histórico. Dentro dela,
                # o nível persistido evita reenviar o alerta já gerado/entregue.
                if current or timestamp > evaluation_start:
                    previous_level = (previous['level'] if previous is not None
                                      and previous['evaluated_at_utc'] > evaluation_start else 0)
                    before_count = max((row['total'] - int(row['event_id'] == event.event_id
                                         and event.outcome == 'failure') for row in counts), default=0)
                    previous_level = min(previous_level, before_count)
                    kinds = []
                    if level >= 2 and level > previous_level and event.outcome == 'failure':
                        kinds.append('critical' if level >= 3 else 'preventive')
                    for signal, kind in ((after_lockout, 'after_lockout'),
                                         ('origem_publica' in signals, 'public_origin')):
                        if current and signal and connection.execute('''SELECT 1 FROM account_alerts a
                            JOIN events e ON e.event_key=a.event_key
                            WHERE e.member_sid=? AND a.kind=? AND e.time_created_utc>?
                            LIMIT 1''', (account_sid, kind, start)).fetchone() is None:
                            kinds.append(kind)
                    for kind in kinds:
                        self._add_account_alert(connection,
                            key=event.event_key + ':' + kind, sid=account_sid, name=account_name,
                            kind=kind, severity='warning' if kind in {'preventive', 'public_origin'} else 'critical',
                            at=evaluated_at if kind in {'preventive', 'critical'} else at,
                            source=event.source_computer, channels=channels,
                            event_id=event.event_id, record_id=event.event_record_id, failure_count=failure_count,
                            details=(f'Falhas na janela de 1 hora (maior contagem por tipo de evento): {failure_count}.\n'
                                     f'IP: {sanitize_text(ip or "Não informado")}. '
                                     f'Estação: {sanitize_text(event.workstation or "Não informada")}.\n'
                                     'Sinais: ' + (', '.join(signals) or 'nenhum sinal adicional') + '.\n'
                                     'Criticidade não confirma bloqueio nem ataque externo.'))
                    connection.execute('''INSERT INTO authentication_state VALUES (?, ?, ?)
                        ON CONFLICT(account_sid) DO UPDATE SET evaluated_at_utc=excluded.evaluated_at_utc,
                            level=excluded.level''', (account_sid, evaluated_timestamp, level))
            self._advance_checkpoint(connection, checkpoint_advance, _utc_iso(now))
            return inserted

    def add_lockout_event(
        self, event: AccountLockoutEvent, *, checkpoint_advance: CheckpointAdvance,
        channels: Iterable[str] = (), account_name: str | None = None,
    ) -> bool:
        timestamp = _utc_iso(event.time_created_utc)
        next_check = (_utc_iso(event.time_created_utc + timedelta(minutes=65))
                      if event.event_id == 4740 else None)
        with self._connection(immediate=True) as connection:
            inserted = connection.execute(
                "INSERT OR IGNORE INTO lockout_history VALUES (?, ?, ?, ?, ?)",
                (event.event_key, event.account_sid, timestamp, str(event.event_id), event.source_computer),
            ).rowcount == 1
            if inserted:
                self._reconcile_lockout_attempts(connection, event.account_sid)
                changed = connection.execute("""
                    INSERT INTO account_lockouts (
                        account_sid, locked_out, locked_at_utc, state_at_utc,
                        next_check_at_utc, checked_at_utc, check_error, source_server, revision
                    ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)
                    ON CONFLICT(account_sid) DO UPDATE SET
                        locked_out=excluded.locked_out, locked_at_utc=excluded.locked_at_utc,
                        state_at_utc=excluded.state_at_utc, next_check_at_utc=excluded.next_check_at_utc,
                        checked_at_utc=NULL, check_error=NULL,
                        source_server=excluded.source_server, revision=excluded.revision
                    WHERE excluded.state_at_utc > account_lockouts.state_at_utc
                       OR (excluded.state_at_utc = account_lockouts.state_at_utc
                           AND excluded.locked_out = 0 AND account_lockouts.locked_out = 1)
                """, (event.account_sid, int(event.event_id == 4740),
                      timestamp if event.event_id == 4740 else None, timestamp,
                      next_check, event.source_computer, uuid.uuid4().hex)).rowcount == 1
                if changed:
                    connection.execute('DELETE FROM runtime_metadata WHERE key=?',
                                       ('lockout_check_attempts:' + event.account_sid,))
                if changed and account_name is not None:
                    self._add_account_alert(connection, key=event.event_key,
                        sid=event.account_sid, name=account_name,
                        kind='locked' if event.event_id == 4740 else 'unlocked',
                        severity='critical' if event.event_id == 4740 else 'info',
                        at=event.time_created_utc, source=event.source_computer,
                        channels=channels, event_id=event.event_id, record_id=event.event_record_id)
            self._advance_checkpoint(connection, checkpoint_advance, _utc_iso(datetime.now(timezone.utc)))
            return inserted

    @staticmethod
    def _reconcile_lockout_attempts(connection: sqlite3.Connection, sid: str) -> None:
        # WEF pode entregar a autenticação antes do bloqueio que a precedeu.
        rows = connection.execute('''SELECT e.event_key, e.after_lockout, e.signals_json,
            (SELECT kind FROM lockout_history h WHERE h.account_sid=e.account_sid
                AND h.occurred_at_utc<=e.occurred_at_utc
                AND kind IN ('4740', '4767', 'ad_unlocked', 'ad_locked')
                ORDER BY h.occurred_at_utc DESC,
                    CASE WHEN kind IN ('4767', 'ad_unlocked') THEN 0 ELSE 1 END LIMIT 1) AS lock_kind
            FROM authentication_events e WHERE e.account_sid=? AND e.outcome='failure' ''', (sid,))
        for row in rows:
            signals = json.loads(row['signals_json'])
            after = 'rejeitada_por_bloqueio' in signals or row['lock_kind'] in {'4740', 'ad_locked'}
            if after != bool(row['after_lockout']):
                signals = [signal for signal in signals if signal != 'tentativa_com_conta_bloqueada']
                if after:
                    signals.append('tentativa_com_conta_bloqueada')
                connection.execute('''UPDATE authentication_events SET after_lockout=?, signals_json=?
                    WHERE event_key=?''', (int(after), json.dumps(signals), row['event_key']))

    def due_lockout_checks(self, now: datetime, *, limit: int = 20) -> list[dict]:
        if not 1 <= limit <= 500:
            raise ValueError("Limite de verificações deve estar entre 1 e 500")
        with self._connection() as connection:
            return [dict(row) for row in connection.execute("""
                SELECT * FROM account_lockouts
                WHERE next_check_at_utc IS NOT NULL AND next_check_at_utc <= ?
                ORDER BY next_check_at_utc LIMIT ?
            """, (_utc_iso(now), limit))]

    def get_lockout_state(self, sid: str) -> dict | None:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM account_lockouts WHERE account_sid = ?", (sid,),
            ).fetchone()
            return dict(row) if row is not None else None

    def finish_lockout_check(
        self, pending: dict, *, now: datetime, locked_out: bool | None,
        source_server: str | None = None, locked_at: datetime | None = None,
        out_of_scope: bool = False,
        channels: Iterable[str] = (), account_name: str | None = None,
    ) -> bool:
        previous_lock = _optional_datetime(pending["locked_at_utc"])
        # Só uma nova data de bloqueio confirmada pelo AD inicia outro prazo de 65 min.
        new_lock = (locked_out is True and locked_at is not None
                    and previous_lock is not None and locked_at > previous_lock)
        next_check = (locked_at + timedelta(minutes=65) if new_lock
                      else now + timedelta(minutes=5))
        if locked_out is False or out_of_scope:
            next_check = None
        kind = ("out_of_scope" if out_of_scope else "ad_unavailable" if locked_out is None
                else "ad_locked" if locked_out else "ad_unlocked")
        with self._connection(immediate=True) as connection:
            # O limite acompanha o bloqueio e sobrevive ao reinício, sem mudar o esquema.
            counter_key = 'lockout_check_attempts:' + pending['account_sid']
            counter = connection.execute(
                'SELECT value FROM runtime_metadata WHERE key=?', (counter_key,),
            ).fetchone()
            attempts = (0 if new_lock or out_of_scope else
                        (int(counter['value']) if counter is not None else 0) + 1)
            exhausted = attempts >= 3 and locked_out is not False and not out_of_scope
            if exhausted:
                next_check = None
            check_error = (kind if locked_out is None else
                           'lockout_checks_exhausted' if exhausted else None)
            updated = connection.execute("""
                UPDATE account_lockouts SET locked_out=?, locked_at_utc=?, state_at_utc=?,
                    next_check_at_utc=?, checked_at_utc=?, check_error=?, source_server=?, revision=?
                WHERE account_sid=? AND revision=?
            """, (
                pending["locked_out"] if locked_out is None else int(locked_out),
                _utc_iso(locked_at) if new_lock else pending["locked_at_utc"],
                _utc_iso(now) if locked_out is not None else pending["state_at_utc"],
                _utc_iso(next_check) if next_check else None, _utc_iso(now),
                check_error, source_server or pending["source_server"],
                uuid.uuid4().hex, pending["account_sid"], pending["revision"],
            )).rowcount == 1
            if updated:
                if locked_out is False or out_of_scope:
                    connection.execute('DELETE FROM runtime_metadata WHERE key=?', (counter_key,))
                else:
                    connection.execute('''INSERT INTO runtime_metadata (key, value) VALUES (?, ?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value''',
                        (counter_key, str(attempts)))
                connection.execute("INSERT INTO lockout_history VALUES (?, ?, ?, ?, ?)", (
                    uuid.uuid4().hex, pending["account_sid"], _utc_iso(now), kind, source_server,
                ))
                self._reconcile_lockout_attempts(connection, pending['account_sid'])
                if locked_out is False and account_name is not None:
                    self._add_account_alert(connection, key='ad-unlocked:' + pending['revision'],
                        sid=pending['account_sid'], name=account_name, kind='ad_unlocked',
                        severity='info', at=now, source=source_server or 'Active Directory',
                        channels=channels,
                        details='Confirmação por consulta ao AD; instante e causa do desbloqueio desconhecidos.')
            return updated

    def get_checkpoint(self, source: str) -> EventCheckpoint | None:
        if not isinstance(source, str) or not source.strip():
            raise ValueError("source do checkpoint não pode ser vazio")
        normalized_source = source.strip().casefold()
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT source, value, generation, sequence
                FROM collection_checkpoints WHERE source = ?
                """,
                (normalized_source,),
            ).fetchone()
        if row is None:
            return None
        return EventCheckpoint(
            str(row["source"]),
            str(row["value"]),
            str(row["generation"]),
            int(row["sequence"]),
        )

    def advance_checkpoint(self, advance: CheckpointAdvance) -> None:
        """Persiste progresso de um item seguro que não gera evento armazenado."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connection(immediate=True) as connection:
            self._advance_checkpoint(connection, advance, now)

    def record_occurrence(
        self,
        occurrence: OperationalOccurrence,
        *,
        checkpoint_advance: CheckpointAdvance | None = None,
    ) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        with self._connection(immediate=True) as connection:
            inserted = self._insert_occurrence(connection, occurrence, now)
            if checkpoint_advance is not None:
                self._advance_checkpoint(connection, checkpoint_advance, now)
            return inserted

    @staticmethod
    def _insert_occurrence(
        connection: sqlite3.Connection,
        occurrence: OperationalOccurrence,
        created_at: str,
    ) -> bool:
        cursor = connection.execute(
            """
            INSERT INTO operational_occurrences (
                category, component, reason_code, fingerprint,
                occurred_at_utc, source, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(category, fingerprint) DO NOTHING
            """,
            (
                occurrence.category.value,
                occurrence.component,
                occurrence.reason_code,
                occurrence.fingerprint,
                _utc_iso(occurrence.occurred_at_utc),
                occurrence.source,
                created_at,
            ),
        )
        return cursor.rowcount == 1

    def occurrence_count(self) -> int:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) AS total FROM operational_occurrences"
            ).fetchone()
        return int(row["total"] if row else 0)

    def list_occurrences(
        self,
        *,
        open_only: bool = True,
        limit: int = 100,
    ) -> list[StoredOccurrence]:
        self._validate_delivery_query_limit(limit)
        condition = "WHERE resolved_at_utc IS NULL" if open_only else ""
        with self._connection() as connection:
            rows = connection.execute(
                f"""
                SELECT occurrence_id, category, component, reason_code,
                       fingerprint, occurred_at_utc, source, resolved_at_utc
                FROM operational_occurrences
                {condition}
                ORDER BY occurred_at_utc, occurrence_id
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            StoredOccurrence(
                occurrence_id=int(row["occurrence_id"]),
                category=str(row["category"]),
                component=str(row["component"]),
                reason_code=str(row["reason_code"]),
                fingerprint=str(row["fingerprint"]),
                occurred_at_utc=datetime.fromisoformat(
                    str(row["occurred_at_utc"])
                ).astimezone(timezone.utc),
                source=row["source"],
                resolved_at_utc=_optional_datetime(row["resolved_at_utc"]),
            )
            for row in rows
        ]

    def resolve_occurrence(
        self,
        occurrence_id: int,
        *,
        resolved_at_utc: datetime | None = None,
    ) -> bool:
        if isinstance(occurrence_id, bool) or not isinstance(occurrence_id, int):
            raise ValueError("occurrence_id deve ser inteiro")
        if occurrence_id < 1:
            raise ValueError("occurrence_id deve ser positivo")
        resolved_at = _utc_iso(resolved_at_utc or datetime.now(timezone.utc))
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE operational_occurrences
                SET resolved_at_utc = ?
                WHERE occurrence_id = ? AND resolved_at_utc IS NULL
                """,
                (resolved_at, occurrence_id),
            )
        return cursor.rowcount == 1

    def status_counts(self) -> dict[str, int]:
        with self._connection() as connection:
            event_total = int(
                connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            )
            open_occurrences = int(
                connection.execute(
                    "SELECT COUNT(*) FROM operational_occurrences WHERE resolved_at_utc IS NULL"
                ).fetchone()[0]
            )
            delivery_rows = connection.execute(
                "SELECT status, COUNT(*) AS total FROM deliveries GROUP BY status"
            ).fetchall()
            active_claims = int(
                connection.execute(
                    "SELECT COUNT(*) FROM deliveries WHERE claim_token IS NOT NULL"
                ).fetchone()[0]
            )
            lockouts = connection.execute("""
                SELECT COUNT(*) AS total,
                    COUNT(next_check_at_utc) AS scheduled,
                    COALESCE(SUM(CASE WHEN check_error='ad_unavailable' THEN 1 ELSE 0 END), 0) AS unconfirmed
                FROM account_lockouts
            """).fetchone()
            authentications = connection.execute('SELECT COUNT(*) FROM authentication_events').fetchone()[0]
            monitored = connection.execute('SELECT COUNT(*) FROM monitored_accounts WHERE enabled=1').fetchone()[0]
        result = {
            "events": event_total,
            "open_occurrences": open_occurrences,
            "pending": 0,
            "sent": 0,
            "failed": 0,
            "active_claims": active_claims,
            "lockout_accounts": int(lockouts["total"]),
            "scheduled_lockout_checks": int(lockouts["scheduled"]),
            "unconfirmed_lockout_checks": int(lockouts["unconfirmed"]),
            'authentication_events': int(authentications),
            'monitored_accounts': int(monitored),
        }
        for row in delivery_rows:
            result[str(row["status"])] = int(row["total"])
        return result

    def operational_status(self) -> dict[str, object]:
        """Estado sanitizado: não expõe bookmark nem conteúdo de eventos."""
        with self._connection() as connection:
            checkpoints = connection.execute(
                """
                SELECT source, generation, sequence, updated_at_utc
                FROM collection_checkpoints ORDER BY source
                """
            ).fetchall()
        return {
            **self.status_counts(),
            "database_mode": self.database_mode,
            "schema_version": self.schema_version(),
            "checkpoints": [
                {
                    "source": str(row["source"]),
                    "generation_id": str(row["generation"])[:16],
                    "logical_sequence": int(row["sequence"]),
                    "updated_at_utc": str(row["updated_at_utc"]),
                }
                for row in checkpoints
            ],
        }

    def purge_completed(
        self,
        *,
        events_before_utc: datetime,
        resolved_occurrences_before_utc: datetime,
        batch_size: int = 500,
    ) -> PurgeResult:
        """Expurgo bloqueado até que a janela real de replay seja comprovada."""
        del events_before_utc, resolved_occurrences_before_utc, batch_size
        raise RuntimeError(
            "Expurgo desabilitado: a janela segura de replay ainda não foi validada"
        )

    def get_event_snapshot(self, event_key: str) -> AlertSnapshot | None:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT e.*
                FROM events AS e
                LEFT JOIN event_identity_aliases AS a ON a.event_key = e.event_key
                WHERE e.event_key = ? OR a.alias_key = ?
                LIMIT 1
                """,
                (event_key, event_key),
            ).fetchone()
        if row is None:
            return None
        timestamp = _optional_datetime(row["time_created_utc"])
        if timestamp is None:  # pragma: no cover - coluna obrigatória no esquema
            raise RuntimeError("Evento persistido sem time_created_utc")
        return AlertSnapshot(
            event_key=str(row["event_key"]),
            message=row["alert_message"],
            snapshot_version=int(row["snapshot_version"]),
            event_key_version=int(row["event_key_version"]),
            event_id=int(row["event_id"]),
            action=row["action"],
            group_scope=row["group_scope"],
            event_record_id=int(row["event_record_id"]),
            source_computer=str(row["source_computer"]),
            channel=str(row["channel"]),
            time_created_utc=timestamp,
            time_created_raw=row["time_created_raw"],
            target_user_name=str(row["target_user_name"]),
            target_domain_name=row["target_domain_name"],
            target_sid=row["target_sid"],
            member_sid=str(row["member_sid"]),
            member_name=row["member_name"],
            subject_user_sid=row["subject_user_sid"],
            subject_user_name=row["subject_user_name"],
            subject_domain_name=row["subject_domain_name"],
            subject_logon_id=row["subject_logon_id"],
            directory_resolution_status=row["directory_resolution_status"],
            directory_account_name=row["directory_account_name"],
            directory_domain_name=row["directory_domain_name"],
            directory_display_name=row["directory_display_name"],
            directory_object_type=row["directory_object_type"],
        )

    def claim_delivery_attempt(
        self,
        delivery: Delivery,
        *,
        started_at_utc: datetime,
        uncertainty_retry_at_utc: datetime,
    ) -> Delivery | None:
        """Reserva por CAS antes da rede; apenas o vencedor pode enviar."""
        if delivery.attempts >= self.max_delivery_attempts:
            return None
        started_at = _utc_iso(started_at_utc)
        retry_at = _utc_iso(uncertainty_retry_at_utc)
        claim_token = uuid.uuid4().hex
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE deliveries
                SET attempts = attempts + 1,
                    last_error = 'Resultado externo ainda não confirmado',
                    next_attempt_at_utc = ?,
                    failure_kind = 'uncertain',
                    claim_token = ?,
                    updated_at_utc = ?
                WHERE event_key = ? AND channel = ?
                  AND status = 'pending' AND attempts = ?
                  AND claim_token IS NULL
                  AND (
                      next_attempt_at_utc IS NULL
                      OR next_attempt_at_utc <= ?
                  )
                """,
                (
                    retry_at,
                    claim_token,
                    started_at,
                    delivery.event_key,
                    delivery.channel,
                    delivery.attempts,
                    started_at,
                ),
            )
            if cursor.rowcount != 1:
                return None
            row = connection.execute(
                "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?",
                (delivery.event_key, delivery.channel),
            ).fetchone()
            if row is None:  # pragma: no cover - protegido pela transação
                raise RuntimeError("Entrega desapareceu durante a reserva")
            return self._to_delivery(row)

    def complete_delivery_attempt(
        self,
        event_key: str,
        channel: str,
        *,
        attempt_number: int,
        success: bool,
        retryable: bool = False,
        error: str | None = None,
        next_attempt_at_utc: datetime | None = None,
        failure_kind: str | None = None,
        claim_token: str | None = None,
        terminal_occurrence: OperationalOccurrence | None = None,
    ) -> Delivery:
        if attempt_number < 1:
            raise ValueError("attempt_number deve ser positivo")
        if not isinstance(claim_token, str) or not claim_token.strip():
            raise ValueError("Conclusão de tentativa exige claim_token")
        if retryable and not success and attempt_number < self.max_delivery_attempts:
            next_status = "pending"
            if next_attempt_at_utc is None:
                raise ValueError("Falha temporária deve informar next_attempt_at_utc")
        elif success:
            next_status = "sent"
        else:
            next_status = "failed"
        next_attempt = (
            _utc_iso(next_attempt_at_utc)
            if next_status == "pending" and next_attempt_at_utc is not None
            else None
        )
        if success:
            normalized_error = None
            normalized_failure = None
        else:
            normalized_error = (error or "Falha sem detalhe").replace("\r", " ").replace("\n", " ")[:512]
            normalized_failure = failure_kind or (
                "temporary" if next_status == "pending" else "permanent"
            )
            if attempt_number >= self.max_delivery_attempts and retryable:
                normalized_failure = "exhausted"
        now = datetime.now(timezone.utc).isoformat()
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE deliveries
                SET status = ?, last_error = ?, next_attempt_at_utc = ?,
                    failure_kind = ?, claim_token = NULL, updated_at_utc = ?
                WHERE event_key = ? AND channel = ?
                  AND status = 'pending' AND attempts = ? AND claim_token = ?
                """,
                (
                    next_status,
                    normalized_error,
                    next_attempt,
                    normalized_failure,
                    now,
                    event_key,
                    channel.strip().casefold(),
                    attempt_number,
                    claim_token,
                ),
            )
            if cursor.rowcount != 1:
                raise DeliveryConflictError(
                    "Entrega mudou durante a tentativa; resultado não sobrescrito"
                )
            if next_status == "failed":
                if terminal_occurrence is None:
                    raise ValueError(
                        "Entrega terminal exige ocorrência operacional atômica"
                    )
                self._insert_occurrence(connection, terminal_occurrence, now)
            row = connection.execute(
                "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?",
                (event_key, channel.strip().casefold()),
            ).fetchone()
            if row is None:  # pragma: no cover - protegido pela transação
                raise RuntimeError("Entrega desapareceu durante a conclusão")
            return self._to_delivery(row)

    def abandon_delivery_claim(self, delivery: Delivery) -> bool:
        """Libera somente o claim indicado; o prazo incerto permanece durável."""
        if not delivery.claim_token:
            return False
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE deliveries SET claim_token = NULL
                WHERE event_key = ? AND channel = ? AND status = 'pending'
                  AND attempts = ? AND claim_token = ?
                """,
                (
                    delivery.event_key,
                    delivery.channel,
                    delivery.attempts,
                    delivery.claim_token,
                ),
            )
        return cursor.rowcount == 1

    def recover_abandoned_claims(self) -> int:
        """Executar somente depois de adquirir o lock exclusivo do worker."""
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE deliveries SET claim_token = NULL
                WHERE status = 'pending' AND claim_token IS NOT NULL
                """
            )
        return cursor.rowcount

    def finalize_exhausted_uncertain(
        self,
        delivery: Delivery,
        occurrence: OperationalOccurrence,
    ) -> Delivery:
        """Finaliza atomicamente uma última tentativa incerta já recuperada."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connection(immediate=True) as connection:
            cursor = connection.execute(
                """
                UPDATE deliveries
                SET status = 'failed',
                    last_error = 'Resultado da última tentativa não foi confirmado',
                    next_attempt_at_utc = NULL,
                    failure_kind = 'uncertain',
                    updated_at_utc = ?
                WHERE event_key = ? AND channel = ? AND status = 'pending'
                  AND attempts = ? AND claim_token IS NULL
                """,
                (now, delivery.event_key, delivery.channel, delivery.attempts),
            )
            if cursor.rowcount != 1:
                raise DeliveryConflictError(
                    "Entrega incerta mudou antes da finalização"
                )
            self._insert_occurrence(connection, occurrence, now)
            row = connection.execute(
                "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?",
                (delivery.event_key, delivery.channel),
            ).fetchone()
            if row is None:  # pragma: no cover
                raise RuntimeError("Entrega desapareceu durante a finalização")
            return self._to_delivery(row)

    def record_delivery_attempt(
        self,
        event_key: str,
        channel: str,
        *,
        success: bool,
        error: str | None = None,
        next_attempt_at_utc: datetime | None = None,
        failure_kind: str | None = None,
    ) -> Delivery:
        normalized_channel = channel.strip().casefold()
        next_attempt = (
            _utc_iso(next_attempt_at_utc) if next_attempt_at_utc is not None else None
        )
        now = datetime.now(timezone.utc).isoformat()
        with self._connection(immediate=True) as connection:
            identity = connection.execute(
                """
                SELECT e.event_key
                FROM events AS e
                LEFT JOIN event_identity_aliases AS a ON a.event_key = e.event_key
                WHERE e.event_key = ? OR a.alias_key = ?
                LIMIT 1
                """,
                (event_key, event_key),
            ).fetchone()
            stored_event_key = (
                str(identity["event_key"]) if identity is not None else event_key
            )
            row = connection.execute(
                "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?",
                (stored_event_key, normalized_channel),
            ).fetchone()
            if row is None:
                raise KeyError(f"Entrega inexistente: {event_key}/{normalized_channel}")
            if row["status"] in {"sent", "failed"}:
                return self._to_delivery(row)

            next_status = (
                "sent"
                if success
                else (
                    "failed"
                    if int(row["attempts"]) + 1 >= self.max_delivery_attempts
                    else "pending"
                )
            )
            last_error = None if success else (error or "Falha sem detalhe")
            connection.execute(
                """
                UPDATE deliveries
                SET status = ?, attempts = attempts + 1, last_error = ?,
                    next_attempt_at_utc = ?, failure_kind = ?, updated_at_utc = ?
                WHERE event_key = ? AND channel = ? AND status = 'pending'
                """,
                (
                    next_status,
                    last_error,
                    None if success else next_attempt,
                    None if success else failure_kind,
                    now,
                    stored_event_key,
                    normalized_channel,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM deliveries WHERE event_key = ? AND channel = ?",
                (stored_event_key, normalized_channel),
            ).fetchone()
            if updated is None:  # pragma: no cover - protegido pela transação
                raise RuntimeError("Entrega desapareceu durante a atualização")
            return self._to_delivery(updated)

    @staticmethod
    def _validate_delivery_query_limit(limit: int) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit deve ser um número inteiro")
        if not 1 <= limit <= MAX_DELIVERY_QUERY_LIMIT:
            raise ValueError(
                f"limit deve estar entre 1 e {MAX_DELIVERY_QUERY_LIMIT}"
            )

    def pending_deliveries(
        self,
        *,
        limit: int = 100,
        now: datetime | None = None,
    ) -> list[Delivery]:
        self._validate_delivery_query_limit(limit)
        due_at = _utc_iso(now or datetime.now(timezone.utc))
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT d.*, e.alert_message, e.snapshot_version
                FROM deliveries AS d
                JOIN events AS e ON e.event_key = d.event_key
                WHERE d.status = 'pending'
                  AND d.claim_token IS NULL
                  AND e.snapshot_version = ?
                  AND e.alert_message IS NOT NULL
                  AND trim(e.alert_message) <> ''
                  AND (
                      d.next_attempt_at_utc IS NULL
                      OR d.next_attempt_at_utc <= ?
                  )
                ORDER BY COALESCE(d.next_attempt_at_utc, d.updated_at_utc),
                         d.event_key, d.channel
                LIMIT ?
                """,
                (CURRENT_SNAPSHOT_VERSION, due_at, limit),
            ).fetchall()
        return [self._to_delivery(row) for row in rows]

    def blocked_deliveries(self, *, limit: int = 100) -> list[Delivery]:
        """Lista entregas pendentes sem snapshot válido para diagnóstico."""
        self._validate_delivery_query_limit(limit)
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT d.*, e.alert_message, e.snapshot_version
                FROM deliveries AS d
                JOIN events AS e ON e.event_key = d.event_key
                WHERE d.status = 'pending'
                  AND (
                      e.snapshot_version <> ?
                      OR e.alert_message IS NULL
                      OR trim(e.alert_message) = ''
                  )
                ORDER BY d.updated_at_utc, d.event_key, d.channel
                LIMIT ?
                """,
                (CURRENT_SNAPSHOT_VERSION, limit),
            ).fetchall()
        return [self._to_delivery(row) for row in rows]

    def event_count(self) -> int:
        with self._connection() as connection:
            row = connection.execute("SELECT COUNT(*) AS total FROM events").fetchone()
        return int(row["total"] if row else 0)

    def attention_report_rows(self) -> list[dict[str, str]]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT event_key, event_id, event_record_id, source_computer,
                       time_created_utc, target_user_name, member_sid, attentions_json
                FROM events
                WHERE attentions_json <> '[]'
                ORDER BY time_created_utc
                """
            ).fetchall()

        report: list[dict[str, str]] = []
        for row in rows:
            attentions = json.loads(str(row["attentions_json"]))
            report.append(
                {
                    "alert_id": str(row["event_key"])[:12],
                    "event_id": str(row["event_id"]),
                    "event_record_id": str(row["event_record_id"]),
                    "source_computer": str(row["source_computer"]),
                    "time_created_utc": str(row["time_created_utc"]),
                    "target_user_name": str(row["target_user_name"]),
                    "member_sid": str(row["member_sid"]),
                    "attentions": " | ".join(str(item) for item in attentions),
                }
            )
        return report

    @staticmethod
    def _to_delivery(row: sqlite3.Row) -> Delivery:
        keys = set(row.keys())
        return Delivery(
            event_key=str(row["event_key"]),
            channel=str(row["channel"]),
            status=str(row["status"]),
            attempts=int(row["attempts"]),
            last_error=row["last_error"],
            next_attempt_at_utc=_optional_datetime(row["next_attempt_at_utc"]),
            failure_kind=row["failure_kind"],
            alert_message=row["alert_message"] if "alert_message" in keys else None,
            snapshot_version=(
                int(row["snapshot_version"]) if "snapshot_version" in keys else 0
            ),
            claim_token=row["claim_token"] if "claim_token" in keys else None,
        )
