"""Blueprint pronto para conectar o backend v0.1 ao Sentinel.

O Sentinel injeta somente duas regras locais: como localizar um switch pelo
host e quais usuarios podem atualizar. Todo o fluxo de preflight, upload,
agendamento, DPAPI, execucao e consulta de progresso permanece neste projeto.
"""

from __future__ import annotations

import logging
from pathlib import Path
import secrets
from typing import Callable
from uuid import uuid4

from flask import Blueprint, Flask, abort, jsonify, render_template, request, session
from flask_login import current_user
from werkzeug.utils import secure_filename
from services.switch_update_jobs_repository import SwitchJobsError

try:  # pacote copiado para services/switch_update_v01 no Sentinel
    from .main import (
        MAX_FIRMWARE_BYTES,
        UpdateError,
        __version__,
        extract_version,
        fetch_web_identity,
    )
    from .scheduler import (
        TZDATA_AVAILABLE,
        ScheduleConflictError,
        ScheduleError,
        SwitchUpdateScheduler,
    )
except ImportError:  # testes/execucao direta neste repositorio
    from main import (
        MAX_FIRMWARE_BYTES,
        UpdateError,
        __version__,
        extract_version,
        fetch_web_identity,
    )
    from scheduler import (
        TZDATA_AVAILABLE,
        ScheduleConflictError,
        ScheduleError,
        SwitchUpdateScheduler,
    )


SwitchResolver = Callable[[str], dict | None]
AuthorizationCheck = Callable[[str], bool]
WorkerTrigger = Callable[[], bool]
WorkerHealth = Callable[[], dict]
LOGGER = logging.getLogger("sentinel.switch-update.backend")


def create_switch_update_blueprint(
    scheduler: SwitchUpdateScheduler,
    *,
    resolve_switch: SwitchResolver,
    is_authorized: AuthorizationCheck,
    default_protocol: str = "https",
    trigger_worker: WorkerTrigger | None = None,
    worker_health: WorkerHealth | None = None,
    execution_mode: str = "internal_thread",
) -> Blueprint:
    normalized_default_protocol = str(default_protocol or "").strip().casefold()
    if normalized_default_protocol not in {"http", "https"}:
        raise ValueError("O protocolo padrao da WebUI deve ser http ou https.")
    blueprint = Blueprint("switch_firmware_v01", __name__)
    # Compartilha o token global do Sentinel. O security.js envia este valor
    # automaticamente e o before_request principal também o valida.
    csrf_session_key = "_csrf_token"

    @blueprint.before_request
    def configure_request_limits() -> None:
        if request.endpoint == "switch_firmware_v01.firmware_preflight":
            request.max_content_length = MAX_FIRMWARE_BYTES + 1024 * 1024

    def user_id() -> str:
        if not current_user.is_authenticated:
            abort(401)
        value = str(current_user.get_id() or "").strip()
        if not value:
            abort(401)
        return value

    def require_authorized_user() -> str:
        value = user_id()
        if not is_authorized(value):
            abort(403)
        return value

    def validate_csrf() -> None:
        expected = str(session.get(csrf_session_key) or "")
        provided = str(request.headers.get("X-CSRF-Token") or "")
        if not expected or not provided or not secrets.compare_digest(expected, provided):
            abort(403, description="Token CSRF ausente ou invalido.")

    def switch_url(host: str, *, require_online: bool = True) -> tuple[dict, str]:
        record = resolve_switch(host)
        if not isinstance(record, dict):
            abort(404, description="Switch nao encontrado no inventario do Sentinel.")
        ip = str(record.get("ip") or "").strip()
        if not ip:
            abort(400, description="Switch sem IP cadastrado.")
        status = str(record.get("status") or "").strip().casefold()
        local_only = record.get("local_only") is True
        if (
            require_online
            and not local_only
            and status
            and status not in {"online", "warning", "atencao", "atenção"}
        ):
            abort(409, description="O switch precisa estar online para iniciar o preflight.")
        protocol = str(
            record.get("protocol")
            or record.get("protocolo")
            or normalized_default_protocol
        ).strip().casefold()
        if protocol not in {"http", "https"}:
            protocol = normalized_default_protocol
        return record, f"{protocol}://{ip}"

    def shared_job(job: dict, viewer: str) -> dict:
        """Remove dados operacionais desnecessários da visão compartilhada."""
        payload = dict(job)
        payload.pop("username", None)
        payload["requested_by"] = payload.get("owner")
        payload["can_cancel"] = payload.get("status") == "scheduled"
        payload["can_reschedule"] = payload.get("status") == "failed"
        payload["can_review"] = (
            payload.get("status") == "needs_review"
            and payload.get("requested_by") == viewer
        )
        return payload

    def history_job(job: dict, viewer: str) -> dict:
        payload = shared_job(job, viewer)
        payload.pop("log_relative_path", None)
        payload.pop("url", None)
        payload.pop("firmware_sha256", None)
        return payload

    def json_error(message: str, status: int):
        return jsonify({"success": False, "message": message}), status

    @blueprint.errorhandler(SwitchJobsError)
    def jobs_persistence_error(exc):
        uncertain = getattr(exc, 'commit_uncertain', False) is True
        message = ('Confirmacao SQL indisponivel. O agendamento pode ter sido gravado; '
                   'confira o historico antes de repetir.' if uncertain else str(exc))
        return jsonify({'success': False, 'code': exc.code, 'message': message,
                        'commit_incerto': uncertain}), 409 if exc.code == 'conflito' else 503

    @blueprint.errorhandler(ScheduleConflictError)
    def conflict_error(exc):
        return json_error(str(exc), 409)

    @blueprint.errorhandler(ScheduleError)
    @blueprint.errorhandler(UpdateError)
    def operational_error(exc):
        return json_error(str(exc), 400)

    @blueprint.errorhandler(400)
    @blueprint.errorhandler(401)
    @blueprint.errorhandler(403)
    @blueprint.errorhandler(404)
    @blueprint.errorhandler(409)
    @blueprint.errorhandler(413)
    def http_error(exc):
        return json_error(str(getattr(exc, "description", exc)), int(exc.code))

    @blueprint.get("/api/switches/firmware/csrf")
    def csrf_token():
        require_authorized_user()
        token = str(session.get(csrf_session_key) or "")
        if not token:
            token = secrets.token_urlsafe(32)
            session[csrf_session_key] = token
        return jsonify({"success": True, "csrf_token": token})

    @blueprint.get("/api/switches/firmware/health")
    def firmware_health():
        require_authorized_user()
        payload = {
            "success": True,
            "version": __version__,
            "scheduler_running": scheduler.is_running,
            "execution_mode": execution_mode,
            "timezone": "America/Sao_Paulo",
            "tzdata_available": TZDATA_AVAILABLE,
        }
        if worker_health is not None:
            try:
                payload["worker"] = dict(worker_health())
            except Exception:
                LOGGER.exception("Nao foi possivel consultar a tarefa externa do worker.")
                payload["worker"] = {"available": False}
        return jsonify(payload)

    @blueprint.get("/switches/firmware/history")
    def firmware_history_page():
        require_authorized_user()
        return render_template("historico_atualizacoes_switches.html")

    @blueprint.get("/api/switches/<path:host>/firmware/identity")
    def firmware_identity(host: str):
        require_authorized_user()
        switch, url = switch_url(host)
        identity = fetch_web_identity(
            url,
            scheduler.settings.http_timeout,
            scheduler.settings.insecure_tls,
        )
        current_version = extract_version(identity.sys_descr)
        if not current_version:
            return json_error("Nao foi possivel identificar a versao atual do switch.", 422)
        inventory = scheduler.record_firmware_identity(
            host=url.split("://", 1)[1],
            current_version=current_version,
            model=identity.model or str(switch.get("modelo") or ""),
            switch_name=str(switch.get("host") or host),
            regional=str(switch.get("regional") or ""),
            ip_address=str(switch.get("ip") or ""),
            source="webui",
        )
        return jsonify({"success": True, "identity": inventory})

    @blueprint.post("/api/switches/<path:host>/firmware/preflight")
    def firmware_preflight(host: str):
        owner = require_authorized_user()
        validate_csrf()
        switch, url = switch_url(host)
        active = scheduler.get_active_schedule_for_host(url.split("://", 1)[1])
        if active:
            return json_error(
                "Ja existe uma atualizacao pendente ou em andamento para este switch.",
                409,
            )
        if request.content_length and request.content_length > MAX_FIRMWARE_BYTES + 1024 * 1024:
            abort(413, description="Upload excede o limite permitido.")
        uploaded = request.files.get("firmware")
        if uploaded is None or not uploaded.filename:
            return json_error("Selecione um firmware .swi.", 400)
        original_name = secure_filename(uploaded.filename)
        if not original_name.lower().endswith(".swi"):
            return json_error("Apenas firmware .swi e permitido.", 400)
        original_name = f"{Path(original_name).stem[:160]}.swi"

        temporary = scheduler.draft_dir / f"upload-{uuid4().hex}-{original_name}"
        total = 0
        try:
            with temporary.open("xb") as output:
                while True:
                    chunk = uploaded.stream.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_FIRMWARE_BYTES:
                        raise ScheduleError(
                            f"O firmware excede {MAX_FIRMWARE_BYTES // (1024 * 1024)} MiB."
                        )
                    output.write(chunk)
            if total == 0:
                raise ScheduleError("O arquivo de firmware esta vazio.")
            draft = scheduler.create_draft(
                owner=owner,
                url=url,
                firmware=temporary,
                original_name=original_name,
            )
            try:
                scheduler.record_firmware_identity(
                    host=str(draft.get("host") or url.split("://", 1)[1]),
                    current_version=str(draft.get("current_version") or ""),
                    model=str(draft.get("current_model") or switch.get("modelo") or ""),
                    switch_name=str(switch.get("host") or host),
                    regional=str(switch.get("regional") or ""),
                    ip_address=str(switch.get("ip") or draft.get("host") or ""),
                    source="preflight",
                )
            except Exception:
                LOGGER.exception(
                    "Preflight concluido, mas nao foi possivel atualizar o inventario de %s.",
                    draft.get("host") or host,
                )
        finally:
            temporary.unlink(missing_ok=True)

        return jsonify(
            {
                "success": True,
                "draft": draft,
                "switch": {
                    "host": host,
                    "ip": switch.get("ip"),
                    "modelo": switch.get("modelo"),
                    "local": switch.get("local"),
                    "status": switch.get("status"),
                    "ultima_verificacao": switch.get("ultima_verificacao_formatada")
                    or switch.get("ultima_verificacao"),
                },
            }
        )

    @blueprint.post("/api/switches/<path:host>/firmware/jobs")
    def create_firmware_job(host: str):
        owner = require_authorized_user()
        validate_csrf()
        switch, _ = switch_url(host)  # confirma novamente que o host continua no inventario
        payload = request.get_json(silent=True) or {}
        password = str(payload.get("password") or "")
        immediate = not payload.get("scheduled_at")
        try:
            draft = scheduler.get_draft(str(payload.get("draft_token") or ""), owner=owner)
            if draft["host"] != switch_url(host)[1].split("://", 1)[1]:
                return json_error("O preflight pertence a outro switch.", 409)
            scheduled_at = payload.get("scheduled_at")
            if not scheduled_at:
                scheduled_at = scheduler.now()
            if bool(switch.get("is_core")):
                schedule_context = scheduler.core_schedule_context(
                    regional=str(switch.get("regional") or ""),
                    scheduled_at=scheduled_at,
                    exclude_host=str(switch.get("ip") or draft.get("host") or ""),
                )
                conflict_code = "CORE_SCHEDULE_CONFLICT"
                conflict_message = (
                    "O switch CORE deve ser agendado depois dos demais "
                    "switches da regional."
                )
            else:
                schedule_context = scheduler.normal_schedule_context(
                    regional=str(switch.get("regional") or ""),
                    scheduled_at=scheduled_at,
                    exclude_host=str(switch.get("ip") or draft.get("host") or ""),
                )
                conflict_code = "REGIONAL_CORE_ORDER_CONFLICT"
                conflict_message = (
                    "O switch deve ser agendado antes do CORE da regional."
                )
            if not schedule_context["valid"]:
                return jsonify({
                    "success": False,
                    "code": conflict_code,
                    "message": conflict_message,
                    "core_schedule": schedule_context,
                }), 409
            try:
                max_attempts = int(payload.get("max_attempts", 1))
            except (TypeError, ValueError):
                return json_error("A quantidade de tentativas e invalida.", 400)
            result = scheduler.schedule_from_draft(
                draft_id=draft["draft_token"],
                owner=owner,
                scheduled_at=scheduled_at,
                username=str(payload.get("username") or ""),
                password=password,
                confirmed_decision=str(payload.get("confirmed_decision") or ""),
                max_attempts=max_attempts,
                switch_name=str(switch.get("host") or host),
                regional=str(switch.get("regional") or ""),
                ip_address=str(switch.get("ip") or draft.get("host") or ""),
                is_core=bool(switch.get("is_core")),
            )
        finally:
            password = ""
        worker_triggered = None
        if immediate and trigger_worker is not None:
            try:
                worker_triggered = bool(trigger_worker())
            except Exception:
                worker_triggered = False
                LOGGER.exception("Nao foi possivel acionar a tarefa externa do worker.")
        return jsonify(
            {
                "success": True,
                "job": shared_job(result, owner),
                "worker_triggered": worker_triggered,
            }
        ), 202

    @blueprint.post("/api/switches/<path:host>/firmware/regional-schedule-check")
    def check_regional_schedule(host: str):
        require_authorized_user()
        validate_csrf()
        switch, _ = switch_url(host)
        payload = request.get_json(silent=True) or {}
        scheduled_at = payload.get("scheduled_at") or scheduler.now()
        is_core = bool(switch.get("is_core"))
        context_builder = (
            scheduler.core_schedule_context
            if is_core
            else scheduler.normal_schedule_context
        )
        context = context_builder(
            regional=str(switch.get("regional") or ""),
            scheduled_at=scheduled_at,
            exclude_host=str(switch.get("ip") or ""),
        )
        if not context["valid"]:
            code = "CORE_SCHEDULE_CONFLICT" if is_core else "REGIONAL_CORE_ORDER_CONFLICT"
            message = (
                "O switch CORE deve ser agendado depois dos demais switches da regional."
                if is_core
                else "O switch deve ser agendado antes do CORE da regional."
            )
            return jsonify({
                "success": False,
                "code": code,
                "message": message,
                "core_schedule": context,
            }), 409
        return jsonify({"success": True, "valid": True, "is_core": is_core})

    @blueprint.get("/api/switches/firmware/jobs")
    def list_firmware_jobs():
        owner = require_authorized_user()
        return jsonify({"success": True, "jobs": scheduler.list_schedules(owner=owner)})

    @blueprint.get("/api/switches/firmware/active-jobs")
    def list_active_firmware_jobs():
        viewer = require_authorized_user()
        jobs = [history_job(job, viewer) for job in scheduler.list_active_schedules()]
        return jsonify({"success": True, "jobs": jobs})

    @blueprint.get("/api/switches/firmware/history")
    def list_firmware_history():
        viewer = require_authorized_user()
        try:
            limit = int(request.args.get("limit", 50))
            offset = int(request.args.get("offset", 0))
        except (TypeError, ValueError):
            return json_error("Paginacao invalida.", 400)
        result = scheduler.list_history(
            search=str(request.args.get("q") or ""),
            limit=limit,
            offset=offset,
        )
        result["items"] = [history_job(job, viewer) for job in result["items"]]
        return jsonify({"success": True, **result})

    @blueprint.get("/api/switches/firmware/history/<job_id>")
    def firmware_history_detail(job_id: str):
        viewer = require_authorized_user()
        job = scheduler.get_history_detail(job_id)
        return jsonify({"success": True, "job": history_job(job, viewer)})

    @blueprint.get("/api/switches/firmware/history/<job_id>/log")
    def firmware_history_log(job_id: str):
        require_authorized_user()
        return jsonify(
            {
                "success": True,
                "job_id": job_id,
                "log": scheduler.read_history_log(job_id),
            }
        )

    @blueprint.get("/api/switches/firmware/jobs/<job_id>")
    def firmware_job_status(job_id: str):
        viewer = require_authorized_user()
        return jsonify(
            {"success": True, "job": shared_job(scheduler.get_schedule(job_id), viewer)}
        )

    @blueprint.get("/api/switches/<path:host>/firmware/active-job")
    def active_firmware_job(host: str):
        viewer = require_authorized_user()
        _, url = switch_url(host, require_online=False)
        job = scheduler.get_active_schedule_for_host(url.split("://", 1)[1])
        return jsonify(
            {"success": True, "job": shared_job(job, viewer) if job else None}
        )

    @blueprint.delete("/api/switches/firmware/jobs/<job_id>")
    def cancel_firmware_job(job_id: str):
        operator = require_authorized_user()
        validate_csrf()
        job = scheduler.get_schedule(job_id)
        result = scheduler.cancel_schedule(job_id, owner=str(job["owner"]))
        LOGGER.info(
            "Agendamento de switch %s criado por %s foi cancelado por %s.",
            job_id,
            job["owner"],
            operator,
        )
        return jsonify({"success": True, "job": shared_job(result, operator)})

    @blueprint.post("/api/switches/firmware/jobs/<job_id>/acknowledge-review")
    def acknowledge_firmware_review(job_id: str):
        owner = require_authorized_user()
        validate_csrf()
        result = scheduler.acknowledge_review(job_id, owner=owner)
        return jsonify({"success": True, "job": shared_job(result, owner)})

    @blueprint.post("/api/switches/firmware/jobs/<job_id>/recheck")
    def recheck_firmware_job(job_id: str):
        owner = require_authorized_user()
        validate_csrf()
        result = scheduler.recheck_review(job_id, owner=owner)
        return jsonify({"success": True, "job": shared_job(result, owner)})

    @blueprint.delete("/api/switches/firmware/drafts/<draft_id>")
    def cancel_firmware_draft(draft_id: str):
        owner = require_authorized_user()
        validate_csrf()
        scheduler.delete_draft(draft_id, owner=owner)
        return jsonify({"success": True})

    return blueprint


def install_switch_update_backend(
    app: Flask,
    scheduler: SwitchUpdateScheduler,
    *,
    resolve_switch: SwitchResolver,
    is_authorized: AuthorizationCheck,
    default_protocol: str = "https",
    start_scheduler: bool = True,
    trigger_worker: WorkerTrigger | None = None,
    worker_health: WorkerHealth | None = None,
) -> Blueprint:
    """Registra as rotas e inicia o unico worker sequencial do processo."""
    existing = app.extensions.get("switch_update_backend_v01")
    if existing:
        return existing["blueprint"]
    blueprint = create_switch_update_blueprint(
        scheduler,
        resolve_switch=resolve_switch,
        is_authorized=is_authorized,
        default_protocol=default_protocol,
        trigger_worker=trigger_worker,
        worker_health=worker_health,
        execution_mode="internal_thread" if start_scheduler else "windows_task",
    )
    app.register_blueprint(blueprint)
    app.extensions["switch_update_backend_v01"] = {
        "blueprint": blueprint,
        "scheduler": scheduler,
    }
    if start_scheduler:
        scheduler.start()
    return blueprint
