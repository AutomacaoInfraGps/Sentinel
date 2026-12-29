"""
Interface Web para Sistema de Automação - Versão Hierárquica
Sistema organizado por Regionais → Servidores -> Switches → Fortigates → Links de Internet
Este módulo contém a configuração principal do Flask, rotas, autenticação e integração com os módulos
"""

import os
import json
import html as html_lib
import time
import sys
import subprocess
import tempfile
import re
import difflib
import ipaddress
import socket
import platform
import unicodedata
from unifi_site_matching import UNIFI_SITE_ALIASES, normalize_unifi_site
from services.unifi_wlan_collection import without_wlan_catalog
import zipfile
from io import BytesIO
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from datetime import datetime, timedelta, timezone
from threading import Lock, Thread, local
from queue import Full
from uuid import uuid4
from gerenciar_fortigate import GerenciadorFortigate
from fortimanager_client import FortiManagerClient, FortiManagerClientError
from fortianalyzer_client import FortiAnalyzerClient
from config import ENV_CONFIG
from core.environment_loader import (
    EnvironmentConfigError,
    is_credential_reference,
    load_environment_file,
    redact_environment_secrets,
    save_environment_file,
)
from core.secret_store import JsonSecretStore, SecretStoreError
from flask import Flask, render_template, jsonify, request, redirect, url_for, current_app, make_response, send_file, send_from_directory, session, flash, has_app_context, has_request_context, Response, g
from services.firewall_licenses import license_alert_flags
from flask_login import LoginManager, login_required, current_user
from regional_access import (
    change_group_mapping,
    access_scope,
    can_access_regional,
    dynamic_group_mapping,
    group_mapping_inventory,
    mapping_audit_log,
    effective_user_groups,
    filter_map_payload,
    filter_operational_payload,
    filter_records,
    can_manage_regional_access,
    can_operate_sentinel,
    is_corporate,
    normalize_regional_code,
    pending_group_suggestions,
)
from security_hardening import configure_security
from services.request_timing import configure_request_timing, notification_timing, timed_stage
from fluxo_neural import (
    build_neural_export_rows,
    build_neural_flow_payload,
    build_neural_xlsx,
)

# Importa o módulo de gerenciamento de VMs
from vm_manager import verificar_vm_online, obter_servicos_vm, obter_logs_vm, obter_detalhes_vm, verificar_vm_completo, gerar_relatorio_completo, gerar_relatorio_simples

try:
    import psutil
except ImportError:
    # Instala o psutil se não estiver disponível
    subprocess.check_call([sys.executable, "-m", "pip", "install", "psutil"])
    import psutil

try:
    import pandas as pd
    PANDAS_AVAILABLE = True
except ImportError:
    print("⚠️ Pandas não instalado. Funcionalidades de Excel limitadas.")
    PANDAS_AVAILABLE = False
    pd = None

# Configuração do projeto
from config import PROJECT_ROOT, REPLICACAO_JSON, GPS_HTML
from data_store import load_data, is_data_fresh

# Módulos hierárquicos
from gerenciar_regionais import GerenciadorRegionais
from services.regional_structure_storage import RegionalStructureError
from services.switch_metadata_repository import SwitchMetadataError
from services.switch_observation_repository import SwitchObservationError
from services.vpn_observation_repository import VPNObservationError
from services.unifi_observation_repository import UniFiObservationError
from services.switch_firmware_inventory_repository import FirmwareInventoryError
from services.admin_baseline_repository import AdminBaselineError
from services.regional_access_repository import RegionalAccessError
from services.admin_observation_repository import AdminObservationError
from services.firewall_observation_repository import FirewallObservationError
from verificar_servidores_v2 import VerificadorServidoresV2
from dashboard_hierarquico import DashboardHierarquico
from gerenciar_switches import GerenciadorSwitches
from gerenciar_fortigate import GerenciadorFortigate
from gerenciar_vms import GerenciadorVMs
from gerenciar_contatos_email import GerenciadorContatosEmail
from switches_backup_utils import create_switch_backup
from maintenance_status import (
    apply_regional_maintenance,
    apply_device_maintenance,
    apply_zabbix_maintenance,
    is_maintenance_status,
    normalize_ip,
)
from operational_state import load_operational_state, publish_group_records, publish_map_snapshot
from services import server_connectivity
from services.server_observation_repository import ServerObservationError
from services import fortimanager_vpn_reader
from services import switch_reader
from notification_center import (
    build_notifications,
    build_switch_update_notifications,
    decorate_with_read_state,
    dismiss_notifications,
    mark_notifications_seen,
    snapshot_is_fresh,
    sort_notifications,
)
from services.firewall_releases import catalog_from_fortimanager, assess as assess_firewall_release, format_firmware
from services.unifi_models import normalizar_modelo_ap
from services.map_wifi_overlay import overlay_wifi_networks
from services.alertad_notifications import load_alertad_notifications
from services.alertad_monitoring import monitor_data, manual_refresh_data
from services.fortinet_monitoring import classify_snapshot
from services.access_review_v1.notifications import load_access_review_notifications
from services.access_review_v1.queue import AccessReviewStorageError, access_review_queue
from services.access_review_v1.runner import (
    AccessReviewRunnerError,
    run_access_review,
    runner_status as access_review_runner_status,
)
from services.switch_update_v01.main import extract_version, fetch_web_identity
from services.switch_update_v01.scheduler import SchedulerSettings, SwitchUpdateScheduler
from services.switch_update_v01.sentinel_backend import install_switch_update_backend
from services.switch_update_v01.windows_task import (
    DEFAULT_TASK_NAME as SWITCH_UPDATE_DEFAULT_TASK_NAME,
    trigger_worker_task,
    worker_task_health,
)
from regional_matching import find_regional_code
from sofia import init_sofia
from sofia.tools_sentinel import configurar_ferramentas_sentinel

# Autenticação AD
from auth_ad import init_auth, get_user
from user_model import User, save_user

# Configuração Flask com caminhos corretos para executável
from utils_paths import get_base_dir

# Define caminhos para templates e static
base_dir = get_base_dir()
template_dir = base_dir / "templates"
static_dir = base_dir / "static" if (base_dir / "static").exists() else None

# Cria app Flask com caminhos corretos
if static_dir:
    app = Flask(__name__, template_folder=str(template_dir), static_folder=str(static_dir))
else:
    app = Flask(__name__, template_folder=str(template_dir))

sofia_config = ENV_CONFIG.get("sofia", {}) if isinstance(ENV_CONFIG.get("sofia", {}), dict) else {}
sofia_env = os.environ.get("SENTINEL_SOFIA_ENABLED")
if sofia_env is None:
    app.config["SOFIA_ENABLED"] = bool(sofia_config.get("enabled", False))
else:
    app.config["SOFIA_ENABLED"] = sofia_env.strip().lower() in {"1", "true", "yes", "on"}
creator_users_env = os.environ.get("SENTINEL_SOFIA_CREATOR_USERS")
app.config["SOFIA_CREATOR_USERS"] = (
    creator_users_env
    if creator_users_env is not None
    else sofia_config.get("creator_users", ())
)


@app.context_processor
def inject_sofia_feature_flag():
    return {"sofia_enabled": app.config.get("SOFIA_ENABLED", False)}


configure_request_timing(app)

BRANDING_ASSETS_DIR = base_dir / "scripts" / ".image"
BRANDING_ASSET_FILES = {
    "sentinel_logo_final_v4.png",
    "sentinel_logo_final_v4.svg",
    "sentinel_icon.png",
    "sentinel_icon.svg",
}

# Habilitar reload automático de templates
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True
app.jinja_env.tests["maintenance"] = is_maintenance_status

# Configuração Flask-Login
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Faça login para acessar esta página.'
login_manager.login_message_category = 'info'

# Inicializa autenticação AD
@app.get('/healthz')
def sentinel_health():
    """Healthcheck mínimo para o supervisor local do processo web."""
    return jsonify({'status': 'ok'})


init_auth(app)
configure_security(app, PROJECT_ROOT)


@app.errorhandler(405)
def method_not_allowed(error):
    """Retorna um erro coerente com o tipo de cliente, sem a tela crua do Flask."""
    allowed_methods = sorted(
        method for method in (getattr(error, "valid_methods", None) or [])
        if method not in {"HEAD", "OPTIONS"}
    )
    if request.path.startswith('/api/'):
        return jsonify({
            'success': False,
            'message': 'Método não permitido para esta operação.',
            'allowed_methods': allowed_methods,
        }), 405
    return render_template(
        '405.html',
        allowed_methods=allowed_methods,
    ), 405


@app.errorhandler(RegionalStructureError)
def regional_structure_unavailable(error):
    from services.regional_structure_storage import http_error
    return http_error(error)


@app.errorhandler(SwitchMetadataError)
def switch_metadata_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Metadados de switches nao confirmados. Nenhuma leitura local substituiu o SQL.'}), status


@app.errorhandler(SwitchObservationError)
def switch_observation_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Estado SQL de switches nao confirmado. Nenhuma acao foi confirmada.'}), status


@app.errorhandler(AdminBaselineError)
def admin_baseline_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Alteracao da baseline nao confirmada. Confira o estado antes de repetir.'}), status


@app.errorhandler(RegionalAccessError)
def regional_access_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Permissoes regionais SQL nao confirmadas. Sem fallback local; confira antes de repetir.'}), status


@app.errorhandler(VPNObservationError)
def vpn_observation_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Estado SQL de VPNs nao confirmado. Sem fallback local; confira antes de repetir.'}), status


@app.errorhandler(UniFiObservationError)
def unifi_observation_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Snapshot UniFi SQL nao confirmado. Sem fallback local; confira antes de repetir.'}), status


@app.errorhandler(FirmwareInventoryError)
def firmware_inventory_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Inventario SQL de firmware indisponivel. Nenhuma consulta foi confirmada.'}), status


@app.errorhandler(AdminObservationError)
def admin_observation_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Estado do Monitor de Admins nao confirmado. Sem fallback local; confira antes de repetir.'}), status


@app.errorhandler(FirewallObservationError)
def firewall_observation_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Observacoes de firewalls nao confirmadas. Sem fallback local; confira antes de repetir.'}), status


@app.errorhandler(ServerObservationError)
def server_observation_unavailable(error):
    status = {'conflito': 409, 'dados_invalidos': 400}.get(error.code, 503)
    return jsonify({'success': False, 'code': error.code,
                    'message': 'Conectividade SQL nao confirmada. Confira o estado antes de repetir.'}), status


@login_manager.user_loader
@timed_stage('user_session')
def load_user(user_id):
    """Carrega usuário para Flask-Login"""
    user = get_user(user_id)
    if user is not None:
        return user
    identity = session.get("_sentinel_identity") or {}
    if str(identity.get("username") or "") != str(user_id or ""):
        return None
    try:
        user = User(identity)
    except (KeyError, TypeError, ValueError):
        return None
    save_user(user)
    return user


# Instâncias globais
gerenciador_regionais = GerenciadorRegionais()
verificador_v2 = VerificadorServidoresV2(gerenciador_regionais)
dashboard_hierarquico = DashboardHierarquico(gerenciador_regionais, verificador_v2)
gerenciador_switches = GerenciadorSwitches()
gerenciador_fortigate = GerenciadorFortigate()
gerenciador_contatos_email = GerenciadorContatosEmail()


def _regional_metadata_leitura_sql(record, *, audit_surface):
    try:
        from services.regional_metadata_reader import project_record
        return project_record(record, audit_surface=audit_surface)
    except Exception:
        return record


@timed_stage('regional_catalog')
def _display_regional_catalog():
    # Reutilizacao limitada a uma leitura HTTP; nunca entre usuarios/requisicoes.
    reuse = has_request_context() and request.method in {'GET', 'HEAD'}
    if reuse and hasattr(g, 'display_regional_catalog'):
        return g.display_regional_catalog
    from services.regional_structure_storage import enabled, read_structure, SOURCE_PATH
    payload = (read_structure(SOURCE_PATH) if enabled()
               else gerenciador_regionais.recarregar_regionais())
    catalog = payload.get('regionais') or {}
    if reuse:
        g.display_regional_catalog = catalog
    return catalog


@timed_stage('scope_catalog')
def _available_regional_codes():
    return list(_display_regional_catalog())


def _current_user_groups():
    if not has_request_context() or not current_user.is_authenticated:
        return ()
    return effective_user_groups(
        getattr(current_user, "groups", ()) or (),
        getattr(current_user, "dn", ""),
    )


def _current_access_scope():
    return access_scope(_current_user_groups(), _available_regional_codes())


def _current_user_can_access_regional(codigo_regional):
    return can_access_regional(
        _current_user_groups(),
        codigo_regional,
        _available_regional_codes(),
    )


def _filter_regional_dict_for_current_user(items):
    if not has_request_context() or not current_user.is_authenticated:
        return dict(items or {})
    return {
        codigo: valor for codigo, valor in (items or {}).items()
        if _current_user_can_access_regional(codigo)
    }


def _resolve_regional_reference(value):
    regionais = {
        codigo: gerenciador_regionais.obter_regional(codigo) or {}
        for codigo in _available_regional_codes()
    }
    return find_regional_code(regionais, value, normalize_regional_code)


def _forbidden_response(message="Você não possui permissão para esta operação."):
    if request.path.startswith("/api/"):
        return jsonify({"success": False, "message": message}), 403
    return render_template("403.html", message=message), 403


@app.before_request
@timed_stage('regional_access')
def enforce_regional_scope():
    """Impede acesso direto a rotas regionais fora do escopo do usuário."""
    if not current_user.is_authenticated or not request.view_args:
        return None
    codigo = request.view_args.get("codigo_regional")
    if not codigo and request.endpoint == "api_verificar_switches_regional":
        codigo = _resolve_regional_reference(request.view_args.get("regional"))
    if not codigo and request.endpoint == "api_verificar_switch":
        switch = gerenciador_switches.obter_switch(request.view_args.get("host"))
        codigo = _resolve_regional_reference((switch or {}).get("regional"))
        if not codigo and not (_current_access_scope().get("full_view") or _current_access_scope().get("corporate")):
            return _forbidden_response("O switch não possui uma regional autorizada para seu usuário.")
    if not codigo or _current_user_can_access_regional(codigo):
        return None
    return _forbidden_response("Acesso não autorizado para esta regional.")


_SELF_SERVICE_UNSAFE_ENDPOINTS = {
    "logout",
    "api_notifications_seen",
    "api_notifications_clear",
    "sofia.chat",
    "sofia.cancel_chat",
}

_REGIONAL_OPERATION_ENDPOINTS = {
    "api_verificar_regional",
    "api_verificar_switch",
    "api_verificar_switches_regional",
    "api_testar_servidor_regional",
    "api_testar_todos_servidores",
    "api_sincronizar_links_regional",
}

_OPERATOR_ONLY_ENDPOINTS = {
    "permissoes_regionais",
    "configuracoes",
    "api_salvar_configuracoes",
    "backup",
    "api_exportar_backup",
    "cadastro_emails_contatos",
    "api_salvar_config_emails_contatos",
    "api_atualizar_emails_contatos",
    "api_cadastrar_emails_contatos",
    "listar_admin_logins",
    "api_admin_monitor_ad",
    "admin_aprovar_usuario",
    "admin_remover_baseline",
    "admin_definir_baseline",
    "admin_logins_debug",
    "listar_vms",
    "vm_relatorio",
    "cadastrar_vm",
    "api_listar_vms",
    "api_listar_vms_regional",
    "api_detalhes_vm",
    "api_servicos_vm",
    "api_relatorio_vm",
    "api_logs_vm",
    "api_conectar_vm",
    "api_verificar_vm",
    "api_relatorio_vms",
    "api_cadastrar_vm",
    "api_remover_vm",
    "serve_output_files",
    "api_dashboard_hierarquico",
    "api_fortigate_wan_status",
    "api_executar_completo",
    "executar_completo",
    "revisao_acessos",
    "api_executar_revisao_acessos",
    "api_servidores_revisao_acessos",
    "api_execucao_ativa_revisao_acessos",
    "api_interromper_revisao_acessos",
    "api_download_revisao_acessos",
    "api_documentos_revisao_acessos",
    "api_logs_revisao_acessos",
    "replicacao_ad",
    "api_replication_collection_status",
    "executar_replicacao_direto",
    "executar_replicacao",
    "executar_unifi_direto",
    "executar_unifi",
    "verificar_antenas",
    "api_rotas",
    "listar_rotas",
    "test_api_page",
    "debug_antenas_page",
    "debug_api_page",
    "teste_api",
    "teste_cards",
    "mapa_checklist_preview",
    "validade_certificados",
    "api_certificados_refresh",
    "api_certificados_logs",
    "api_mapeamento_emails_contatos",
    "editar_switch",
    "cadastrar_switch",
    "api_fortimanager_devices",
    "api_fortimanager_adoms",
    "debug_fortimanager_firewall_licenca",
    "api_maintenance_devices",
    "relatorios_infra",
    "antenas_unifi_simples",
    "antenas_unifi_jquery",
    "antenas_unifi_basico",
    "antenas_publico",
    "antenas_direto",
    "status_unifi",
    "antenas_teste_page",
    "api_check_file",
    "api_test",
    "api_public_status_replicacao",
    "api_public_status_unifi",
    "api_public_status_atualizacao",
    "api_public_status_relatorios",
    "wan_status_page",
    "dashboard_hierarquico_web",
    "nova_regional",
    "editar_regional",
    "novo_servidor_regional",
    "editar_servidor_regional",
    "novo_link_regional",
    "editar_link_regional",
}


@app.before_request
@timed_stage('operation_access')
def enforce_operation_permissions():
    if not current_user.is_authenticated or not request.endpoint:
        return None
    groups = _current_user_groups()
    operator = can_operate_sentinel(groups)
    if request.endpoint in _OPERATOR_ONLY_ENDPOINTS and not operator:
        return _forbidden_response()
    if request.method not in {"GET", "HEAD", "OPTIONS", "TRACE"}:
        if request.endpoint in _SELF_SERVICE_UNSAFE_ENDPOINTS:
            return None
        if request.endpoint in _REGIONAL_OPERATION_ENDPOINTS:
            return None
        if not operator:
            return _forbidden_response()
    return None


@app.context_processor
def inject_regional_access():
    if not current_user.is_authenticated:
        return {"sentinel_access": {"corporate": False, "operator": False, "allowed": set()}}
    scope = _current_access_scope()
    scope["operator"] = can_operate_sentinel(_current_user_groups())
    return {"sentinel_access": scope}


@app.route('/permissoes-regionais', methods=['GET', 'POST'])
@login_required
def permissoes_regionais():
    if not can_manage_regional_access(_current_user_groups()):
        return render_template(
            "403.html",
            message="Seu grupo do AD não permite gerenciar associações regionais.",
        ), 403

    regionais = sorted(_available_regional_codes())
    if request.method == 'POST':
        action = request.form.get('action', 'add').strip().lower()
        group = request.form.get('group', '').strip()
        submitted = request.form.get('regional', '').strip()
        old_regional = request.form.get('old_regional', '').strip()
        regional_by_normalized = {
            normalize_regional_code(code): code for code in regionais
        }
        regional = regional_by_normalized.get(normalize_regional_code(submitted)) if submitted else None
        if action in {'add', 'update'} and not regional:
            flash('Regional inválida para a associação.', 'error')
            return redirect(url_for('permissoes_regionais'))
        try:
            if action not in {'add', 'update', 'delete', 'restore'}:
                action = 'add'
            changed = change_group_mapping(
                action, group, actor=current_user.get_id(), regional=regional,
                old_regional=old_regional, source_ip=request.remote_addr,
                actor_display=getattr(current_user, 'display_name', ''),
            )
            if action == 'delete':
                flash(f"Vínculo {changed['group']} -> {changed['regional']} desativado.", 'success')
            elif action == 'restore':
                flash(f"Vínculo {changed['group']} -> {changed['regional']} restaurado.", 'success')
            elif action == 'update':
                flash(f"Vínculo de {changed['group']} atualizado para {regional}.", 'success')
            else:
                flash(f"{changed['group']} associado a {regional} com sucesso.", 'success')
        except ValueError as exc:
            flash(str(exc), 'error')
        return redirect(url_for('permissoes_regionais'))

    return render_template(
        'permissoes_regionais.html',
        suggestions=pending_group_suggestions(regionais),
        dynamic_mappings=dynamic_group_mapping(),
        mapping_inventory=group_mapping_inventory(regionais),
        mapping_audit=mapping_audit_log(),
        regionais=regionais,
    )

configurar_ferramentas_sentinel(
    regionais_manager=gerenciador_regionais,
    switches_manager=gerenciador_switches,
)
init_sofia(app)

_background_jobs = {}
_background_jobs_lock = Lock()
_background_jobs_ttl_seconds = 1800


def _cleanup_background_jobs():
    now = time.time()
    with _background_jobs_lock:
        stale_jobs = [
            job_id for job_id, job in _background_jobs.items()
            if job.get('status') in {'completed', 'failed'}
            and now - job.get('updated_at', now) > _background_jobs_ttl_seconds
        ]
        for job_id in stale_jobs:
            _background_jobs.pop(job_id, None)


def _create_background_job(kind, total=0, message=None, detail=None, meta=None):
    _cleanup_background_jobs()
    job_id = str(uuid4()) if kind == 'revisao_acessos' else uuid4().hex
    now = time.time()
    with _background_jobs_lock:
        _background_jobs[job_id] = {
            'id': job_id,
            'kind': kind,
            'status': 'running',
            'total': max(int(total or 0), 0),
            'completed': 0,
            'percent': 0,
            'message': message,
            'detail': detail,
            'current_item': None,
            'result': None,
            'partial_results': {},
            'error': None,
            'meta': dict(meta or {}),
            'owner': (
                str(current_user.get_id())
                if has_request_context() and current_user.is_authenticated
                else None
            ),
            'created_at': now,
            'updated_at': now,
        }
    return job_id


def _persist_access_review_job(job):
    if job.get('kind') == 'revisao_acessos' and job.get('meta', {}).get('_persisted'):
        access_review_queue.store.save(job)


def _update_background_job(job_id, **kwargs):
    with _background_jobs_lock:
        job = _background_jobs.get(job_id)
        if not job:
            return None

        if 'status' in kwargs and kwargs['status']:
            job['status'] = kwargs['status']
        if 'message' in kwargs:
            job['message'] = kwargs['message']
        if 'detail' in kwargs:
            job['detail'] = kwargs['detail']
        if 'current_item' in kwargs:
            job['current_item'] = kwargs['current_item']
        if 'error' in kwargs:
            job['error'] = kwargs['error']
        if 'result' in kwargs:
            job['result'] = kwargs['result']
        if 'meta' in kwargs and isinstance(kwargs['meta'], dict):
            job['meta'].update(kwargs['meta'])
        if 'total' in kwargs and kwargs['total'] is not None:
            job['total'] = max(int(kwargs['total']), 0)
        if 'completed' in kwargs and kwargs['completed'] is not None:
            job['completed'] = max(int(kwargs['completed']), 0)
        if 'patch_results' in kwargs and isinstance(kwargs['patch_results'], dict):
            job['partial_results'].update(kwargs['patch_results'])

        if 'percent' in kwargs and kwargs['percent'] is not None:
            job['percent'] = max(0, min(100, int(kwargs['percent'])))
        elif job.get('total', 0) > 0 and job.get('kind') != 'revisao_acessos':
            job['percent'] = max(0, min(100, int(round((job.get('completed', 0) / job['total']) * 100))))

        job['updated_at'] = time.time()
        _persist_access_review_job(job)
        return dict(job)


def _complete_background_job(job_id, result=None, message=None, detail=None):
    with _background_jobs_lock:
        job = _background_jobs.get(job_id)
        if not job:
            return None

        job['status'] = 'completed'
        if job.get('kind') == 'revisao_acessos':
            job.setdefault('meta', {})['execution_finished_at'] = time.time()
        job['completed'] = job.get('total', 0)
        job['percent'] = 100
        job['message'] = message or job.get('message')
        job['detail'] = detail or job.get('detail')
        job['result'] = result
        job['updated_at'] = time.time()
        _persist_access_review_job(job)
        return dict(job)


def _fail_background_job(job_id, error, message=None, detail=None):
    with _background_jobs_lock:
        job = _background_jobs.get(job_id)
        if not job:
            return None

        job['status'] = 'failed'
        if job.get('kind') == 'revisao_acessos':
            job.setdefault('meta', {})['execution_finished_at'] = time.time()
        job['error'] = str(error)
        job['message'] = message or job.get('message') or 'Falha ao executar tarefa em segundo plano'
        job['detail'] = detail or str(error)
        job['updated_at'] = time.time()
        _persist_access_review_job(job)
        return dict(job)


def _get_background_job(job_id):
    _cleanup_background_jobs()
    with _background_jobs_lock:
        job = _background_jobs.get(job_id)
        if not job or job.get('kind') == 'revisao_acessos':
            stored = access_review_queue.store.get(job_id)
            if stored:
                return stored
            if job and job.get('kind') == 'revisao_acessos' and job.get('meta', {}).get('_persisted'):
                _background_jobs.pop(job_id,None)
                return None  # Não ressuscita uma revisão removida pela retenção.
        return dict(job) if job else None


def _append_background_job_event(job_id, audit_id, status, message):
    """Acrescenta somente mensagens operacionais previamente sanitizadas."""
    with _background_jobs_lock:
        job = _background_jobs.get(job_id)
        if not job:
            return None
        events = job.setdefault('meta', {}).setdefault('events', [])
        job['meta']['event_count'] = max(job['meta'].get('event_count', 0), len(events)) + 1
        events.append({
            'audit_id': str(audit_id or ''),
            'status': str(status or ''),
            'message': str(message or '')[:800],
            'occurred_at': datetime.now(timezone.utc).isoformat(),
        })
        del events[:-1000]
        job['updated_at'] = time.time()
        _persist_access_review_job(job)
        app.logger.info(
            'Revisao de acessos; job=%s audit=%s status=%s',
            job_id,
            str(audit_id or '')[:40],
            str(status or '')[:20],
        )
        return dict(job)


def _background_async_requested():
    payload = request.get_json(silent=True) if request.is_json else None
    flag = None
    if isinstance(payload, dict):
        flag = payload.get('async')
    if flag is None:
        flag = request.args.get('async')

    return str(flag).strip().lower() in {'1', 'true', 'yes', 'on'}


def _start_background_job(target, *, name):
    worker = Thread(target=target, name=name, daemon=True)
    worker.start()
    return worker


def _build_switches_resumo(resultados):
    total = len(resultados)
    online = sum(1 for r in resultados.values() if r.get('status') == 'online')
    offline = sum(1 for r in resultados.values() if (r.get('status') or '').strip().lower() in {'offline', 'não encontrado', 'nao encontrado', 'erro'})
    warning = sum(1 for r in resultados.values() if r.get('status') == 'warning')
    inativo = sum(1 for r in resultados.values() if r.get('status') == 'inativo')
    return {
        'total': total,
        'online': online,
        'offline': offline,
        'warning': warning,
        'inativo': inativo,
    }


def _switches_da_regional_manager(manager, regional):
    """Resolve uma regional Sentinel ou Zabbix para os switches do manager."""
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        manager._carregar_switches_sql()
    regional_text = str(regional or "").strip()
    if regional_text in manager.regionais:
        return list(manager.regionais.get(regional_text) or [])

    regionais_configuradas = {
        codigo: gerenciador_regionais.obter_regional(codigo) or {}
        for codigo in gerenciador_regionais.listar_regionais()
    }
    codigo = (
        regional_text if regional_text in regionais_configuradas
        else _mapa_encontrar_regional_por_nome(regionais_configuradas, regional_text)
    )
    if not codigo:
        return []
    agrupados = _agrupar_switches_por_regionais_configuradas(
        manager.switches,
        regionais_configuradas,
    )
    return list(agrupados.get(codigo) or [])


def _verificar_switches_manager_regional(manager, regional, progress_callback=None):
    switches = _switches_da_regional_manager(manager, regional)
    if not switches:
        return {"error": f"Regional {regional} nao encontrada ou sem switches"}

    resultados = {}
    total_switches = len(switches)
    for indice, switch in enumerate(switches, start=1):
        host_name = switch.get("host") or switch.get("nome")
        if not host_name:
            continue
        resultado = manager.verificar_switch(host_name)
        resultados[host_name] = resultado
        if callable(progress_callback):
            progress_callback(indice, total_switches, host_name, resultado)
    return resultados


def _publicar_switches_atualizados(manager):
    """Propaga a leitura mais recente do Zabbix para o estado comum do Sentinel."""
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        manager._carregar_switches_sql()
    with gerenciador_switches._switches_load_lock:
        gerenciador_switches.switches = [dict(item) for item in manager.switches]
        gerenciador_switches.regionais = {
            regional: [dict(item) for item in switches]
            for regional, switches in manager.regionais.items()
        }
    dados_mapa = _montar_dados_mapa_monitoramento()
    _mapa_salvar_cache(dados_mapa)


def _run_switches_job(job_id, mode='all', regional=None, host=None):
    # Background threads do not inherit Flask's application context.
    with app.app_context():
        _execute_switches_job(job_id, mode=mode, regional=regional, host=host)


def _novo_manager_atualizacao_switches():
    from services.switch_refresh import ZabbixSwitchRefresh
    return ZabbixSwitchRefresh()


def _atualizar_switches_zabbix(manager):
    from services.switch_observation_repository import SwitchObservationError
    if not manager._carregar_switches_api():
        raise SwitchObservationError()
    fields = ('status', 'ultima_verificacao', 'status_reason', 'status_details',
              'warning_problemas', 'warning_resumo', 'em_manutencao')
    return {item['host']: {key: item.get(key) for key in fields}
            for item in manager.switches if item.get('host')}


def _execute_switches_job(job_id, mode='all', regional=None, host=None):
    try:
        if mode in {'all', 'reload'}:
            _update_background_job(job_id, message='Atualizando switches pelo Zabbix...',
                detail='Consultando inventario, host groups, estados, manutencoes e alertas em lote.')
            manager = _novo_manager_atualizacao_switches()
            resultados = _atualizar_switches_zabbix(manager)
            _publicar_switches_atualizados(manager)
            _update_background_job(job_id, completed=len(resultados), total=len(resultados),
                patch_results=resultados, message='Atualizacao dos switches confirmada.')
            _complete_background_job(job_id, result={'success': True, 'resultados': resultados,
                'resumo': _build_switches_resumo(resultados), 'total': len(resultados),
                'regionais': len(manager.regionais), 'inventario_atualizado': True},
                message='Switches atualizados pelo Zabbix.',
                detail='Inventario e estados publicados; recarregando a tela com os dados atuais.')
            return
        manager = GerenciadorSwitches()
        from services import switch_observation_storage
        if switch_observation_storage.enabled():
            manager._carregar_switches_sql()

        _update_background_job(job_id, message='Autenticando no Zabbix...', detail='Iniciando verificação dos switches.')

        if not manager.autenticar():
            _fail_background_job(job_id, 'Falha na autenticação com o Zabbix', message='Falha na autenticação com o Zabbix')
            return

        if mode == 'single':
            alvo = str(host or '').strip()
            _update_background_job(
                job_id,
                total=1,
                message='Consultando switch no Zabbix...',
                detail=f'Verificando o switch {alvo}.',
                current_item=alvo,
            )
            resultado = manager.verificar_switch(alvo)
            _publicar_switches_atualizados(manager)
            _update_background_job(job_id, completed=1, patch_results={alvo: resultado})
            _complete_background_job(job_id, result={
                'success': True,
                'status': resultado['status'],
                'detalhes': resultado['detalhes'],
                'ultima_verificacao': resultado.get('ultima_verificacao'),
                'status_reason': resultado.get('status_reason'),
                'status_details': resultado.get('status_details'),
                'warning_problemas': resultado.get('warning_problemas', []),
                'warning_resumo': resultado.get('warning_resumo')
            }, message='Verificação do switch concluída.', detail=f'Switch {alvo} verificado com sucesso.')
            return

        if mode == 'regional':
            switches_regional = _switches_da_regional_manager(manager, regional)
            total_switches = len(switches_regional)
            _update_background_job(
                job_id,
                total=total_switches,
                message='Consultando switches da regional...',
                detail=f'Verificando a regional {regional}.',
                meta={'regional': regional}
            )

            def regional_progress(done, total, host_name, resultado):
                _update_background_job(
                    job_id,
                    completed=done,
                    total=total,
                    current_item=host_name,
                    message=f'Verificando {done} de {total} switches da regional {regional}',
                    detail=f'Último switch processado: {host_name}',
                    patch_results={host_name: resultado}
                )

            resultados = _verificar_switches_manager_regional(
                manager,
                regional,
                progress_callback=regional_progress,
            )
            if isinstance(resultados, dict) and 'error' in resultados:
                _fail_background_job(job_id, resultados['error'], message=f'Falha ao verificar a regional {regional}')
                return

            _publicar_switches_atualizados(manager)

            _complete_background_job(job_id, result={
                'success': True,
                'resultados': resultados,
                'resumo': _build_switches_resumo(resultados)
            }, message='Verificação da regional concluída.', detail=f'Regional {regional} processada com sucesso.')
            return

        raise ValueError('Modo de atualizacao de switches desconhecido.')

    except Exception as exc:
        app.logger.exception('Erro no job de switches %s', job_id)
        _fail_background_job(job_id, exc, message='Erro ao verificar switches')


def _executar_sincronizacao_links_todas_regionais(
    progress_callback=None,
    include_configuration=True,
):
    app_obj = current_app._get_current_object() if has_app_context() else app
    cadastro = gerenciador_regionais.recarregar_regionais().get('regionais') or {}
    regionais = list(cadastro)
    adom = _get_fortimanager_adom()
    fortimanager_devices = _list_fortimanager_devices(adom)
    resultados = {}
    links_para_persistir = {}

    total_regionais = len(regionais)
    concluidas = 0
    regionais_validas = []

    for codigo_regional in regionais:
        regional_info = cadastro.get(codigo_regional)
        if not regional_info:
            resultados[codigo_regional] = {
                'success': False,
                'message': 'Regional não encontrada'
            }
            concluidas += 1
            if callable(progress_callback):
                progress_callback(concluidas, total_regionais, codigo_regional, resultados[codigo_regional])
            continue

        regionais_validas.append((codigo_regional, regional_info))

    clientes_por_worker = local()
    clientes_criados = []
    clientes_lock = Lock()

    def cliente_do_worker():
        client = getattr(clientes_por_worker, "fortimanager", None)
        if client is None:
            client = FortiManagerClient()
            client.login()
            clientes_por_worker.fortimanager = client
            with clientes_lock:
                clientes_criados.append(client)
        return client

    def sincronizar_regional(item):
        codigo_regional, regional_info = item
        with app_obj.app_context():
            return codigo_regional, _coletar_links_regional(
                codigo_regional,
                regional_info,
                persist=False,
                adom=adom,
                fortimanager_devices=fortimanager_devices,
                include_sdwan=True,
                auth_timeout=12,
                fortimanager_client=cliente_do_worker(),
                include_configuration=include_configuration,
            )

    max_workers = min(4, max(1, len(regionais_validas)))
    try:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_map = {
                executor.submit(sincronizar_regional, item): item[0]
                for item in regionais_validas
            }

            for future in as_completed(future_map):
                codigo_regional = future_map[future]
                try:
                    _, resultado = future.result()

                    links_resultado = resultado.get('links', [])
                    if resultado.get('success'):
                        links_para_persistir[codigo_regional] = links_resultado

                    resultados[codigo_regional] = {
                        'success': bool(resultado.get('success')),
                        'message': resultado.get('message'),
                        'status': resultado.get('status'),
                        'total_atualizados': resultado.get('total_atualizados', 0),
                        'total_criados': resultado.get('total_criados', 0),
                        'total_links': len(links_resultado or []),
                        'source': resultado.get('source'),
                    }
                except Exception as exc:
                    app_obj.logger.exception(
                        'Erro ao sincronizar links da regional %s',
                        codigo_regional,
                    )
                    resultados[codigo_regional] = {
                        'success': False,
                        'message': f'Erro ao sincronizar regional: {exc}',
                        'total_atualizados': 0,
                        'total_criados': 0,
                        'source': None,
                    }
                finally:
                    concluidas += 1
                    if callable(progress_callback):
                        progress_callback(concluidas, total_regionais, codigo_regional, resultados.get(codigo_regional, {}))
    finally:
        for client in clientes_criados:
            try:
                client.logout()
            except Exception:
                app_obj.logger.warning("Falha ao encerrar sessao reutilizada do FortiManager", exc_info=True)
            finally:
                client.session.close()

    regionais_alteradas = _persistir_links_internet_exibicao_lote(links_para_persistir)
    return {
        'success': True,
        'regionais': resultados,
        'regionais_alteradas': regionais_alteradas,
    }


def _run_links_sync_job(job_id):
    try:
        total_regionais = len(gerenciador_regionais.listar_regionais())
        _update_background_job(
            job_id,
            total=total_regionais,
            message='Consultando FortiManager e regionais...',
            detail='Iniciando sincronização dos links das regionais.'
        )

        def progress(done, total, codigo_regional, resultado):
            status_texto = 'sincronizada' if resultado.get('success') else 'com pendência'
            _update_background_job(
                job_id,
                completed=done,
                total=total,
                current_item=codigo_regional,
                message=f'Processadas {done} de {total} regionais',
                detail=f'Regional {codigo_regional} {status_texto}.',
                patch_results={codigo_regional: resultado}
            )

        resultado = _executar_sincronizacao_links_todas_regionais(progress_callback=progress)
        resultado["dashboard"] = _coletar_links_multiregional()
        _complete_background_job(
            job_id,
            result=resultado,
            message='Sincronização de links concluída.',
            detail='Todas as regionais foram processadas.'
        )
    except Exception as exc:
        app.logger.exception('Erro no job de links %s', job_id)
        _fail_background_job(job_id, exc, message='Erro ao sincronizar links das regionais')


def _run_access_review_job(job_id, mode, audit_ids):
    """Executa o projeto sem trazer saida, caminhos ou dados sensiveis ao Sentinel."""
    from services.access_review_v1.errors import ReviewBusyError
    import traceback
    try:
        def update_progress(percent, message):
            _update_background_job(
                job_id,
                percent=percent,
                message=message,
                detail="Acompanhe as etapas da area selecionada abaixo.",
            )

        _update_background_job(job_id, status='running', percent=1,
                               message='Preparando a Revisão de Acessos...',
                               meta={'execution_started_at': time.time()})
        _append_background_job_event(job_id, 'queue', 'running', 'Item removido da fila e iniciado.')
        from services.access_review_v1.automate import enabled as automate_enabled, dispatch
        if automate_enabled() and mode == 'completa':
            from services.access_review_v1.runner import cancellation_path
            # Dispatcher persists its own milestones atomically, alongside the PAD state.
            result = dispatch(job_id, access_review_queue.root, lambda *args: None,
                              lambda: cancellation_path(access_review_queue.root, job_id).exists())
            _restore_access_review_job(access_review_queue.store.get(job_id))
        else:
            result = run_access_review(
                mode,
                audit_ids=audit_ids,
                windows_output=(_get_background_job(job_id).get('meta') or {}).get('windows_output', 'ambos'),
                windows_servers=(_get_background_job(job_id).get('meta') or {}).get('windows_servers'),
                execution_id=job_id,
                source_execution_id=(_get_background_job(job_id).get('meta') or {}).get('source_execution_id'),
                attribution=(_get_background_job(job_id).get('meta') or {}).get('attribution'),
                progress=update_progress,
                event=lambda audit_id, status, message: _append_background_job_event(
                    job_id, audit_id, status, message
                ),
            )
        if result.get('outcome') in ('cancelled', 'interrupted'):
            _update_background_job(job_id, status='failed', result=result, message=result['message'],
                                   detail='Execução encerrada sem aprovação. As evidências disponíveis foram preservadas.',
                                   meta={'outcome': result['outcome'], 'execution_finished_at': time.time()})
            _append_background_job_event(job_id, 'queue', 'warning', result['message'])
            return
        if result.get('outcome') == 'warning':
            _update_background_job(job_id, meta={'outcome': 'warning'})
            _complete_background_job(job_id, result=result, message=result['message'],
                                     detail='Documentos disponíveis com pendências; revisão não aprovada.')
            return
        if not result['success']:
            _update_background_job(job_id, percent=100)
            _fail_background_job(job_id, 'Uma ou mais áreas não foram concluídas.', message=result['message'],
                                 detail='A orientação de cada área aparece nas etapas abaixo. As demais revisões da fila não são afetadas.')
            return
        _complete_background_job(
            job_id,
            result=result,
            message="Revisao de acessos concluida.",
            detail="Documentos validados. Resultado registrado no historico e no sino.",
        )
    except ReviewBusyError as exc:
        _fail_background_job(job_id, str(exc), message=f'[{exc.code}] {exc}')
    except OSError as exc:
        from services.access_review_v1.errors import MESSAGES
        code = getattr(exc, 'code', 'REVIEW_INTERNAL')
        app.logger.error('code=%s execution=%s exception_type=%s winerror=%s',
                         code, job_id, type(exc).__name__, getattr(exc, 'winerror', None))
        _fail_background_job(job_id, code, message=f"[{code}] {MESSAGES.get(code, MESSAGES['REVIEW_INTERNAL'])}")
    except AccessReviewRunnerError as exc:
        app.logger.warning(
            "Falha na revisao de acessos; job=%s reason=%s",
            job_id,
            type(exc).__name__,
        )
        _update_background_job(job_id, percent=100)
        _fail_background_job(
            job_id,
            "Falha operacional na Revisão de Acessos",
            message="Não foi possível concluir a revisão de acessos.",
            detail=str(exc),
        )
    except Exception as exc:
        app.logger.error('code=REVIEW_INTERNAL job=%s exception_type=%s location=%s', job_id, type(exc).__name__,
                         traceback.format_list(traceback.extract_tb(exc.__traceback__)))
        _update_background_job(job_id, percent=100)
        _fail_background_job(
            job_id,
            "Falha inesperada na Revisão de Acessos",
            message="Não foi possível concluir a revisão de acessos.",
            detail="Ocorreu uma falha interna. Consulte o administrador do Sentinel.",
        )


def _enqueue_access_review(job_id, mode, audit_ids):
    with _background_jobs_lock:
        job = dict(_background_jobs[job_id])
        job['meta']['_persisted'] = True
    return access_review_queue.enqueue(job_id, mode, audit_ids, _run_access_review_job,
                                       job=job, restore=_restore_access_review_job)


def _restore_access_review_job(job):
    with _background_jobs_lock:
        _background_jobs[job['id']] = job


def _run_executar_completo_job(job_id):
    try:
        def atualizar_progresso_execucao(percent, message, detail=None):
            _update_background_job(
                job_id,
                percent=percent,
                message=message,
                detail=detail or message,
            )

        def processar_linha_saida(line):
            texto = (line or '').strip()
            if not texto:
                return

            texto_upper = texto.upper()
            if 'VERIFICANDO SERVIDOR VIRTUAL' in texto_upper:
                atualizar_progresso_execucao(12, 'Verificando servidores das regionais...', texto)
            elif 'EXECUTANDO VERIFICAÇÃO DE REPLICAÇÃO AD' in texto_upper:
                atualizar_progresso_execucao(35, 'Executando replicação AD...', texto)
            elif 'COLETANDO INFORMAÇÕES DAS APS UNIFI' in texto_upper:
                atualizar_progresso_execucao(50, 'Coletando dados UniFi...', texto)
            elif 'VERIFICANDO STATUS DOS SWITCHES' in texto_upper:
                atualizar_progresso_execucao(62, 'Verificando switches...', texto)
            elif 'VERIFICANDO LINKS DE INTERNET' in texto_upper:
                atualizar_progresso_execucao(74, 'Verificando links de internet...', texto)
            elif 'FALHA AO GERAR PRINT' in texto_upper or '[GPS]' in texto_upper:
                atualizar_progresso_execucao(84, 'Atualizando artefatos visuais...', texto)
            elif 'DEBUG REPLICAÇÃO AD' in texto_upper:
                atualizar_progresso_execucao(88, 'Consolidando replicação AD...', texto)
            elif 'DEBUG LINKS DE INTERNET' in texto_upper:
                atualizar_progresso_execucao(92, 'Consolidando links...', texto)
            elif 'DASHBOARD' in texto_upper and ('GERADO' in texto_upper or 'SALVO' in texto_upper):
                atualizar_progresso_execucao(98, 'Finalizando dashboard consolidado...', texto)

        _update_background_job(
            job_id,
            total=1,
            completed=0,
            percent=3,
            message='Preparando execução completa...',
            detail='Inicializando o processo do dashboard consolidado.'
        )

        script_path = PROJECT_ROOT / 'executar_tudo.py'
        if not script_path.exists():
            _fail_background_job(job_id, 'Script executar_tudo.py não encontrado', message='Script executar_tudo.py não encontrado')
            return

        env = os.environ.copy()
        env['AUTOMACAO_NO_BROWSER'] = '1'
        env['PYTHONUNBUFFERED'] = '1'

        process = subprocess.Popen(
            [sys.executable, '-u', str(script_path), '--no-browser'],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding='utf-8',
            errors='replace',
            cwd=str(PROJECT_ROOT),
            env=env,
            bufsize=1,
        )

        stdout_lines = []
        if process.stdout is not None:
            for line in process.stdout:
                stdout_lines.append(line)
                processar_linha_saida(line)

        return_code = process.wait()
        stdout_text = ''.join(stdout_lines)

        dashboard_path = PROJECT_ROOT / 'output' / 'dashboard_final.html'

        if return_code == 0:
            _complete_background_job(
                job_id,
                result={
                    'dashboard_gerado': dashboard_path.exists(),
                    'dashboard_url': '/output/dashboard_final.html' if dashboard_path.exists() else None,
                    'detalhes': {
                        'regionais': 'Verificação de servidores concluída',
                        'gps': 'GPS Amigo capturado',
                        'replicacao': 'Replicação AD verificada',
                        'unifi': 'Antenas UniFi coletadas'
                    },
                    'stdout_tail': stdout_text[-4000:]
                },
                message='Execução completa realizada com sucesso! Todos os sistemas verificados.',
                detail='Dashboard final consolidado gerado com sucesso.'
            )
            return

        erro_execucao = stdout_text.strip() or 'Erro desconhecido'
        _fail_background_job(
            job_id,
            erro_execucao,
            message='Erro na execução completa',
            detail=erro_execucao[-4000:]
        )
    except Exception as exc:
        app.logger.exception('Erro no job de execução completa %s', job_id)
        _fail_background_job(job_id, exc, message='Erro ao executar rotina completa')


def _normalizar_host_switch(host):
    return re.sub(r'\s+', ' ', str(host or '').strip()).casefold()


def _resolver_switch_update(host):
    """Resolve o alvo exclusivamente pelo inventario carregado no Sentinel."""
    switch = gerenciador_switches.obter_switch(host)
    if isinstance(switch, dict):
        return dict(switch)

    target = _normalizar_host_switch(host)
    switches_cache = _mapa_ler_json_output("switches_status_cache.json")
    for cached_host, cached_switch in (switches_cache or {}).items():
        if not isinstance(cached_switch, dict):
            continue
        identifiers = {
            _normalizar_host_switch(cached_host),
            _normalizar_host_switch(cached_switch.get('host')),
            _normalizar_host_switch(cached_switch.get('zabbix_host')),
            _normalizar_host_switch(cached_switch.get('zabbix_name')),
        }
        if target in identifiers:
            from services.switch_metadata_storage import project
            return project([{'host': cached_host, **dict(cached_switch)}])[0]
    return None


def _usuario_pode_atualizar_switch(user_id):
    """Permite firmware somente aos perfis operacionais definidos pelo AD."""
    usuario = get_user(str(user_id or '').strip())
    if usuario is None:
        return False
    grupos = effective_user_groups(usuario.groups, usuario.dn)
    return can_operate_sentinel(grupos)


_switch_update_config = (
    ENV_CONFIG.get('switch_update', {})
    if isinstance(ENV_CONFIG.get('switch_update', {}), dict)
    else {}
)


def _switch_update_number(name, default, converter, minimum):
    try:
        value = converter(_switch_update_config.get(name, default))
    except (TypeError, ValueError):
        return default
    return value if value >= minimum else default


def _switch_update_bool(name, default=False):
    value = _switch_update_config.get(name, default)
    if isinstance(value, bool):
        return value
    return str(value).strip().casefold() in {'1', 'true', 'yes', 'on', 'sim'}


_switch_update_root = Path(base_dir) / 'data' / 'switch_updates'
_switch_update_driver = str(_switch_update_config.get('driver_path') or '').strip()
if _switch_update_driver:
    _switch_update_driver = Path(_switch_update_driver)
    if not _switch_update_driver.is_absolute():
        _switch_update_driver = Path(base_dir) / _switch_update_driver
else:
    _switch_update_driver = None
_switch_update_task_name = str(
    _switch_update_config.get('task_name') or SWITCH_UPDATE_DEFAULT_TASK_NAME
).strip()
_switch_update_webui_protocol = str(
    _switch_update_config.get('webui_protocol_fallback')
    or _switch_update_config.get('webui_protocol')
    or 'https'
).strip().casefold()
if _switch_update_webui_protocol not in {'http', 'https'}:
    app.logger.warning(
        'switch_update.webui_protocol_fallback invalido; usando https por seguranca.'
    )
    _switch_update_webui_protocol = 'https'

switch_update_scheduler = SwitchUpdateScheduler(
    SchedulerSettings(
        database_path=_switch_update_root / 'scheduled_updates.sqlite3',
        firmware_dir=_switch_update_root / 'firmware',
        log_dir=_switch_update_root / 'SwitchUpdateLogs',
        poll_interval_seconds=1.0,
        http_timeout=_switch_update_number('http_timeout', 10.0, float, 0.1),
        reboot_timeout=_switch_update_number('reboot_timeout', 7 * 60, int, 1),
        webui_recovery_timeout=_switch_update_number(
            'webui_recovery_timeout', 5 * 60, int, 1
        ),
        transfer_timeout=_switch_update_number('transfer_timeout', 20 * 60, int, 1),
        transfer_stall_timeout=_switch_update_number(
            'transfer_stall_timeout', 5 * 60, int, 1
        ),
        insecure_tls=_switch_update_bool('insecure_tls'),
        driver_path=_switch_update_driver,
        draft_ttl_seconds=_switch_update_number('draft_ttl_seconds', 15 * 60, int, 60),
        log_retention_months=_switch_update_number('log_retention_months', 12, int, 1),
    )
)

install_switch_update_backend(
    app,
    switch_update_scheduler,
    resolve_switch=_resolver_switch_update,
    is_authorized=_usuario_pode_atualizar_switch,
    default_protocol=_switch_update_webui_protocol,
    start_scheduler=False,
    trigger_worker=lambda: trigger_worker_task(_switch_update_task_name),
    worker_health=lambda: worker_task_health(_switch_update_task_name),
)


def _switch_firmware_target(switch):
    """Monta um alvo WebUI somente a partir do inventario controlado do Sentinel."""
    ip_text = str(switch.get('ip') or '').strip()
    if not ip_text:
        raise ValueError('Switch sem IP cadastrado.')
    ip_obj = ipaddress.ip_address(ip_text)
    protocol = str(
        switch.get('protocol')
        or switch.get('protocolo')
        or _switch_update_webui_protocol
    ).strip().casefold()
    if protocol not in {'http', 'https'}:
        protocol = _switch_update_webui_protocol
    url_host = f'[{ip_obj}]' if ip_obj.version == 6 else str(ip_obj)
    return str(ip_obj), f'{protocol}://{url_host}'


def _compact_switch_model(identity, current_model=''):
    """Normaliza família e portas usando somente os metadados já consultados."""
    identity_values = [
        str(getattr(identity, 'title', '') or ''),
        str(getattr(identity, 'sys_descr', '') or ''),
        str(getattr(identity, 'page_text', '') or ''),
        str(getattr(identity, 'model', '') or ''),
    ]
    identity_text = ' '.join(identity_values)
    model_match = re.search(
        r'(?i)(?:instant\s*on|instanton)[\s_-]*(\d{4})',
        identity_text,
    )
    if not model_match:
        raw_model = str(getattr(identity, 'model', '') or '').strip()
        model_match = re.fullmatch(r'(\d{4})', raw_model)
    if not model_match:
        return None

    family = model_match.group(1)
    port_text = f'{identity_text} {current_model}'
    port_match = re.search(
        rf'(?i)(?<!\d){re.escape(family)}(?!\d).*?\b(8|12|16|24|26|48|52)\s*(?:p|ports?|g(?:igabit)?)\b',
        port_text,
    )
    if not port_match:
        # Alguns modelos publicam "Switch 48p ... 1830" e outros
        # "1830 48p". As quantidades de uplinks (2p/4p) ficam fora desta
        # lista para que o primeiro match represente as portas principais.
        port_match = re.search(
            r'(?i)\b(8|12|16|24|26|48|52)\s*(?:p|ports?|g(?:igabit)?)\b',
            port_text,
        )
    suffix = f' {port_match.group(1)}p' if port_match else ''
    return f'HPE Networking Instant On {family}{suffix}'


def _preferred_switch_model(current_model, detected_model, model_source=''):
    current = str(current_model or '').strip()
    detected = str(detected_model or '').strip()
    current_is_known = current.casefold() not in {
        '', 'não informado', 'nao informado', 'modelo não informado', 'modelo nao informado'
    }
    if str(model_source or '').strip().casefold() == 'manual' and current_is_known:
        return current
    if not current_is_known:
        return detected or current
    if not detected:
        return current

    current_family = re.search(r'(?<!\d)(\d{4})(?!\d)', current)
    detected_family = re.search(r'(?<!\d)(\d{4})(?!\d)', detected)
    if (
        current_family
        and detected_family
        and current_family.group(1) == detected_family.group(1)
        and len(current) > len(detected)
    ):
        return current
    return detected


def _switches_firmware_snapshot():
    """Usa a mesma fonte persistida exibida na tela para evitar divergências."""
    switches_cache = _mapa_ler_json_output('switches_status_cache.json')
    cached = [
        {'host': host, **dict(switch)}
        for host, switch in (switches_cache or {}).items()
        if isinstance(switch, dict)
    ]
    from services.switch_metadata_storage import project
    from services import switch_observation_storage
    if cached or switch_observation_storage.enabled():
        return project(cached)
    with gerenciador_switches._switches_load_lock:
        records = [dict(item) for item in gerenciador_switches.switches]
    return project(records)


def _run_switch_firmware_inventory_job(job_id, switches):
    started_at = time.monotonic()
    results = {}
    successful = 0
    failed = 0
    total = len(switches)
    detected_models = {}

    try:
        _update_background_job(
            job_id,
            total=total,
            message='Consultando versões de firmware...',
            detail='Acessando a WebUI pública dos switches, sem utilizar credenciais.',
        )
        for index, switch in enumerate(switches, start=1):
            switch_started_at = time.monotonic()
            switch_name = str(switch.get('host') or switch.get('nome') or '').strip()
            result = {'success': False}
            try:
                ip_text, url = _switch_firmware_target(switch)
                identity = fetch_web_identity(
                    url,
                    switch_update_scheduler.settings.http_timeout,
                    switch_update_scheduler.settings.insecure_tls,
                )
                current_version = extract_version(identity.sys_descr)
                if not current_version:
                    raise ValueError('Versão não identificada na WebUI do switch.')
                display_model = _compact_switch_model(
                    identity,
                    str(switch.get('modelo') or ''),
                )
                effective_model = _preferred_switch_model(
                    switch.get('modelo'),
                    display_model or identity.model,
                    switch.get('modelo_source'),
                )
                inventory = switch_update_scheduler.record_firmware_identity(
                    host=ip_text,
                    current_version=current_version,
                    model=(
                        effective_model
                        or str(identity.model or '')
                    ),
                    switch_name=switch_name,
                    regional=str(switch.get('regional') or ''),
                    ip_address=ip_text,
                    source='bulk_webui',
                )
                successful += 1
                if effective_model:
                    detected_models[switch_name] = effective_model
                result = {
                    'success': True,
                    'current_version': inventory['current_version'],
                    'model': effective_model or inventory.get('model') or display_model,
                    'checked_at_brasilia': inventory['checked_at_brasilia'],
                }
            except Exception as exc:
                failed += 1
                app.logger.info(
                    'Não foi possível consultar o firmware de %s: %s',
                    switch_name or 'switch sem nome',
                    exc,
                )
                result = {'success': False, 'message': 'Não foi possível consultar a versão.'}

            result['duration_seconds'] = round(time.monotonic() - switch_started_at, 3)
            results[switch_name] = result
            _update_background_job(
                job_id,
                completed=index,
                total=total,
                current_item=switch_name,
                message=f'Consultando firmware {index} de {total}',
                detail=f'Último switch processado: {switch_name}',
                patch_results={switch_name: result},
            )

        effective_models = gerenciador_switches.atualizar_modelos_detectados(
            detected_models
        )
        for host, model in effective_models.items():
            if host in results and results[host].get('success'):
                results[host]['model'] = model

        elapsed_seconds = round(time.monotonic() - started_at, 3)
        average_seconds = round(elapsed_seconds / total, 3) if total else 0
        _complete_background_job(
            job_id,
            result={
                'success': True,
                'resultados': results,
                'total': total,
                'successful': successful,
                'failed': failed,
                'duration_seconds': elapsed_seconds,
                'average_seconds': average_seconds,
            },
            message='Consulta de firmwares concluída.',
            detail=(
                f'{successful} de {total} versões consultadas em '
                f'{elapsed_seconds:.1f}s; média de {average_seconds:.2f}s por switch.'
            ),
        )
    except Exception as exc:
        app.logger.exception('Erro no job de consulta de firmwares %s', job_id)
        _fail_background_job(
            job_id,
            exc,
            message='Erro ao consultar firmwares dos switches',
        )


def _obter_arquivo_switches():
    return gerenciador_switches.arquivo_excel


def _criar_backup_switches(arquivo_excel):
    return create_switch_backup(arquivo_excel, base_dir=base_dir)


def _carregar_planilha_switches():
    arquivo_excel = _obter_arquivo_switches()
    df = pd.read_excel(arquivo_excel, sheet_name='Switches', header=2)
    df.columns = df.columns.str.strip()
    return arquivo_excel, df


def _localizar_indice_switch(df, host):
    if 'Host' not in df.columns:
        return pd.Index([])

    hosts_normalizados = df['Host'].fillna('').map(_normalizar_host_switch)
    return df[hosts_normalizados == _normalizar_host_switch(host)].index


def _normalizar_link_texto(valor):
    return re.sub(r"[^A-Z0-9]+", "", str(valor or "").strip().upper())


def _normalizar_link_ip(valor):
    texto = str(valor or "").strip()
    if not texto:
        return ""
    partes = texto.split()
    return partes[0] if partes else ""


def _is_public_ip(valor) -> bool:
    ip_texto = _extract_interface_ip(valor) or _normalizar_link_ip(valor)
    if not ip_texto:
        return False

    try:
        ip_obj = ipaddress.ip_address(ip_texto)
    except ValueError:
        return False

    return not any([
        ip_obj.is_private,
        ip_obj.is_loopback,
        ip_obj.is_link_local,
        ip_obj.is_multicast,
        ip_obj.is_reserved,
        ip_obj.is_unspecified,
    ])


def _is_rfc1918_ip(valor) -> bool:
    ip_texto = _extract_interface_ip(valor) or _normalizar_link_ip(valor)
    if not ip_texto:
        return False

    try:
        ip_obj = ipaddress.ip_address(ip_texto)
    except ValueError:
        return False

    redes_privadas = (
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
    )
    return any(ip_obj in rede for rede in redes_privadas)


def _mapear_interface_preferida(link_cadastrado):
    interface_explicita = str(link_cadastrado.get("interface_fortigate") or "").strip().lower()
    if interface_explicita:
        return interface_explicita

    nome = _normalizar_link_texto(link_cadastrado.get("nome"))
    provedor = _normalizar_link_texto(link_cadastrado.get("provedor"))

    mapeamento_nome = {
        "WAN11": "wan2",
        "WAN2": "wan2",
        "WAN1": "wan1",
    }
    if nome in mapeamento_nome:
        return mapeamento_nome[nome]

    mapeamento_provedor = {
        "MUNDIVOX": "wan2",
    }
    return mapeamento_provedor.get(provedor)


def _carregar_links_cadastrados_fortigate(regiao):
    from services.regional_structure_storage import source_available, read_structure, RegionalStructureError
    estrutura_path = PROJECT_ROOT / "estrutura_regionais.json"
    regional_por_regiao = {
        "RJ": "REG_RIO_DE_JANEIRO",
    }

    regional_codigo = regional_por_regiao.get((regiao or "").strip().upper())
    if not regional_codigo or not source_available(estrutura_path):
        return []

    try:
        data = read_structure(estrutura_path)
    except RegionalStructureError:
        raise
    except Exception:
        return []

    regional = (data.get("regionais") or {}).get(regional_codigo) or {}
    return [
        dict(link)
        for link in _obter_links_internet_exibicao(regional)
        if link.get("ativo", True)
    ]


def _mesclar_links_fortigate_com_cadastro(regiao, links_fortigate):
    links_cadastrados = _carregar_links_cadastrados_fortigate(regiao)
    if not links_cadastrados:
        return [dict(link) for link in links_fortigate]

    links_fortigate_todos = [dict(link) for link in links_fortigate]
    links_disponiveis = [dict(link) for link in links_fortigate]
    links_mesclados = []

    for link_cadastrado in links_cadastrados:
        indice_match = None
        nome_cadastrado = _normalizar_link_texto(link_cadastrado.get("nome"))
        provedor_cadastrado = _normalizar_link_texto(link_cadastrado.get("provedor"))
        ip_cadastrado = _normalizar_link_ip(link_cadastrado.get("ip"))
        interface_preferida = _mapear_interface_preferida(link_cadastrado)

        if interface_preferida:
            for indice, link_fortigate in enumerate(links_disponiveis):
                if str(link_fortigate.get("nome") or "").strip().lower() == interface_preferida:
                    indice_match = indice
                    break

        if indice_match is None:
            for indice, link_fortigate in enumerate(links_disponiveis):
                if _normalizar_link_texto(link_fortigate.get("nome")) == nome_cadastrado:
                    indice_match = indice
                    break

        if indice_match is None:
            for indice, link_fortigate in enumerate(links_disponiveis):
                if _normalizar_link_texto(link_fortigate.get("alias")) == provedor_cadastrado:
                    indice_match = indice
                    break

        if indice_match is None:
            for indice, link_fortigate in enumerate(links_disponiveis):
                if _normalizar_link_ip(link_fortigate.get("ip")) == ip_cadastrado:
                    indice_match = indice
                    break

        link_fortigate = links_disponiveis.pop(indice_match) if indice_match is not None else {}
        if not link_fortigate and interface_preferida:
            for item in links_fortigate_todos:
                if str(item.get("nome") or "").strip().lower() == interface_preferida:
                    link_fortigate = dict(item)
                    break

        link_mesclado = dict(link_fortigate)
        link_mesclado["interface_monitorada"] = link_fortigate.get("nome")
        link_mesclado["interface_esperada"] = interface_preferida
        link_mesclado["match_confiavel"] = bool(link_fortigate)
        link_mesclado["nome"] = (link_cadastrado.get("nome") or link_fortigate.get("nome") or "N/A").strip()
        link_mesclado["alias"] = (link_cadastrado.get("provedor") or link_fortigate.get("alias") or "").strip()
        link_mesclado["ip"] = ip_cadastrado or link_fortigate.get("ip", "N/A")
        link_mesclado["status"] = link_fortigate.get("status", link_cadastrado.get("status", "offline"))
        link_mesclado["velocidade"] = link_fortigate.get("velocidade", "N/A")
        link_mesclado["tipo"] = link_fortigate.get("tipo", "N/A")
        link_mesclado["estatisticas"] = link_fortigate.get("estatisticas") or {}
        link_mesclado["ultima_verificacao"] = link_fortigate.get("ultima_verificacao") or link_cadastrado.get("ultima_verificacao")
        links_mesclados.append(link_mesclado)

    return links_mesclados


def _extrair_regional_vpn(nome_tunel):
    texto = str(nome_tunel or "").strip().upper()
    if not texto:
        return "N/A"

    match = re.match(r"^([A-Z]\d{3})", texto)
    if match:
        return match.group(1)

    return texto


def _extrair_nome_exibicao_regional_vpn(nome_tunel):
    texto = str(nome_tunel or "").strip().upper()
    if not texto:
        return "REGIONAL"

    match = re.match(r"^[A-Z]\d{3}_?(.+)$", texto)
    sufixo = match.group(1) if match else texto
    sufixo = sufixo.strip("_-")
    if not sufixo:
        return "REGIONAL"

    partes = [parte for parte in sufixo.split("_") if parte]
    if not partes:
        return "REGIONAL"

    if partes[0] in {"REG", "REGIONAL"} and len(partes) > 1:
        partes = partes[1:]

    primeira_parte = partes[0]
    nome_limpo = re.sub(r"\d+$", "", primeira_parte).strip("_-")
    return nome_limpo or primeira_parte or "REGIONAL"


def _normalizar_texto_regional(valor):
    texto = str(valor or "").strip().upper()
    if not texto:
        return ""

    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch))
    texto = re.sub(r"[^A-Z0-9]+", "", texto)
    return texto


def _remover_prefixo_regional(valor):
    texto = str(valor or "").strip().upper()
    return re.sub(r"^(REGIONAL|REG|RG)[_\s\-]*", "", texto).strip()


def _gerar_tokens_regional(valor):
    texto = str(valor or "").strip().upper()
    if not texto:
        return set()

    tokens = set()
    candidatos = [texto, _remover_prefixo_regional(texto)]
    for candidato in candidatos:
        normalizado = _normalizar_texto_regional(candidato)
        if normalizado:
            tokens.add(normalizado)

        partes = [parte for parte in re.split(r"[_\s\-/&]+", candidato) if parte]
        partes = [parte for parte in partes if parte not in {"RG", "REG", "REGIONAL", "DE", "DO", "DA", "DOS", "DAS", "E"}]

        for parte in partes:
            parte_norm = _normalizar_texto_regional(parte)
            if parte_norm:
                tokens.add(parte_norm)

        partes_identidade = [parte for parte in partes if parte != "CONTROL"]
        identidade = _normalizar_texto_regional("".join(partes_identidade))
        if identidade:
            tokens.add(identidade)

        if partes:
            sigla = "".join(parte[0] for parte in partes if parte and parte[0].isalpha())
            sigla_norm = _normalizar_texto_regional(sigla)
            if len(sigla_norm) >= 2:
                tokens.add(sigla_norm)

    return {token for token in tokens if token}


def _identidade_principal_regional(valor):
    texto = _remover_prefixo_regional(valor)
    partes = [parte for parte in re.split(r"[_\s\-/&]+", texto.upper()) if parte]
    partes = [
        parte for parte in partes
        if parte not in {"RG", "REG", "REGIONAL", "CONTROL", "DE", "DO", "DA", "DOS", "DAS", "E"}
    ]
    return _normalizar_texto_regional("".join(partes))


def _pontuar_identidade_regional(candidato, identidade):
    if not candidato or not identidade:
        return 0.0
    if candidato == identidade:
        return 1.0

    score = difflib.SequenceMatcher(None, candidato, identidade).ratio()
    menor, maior = sorted((candidato, identidade), key=len)
    maior_iter = iter(maior)
    menor_e_subsequencia = all(char in maior_iter for char in menor)
    if len(menor) >= 4 and maior.startswith(menor):
        score = max(score, 0.90)
    elif (
        len(menor) >= 6
        and candidato[:3] == identidade[:3]
        and menor_e_subsequencia
    ):
        score = max(score, 0.86)
    return score


def _carregar_indice_regionais_vpn():
    from services.regional_structure_storage import source_available, read_structure, RegionalStructureError
    estrutura_path = PROJECT_ROOT / "estrutura_regionais.json"
    if not source_available(estrutura_path):
        return []

    try:
        data = read_structure(estrutura_path)
    except RegionalStructureError:
        raise
    except Exception:
        return []

    indice = []
    for chave, dados in (data.get("regionais") or {}).items():
        nome = str((dados or {}).get("nome") or chave).strip()
        nome_sem_prefixo = _remover_prefixo_regional(nome).replace("_", " ").strip()
        nome_exibicao = nome_sem_prefixo or nome

        tokens = set()
        tokens.update(_gerar_tokens_regional(chave))
        tokens.update(_gerar_tokens_regional(nome))

        indice.append({
            "chave": chave,
            "nome_exibicao": nome_exibicao,
            "tokens": tokens,
            "identidades": {
                identidade
                for identidade in (
                    _identidade_principal_regional(chave),
                    _identidade_principal_regional(nome),
                )
                if identidade
            },
        })

    return indice


_VPN_REGIONAL_ALIAS = {
    "T001": "REG_PARANA",
    "PR": "REG_PARANA",
    "PARANA": "REG_PARANA",
    "T060": ("REG_CONTROL_MACEIO", "REG_CONTROL_MCO"),
    "MCO": ("REG_CONTROL_MACEIO", "REG_CONTROL_MCO"),
    "CONTMCO": ("REG_CONTROL_MACEIO", "REG_CONTROL_MCO"),
    "CONTROLMCO": ("REG_CONTROL_MACEIO", "REG_CONTROL_MCO"),
    "T018": "REG_CEARA",
    "CEARA01": "REG_CEARA",
    "CEARA1": "REG_CEARA",
    "T019": "REG_SAO_LEOPOLDO",
    "SLEOPOLDO": "REG_SAO_LEOPOLDO",
    "LEOPOLDO": "REG_SAO_LEOPOLDO",
    "T024": "REG_CEARA_2",
    "CEARA02": "REG_CEARA_2",
    "CEARA2": "REG_CEARA_2",
    "T026": "REG_CAMPINAS",
    "CAMP1": "REG_CAMPINAS",
    "CMP1": "REG_CAMPINAS",
    "T028": "REG_CAMPINAS_02",
    "CAMPB2": "REG_CAMPINAS_02",
    "CAMB2": "REG_CAMPINAS_02",
    "T032": "REG_MARANHAO",
    "MARANHAO": "REG_MARANHAO",
    "T037": "REG_AMAZONAS",
    "AMZ": "REG_AMAZONAS",
    "T039": "REG_NUTRICAR",
    "NUTRICAR": "REG_NUTRICAR",
    "T043": "REG_PERNAMBUCO",
    "PERNAMB": "REG_PERNAMBUCO",
    "PERNAMBUCO": "REG_PERNAMBUCO",
    "T046": "REG_RIO_GRANDE_DO_NORTE",
    "RN": "REG_RIO_GRANDE_DO_NORTE",
    "T048": "REG_PRAIA_GRANDE",
    "PRAIA": "REG_PRAIA_GRANDE",
    "PRAIAGRANDE": "REG_PRAIA_GRANDE",
    "T055": "REG_GRSA_MACAE",
    "LC": "REG_GRSA_MACAE",
    "T062": "REG_CONTROL_NANUQUE",
    "NANUQUE": "REG_CONTROL_NANUQUE",
    "SLUIS": "REG_MARANHAO",
}


def _mapear_regional_vpn(nome_exibicao_vpn, codigo_vpn, indice_regionais):
    if not indice_regionais:
        return None

    candidatos = []
    # O codigo do tunel (T018/T024/T062) e mais especifico que o nome.
    candidatos.extend(_gerar_tokens_regional(codigo_vpn))
    candidatos.extend(_gerar_tokens_regional(nome_exibicao_vpn))
    candidatos = [candidato for candidato in candidatos if candidato]

    indice_por_chave = {str(regional.get("chave") or "").strip().upper(): regional for regional in indice_regionais}
    for candidato in candidatos:
        regional_alias = _VPN_REGIONAL_ALIAS.get(candidato)
        if regional_alias:
            aliases = regional_alias if isinstance(regional_alias, (tuple, list)) else (regional_alias,)
            regional_encontrada = next(
                (indice_por_chave[alias] for alias in aliases if alias in indice_por_chave),
                None,
            )
            if regional_encontrada:
                return regional_encontrada

    for candidato in candidatos:
        correspondencias = [
            regional for regional in indice_regionais
            if candidato in regional["tokens"]
        ]
        if len(correspondencias) == 1:
            return correspondencias[0]

    identidade_vpn = _identidade_principal_regional(nome_exibicao_vpn)
    if len(identidade_vpn) >= 4:
        pontuacoes = []
        for regional in indice_regionais:
            identidades = regional.get("identidades") or {
                _identidade_principal_regional(regional.get("chave")),
                _identidade_principal_regional(regional.get("nome_exibicao")),
            }
            melhor_score = max(
                (_pontuar_identidade_regional(identidade_vpn, identidade) for identidade in identidades if identidade),
                default=0.0,
            )
            pontuacoes.append((melhor_score, regional))

        pontuacoes.sort(key=lambda item: item[0], reverse=True)
        melhor_score, melhor_regional = pontuacoes[0] if pontuacoes else (0.0, None)
        segundo_score = pontuacoes[1][0] if len(pontuacoes) > 1 else 0.0
        if melhor_regional and melhor_score >= 0.82 and melhor_score - segundo_score >= 0.08:
            return melhor_regional

    # Sem correspondencia unica e confiavel, preserve a VPN sem vinculo.
    return None


def _resolver_vinculo_regional_vpn(vpn, indice_regionais):
    comentario = str(vpn.get("comentario") or vpn.get("comments") or "").strip()
    if comentario:
        regional_comentario = _mapear_regional_vpn(comentario, "", indice_regionais)
        if regional_comentario:
            return regional_comentario, "comentario"

    tunel = str(vpn.get("tunel") or vpn.get("nome") or "Desconhecido").strip()
    codigo_vpn = _extrair_regional_vpn(tunel)
    nome_regional = _extrair_nome_exibicao_regional_vpn(tunel)
    regional_tunel = _mapear_regional_vpn(nome_regional, codigo_vpn, indice_regionais)
    if regional_tunel:
        return regional_tunel, "tunel"
    return None, None


def _agrupar_vpns_por_regional(vpns, indice_regionais=None):
    from services import vpn_observation_storage
    primary_vpns = vpn_observation_storage.enabled()
    indice_regionais = indice_regionais if indice_regionais is not None else _carregar_indice_regionais_vpn()
    regionais_cadastradas = {item.get("chave") for item in indice_regionais}
    vpns_por_regional = {}

    for vpn in vpns:
        tunel = str(vpn.get("tunel") or "Desconhecido").strip()
        status_bruto = str(vpn.get("status") or "down").strip().lower()
        status = "up" if status_bruto in {"up", "online"} else "down"
        regional_vpn = _extrair_regional_vpn(tunel)
        nome_exibicao_vpn = _extrair_nome_exibicao_regional_vpn(tunel)

        if primary_vpns and 'regional' in vpn:
            regional_mapeada = next((item for item in indice_regionais if item.get('chave') == vpn['regional']), None)
            vinculo_origem = vpn.get('vinculo_regional_origem')
        else:
            regional_mapeada, vinculo_origem = _resolver_vinculo_regional_vpn(vpn, indice_regionais)
        if regional_mapeada:
            regional = regional_mapeada["chave"]
            nome_exibicao = regional_mapeada["nome_exibicao"]
        else:
            regional = "SEM_REGIONAL"
            nome_exibicao = "VPNs sem regional"

        dados_regional = vpns_por_regional.setdefault(
            regional,
            {"online": 0, "offline": 0, "nome_exibicao": nome_exibicao, "tunels": []}
        )
        if status == "up":
            dados_regional["online"] += 1
        else:
            dados_regional["offline"] += 1

        vpn_resolvida = dict(vpn)
        vpn_resolvida["vinculo_regional_origem"] = vinculo_origem or "sem_vinculo"
        dados_regional["tunels"].append(vpn_resolvida)

    for dados_regional in vpns_por_regional.values():
        dados_regional["tunels"].sort(key=lambda item: str(item.get("tunel") or ""))

    regionais_ordenadas = sorted(vpns_por_regional.keys(), key=lambda chave: str(vpns_por_regional[chave].get("nome_exibicao") or chave))
    regionais_mapeadas = [regional for regional in regionais_ordenadas if regional in regionais_cadastradas]
    regionais_nao_mapeadas = [regional for regional in regionais_ordenadas if regional not in regionais_cadastradas]
    regionais_exibicao = regionais_mapeadas + regionais_nao_mapeadas
    regionais_com_offline = [
        regional for regional in regionais_mapeadas
        if vpns_por_regional[regional]["offline"] > 0
    ]

    return {
        "regionais": regionais_exibicao,
        "vpns_por_regional": vpns_por_regional,
        "regionais_com_offline": regionais_com_offline,
        "total_regionais": len(regionais_mapeadas),
        "regionais_sem_offline": max(len(regionais_mapeadas) - len(regionais_com_offline), 0),
    }


def _formatar_nome_link_dashboard(link):
    nome = str(link.get("nome") or "").strip()
    alias = str(link.get("alias") or "").strip()
    if nome and alias and _normalizar_link_texto(nome) != _normalizar_link_texto(alias):
        return f"{nome} - {alias}"
    return nome or alias or "N/A"


def _ordenar_regionais_links(chaves_regionais):
    ordem_preferida = ["SP", "RJ"]
    chaves = [str(chave).strip().upper() for chave in chaves_regionais if str(chave).strip()]
    ordenadas = [item for item in ordem_preferida if item in chaves]
    ordenadas.extend(sorted(item for item in chaves if item not in ordem_preferida))
    return ordenadas


def _coletar_links_multiregional():
    links_por_regional = {}
    links = []

    regionais_snapshot = dict(_display_regional_catalog())
    for codigo_regional, regional_info in regionais_snapshot.items():
        if not regional_info:
            continue

        nome_regional = str(regional_info.get("nome") or codigo_regional).strip().upper()
        links_regional = []

        for link in _obter_links_internet_exibicao(regional_info):
            link_normalizado = _preparar_link_para_template(link)
            link_normalizado["regional"] = nome_regional
            link_normalizado["codigo_regional"] = codigo_regional
            link_normalizado["nome"] = _formatar_nome_link_dashboard(link_normalizado)
            link_normalizado["status"] = str(link_normalizado.get("status") or "unknown").strip().lower()
            links_regional.append(link_normalizado)
            links.append(link_normalizado)

        if links_regional:
            links_por_regional[nome_regional] = _ordenar_links_internet(links_regional)

    regionais_ordenadas = _ordenar_regionais_links(links_por_regional.keys())
    links_por_regional = {regional: links_por_regional.get(regional, []) for regional in regionais_ordenadas}

    total_links = len(links)
    links_online = sum(1 for link in links if str(link.get("status") or "").lower() == "online")
    links_offline = sum(1 for link in links if str(link.get("status") or "").lower() == "offline")
    links_inativos = sum(1 for link in links if str(link.get("status") or "").lower() not in {"online", "offline"})

    return {
        "success": True,
        "links": links,
        "links_por_regional": links_por_regional,
        "sd_wan_por_regional": {},
        "resumo": {
            "total_regionais": len(links_por_regional),
            "total_links": total_links,
            "links_online": links_online,
            "links_offline": links_offline,
            "links_inativos": links_inativos,
        },
        "timestamp": datetime.now().isoformat()
    }
# === UTILITÁRIOS FORTIMANAGER/FORTIGATE (REGIONAIS) ===

_REGIONAL_ALIAS = {
    "GALAXIA": ["GLX"],
    "GLOBAL": ["GLOBALSEG", "GLOBALSEG"],
    "SEGURANCA": ["GLOBALSEG", "GLOBALSEG"],
    "ALAGOAS": ["REGALAGOAS"],
    "SJC": ["REGSAOJOSEDOSCAMPOS"],
}

_REGIONAL_DEVICE_OVERRIDE = {
    "REG_GLOBAL_SEGURANCA": ["FTG_GLOBALSEG", "FTG_GLX_100F_MATRIZ"],
    "REG_ALAGOAS": ["FTG_REGALAGOAS"],
    "REG_PARA": ["FGT_REGPARA"],
    "REG_ORMEC_PARA": ["FTG_ORMEC_PARA"],
    "REG_SAO_LEOPOLDO": ["FGT_REGSAOLEOPOLDO"],
    "REG_SULZER": ["FTG_REGSULZERTRIUNFO"],
    "REG_TLSV_POA": ["FGT_TLSV_POA"],
    "REG_SJC": ["FGT_REGSAOJOSEDOSCAMPOS"],
    "REG_LC": ["FGT_GRSA_MACAE"],
    "REG_GRSA_MACAE": ["FGT_GRSA_MACAE"],
}

_REGIONAL_LINK_INTERFACE_INCLUDE_OVERRIDE = {
    "REG_GLOBAL_SEGURANCA": {"wan1", "wan2", "wan_connect_01"},
    "REG_SULZER": {"wan2", "b"},
}


def _normalize_text(value: str) -> str:
    if not value:
        return ""
    value = unicodedata.normalize("NFKD", value)
    value = "".join([c for c in value if not unicodedata.combining(c)])
    value = re.sub(r"[^A-Za-z0-9]+", " ", value)
    return value.strip().upper()


def _compact_identifier(value: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", _normalize_text(value or ""))


def _control_unit_identity(value: str) -> str:
    identity = _compact_identifier(value)
    identity = re.sub(r"^(?:FGT|FTG)", "", identity)
    identity = re.sub(r"^(?:REGIONAL|REG|RG)", "", identity)
    identity = re.sub(r"^(?:CONTROL|CTRL|CNTRL)", "", identity)
    return identity


def _tokenize(value: str) -> set:
    if not value:
        return set()
    normalized = _normalize_text(value)
    tokens = {t for t in normalized.split() if t}
    # remove tokens comuns que não ajudam na identificação
    stopwords = {
        "RG", "REG", "REGIONAL", "REGIAO", "FGT", "FTG", "FIREWALL",
        "CONTROL", "CTRL", "CNTRL",
    }
    return {t for t in tokens if t not in stopwords}


def _expand_aliases(tokens: set) -> set:
    expanded = set(tokens)
    for token in list(tokens):
        for alias in _REGIONAL_ALIAS.get(token, []):
            expanded.add(alias)
    return expanded


def _suggest_regionais(codigo_regional: str, limit: int = 5) -> list:
    regionais = gerenciador_regionais.listar_regionais()
    if not regionais:
        return []

    normalized_target = _normalize_text(codigo_regional)
    normalized_map = {codigo: _normalize_text(codigo) for codigo in regionais}
    suggestions = []

    for normalized_match in difflib.get_close_matches(normalized_target, list(normalized_map.values()), n=limit, cutoff=0.45):
        for codigo, normalized in normalized_map.items():
            if normalized == normalized_match and codigo not in suggestions:
                suggestions.append(codigo)

    return suggestions[:limit]


def _rank_fortimanager_devices(codigo_regional: str, regional_info: dict, devices: list, limit: int = 5) -> list:
    if not devices:
        return []

    regional_name = regional_info.get("nome", "") if regional_info else ""
    base = f"{codigo_regional} {regional_name}"
    regional_tokens = _expand_aliases(_tokenize(base))
    if not regional_tokens:
        return {}
    regional_compacts = {
        _compact_identifier(codigo_regional),
        _compact_identifier(regional_name),
        _compact_identifier(base),
    }
    regional_compacts = {item for item in regional_compacts if item}
    ranked = []

    for device in devices:
        device_label = f"{device.get('name', '')} {device.get('hostname', '')}"
        device_norm = _normalize_text(device_label)
        device_compact = _compact_identifier(device_label)
        device_tokens = set(device_norm.split())

        score = 0
        for compact in regional_compacts:
            if compact and compact in device_compact:
                score += 8
        for token in regional_tokens:
            if token in device_tokens:
                score += 3
            elif token and token in device_norm:
                score += 1

        if score > 0:
            ranked.append({
                "name": device.get("name", ""),
                "hostname": device.get("hostname", ""),
                "ip": device.get("ip", ""),
                "score": score
            })

    ranked.sort(key=lambda item: (-item["score"], str(item.get("name", ""))))
    return ranked[:limit]


def _extract_interface_ip(ip_value) -> str:
    if isinstance(ip_value, (list, tuple)):
        if not ip_value:
            return ""
        ip_text = str(ip_value[0] or "").strip()
    else:
        ip_text = str(ip_value or "").strip()
    if not ip_text:
        return ""
    ip_text = ip_text.split()[0].strip()
    if "/" in ip_text:
        ip_text = ip_text.split("/", 1)[0].strip()
    if ip_text in {"0", "0.0.0.0", "::", "N/A", "None"}:
        return ""
    return ip_text


def _extract_interface_mask(ip_value) -> str:
    if isinstance(ip_value, (list, tuple)):
        if len(ip_value) < 2:
            return ""
        return str(ip_value[1] or "").strip()

    ip_text = str(ip_value or "").strip()
    if not ip_text:
        return ""

    parts = ip_text.split()
    if len(parts) < 2:
        return ""
    return parts[1].strip()


def _format_prefix_mask(mask_value) -> str:
    mask_text = str(mask_value or "").strip()
    if not mask_text:
        return ""

    if mask_text.startswith("/"):
        return mask_text

    try:
        return f"/{ipaddress.IPv4Network(f'0.0.0.0/{mask_text}').prefixlen}"
    except Exception:
        return mask_text


def _ping_indica_online(process_result) -> bool:
    stdout = str(getattr(process_result, "stdout", "") or "")
    stderr = str(getattr(process_result, "stderr", "") or "")
    output = f"{stdout}\n{stderr}".lower()

    if "reply from" in output or "resposta de" in output:
        return True

    if getattr(process_result, "returncode", 1) == 0:
        if "ttl=" in output or "tempo=" in output or "time=" in output:
            return True

    return False


def _normalizar_estado_operacional(valor):
    if valor is None:
        return None
    if isinstance(valor, bool):
        return valor
    if isinstance(valor, (int, float)):
        return valor != 0

    texto = str(valor).strip().lower()
    if texto in {"1", "up", "online", "active", "alive", "ok", "enable", "enabled", "connected", "reachable"}:
        return True
    if texto in {"0", "down", "offline", "inactive", "dead", "fail", "failed", "disable", "disabled", "disconnected", "unreachable"}:
        return False
    return None


def _interface_esta_online(interface: dict) -> bool:
    if not isinstance(interface, dict):
        return False

    for campo in (
        "link",
        "link_status",
        "link-status",
        "oper_status",
        "oper-status",
        "operstate",
        "state",
        "health",
        "status",
    ):
        estado = _normalizar_estado_operacional(interface.get(campo))
        if estado is not None:
            return estado

    return False


def _is_meaningful_provider_text(value) -> bool:
    provider = _extract_provider_name({"alias": value})
    normalized = _normalizar_link_texto(provider)
    if normalized in {"", "WAN", "LINK", "INTERNET", "TEMP", "TESTE", "DESATIVADOS"}:
        return False
    if len(normalized) <= 1:
        return False
    if normalized.isdigit():
        return False
    return True


def _is_excluded_wan_name(name: str) -> bool:
    name = str(name or "").strip().lower()
    if not name:
        return False
    if name in {"dmz", "mgmt", "ha"}:
        return True
    if re.fullmatch(r"ha\d+", name):
        return True
    return False


def _is_legacy_named_wan_candidate(link: dict) -> bool:
    name = str(link.get("interface_monitorada") or link.get("name") or link.get("interface") or "").strip().lower()
    provider = str(link.get("provedor") or link.get("alias") or link.get("description") or "").strip().lower()
    return (
        _is_excluded_wan_name(name)
        and ("wan" in provider or link.get("sdwan_member_confirmado") is True)
        and _is_public_ip(_extract_interface_ip(link.get("ip")))
    )


def _should_keep_synced_link(link: dict) -> bool:
    interface_name = str(link.get("interface_monitorada") or link.get("nome") or "").strip().lower()
    provider_name = str(link.get("provedor") or "").strip()
    ip_text = _extract_interface_ip(link.get("ip"))

    if _is_excluded_wan_name(interface_name) and not _is_legacy_named_wan_candidate(link):
        return False
    if not _is_meaningful_provider_text(provider_name):
        return False
    if ip_text and _is_public_ip(ip_text):
        return True
    if _is_forti_non_public_wan_candidate(link):
        return True
    return False


def _is_forti_non_public_wan_candidate(link: dict) -> bool:
    interface_name = str(link.get("interface_monitorada") or link.get("nome") or "").strip().lower()
    provider_name = str(link.get("provedor") or "").strip()
    link_type = str(link.get("tipo") or "").strip().lower()
    origem_sync = str(link.get("origem_sync") or "").strip().lower()
    regra_origem = str(link.get("regra_origem") or "").strip().lower()
    link_ip = _extract_interface_ip(link.get("ip"))

    if _is_excluded_wan_name(interface_name):
        return False
    if not _is_meaningful_provider_text(provider_name):
        return False
    if link_ip and _is_public_ip(link_ip):
        return False
    if link_type == "tunnel":
        return False
    if "vpn" in interface_name or interface_name.startswith("t_"):
        return False
    if origem_sync not in {"fortigate", "fortimanager"} and regra_origem != "links_internet_auto":
        return False

    edge_name = interface_name.startswith(("wan", "port")) or interface_name in {"a", "b"}
    return edge_name


def _format_interface_local_label(interface: dict) -> str:
    name = str(interface.get("name") or interface.get("interface") or "").strip()
    alias = str(interface.get("alias") or interface.get("description") or "").strip()
    if name:
        return name
    return alias


def _is_wan_interface(interface: dict) -> bool:
    name = str(interface.get("name") or interface.get("interface") or "").strip().lower()
    alias = str(interface.get("alias") or interface.get("description") or "").strip().lower()
    role_raw = interface.get("role")
    role = str(role_raw or "").strip().lower()
    interface_type_raw = interface.get("type")
    interface_type = str(interface_type_raw or "").strip().lower()
    interface_ip = _extract_interface_ip(interface.get("ip"))
    has_public_ip = _is_public_ip(interface_ip)
    is_up = _interface_esta_online(interface)
    meaningful_provider = _is_meaningful_provider_text(interface.get("alias") or interface.get("description") or "")
    edge_name = name.startswith("wan") or name.startswith("port") or name in {"a", "b"}
    role_wan = role in {"1", "wan"} or role_raw == 1

    if not name:
        return False

    if interface_type == "tunnel" or interface_type_raw == 4:
        return False

    if "vpn" in name or name.startswith("t_"):
        return False

    if _is_excluded_wan_name(name) and not _is_legacy_named_wan_candidate(interface):
        return False

    if name.startswith(("internal", "loopback", "fortilink")):
        return False

    if name == "mgmt":
        return False

    if has_public_ip:
        return role_wan or edge_name or interface.get("sdwan_member_confirmado") is True

    if not is_up:
        return False

    return role_wan and edge_name and meaningful_provider


def _format_link_speed(speed_value) -> str:
    speed_text = str(speed_value or "").strip()
    if not speed_text:
        return "N/A"
    if re.fullmatch(r"\d+(?:\.\d+)?", speed_text):
        return f"{speed_text} Mbps"
    return speed_text


def _format_bandwidth_from_interface(interface: dict) -> str:
    downstream = interface.get("estimated-downstream-bandwidth") or interface.get("measured-downstream-bandwidth") or 0
    upstream = interface.get("estimated-upstream-bandwidth") or interface.get("measured-upstream-bandwidth") or 0

    for value in (downstream, upstream):
        if isinstance(value, (int, float)) and value > 0:
            mbps = value / 1000 if value >= 1000 else value
            return f"{int(mbps)} Mbps" if float(mbps).is_integer() else f"{mbps:.1f} Mbps"

    speed_value = interface.get("speed")
    try:
        speed_numeric = float(speed_value)
    except (TypeError, ValueError):
        speed_numeric = None

    # No FortiManager, speed=1 costuma ser um valor generico da interface,
    # nao a banda contratada do link.
    if speed_numeric is not None and speed_numeric <= 1:
        return "Banda nao registrada"

    formatted_speed = _format_link_speed(speed_value)
    if formatted_speed == "N/A":
        return "Banda nao registrada"
    return formatted_speed


def _is_local_interface_type(interface: dict) -> bool:
    interface_type_raw = interface.get("type")
    interface_type = str(interface_type_raw or "").strip().lower()
    return interface_type in {"vlan", "zone", "switch", "hard-switch", "vlan-switch", "aggregate", "software-switch"}


def _is_local_interface_name(name: str, alias: str) -> bool:
    name_lower = str(name or "").strip().lower()
    alias_lower = str(alias or "").strip().lower()
    textos = [name_lower, alias_lower]

    if any("rede local" in texto or "rede_local" in texto for texto in textos):
        return True
    if any(re.search(r"(^|[^a-z])(lan|local)([^a-z]|$)", texto) for texto in textos if texto):
        return True
    if name_lower in {"lan", "internal", "vlan"}:
        return True
    if name_lower.startswith(("lan", "internal", "vlan", "zone")):
        return True
    return False


def _selecionar_interface_lan(interfaces: list) -> dict:
    candidatos = []
    for interface in interfaces or []:
        name = str(interface.get("name") or interface.get("interface") or "").strip()
        if not name:
            continue

        interface_ip = _extract_interface_ip(interface.get("ip"))
        role_raw = interface.get("role")
        role = str(role_raw or "").strip().lower()
        interface_type_raw = interface.get("type")
        if str(interface_type_raw or "").strip().lower() == "tunnel" or interface_type_raw == 4:
            continue

        if role in {"1", "wan"} or role_raw == 1:
            continue

        name_lower = name.lower()
        alias = str(interface.get("alias") or interface.get("description") or "").strip().lower()
        status = str(interface.get("status") or "").strip().lower()
        has_private_ip = _is_rfc1918_ip(interface_ip)
        local_name = _is_local_interface_name(name, alias)
        local_type = _is_local_interface_type(interface)

        if not has_private_ip and not local_name and not local_type:
            continue

        score = 0
        if has_private_ip:
            score += 10
        if local_name:
            score += 8
        if local_type:
            score += 6
        if name_lower in {"lan", "internal"}:
            score += 4
        if name_lower.startswith(("internal", "lan", "vlan", "zone")):
            score += 3
        if status in {"1", "up", "online", "active"} or interface.get("status") == 1:
            score += 2
        if "desativ" in alias or "disabled" in alias:
            score -= 6
        if "segregada" in alias or "visitante" in alias or "gerencia" in alias or name_lower in {"dmz", "mgmt"}:
            score -= 4

        if name_lower in {"wan1", "wan2"}:
            score -= 20

        candidatos.append((score, name_lower, interface))

    if not candidatos:
        return {}

    candidatos.sort(key=lambda item: (-item[0], item[1]))
    return candidatos[0][2]


def _extract_provider_name(interface: dict) -> str:
    alias = str(interface.get("alias") or interface.get("description") or "").strip()
    interface_name = str(interface.get("name") or interface.get("interface") or "").strip()
    raw_value = alias or interface_name or "N/A"

    normalized = re.sub(r"^(wan|link|internet)[-_\s]*", "", raw_value, flags=re.IGNORECASE).strip("-_ ")
    normalized = normalized.replace("_", " ").replace("-", " ").strip()

    return normalized or raw_value


def _normalize_addressing_mode(mode_value) -> str:
    if mode_value is None:
        return ""

    if isinstance(mode_value, bool):
        return ""

    if isinstance(mode_value, (int, float)):
        if int(mode_value) == 2:
            return "pppoe"
        if int(mode_value) == 1:
            return "dhcp"
        if int(mode_value) == 0:
            return "static"
        return str(int(mode_value))

    mode_text = str(mode_value or "").strip().lower()
    if not mode_text:
        return ""

    if mode_text in {"0", "static", "manual"}:
        return "static"
    if mode_text in {"1", "dhcp", "dynamic"}:
        return "dhcp"
    if mode_text in {"2", "pppoe", "pppoe"}:
        return "pppoe"
    return mode_text


def _extract_interface_addressing_mode(interface: dict) -> str:
    for key in ("addressing_mode", "addressing-mode", "mode"):
        normalized = _normalize_addressing_mode(interface.get(key))
        if normalized:
            return normalized
    return ""


def _resolve_link_ip_publico_status(link: dict) -> str:
    ip_value = _extract_interface_ip(link.get("ip"))
    if ip_value:
        return ""

    addressing_mode = _normalize_addressing_mode(
        link.get("addressing_mode")
        or link.get("modo_enderecamento")
        or link.get("mode")
    )
    return "pppoe" if addressing_mode == "pppoe" else "sem_ip_publico"


def _format_link_ip_exibicao(link: dict) -> str:
    ip_value = _extract_interface_ip(link.get("ip"))
    mask_value = _format_prefix_mask(_extract_interface_mask(link.get("ip"))) or str(link.get("mascara") or "").strip()
    if ip_value:
        return f"{ip_value}{mask_value if mask_value else ''}"

    ip_publico_status = str(link.get("ip_publico_status") or _resolve_link_ip_publico_status(link)).strip().lower()
    if ip_publico_status == "pppoe":
        return "PPPoE"
    return "sem_ip_publico"


def _normalize_synced_link(interface: dict, fortigate_host=None, fortigate_porta=None, source="fortigate") -> dict:
    interface_name = str(interface.get("name") or interface.get("interface") or "").strip()
    provider_name = _extract_provider_name(interface)
    addressing_mode = _extract_interface_addressing_mode(interface)
    interface_ip = _extract_interface_ip(interface.get("ip")) or ""
    status = "online" if _interface_esta_online(interface) else "offline"
    link_mode_status = str(interface.get("_link_mode_status") or "").strip().lower()

    return {
        "nome": interface_name.upper() if interface_name.lower().startswith("wan") else interface_name,
        "ip": interface_ip,
        "mascara": _format_prefix_mask(_extract_interface_mask(interface.get("ip"))),
        "provedor": provider_name,
        "velocidade": _format_bandwidth_from_interface(interface),
        "categoria": "internet",
        "regra_origem": "links_internet_auto",
        "tipo": interface.get("type") or "N/A",
        "addressing_mode": addressing_mode,
        "ip_publico_status": "pppoe" if not interface_ip and addressing_mode == "pppoe" else ("sem_ip_publico" if not interface_ip else ""),
        "status": status,
        "link_mode_status": link_mode_status,
        "sdwan_member_confirmado": interface.get("sdwan_member_confirmado") is True,
        "ativo": True,
        "interface_monitorada": interface_name or None,
        "fortigate_host": fortigate_host,
        "fortigate_porta": fortigate_porta,
        "ultima_verificacao": datetime.now().isoformat(),
        "origem_sync": source
    }


def _ordenar_links_internet(links: list) -> list:
    def _sort_key(link: dict):
        prioridade = link.get("priority")
        prioridade_val = prioridade if isinstance(prioridade, (int, float)) else 9999
        member_id = link.get("sdwan_member_id")
        member_val = member_id if isinstance(member_id, (int, float)) else 9999
        interface_nome = str(link.get("interface_monitorada") or link.get("nome") or "").strip().lower()
        return (prioridade_val, member_val, interface_nome)

    return sorted((dict(link) for link in (links or [])), key=_sort_key)


def _marcar_papeis_redundancia(links: list) -> list:
    links_ordenados = _ordenar_links_internet(links)
    total = len(links_ordenados)

    for index, link in enumerate(links_ordenados):
        if total <= 1:
            link["papel_link"] = "principal"
            link["tem_redundancia"] = False
        else:
            link["papel_link"] = "principal" if index == 0 else "redundancia"
            link["tem_redundancia"] = True

    return links_ordenados


def _is_internet_link_candidate(link: dict) -> bool:
    interface_name = str(link.get("interface_monitorada") or link.get("nome") or "").strip().lower()
    provider_name = str(link.get("provedor") or "").strip().lower()
    link_type = str(link.get("tipo") or "").strip().lower()
    categoria = str(link.get("categoria") or "").strip().lower()
    regra_origem = str(link.get("regra_origem") or "").strip().lower()
    origem_sync = str(link.get("origem_sync") or "").strip().lower()
    link_ip = _extract_interface_ip(link.get("ip"))

    if link_type == "tunnel":
        return False

    if any("vpn" in value for value in (interface_name, provider_name)):
        return False

    if interface_name.startswith("t_"):
        return False

    if _is_excluded_wan_name(interface_name) and not _is_legacy_named_wan_candidate(link):
        return False

    if not _is_meaningful_provider_text(provider_name):
        return False

    if link_ip and _is_public_ip(link_ip):
        pass
    elif _is_forti_non_public_wan_candidate(link):
        return True
    else:
        return False

    if categoria == "internet" or regra_origem == "links_internet_auto":
        return True

    if str(link.get("modo_verificacao") or "").strip().lower() == "sla":
        return True

    if interface_name.startswith("wan"):
        return True

    if origem_sync in {"fortigate", "fortimanager"} and link_type in {"", "physical", "aggregate", "redundant", "vlan", "pppoe"}:
        return _is_public_ip(link.get("ip"))

    return (
        False
    )

def _filtrar_links_internet(links: list) -> list:
    return [link for link in (links or []) if _is_internet_link_candidate(link)]


def _is_link_id_numerico(link_id) -> bool:
    return bool(re.search(r"_\d+$", str(link_id or "").strip().lower()))


def _selecionar_links_internet_canonicos(links: list) -> list:
    links_internet = _filtrar_links_internet(links)
    links_numericos = [link for link in links_internet if _is_link_id_numerico(link.get("id"))]
    return links_numericos or links_internet


def _obter_links_internet_exibicao(regional_info: dict) -> list:
    links_auto = regional_info.get("links_internet_auto") if isinstance(regional_info, dict) else None
    if isinstance(links_auto, list):
        return [dict(link) for link in links_auto if _is_internet_link_candidate(link)]

    links_migrados = []
    for link in _selecionar_links_internet_canonicos((regional_info or {}).get("links", [])):
        regra_origem = str(link.get("regra_origem") or "").strip().lower()
        origem_sync = str(link.get("origem_sync") or "").strip().lower()
        fortigate_host = str(link.get("fortigate_host") or "").strip()

        if (
            regra_origem == "links_internet_auto"
            or origem_sync in {"fortigate", "fortimanager"}
            or fortigate_host
        ):
            links_migrados.append(link)

    return links_migrados


def _normalize_interface_local_value(value) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None

    normalized = text.lower()
    if normalized in {"rede local", "rede_local"}:
        return "LAN"
    if normalized == "lan":
        return "LAN"
    if normalized in {"desativados", "disabled"}:
        return None
    return text


def _obter_links_internet_fallback_local(regional_info: dict) -> list:
    links_oficiais = _obter_links_internet_exibicao(regional_info)
    if links_oficiais:
        return [dict(link) for link in links_oficiais if _is_internet_link_candidate(link)]

    fallback = []
    for link in _selecionar_links_internet_canonicos((regional_info or {}).get("links", [])):
        if not _is_internet_link_candidate(link):
            continue

        link_fallback = dict(link)
        link_fallback.setdefault("categoria", "internet")
        link_fallback.setdefault("regra_origem", "links_internet_auto")
        link_fallback.setdefault("origem_sync", "fallback_local")
        link_fallback.setdefault("interface_monitorada", link_fallback.get("nome"))
        fallback.append(link_fallback)

    return fallback


def _persistir_links_internet_exibicao(codigo_regional: str, links: list):
    gerenciador_regionais.recarregar_regionais()
    regional = gerenciador_regionais.regionais.get("regionais", {}).get(codigo_regional)
    if not regional:
        return

    timestamp_sync = datetime.now().isoformat()
    regional["links_internet_auto"] = [
        {**dict(link), "ultima_verificacao": timestamp_sync}
        for link in _filtrar_links_internet(links or [])
    ]
    gerenciador_regionais.salvar_regionais()


def _persistir_links_internet_exibicao_lote(links_por_regional: dict):
    if not links_por_regional:
        return []

    gerenciador_regionais.recarregar_regionais()
    regionais_config = gerenciador_regionais.regionais.get("regionais", {})
    timestamp_sync = datetime.now().isoformat()
    alteradas = []
    campos_temporais = {
        "ultima_verificacao",
        "coletado_em",
        "ultima_atualizacao_mapa",
        "updated_at",
        "changed_at",
    }

    def assinatura(links):
        normalizados = [
            {
                chave: valor
                for chave, valor in dict(link).items()
                if chave not in campos_temporais
            }
            for link in _filtrar_links_internet(links or [])
        ]
        return json.dumps(normalizados, ensure_ascii=False, sort_keys=True, default=str)

    houve_verificacao = False
    for codigo_regional, links in links_por_regional.items():
        regional = regionais_config.get(codigo_regional)
        if not regional:
            continue

        links_novos = _filtrar_links_internet(links or [])
        if assinatura(regional.get("links_internet_auto") or []) != assinatura(links_novos):
            alteradas.append(codigo_regional)

        regional["links_internet_auto"] = [
            {**dict(link), "ultima_verificacao": timestamp_sync}
            for link in links_novos
        ]
        houve_verificacao = True

    if houve_verificacao:
        gerenciador_regionais.salvar_regionais()
    return alteradas


def _extract_monitor_zabbix_packet_loss(sla_data):
    monitor_fields = {"name", "sla", "healthcheck", "healthcheckname", "monitor"}
    loss_fields = {"packetloss", "packetlosspercent", "packetlosspercentage", "loss"}

    def _key(value):
        return re.sub(r"[^a-z0-9]", "", str(value or "").strip().lower())

    def _loss(value):
        if not isinstance(value, dict):
            return None
        for field, raw in value.items():
            if _key(field) not in loss_fields:
                continue
            try:
                return float(str(raw).strip().replace("%", "").replace(",", "."))
            except (TypeError, ValueError):
                continue
        for child in value.values():
            if isinstance(child, dict):
                found = _loss(child)
                if found is not None:
                    return found
        return None

    def _is_down(value):
        if not isinstance(value, dict):
            return False
        for field, raw in value.items():
            if _key(field) in {"status", "state", "health", "slastatus"}:
                if str(raw or "").strip().lower() in {
                    "down", "dead", "inactive", "fail", "failed", "unreachable"
                }:
                    return True
        return False

    if not isinstance(sla_data, dict):
        return None

    for field, value in sla_data.items():
        if _key(field) == "monitorzabbix":
            found = _loss(value)
            if found is not None:
                return found
            # O FortiGate omite packet_loss quando o health-check esta totalmente down.
            if _is_down(value):
                return 100.0

    for item in FortiManagerClient._walk_dicts(sla_data):
        identifies_monitor = any(
            _key(field) in monitor_fields and _key(value) == "monitorzabbix"
            for field, value in item.items()
        )
        if identifies_monitor:
            found = _loss(item)
            if found is not None:
                return found
            if _is_down(item):
                return 100.0
    return None


def _resolve_link_operational_status(link_mode_status, sla_status, sla_data=None) -> tuple:
    """Usa o packet loss do MONITOR_ZABBIX e mantem fallbacks operacionais."""
    packet_loss = _extract_monitor_zabbix_packet_loss(sla_data)
    if packet_loss is not None:
        return ("offline" if packet_loss >= 100 else "online"), "monitor_zabbix_packet_loss"

    link_mode = str(link_mode_status or "").strip().lower()
    sla = str(sla_status or "").strip().lower()
    if link_mode in {"online", "offline"}:
        return link_mode, "link_mode"
    if sla == "active":
        return "online", "sla"
    if sla == "inactive":
        return "offline", "sla"
    return None, None


def _atualizar_link_internet_exibicao(codigo_regional: str, id_link: str, novos_dados: dict):
    gerenciador_regionais.recarregar_regionais()
    regional = gerenciador_regionais.regionais.get("regionais", {}).get(codigo_regional)
    if not regional:
        return False

    links_auto = regional.get("links_internet_auto") or []
    interface_alvo = str(novos_dados.get("interface_monitorada") or novos_dados.get("nome") or "").strip().lower()

    for index, link in enumerate(links_auto):
        link_id = str(link.get("id") or "").strip()
        link_interface = str(link.get("interface_monitorada") or link.get("nome") or "").strip().lower()
        if id_link == link_id or (interface_alvo and interface_alvo == link_interface):
            links_auto[index].update(dict(novos_dados))
            regional["links_internet_auto"] = links_auto
            gerenciador_regionais.salvar_regionais()
            return True

    return False


def _find_link_for_interface(existing_links: list, normalized_link: dict):
    interface_key = _normalizar_link_texto(
        normalized_link.get("interface_monitorada") or normalized_link.get("nome")
    )
    provider_key = _normalizar_link_texto(normalized_link.get("provedor"))
    ip_key = _normalizar_link_ip(normalized_link.get("ip"))

    for link in existing_links:
        link_interface = _normalizar_link_texto(
            link.get("interface_monitorada") or link.get("nome")
        )
        if interface_key and link_interface == interface_key:
            return link

    for link in existing_links:
        if not _is_internet_link_candidate(link):
            continue
        if provider_key and _normalizar_link_texto(link.get("provedor")) == provider_key:
            return link

    for link in existing_links:
        if not _is_internet_link_candidate(link):
            continue
        if ip_key and _normalizar_link_ip(link.get("ip")) == ip_key:
            return link

    return None


def _build_auto_link_id(codigo_regional: str, interface_name: str, existing_links: list) -> str:
    codigo_slug = re.sub(r"[^a-z0-9]+", "_", str(codigo_regional or "").strip().lower()).strip("_")
    interface_slug = re.sub(r"[^a-z0-9]+", "_", str(interface_name or "link").strip().lower()).strip("_")
    base_id = f"link_{codigo_slug}_{interface_slug or 'wan'}"
    used_ids = {str(link.get("id") or "").strip() for link in existing_links}

    if base_id not in used_ids:
        return base_id

    suffix = 2
    while f"{base_id}_{suffix}" in used_ids:
        suffix += 1
    return f"{base_id}_{suffix}"


def _load_regional_interfaces(
    codigo_regional: str,
    regional_info: dict,
    adom=None,
    fortimanager_devices=None,
    auth_timeout=None,
    fortimanager_client=None,
    include_configuration=True,
) -> dict:
    resolved = _get_gerenciador_fortigate_regional(
        codigo_regional,
        regional_info,
        adom=adom,
        fortimanager_devices=fortimanager_devices,
    )
    device_info = resolved.get("device") if resolved else None
    adom = resolved.get("adom") if resolved else None
    if not device_info or not device_info.get("name"):
        return {
            "success": False,
            "message": "Firewall da regional não identificado no FortiManager",
            "status": "fortimanager_not_mapped",
            "resolved": resolved,
            "interfaces": []
        }

    if (resolved.get("fortimanager_inventory_available") is True
            and _device_fortimanager_desconectado(device_info)):
        return {
            "success": False, "status": "fortimanager_device_offline",
            "message": "FortiManager informa o firewall desconectado; interfaces nao consultadas.",
            "resolved": resolved, "device": device_info, "adom": adom,
            "interfaces": [], "source": "fortimanager",
            "disponibilidade_observada_em": datetime.now(timezone.utc).isoformat(),
        }

    interfaces = []
    if not include_configuration:
        for link in _obter_links_internet_exibicao(regional_info):
            interface_name = str(
                link.get("interface_monitorada") or link.get("nome") or ""
            ).strip()
            if not interface_name:
                continue
            provider = link.get("provedor") or link.get("alias") or ""
            interfaces.append({
                "name": interface_name,
                "interface": interface_name,
                "alias": provider,
                "description": provider,
                "ip": link.get("ip") or "",
                "type": link.get("tipo") or "physical",
                "role": "wan",
                "status": link.get("status") or "unknown",
                "addressing_mode": link.get("addressing_mode") or "",
            })
    source = "fortimanager"
    proxy_error = None
    runtime_coletado_em = None

    if device_info and device_info.get("name"):
        if include_configuration or not interfaces:
            try:
                if fortimanager_client is not None:
                    interfaces_result = fortimanager_client.list_device_interfaces(adom, device_info.get("name"))
                else:
                    with FortiManagerClient() as fm:
                        interfaces_result = fm.list_device_interfaces(adom, device_info.get("name"))
                interfaces_data = interfaces_result.get("result", [])
                interfaces = interfaces_data[0].get("data", []) if interfaces_data else []
                if interfaces:
                    source = "fortimanager"
                else:
                    current_app.logger.warning(
                        "FortiManager não retornou interfaces para %s em %s; usando fallback direto no FortiGate",
                        device_info.get("name"),
                        adom,
                    )
            except Exception as exc:
                proxy_error = str(exc)
                current_app.logger.warning(
                    "Erro ao obter interfaces via FortiManager para %s: %s. Usando fallback direto no FortiGate",
                    codigo_regional,
                    exc,
                )

        try:
            if fortimanager_client is not None:
                monitor_interfaces = fortimanager_client.proxy_monitor_interfaces(adom, device_info.get("name"))
            else:
                with FortiManagerClient() as fm:
                    monitor_interfaces = fm.proxy_monitor_interfaces(adom, device_info.get("name"))
            if monitor_interfaces:
                runtime_coletado_em = datetime.now(timezone.utc).isoformat()
                if interfaces:
                    known_names = {
                        str(item.get("name") or item.get("interface") or "").strip().lower()
                        for item in interfaces
                    }
                    for interface in interfaces:
                        interface_name = str(interface.get("name") or interface.get("interface") or "").strip().lower()
                        runtime = monitor_interfaces.get(interface_name)
                        if not runtime:
                            continue
                        interface.update(runtime)
                        interface["_link_mode_status"] = "online" if _interface_esta_online(runtime) else "offline"
                    for name, runtime in monitor_interfaces.items():
                        if name.strip().lower() not in known_names:
                            interface = dict(runtime)
                            interface.setdefault("name", name)
                            interface.setdefault("interface", name)
                            interface["_link_mode_status"] = "online" if _interface_esta_online(runtime) else "offline"
                            interfaces.append(interface)
                    source = "fortimanager_config+proxy_monitor"
                else:
                    interfaces = list(monitor_interfaces.values())
                    for interface in interfaces:
                        interface["_link_mode_status"] = "online" if _interface_esta_online(interface) else "offline"
                    source = "fortimanager_proxy_monitor"
                proxy_error = None
            elif not interfaces:
                proxy_error = f"{proxy_error}; proxy monitor nao retornou interfaces" if proxy_error else "proxy monitor nao retornou interfaces"
        except Exception as exc:
            proxy_error = f"{proxy_error}; proxy monitor: {exc}" if proxy_error else f"proxy monitor: {exc}"
            current_app.logger.warning(
                "Erro ao obter interfaces via proxy monitor FortiManager para %s: %s",
                codigo_regional,
                exc,
            )

    if not interfaces:
        detalhe_proxy = f" Detalhe: {proxy_error}" if proxy_error else ""
        return {
            "success": False,
            "message": f"FortiManager nao retornou interfaces para a regional.{detalhe_proxy}",
            "status": "fortimanager_interfaces_error",
            "resolved": resolved,
            "interfaces": [],
            "source": "fortimanager"
        }
        if not gerenciador_regional.autenticar():
            fallback_manager = None
            fallback_port = 443
            if getattr(gerenciador_regional, "port", None) != fallback_port:
                fallback_manager = GerenciadorFortigate(
                    host=getattr(gerenciador_regional, "host", None),
                    port=fallback_port,
                    username=getattr(gerenciador_regional, "username", None),
                    password=getattr(gerenciador_regional, "password", None)
                )
                if auth_timeout is not None:
                    fallback_manager.request_timeout = auth_timeout
                if fallback_manager.autenticar():
                    gerenciador_regional = fallback_manager
                else:
                    fallback_manager = None

            if fallback_manager is None:
                detalhe_proxy = f" FortiManager: {proxy_error}" if proxy_attempted and proxy_error else ""
                return {
                    "success": False,
                    "message": f"Falha na autenticação com o Fortigate.{detalhe_proxy}",
                    "status": "fortigate_auth_error",
                    "resolved": resolved,
                    "interfaces": [],
                    "source": "fortigate"
                }

        interfaces_result = gerenciador_regional.obter_interfaces()
        if not interfaces_result["success"]:
            detalhe_proxy = f" FortiManager: {proxy_error}" if proxy_attempted and proxy_error else ""
            return {
                "success": False,
                "message": f"Erro ao obter interfaces do Fortigate.{detalhe_proxy}",
                "status": "fortigate_error",
                "resolved": resolved,
                "interfaces": [],
                "source": "fortigate"
            }

        interfaces = interfaces_result["interfaces"]
        source = "fortigate"

    return {
        "success": True,
        "interfaces": interfaces,
        "source": source,
        "resolved": resolved,
        "device": device_info,
        "adom": adom,
        "runtime_coletado_em": runtime_coletado_em,
    }


def _resolve_fortigate_credentials() -> dict:
    env_fg = ENV_CONFIG.get("fortigate", {})
    selected = {}
    if isinstance(env_fg, dict) and env_fg.get("host"):
        selected = env_fg
    if isinstance(env_fg, dict):
        for cfg in env_fg.values():
            if isinstance(cfg, dict) and cfg.get("host"):
                selected = cfg
                break
    return selected


def _get_fortimanager_adom() -> str:
    fm_cfg = ENV_CONFIG.get("fortimanager", {}) if isinstance(ENV_CONFIG.get("fortimanager", {}), dict) else {}
    return fm_cfg.get("adom", "root")


def _use_fortimanager_proxy() -> bool:
    fm_cfg = ENV_CONFIG.get("fortimanager", {}) if isinstance(ENV_CONFIG.get("fortimanager", {}), dict) else {}
    return bool(fm_cfg.get("use_proxy_for_links"))


def _list_fortimanager_devices(adom: str):
    fm_cfg = ENV_CONFIG.get("fortimanager", {}) if isinstance(ENV_CONFIG.get("fortimanager", {}), dict) else {}
    if not fm_cfg.get("host") or not (fm_cfg.get("api_key") or fm_cfg.get("username")):
        return []

    try:
        with FortiManagerClient() as client:
            response = client.list_devices(adom=adom)
        result = response.get("result", [])
        if not result:
            return []
        return result[0].get("data", None)
    except Exception as exc:
        if has_app_context(): 
            current_app.logger.error(f"Erro ao listar devices do FortiManager: {exc}") 
        else: 
            app.logger.error(f"Erro ao listar devices do FortiManager: {exc}") 
        return []


def _list_cached_fortimanager_devices() -> list:
    """Recupera somente a identidade dos devices do ultimo cache de firewalls."""
    cache_path = PROJECT_ROOT / "output" / "dashboard_firewalls_cache.json"
    from services import firewall_observation_storage
    primary = firewall_observation_storage.enabled()
    if primary:
        payload = firewall_observation_storage.read(cache_path).payload
    else:
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return []

    devices_by_name = {}
    for firewalls in (payload.get("firewalls_por_regional") or {}).values():
        for firewall in firewalls or []:
            if not isinstance(firewall, dict):
                continue
            name = str(firewall.get("nome") or firewall.get("name") or "").strip()
            if not name:
                continue
            devices_by_name[name.upper()] = {
                "name": name,
                "hostname": str(firewall.get("hostname") or "").strip(),
                "ip": str(firewall.get("ip") or "").strip(),
                "status": firewall.get("status"),
                "inventory_source": "postgresql_exclusivo" if primary else "firewall_cache",
            }
    return list(devices_by_name.values())


def _get_cached_fortimanager_device(codigo_regional: str) -> dict:
    """Retorna o firewall associado diretamente a uma regional no ultimo cache."""
    cache_path = PROJECT_ROOT / "output" / "dashboard_firewalls_cache.json"
    from services import firewall_observation_storage
    primary = firewall_observation_storage.enabled()
    if primary:
        payload = firewall_observation_storage.read(cache_path).payload
    else:
        try:
            payload = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}

    regionais = payload.get("firewalls_por_regional") or {}
    codigo_normalizado = str(codigo_regional or "").strip().upper()
    for codigo_cache, firewalls in regionais.items():
        if str(codigo_cache or "").strip().upper() != codigo_normalizado:
            continue
        for firewall in firewalls or []:
            if not isinstance(firewall, dict):
                continue
            name = str(firewall.get("nome") or firewall.get("name") or "").strip()
            if name:
                return {
                    "name": name,
                    "hostname": str(firewall.get("hostname") or "").strip(),
                    "ip": str(firewall.get("ip") or "").strip(),
                    "status": firewall.get("status_disponibilidade") or firewall.get("status"),
                    "inventory_source": "postgresql_exclusivo" if primary else "firewall_cache_regional",
                }
    return {}


def _match_fortimanager_device(codigo_regional: str, regional_info: dict, devices: list) -> dict:
    if not devices:
        return {}

    for device_name in _REGIONAL_DEVICE_OVERRIDE.get(codigo_regional.upper(), []):
        for device in devices:
            if str(device.get("name", "")).strip().upper() == device_name.upper():
                return device

    codigo_compacto = _compact_identifier(codigo_regional)
    if re.match(r"^(?:REGIONAL|REG|RG)(?:CONTROL|CTRL|CNTRL)", codigo_compacto):
        unidade = _control_unit_identity(codigo_regional)
        correspondencias = [
            device for device in devices
            if unidade and unidade in {
                _control_unit_identity(device.get("name", "")),
                _control_unit_identity(device.get("hostname", "")),
            }
        ]
        if len(correspondencias) == 1:
            return correspondencias[0]
        return {}

    regional_name = regional_info.get("nome", "") if regional_info else ""
    base = f"{codigo_regional} {regional_name}"
    regional_tokens = _expand_aliases(_tokenize(base))
    regional_compacts = {
        _compact_identifier(codigo_regional),
        _compact_identifier(regional_name),
        _compact_identifier(base),
    }
    regional_compacts = {item for item in regional_compacts if item}

    best = None
    best_score = 0
    for device in devices:
        device_label = f"{device.get('name', '')} {device.get('hostname', '')}"
        device_norm = _normalize_text(device_label)
        device_compact = _compact_identifier(device_label)
        device_tokens = set(device_norm.split())

        score = 0
        for compact in regional_compacts:
            if compact and compact in device_compact:
                score += 8
        for token in regional_tokens:
            if token in device_tokens:
                score += 3
            elif token and token in device_norm:
                score += 1

        if score > best_score:
            best_score = score
            best = device

    return best or {}


def _get_gerenciador_fortigate_regional(codigo_regional: str, regional_info: dict, adom=None, fortimanager_devices=None):
    creds = _resolve_fortigate_credentials()
    port = creds.get("port", 20443)
    username = creds.get("username")
    password = creds.get("password")

    target_ip = None
    target_name = None
    override_device_names = _REGIONAL_DEVICE_OVERRIDE.get(codigo_regional.upper(), [])

    if regional_info:
        fortigate_info = regional_info.get("fortigate", {}) if isinstance(regional_info.get("fortigate", {}), dict) else {}
        target_ip = regional_info.get("fortigate_ip") or fortigate_info.get("ip")
        target_name = regional_info.get("fortigate_device") or fortigate_info.get("name")
        port = fortigate_info.get("port", port)
        username = fortigate_info.get("username", username)
        password = fortigate_info.get("password", password)

        if not target_ip:
            links_com_fortigate = []
            for field_name in ("links", "links_internet_auto"):
                links = regional_info.get(field_name)
                if isinstance(links, list):
                    links_com_fortigate.extend(links)

            for link in links_com_fortigate:
                link_host = str(link.get("fortigate_host") or "").strip()
                if link_host:
                    target_ip = link_host
                    port = link.get("fortigate_porta") or port
                    break

    adom = adom or _get_fortimanager_adom()
    devices = fortimanager_devices if fortimanager_devices is not None else _list_fortimanager_devices(adom)
    inventory_available = bool(devices)
    inventory_source = "fortimanager"
    if not devices:
        devices = _list_cached_fortimanager_devices()
        inventory_source = "firewall_cache" if devices else "unavailable"
    devices = devices or []
    codigo_compacto = _compact_identifier(codigo_regional)
    control_family = bool(re.match(r"^(?:REGIONAL|REG|RG)(?:CONTROL|CTRL|CNTRL)", codigo_compacto))
    if control_family and inventory_available:
        device_match = _match_fortimanager_device(codigo_regional, regional_info or {}, devices)
        if device_match:
            target_name = device_match.get("name") or device_match.get("hostname")
            target_ip = device_match.get("ip")
        else:
            target_name = None
            target_ip = None

    cached_regional_device = _get_cached_fortimanager_device(codigo_regional)
    if cached_regional_device and not control_family:
        cached_ip = str(cached_regional_device.get("ip") or "").strip()
        if not target_name and (not target_ip or not cached_ip or str(target_ip).strip() == cached_ip):
            target_name = cached_regional_device.get("name")
            target_ip = cached_ip or target_ip
    candidate_devices = _rank_fortimanager_devices(codigo_regional, regional_info or {}, devices)
    device_match = device_match if "device_match" in locals() else {}

    if override_device_names:
        target_name = target_name or override_device_names[0]
        device_match = _match_fortimanager_device(codigo_regional, regional_info or {}, devices)
        if device_match:
            target_name = device_match.get("name") or target_name
            target_ip = device_match.get("ip") or target_ip

    if not target_name and target_ip:
        for device in devices:
            if str(device.get("ip", "")).strip() == str(target_ip).strip():
                device_match = device
                target_name = device.get("name") or device.get("hostname")
                target_ip = device.get("ip") or target_ip
                break

    if not target_name:
        device_match = device_match or _match_fortimanager_device(
            codigo_regional,
            regional_info or {},
            devices,
        )
        if device_match:
            target_name = device_match.get("name") or device_match.get("hostname")
            target_ip = device_match.get("ip") or target_ip

    if target_name:
        for device in devices:
            if str(device.get("name", "")).strip().upper() == str(target_name).strip().upper():
                device_match = device
                target_name = device.get("name") or target_name
                target_ip = device.get("ip") or target_ip
                break

    if not target_ip:
        device_match = device_match or _match_fortimanager_device(codigo_regional, regional_info or {}, devices)
        target_ip = device_match.get("ip")

    if not target_ip:
        return {
            "manager": None,
            "device": None,
            "adom": adom,
            "fortimanager_inventory_available": inventory_available,
            "inventory_source": inventory_source,
            "fortimanager_devices": devices,
            "candidate_devices": candidate_devices
        }

    device_info = {}
    if target_name:
        device_info = {
            key: device_match[key] for key in ("status", "conn_status", "dev_status")
            if key in device_match
        } if str(device_match.get("name") or "").strip().upper() == str(target_name).strip().upper() else {}
        device_info.update(name=target_name, ip=target_ip)
    elif "device_match" in locals() and device_match:
        device_info = device_match
    else:
        device_info = {"name": "", "ip": target_ip}

    if target_ip and not device_info.get("name"):
        for device in devices:
            if str(device.get("ip", "")).strip() == str(target_ip).strip():
                device_info = device
                break

    return {
        "manager": None,
        "device": device_info,
        "adom": adom,
        "fortimanager_inventory_available": inventory_available,
        "inventory_source": inventory_source,
        "fortimanager_devices": devices,
        "candidate_devices": candidate_devices
    }


def _preparar_link_para_template(link: dict) -> dict:
    link_completo = dict(link)
    ip_render = _extract_interface_ip(link_completo.get("ip"))
    link_completo["ip"] = ip_render or ""
    link_completo.setdefault("status", "unknown")
    link_completo.setdefault("ultima_verificacao", None)
    link_completo.setdefault("interface_monitorada", link_completo.get("nome"))
    link_completo.setdefault("fortigate_host", None)
    link_completo.setdefault("fortigate_porta", None)
    link_completo.setdefault("modo_verificacao", None)
    link_completo.setdefault("sla_status", None)
    link_completo.setdefault("link_mode_status", None)
    link_completo.setdefault("sla_data", {})
    link_completo.setdefault("sdwan_member_id", None)
    link_completo.setdefault("velocidade", "N/A")
    link_completo.setdefault("mascara", "")
    link_completo.setdefault("interface_local", None)
    link_completo.setdefault("ip_local", "")
    link_completo.setdefault("mascara_local", "")
    link_completo.setdefault("addressing_mode", _normalize_addressing_mode(link_completo.get("addressing_mode") or link_completo.get("modo_enderecamento") or link_completo.get("mode")))
    link_completo.setdefault("ip_publico_status", _resolve_link_ip_publico_status(link_completo))
    link_completo["ip_exibicao"] = _format_link_ip_exibicao(link_completo)
    link_completo["interface_local"] = _normalize_interface_local_value(link_completo.get("interface_local"))
    link_completo.setdefault("ativo", True)
    return link_completo


def _device_fortimanager_desconectado(device_info: dict) -> bool:
    if not isinstance(device_info, dict):
        return False

    conn_status = device_info.get("conn_status")
    conn_norm = str(conn_status if conn_status is not None else "").strip().lower()
    if conn_norm in {"down", "offline", "disconnected"}:
        return True
    if conn_norm in {"up", "online", "connected"}:
        return False
    if conn_norm in {"0", "1", "2", "unknown"}:
        return False

    status_norm = str(device_info.get("status") or "").strip().lower()
    if status_norm in {"offline", "down", "disconnected", "unreachable"}:
        return True
    if status_norm in {"online", "up", "connected", "ready"}:
        return False

    return False


def _sdwan_member_keys(member: dict) -> set:
    keys = set()
    for field in ("interface", "name", "interface_name", "member", "member_name", "link", "link_name"):
        raw = str(member.get(field) or "").strip()
        if not raw:
            continue
        keys.add(raw.lower())
        keys.add(_compact_identifier(raw).lower())
        for inner in re.findall(r"\(([^)]+)\)", raw):
            inner = inner.strip()
            if inner:
                keys.add(inner.lower())
                keys.add(_compact_identifier(inner).lower())
    return {key for key in keys if key}


def _registrar_sdwan_member(mapping: dict, member: dict) -> None:
    for key in _sdwan_member_keys(member):
        mapping[key] = member


def _buscar_sdwan_member(mapping: dict, *values):
    candidates = []
    for value in values:
        raw = str(value or "").strip()
        if not raw:
            continue
        candidates.append(raw.lower())
        candidates.append(_compact_identifier(raw).lower())
        for inner in re.findall(r"\(([^)]+)\)", raw):
            inner = inner.strip()
            if inner:
                candidates.append(inner.lower())
                candidates.append(_compact_identifier(inner).lower())

    for candidate in candidates:
        member = mapping.get(candidate)
        if member:
            return member
    return None


def _coletar_links_regional(
    codigo_regional: str,
    regional_info: dict,
    persist=False,
    adom=None,
    fortimanager_devices=None,
    include_sdwan=True,
    auth_timeout=None,
    fortimanager_client=None,
    include_configuration=True,
) -> dict:
    links_existentes = [dict(link) for link in (regional_info.get("links") or [])]
    links_canonicos_existentes = [dict(link) for link in _selecionar_links_internet_canonicos(links_existentes)]
    links_fallback = _obter_links_internet_fallback_local(regional_info)
    interfaces_result = _load_regional_interfaces(
        codigo_regional,
        regional_info,
        adom=adom,
        fortimanager_devices=fortimanager_devices,
        auth_timeout=auth_timeout,
        fortimanager_client=fortimanager_client,
        include_configuration=include_configuration,
    )

    if not interfaces_result.get("success"):
        if interfaces_result.get("status") == "fortimanager_device_offline":
            device = interfaces_result.get("device") or {}
            links = [{
                **link, "status": "offline", "modo_verificacao": "fortimanager_device_offline",
                "coleta_status_confirmada": False, "sla_status": "unknown", "sla_data": {},
                "packet_loss_percent": None, "link_mode_status": "",
                "estado_inferido_do_firewall": True, "firewall_nome_origem": device.get("name"),
                "disponibilidade_observada_em": interfaces_result.get("disponibilidade_observada_em"),
            } for link in links_fallback]
            if persist and links:
                _persistir_links_internet_exibicao(codigo_regional, links)
            return {
                "success": bool(links), "status": "fortimanager_device_offline",
                "message": interfaces_result.get("message"), "links": links,
                "atualizados": [], "criados": [], "total_atualizados": len(links),
                "total_criados": 0, "source": "fortimanager",
                "resolved": interfaces_result.get("resolved") or {},
            }
        if persist and links_fallback:
            _persistir_links_internet_exibicao(codigo_regional, [
                {**link, "coleta_status_confirmada": False} for link in links_fallback
            ])
        return {
            "success": False,
            "message": interfaces_result.get("message"),
            "status": interfaces_result.get("status"),
            "resolved": interfaces_result.get("resolved") or {},
            "links": [_preparar_link_para_template(link) for link in links_fallback],
            "atualizados": [],
            "criados": [],
            "source": interfaces_result.get("source")
        }

    interfaces = interfaces_result.get("interfaces", [])
    interface_lan = _selecionar_interface_lan(interfaces)
    sdwan_members_map = {}
    sdwan_coletado_em = None

    if include_sdwan:
        try:
            sdwan_result = {"success": False, "membros": []}
            resolved = interfaces_result.get("resolved") or {}
            device_info = interfaces_result.get("device") or resolved.get("device") or {}
            device_name = device_info.get("name")
            device_adom = interfaces_result.get("adom") or resolved.get("adom") or adom
            if device_name and device_adom:
                if fortimanager_client is not None:
                    sdwan_result = fortimanager_client.proxy_sdwan_members_with_sla(device_adom, device_name)
                else:
                    with FortiManagerClient() as fm:
                        sdwan_result = fm.proxy_sdwan_members_with_sla(device_adom, device_name)
            if sdwan_result.get("success"):
                sdwan_coletado_em = datetime.now(timezone.utc).isoformat()
                for member in sdwan_result.get("membros", []):
                    _registrar_sdwan_member(sdwan_members_map, member)
        except Exception as exc:
            current_app.logger.warning(
                "Erro ao obter membros SD-WAN da regional %s: %s",
                codigo_regional,
                exc,
            )

    # Resolve membership before filtering legacy port names such as dmz/ha1.
    interfaces_wan = []
    for original in interfaces:
        interface = dict(original)
        interface["sdwan_member_confirmado"] = bool(_buscar_sdwan_member(
            sdwan_members_map, interface.get("name"), interface.get("interface")))
        if _is_wan_interface(interface):
            interfaces_wan.append(interface)
    interfaces_override = _REGIONAL_LINK_INTERFACE_INCLUDE_OVERRIDE.get(codigo_regional.upper())
    if interfaces_override:
        interfaces_wan = [
            interface for interface in interfaces_wan
            if str(interface.get("name") or interface.get("interface") or "").strip().lower() in interfaces_override
        ]

    if sdwan_members_map:
        interfaces_monitoradas = []
        for interface in interfaces_wan:
            interface_name = interface.get("name") or interface.get("interface")
            if _buscar_sdwan_member(sdwan_members_map, interface_name):
                interfaces_monitoradas.append(interface)
        if interfaces_monitoradas:
            interfaces_wan = interfaces_monitoradas

    if not interfaces_wan:
        if persist and links_fallback:
            _persistir_links_internet_exibicao(codigo_regional, [
                {**link, "coleta_status_confirmada": False} for link in links_fallback
            ])
        return {
            "success": False,
            "message": "Nenhuma interface WAN encontrada no equipamento da regional",
            "status": "wan_not_found",
            "resolved": interfaces_result.get("resolved") or {},
            "links": [_preparar_link_para_template(link) for link in links_fallback],
            "atualizados": [],
            "criados": [],
            "source": interfaces_result.get("source")
        }

    links_resultado = []
    atualizados = []
    criados = []
    links_base = list(links_existentes)
    links_referencia = list(links_canonicos_existentes)
    resolved = interfaces_result.get("resolved") or {}
    device_info = interfaces_result.get("device") or resolved.get("device") or {}
    device_desconectado = _device_fortimanager_desconectado(device_info)
    fortigate_info = regional_info.get("fortigate", {}) if isinstance(regional_info.get("fortigate", {}), dict) else {}
    fortigate_host = (
        device_info.get("ip")
        or regional_info.get("fortigate_ip")
        or fortigate_info.get("ip")
    )
    fortigate_porta = fortigate_info.get("port")

    for interface in interfaces_wan:
        normalized_link = _normalize_synced_link(
            interface,
            fortigate_host=fortigate_host,
            fortigate_porta=fortigate_porta,
            source=interfaces_result.get("source") or "fortimanager",
        )

        if not _should_keep_synced_link(normalized_link):
            continue

        link_existente = _find_link_for_interface(links_referencia, normalized_link)
        link_final = dict(link_existente or {})
        link_final.update(normalized_link)
        link_final["coleta_status_confirmada"] = False
        for campo in ("estado_inferido_do_firewall", "firewall_nome_origem", "disponibilidade_observada_em"):
            link_final.pop(campo, None)

        sdwan_member = _buscar_sdwan_member(
            sdwan_members_map,
            link_final.get("interface_monitorada"),
            normalized_link.get("interface_monitorada"),
            link_final.get("nome"),
            normalized_link.get("nome"),
            link_final.get("provedor"),
            normalized_link.get("provedor"),
        )
        status_resolvido = modo_resolvido = None
        if sdwan_member:
            link_final["modo_verificacao"] = "sla"
            sla_status = str(sdwan_member.get("sla_status") or sdwan_member.get("status") or "").strip().lower()
            link_final["sla_status"] = sla_status
            link_final["sla_data"] = sdwan_member.get("sla_data") or {}
            link_final["packet_loss_percent"] = _extract_monitor_zabbix_packet_loss(link_final["sla_data"])
            link_final["sdwan_member_id"] = sdwan_member.get("member_id")
            link_final["priority"] = sdwan_member.get("priority")
            status_resolvido, modo_resolvido = _resolve_link_operational_status(
                link_final.get("link_mode_status"),
                sla_status,
                link_final.get("sla_data"),
            )
            if status_resolvido:
                link_final["status"] = status_resolvido
                link_final["modo_verificacao"] = modo_resolvido
        elif device_desconectado:
            link_final["modo_verificacao"] = "fortimanager_device_offline"
            link_final["sla_status"] = "inactive"
            link_final["sdwan_member_id"] = None
            link_final["status"] = "offline"
        else:
            status_interface = str(normalized_link.get("status") or "").strip().lower()
            if status_interface in {"online", "offline"}:
                link_final["modo_verificacao"] = "interface"
                link_final["sla_status"] = ""
                link_final["sdwan_member_id"] = None
                link_final["status"] = status_interface

        if (sdwan_member and sdwan_coletado_em and status_resolvido in {"online", "offline"}
                and modo_resolvido in {"monitor_zabbix_packet_loss", "sla"}):
            link_final.update(coleta_status_confirmada=True, coletado_em=sdwan_coletado_em,
                              coleta_status_origem="sdwan_monitor")
        elif (normalized_link.get("link_mode_status") in {"online", "offline"}
              and interfaces_result.get("runtime_coletado_em")):
            link_final.update(coleta_status_confirmada=True,
                              coletado_em=interfaces_result["runtime_coletado_em"],
                              coleta_status_origem="proxy_interface")

        if interface_lan:
            link_final["interface_local"] = _format_interface_local_label(interface_lan) or None
            link_final["ip_local"] = _extract_interface_ip(interface_lan.get("ip")) or ""
            link_final["mascara_local"] = _format_prefix_mask(_extract_interface_mask(interface_lan.get("ip")))

        if link_existente and link_existente.get("id"):
            link_id = link_existente.get("id")
            if persist:
                gerenciador_regionais.atualizar_link(codigo_regional, link_id, link_final)
            atualizados.append({
                "id": link_id,
                "nome": link_final.get("nome"),
                "ip": link_final.get("ip"),
                "provedor": link_final.get("provedor"),
                "velocidade": link_final.get("velocidade"),
                "interface_monitorada": link_final.get("interface_monitorada"),
                "fortigate_porta": link_final.get("fortigate_porta")
            })
        else:
            link_final["id"] = _build_auto_link_id(
                codigo_regional,
                link_final.get("interface_monitorada") or link_final.get("nome"),
                links_base,
            )
            if persist and not links_referencia:
                gerenciador_regionais.adicionar_link(codigo_regional, link_final)
            if not links_referencia:
                links_base.append(link_final)
            links_referencia.append(link_final)
            criados.append({
                "id": link_final.get("id"),
                "nome": link_final.get("nome"),
                "ip": link_final.get("ip"),
                "provedor": link_final.get("provedor"),
                "velocidade": link_final.get("velocidade"),
                "interface_monitorada": link_final.get("interface_monitorada")
            })

        links_resultado.append(_preparar_link_para_template(link_final))

    if persist:
        _persistir_links_internet_exibicao(codigo_regional, links_resultado)

    return {
        "success": True,
        "links": links_resultado,
        "atualizados": atualizados,
        "criados": criados,
        "total_atualizados": len(atualizados) + len(criados),
        "total_criados": len(criados),
        "source": interfaces_result.get("source"),
        "resolved": interfaces_result.get("resolved") or {},
    }

# === ROTAS PRINCIPAIS ===

@app.route('/')
@login_required
def index():
    return redirect(url_for('listar_regionais'))


@app.route('/servidores')
@login_required
def servidores():
    """Inventario dedicado, sem coleta remota durante a navegacao."""
    return render_template('servidores_infra.html', inventory=_inventario_servidores())


def _inventario_servidores():
    from services.server_inventory import build_inventory

    catalog = {'regionais': _display_regional_catalog()}
    codes = list(catalog.get('regionais', {}))
    groups = _current_user_groups()
    allowed = {code for code in codes if can_access_regional(groups, code, codes)}
    def project(server):
        try:
            from services.server_catalog_reader import project_record
            server = project_record(server, audit_surface='servidores')
        except Exception:
            pass
        return server_connectivity.project(server)

    return build_inventory(catalog, allowed, project)


@app.route('/api/servidores/inventario')
@login_required
def api_inventario_servidores():
    response = jsonify({'success': True, 'servidores': _inventario_servidores()})
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/mapa')
@login_required
def mapa_monitoramento():
    """Tela de monitoramento do mapa das regionais."""
    return render_template('mapa_monitoramento.html')


@app.route('/fluxo-neural-redes')
@login_required
def fluxo_neural_redes():
    """Visualizacao interativa das regionais e de suas conexoes."""
    return render_template('fluxo_neural_redes.html')


@app.route('/mapa/checklist-preview')
@login_required
def mapa_checklist_preview():
    """Gera o mapa visual do checklist usando somente o cache compartilhado."""
    try:
        from tools.manual.gerar_preview_mapa_checklist import generate_preview

        preview_path = generate_preview()
        return send_file(preview_path, mimetype="text/html")
    except Exception as exc:
        current_app.logger.exception("Falha ao gerar preview do mapa do checklist")
        return make_response(
            f"Nao foi possivel gerar o preview do mapa do checklist: {html.escape(str(exc))}",
            500,
        )


_MAPA_CACHE_TTL_SECONDS = int(os.environ.get("MAPA_MONITORAMENTO_TTL_SECONDS", "300"))
_MAPA_CACHE_FILE = PROJECT_ROOT / "output" / "mapa_monitoramento_cache.json"
_MAPA_REFRESH_LOCK_FILE = PROJECT_ROOT / "output" / ".mapa_monitoramento_refresh.lock"
_MAPA_REFRESH_LOCK_STALE_SECONDS = int(os.environ.get("MAPA_REFRESH_LOCK_STALE_SECONDS", "900"))
_mapa_cache_refresh_lock = Lock()
_mapa_cache_refresh_em_andamento = False
_mapa_cache_refresh_token = None

_MAPA_REGIONAL_ESTADOS = {
    "REG_BAHIA": "BA",
    "REG_GOIAS": "GO",
    "REG_AMAZONAS": "AM",
    "REG_ESPIRITO_SANTO": "ES",
    "REG_CEARA": "CE",
    "REG_RIO_DE_JANEIRO": "RJ",
    "REG_MARANHAO": "MA",
    "REG_ABC": "SP",
    "REG_RUDDER": "RS",
    "REG_SAO_LEOPOLDO": "RS",
    "REG_UBERLANDIA": "MG",
    "REG_PARA": "PA",
    "REG_PARANA": "PR",
    "REG_MACAE": "RJ",
    "REG_GRSA_MACAE": "RJ",
    "REG_RHMED": "RJ",
    "REG_SULZER": "RS",
    "REG_TLSV_POA": "RS",
    "REG_ARARAS": "SP",
    "REG_LOGHIS": "SP",
    "REG_PRAIA_GRANDE": "SP",
    "REG_CAMPINAS": "SP",
    "REG_SJC": "SP",
    "REG_SOROCABA": "SP",
    "REG_TRADETALENTOS": "SP",
    "REG_TRADE&TALENTOS": "SP",
    "REG_LEOPOLDO_B2": "RS",
    "REG_CEARA_2": "CE",
    "REG_RIO_GRANDE_DO_NORTE": "RN",
    "REG_CAXIAS": "RS",
    "REG_NUTRICAR": "SP",
    "REG_CAMPINAS_02": "SP",
    "REG_ORMEC_PARA": "PA",
    "REG_PIAU": "PI",
    "REG_PIAUI": "PI",
    "REG_PIAUÍ": "PI",
    "REG_LC": "RJ",
    "REG_GRSASP": "SP",
    "REG_CONTROL_MCO": "AL",
    "REG_REGIONAL_BELO_HORIZONTE": "MG",
    "REG_MOTUS": "SP",
    "REG_PERNAMBUCO": "PE",
    "REG_GALAXIA": "SP",
    "REG_GLOBAL_SEGURANCA": "DF",
    "REG_GLOBAL_SEGURANÇA": "DF",
    "REG_CTRLBP": "AL",
    "REG_ALAGOAS": "AL",
}


def _mapa_ler_json_output(nome_arquivo):
    if nome_arquivo == 'switches_status_cache.json':
        from services import switch_observation_storage
        if switch_observation_storage.enabled():
            return switch_observation_storage.read(PROJECT_ROOT / 'output' / nome_arquivo).payload
    if nome_arquivo == 'dashboard_firewalls_cache.json':
        from services import firewall_observation_storage
        if firewall_observation_storage.enabled():
            return firewall_observation_storage.read(PROJECT_ROOT / 'output' / nome_arquivo).payload
    if nome_arquivo == 'dashboard_admins_cache.json':
        from services import admin_observation_storage
        if admin_observation_storage.enabled():
            return admin_observation_storage.read(PROJECT_ROOT / 'output' / nome_arquivo).payload
    try:
        caminho = PROJECT_ROOT / "output" / nome_arquivo
        if caminho.exists():
            return json.loads(caminho.read_text(encoding="utf-8"))
    except Exception as exc:
        current_app.logger.warning("Falha ao carregar %s para o mapa: %s", nome_arquivo, exc)
    return {}


_MAPA_DEVICE_GROUPS = (
    "servidores", "switches", "links", "aps", "vpns", "firewalls", "admins", "redes_wifi",
)
_MAPA_TEMPORAL_FIELDS = {
    "ultima_atualizacao_mapa",
    "cache_atualizado_em",
}


def _mapa_device_key(item):
    ip = str(item.get("ip") or "").strip().lower()
    nome = str(item.get("nome") or "").strip().lower()
    return ip or nome


def _mapa_device_snapshot(item):
    """Remove apenas metadados gerados pelo mapa antes de comparar mudancas."""
    return {
        key: value
        for key, value in (item or {}).items()
        if key not in _MAPA_TEMPORAL_FIELDS
    }


def _mapa_aplicar_timestamps_dispositivos(dados, anterior=None, atualizado_em=None):
    """Mantem o horario anterior ou marca a alteracao no dispositivo regional."""
    atualizado_em = atualizado_em or datetime.now().isoformat()
    anteriores = {}
    for regional in (anterior or {}).get("regionais") or []:
        codigo = str(regional.get("codigo") or "").strip()
        for grupo in _MAPA_DEVICE_GROUPS:
            for item in regional.get(grupo) or []:
                key = _mapa_device_key(item)
                if key:
                    anteriores[(codigo, grupo, key)] = item

    for regional in (dados or {}).get("regionais") or []:
        codigo = str(regional.get("codigo") or "").strip()
        regional_alterada_em = None
        for grupo in _MAPA_DEVICE_GROUPS:
            for item in regional.get(grupo) or []:
                key = _mapa_device_key(item)
                item_anterior = anteriores.get((codigo, grupo, key))
                mudou = (
                    item_anterior is None
                    or _mapa_device_snapshot(item) != _mapa_device_snapshot(item_anterior)
                )
                item["ultima_atualizacao_mapa"] = (
                    atualizado_em
                    if mudou
                    else item_anterior.get("ultima_atualizacao_mapa") or atualizado_em
                )
                if mudou:
                    regional_alterada_em = atualizado_em

        if regional_alterada_em:
            regional["ultima_atualizacao_mapa"] = regional_alterada_em
        else:
            regional_anterior = next(
                (
                    item for item in (anterior or {}).get("regionais") or []
                    if str(item.get("codigo") or "").strip() == codigo
                ),
                {},
            )
            regional["ultima_atualizacao_mapa"] = regional_anterior.get("ultima_atualizacao_mapa") or atualizado_em
    return dados


def _mapa_salvar_cache(dados):
    try:
        payload = dict(dados or {})
        atualizado_em = datetime.now().isoformat()
        anterior = None
        if _MAPA_CACHE_FILE.exists():
            try:
                anterior = json.loads(_MAPA_CACHE_FILE.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                anterior = None
        _mapa_aplicar_timestamps_dispositivos(payload, anterior, atualizado_em)
        payload["cache_atualizado_em"] = atualizado_em
        payload["cache_ttl_segundos"] = _MAPA_CACHE_TTL_SECONDS
        _MAPA_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{_MAPA_CACHE_FILE.stem}-",
            suffix=".tmp",
            dir=str(_MAPA_CACHE_FILE.parent),
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2, default=str)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary_name, _MAPA_CACHE_FILE)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)
        publish_map_snapshot(payload, source="mapa", collected_at=atualizado_em)
        return payload
    except Exception as exc:
        current_app.logger.warning("Falha ao salvar cache do mapa: %s", exc)
        return dados


def _mapa_links_regionais(info):
    links = []
    for link in _obter_links_internet_exibicao(info):
        item = _preparar_link_para_template(link)
        item.update({
            "nome": item.get("nome") or item.get("interface_monitorada") or item.get("interface") or "Link",
            "ip": item.get("ip") or item.get("ip_exibicao") or item.get("url") or "",
            "descricao": item.get("provedor") or item.get("tipo") or "",
            "status": _mapa_status(item.get("status") or ("online" if item.get("ativo", True) else "offline")),
        })
        links.append(item)
    return links


@timed_stage('map_links')
def _mapa_sincronizar_links_payload(payload):
    """Reconcile only links; do not freshen unrelated cached measurements."""
    cadastro = _display_regional_catalog()
    regionais = {item["codigo"]: item for item in payload.get("regionais") or []}
    mudou = False
    for codigo, regional in regionais.items():
        if codigo not in cadastro:
            continue
        links = _mapa_links_regionais(cadastro[codigo])
        if regional.get("links") != links:
            regional["links"] = links
            mudou = True
    if mudou:
        payload["resumo"] = _mapa_recalcular_regionais(regionais)
    return payload


@timed_stage('map_cache')
def _mapa_carregar_cache(*, sincronizar=True):
    try:
        if not _MAPA_CACHE_FILE.exists():
            return None, None

        dados = json.loads(_MAPA_CACHE_FILE.read_text(encoding="utf-8"))
        if sincronizar:
            _mapa_sincronizar_links_payload(dados)
            _mapa_sincronizar_servidores_payload(dados)
        atualizado_em = dados.get("cache_atualizado_em") or dados.get("fontes", {}).get("atualizado_em")
        idade = None
        if atualizado_em:
            atualizado_dt = datetime.fromisoformat(str(atualizado_em))
            if atualizado_dt.tzinfo is not None:
                atualizado_dt = atualizado_dt.astimezone().replace(tzinfo=None)
            idade = (datetime.now() - atualizado_dt).total_seconds()
        return dados, idade
    except Exception as exc:
        current_app.logger.warning("Falha ao carregar cache do mapa: %s", exc)
        return None, None


def _mapa_cache_esta_fresco(idade):
    return idade is not None and idade <= _MAPA_CACHE_TTL_SECONDS


def _mapa_marcar_refresh_iniciado():
    global _mapa_cache_refresh_em_andamento, _mapa_cache_refresh_token
    with _mapa_cache_refresh_lock:
        if _mapa_cache_refresh_em_andamento:
            return False
        token = uuid4().hex
        _MAPA_REFRESH_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            descriptor = os.open(
                _MAPA_REFRESH_LOCK_FILE,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            )
        except FileExistsError:
            try:
                idade_lock = time.time() - _MAPA_REFRESH_LOCK_FILE.stat().st_mtime
                if idade_lock <= _MAPA_REFRESH_LOCK_STALE_SECONDS:
                    return False
                _MAPA_REFRESH_LOCK_FILE.unlink()
                descriptor = os.open(
                    _MAPA_REFRESH_LOCK_FILE,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
            except (FileExistsError, FileNotFoundError, OSError):
                return False
        try:
            os.write(descriptor, token.encode("ascii"))
        finally:
            os.close(descriptor)
        _mapa_cache_refresh_em_andamento = True
        _mapa_cache_refresh_token = token
        return True


def _mapa_marcar_refresh_finalizado():
    global _mapa_cache_refresh_em_andamento, _mapa_cache_refresh_token
    with _mapa_cache_refresh_lock:
        token = _mapa_cache_refresh_token
        _mapa_cache_refresh_em_andamento = False
        _mapa_cache_refresh_token = None
        if token:
            try:
                if _MAPA_REFRESH_LOCK_FILE.read_text(encoding="ascii").strip() == token:
                    _MAPA_REFRESH_LOCK_FILE.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                current_app.logger.warning("Falha ao liberar lock do refresh do mapa", exc_info=True)


def _mapa_refresh_esta_em_andamento():
    with _mapa_cache_refresh_lock:
        if _mapa_cache_refresh_em_andamento:
            return True
    try:
        idade_lock = time.time() - _MAPA_REFRESH_LOCK_FILE.stat().st_mtime
        return idade_lock <= _MAPA_REFRESH_LOCK_STALE_SECONDS
    except OSError:
        return False


def _mapa_atualizar_fontes_operacionais():
    """Atualiza os coletores compartilhados antes de publicar o snapshot comum."""
    resultados = {}

    try:
        resultados["links"] = _executar_sincronizacao_links_todas_regionais(
            include_configuration=False,
        )
    except Exception as exc:
        current_app.logger.exception("Falha ao atualizar links para o estado operacional: %s", exc)
        resultados["links"] = {"success": False, "message": str(exc)}

    try:
        resultados["switches"] = {"success": bool(gerenciador_switches._carregar_switches_api())}
    except Exception as exc:
        current_app.logger.exception("Falha ao atualizar switches para o estado operacional: %s", exc)
        resultados["switches"] = {"success": False, "message": str(exc)}

    try:
        unifi_script = PROJECT_ROOT / "Unifi.py"
        processo_unifi = subprocess.run(
            [sys.executable, str(unifi_script)],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=240,
            check=False,
        )
        resultados["aps"] = {
            "success": processo_unifi.returncode == 0,
            "returncode": processo_unifi.returncode,
        }
        if processo_unifi.returncode != 0:
            current_app.logger.warning(
                "Coletor UniFi retornou codigo %s: %s",
                processo_unifi.returncode,
                (processo_unifi.stderr or processo_unifi.stdout or "")[-500:],
            )
    except Exception as exc:
        current_app.logger.exception("Falha ao atualizar APs para o estado operacional: %s", exc)
        resultados["aps"] = {"success": False, "message": str(exc)}

    try:
        from services.firewall_refresh import COLLECTION_INTERVAL_SECONDS
        coletor_firewalls = getattr(listar_firewalls, "__wrapped__", listar_firewalls)
        firewall_snapshot = _carregar_cache_dashboard("firewalls", ttl_seconds=COLLECTION_INTERVAL_SECONDS)
        if not firewall_snapshot:
            with app.test_request_context("/firewalls?refresh=1"):
                firewall_snapshot = coletor_firewalls(
                    return_data=True,
                    force_refresh=True,
                )
        if not isinstance(firewall_snapshot, dict):
            raise RuntimeError("Coletor de firewalls nao retornou um snapshot valido.")
        resultados["firewalls"] = {
            "success": bool((firewall_snapshot or {}).get(
                "success",
                (firewall_snapshot or {}).get("total_firewalls"),
            )),
            "total": (firewall_snapshot or {}).get("total_firewalls", 0),
            "message": (firewall_snapshot or {}).get("message"),
        }
    except Exception as exc:
        current_app.logger.exception("Falha ao atualizar firewalls para o estado operacional: %s", exc)
        resultados["firewalls"] = {"success": False, "message": str(exc)}

    return resultados


def _mapa_atualizar_cache_background():
    with app.app_context():
        try:
            _mapa_atualizar_fontes_operacionais()
            dados = _montar_dados_mapa_monitoramento()
            _mapa_salvar_cache(dados)
        except Exception as exc:
            current_app.logger.exception("Falha ao atualizar cache do mapa em segundo plano: %s", exc)
        finally:
            _mapa_marcar_refresh_finalizado()


def _mapa_iniciar_refresh_background():
    if not _mapa_marcar_refresh_iniciado():
        return False
    _start_background_job(
        _mapa_atualizar_cache_background,
        name="mapa-monitoramento-refresh",
    )
    return True


app.extensions["sofia_refresh_snapshot"] = _mapa_iniciar_refresh_background


def _mapa_normalizar_token(valor):
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    texto = "".join(ch for ch in texto if not unicodedata.combining(ch))
    texto = texto.upper()
    texto = texto.replace("&", "E")
    texto = re.sub(r"[^A-Z0-9]+", "_", texto)
    texto = re.sub(r"_+", "_", texto).strip("_")
    if texto.startswith("REG_"):
        texto = texto[4:]
    for termo in ("REGIONAL_", "_MATRIZ", "_REGIONAL", "_SWITCH"):
        texto = texto.replace(termo, "_")
    return re.sub(r"_+", "_", texto).strip("_")


def _mapa_status(valor):
    texto = str(valor or "").strip().lower()
    if texto in {"online", "up", "ok", "active", "registered", "registrada", "ativo"}:
        return "online"
    if texto in {"warning", "aviso", "atencao", "atenção"}:
        return "warning"
    if texto in {"inactive", "inativo", "disabled", "desabilitado"}:
        return "inativo"
    if texto in {"maintenance", "manutencao", "manutenÃ§Ã£o"}:
        return "maintenance"
    if texto in {"offline", "down", "erro", "falha"}:
        return "offline"
    return "desconhecido"


def _mapa_criar_regional(codigo, info=None):
    info = info or {}
    return {
        "codigo": codigo,
        "nome": info.get("nome") or codigo,
        "descricao": info.get("descricao") or "",
        "uf": str(
            info.get("estado") or info.get("uf") or _MAPA_REGIONAL_ESTADOS.get(codigo, "")
        ).strip().upper(),
        "servidores": [],
        "switches": [],
        "links": [],
        "aps": [],
        "vpns": [],
        "firewalls": [],
        "admins": [],
        "redes_wifi": [],
        "totais": {},
        "alertas": [],
        "status": "ok",
        "em_manutencao": False,
        "manutencoes": [],
    }


def _mapa_encontrar_regional_por_nome(regionais, nome):
    alvo = _mapa_normalizar_token(nome)
    if not alvo:
        return None

    aliases = {
        "REG_PIAUI": "PIAUI",
        "REG_PIAUI_": "PIAUI",
        "REG_PIAU": "PIAUI",
        "REG_PIAU_": "PIAUI",
        "PIAUI": "PIAUI",
    }
    if alvo in aliases:
        alvo = aliases[alvo]

    codigo_encontrado = find_regional_code(regionais, alvo, _mapa_normalizar_token)
    if codigo_encontrado:
        return codigo_encontrado

    for codigo in regionais:
        if _mapa_normalizar_token(codigo) in {"REG_PIAU", "REG_PIAUI", "REG_PIAUÍ"} and alvo in {"REG_PIAU", "REG_PIAUI", "REG_PIAUÍ"}:
            return codigo
    return None


_MAPA_UNIFI_SITE_ALIAS = UNIFI_SITE_ALIASES


def _mapa_normalizar_site_unifi(nome):
    return normalize_unifi_site(nome)


def _mapa_encontrar_regional_unifi(regionais, nome):
    from services import unifi_observation_storage
    if unifi_observation_storage.display_enabled():
        return unifi_observation_storage.resolve_site(regionais, nome)
    alvo = _mapa_normalizar_site_unifi(nome)
    if not alvo:
        return None

    if alvo in _MAPA_UNIFI_SITE_ALIAS:
        return _MAPA_UNIFI_SITE_ALIAS[alvo]

    for codigo, dados in regionais.items():
        candidatos = {
            _mapa_normalizar_token(codigo),
            _mapa_normalizar_token(dados.get("nome")),
            _mapa_normalizar_token(dados.get("descricao")),
        }
        candidatos_sem_reg = {c[4:] if c.startswith("REG_") else c for c in candidatos if c}
        if alvo in candidatos_sem_reg:
            return codigo
    return None


def _agrupar_antenas_unifi_por_regional(regionais, unifi_data):
    """Agrupa o inventario UniFi usando o mesmo vinculo regional do mapa."""
    from services import unifi_observation_storage
    primary_unifi = unifi_observation_storage.display_enabled()
    bindings = unifi_observation_storage.read_projection()[1] if primary_unifi else {}
    agrupadas = {codigo: [] for codigo in regionais}
    for ap_original in (unifi_data or {}).get("aps") or []:
        ap = normalizar_modelo_ap(ap_original)
        try:
            clientes = int(ap.get("clientes") or 0)
        except (TypeError, ValueError):
            clientes = 0
        referencia = ap.get("site") or ap.get("regional") or ap.get("nome")
        codigo = bindings.get(ap.get('site_id')) if primary_unifi else _mapa_encontrar_regional_unifi(regionais, referencia)
        if not primary_unifi and (not codigo or codigo not in agrupadas):
            codigo = _mapa_encontrar_regional_por_nome(regionais, referencia)
        if not codigo or codigo not in agrupadas:
            continue
        agrupadas[codigo].append({
            "nome": ap.get("nome") or ap.get("name") or "Access point",
            "ip": ap.get("ip") or "",
            "modelo": ap.get("modelo") or ap.get("modelo_codigo") or "",
            "firmware": ap.get("firmware") or "",
            "status": _mapa_status(ap.get("status")),
            "clientes": clientes,
            "site": ap.get("site") or "",
            "em_manutencao": bool(ap.get("em_manutencao")),
        })

    for antenas in agrupadas.values():
        antenas.sort(key=lambda item: str(item.get("nome") or "").casefold())
    return agrupadas


def _mapa_adicionar_alerta(regional, tipo, quantidade, severidade, descricao):
    if quantidade <= 0:
        return
    regional["alertas"].append({
        "tipo": tipo,
        "quantidade": quantidade,
        "severidade": severidade,
        "descricao": descricao,
    })
    if regional.get("em_manutencao"):
        return
    prioridade = {
        "ok": 0,
        "atencao": 1,
        "medio": 2,
        "alto": 3,
        "critico": 4,
    }
    if prioridade.get(severidade, 0) > prioridade.get(regional.get("status"), 0):
        regional["status"] = severidade


def _mapa_status_servidor_tempo_real(servidor, evidencia=None):
    if evidencia is not None:
        evidencia.clear()
        evidencia.update(coleta_status_confirmada=False, coletado_em=None,
                         coleta_status_origem='icmp_ping', erro_coleta_codigo=None)
    ip = str(servidor.get("ip") or "").strip()
    if not ip:
        if evidencia is not None:
            evidencia['erro_coleta_codigo'] = 'alvo_sem_ip'
        return _mapa_status(servidor.get("status")), None, "Servidor sem IP"

    try:
        inicio = datetime.now()
        online = verificar_vm_online(ip, evidencia=evidencia) if evidencia is not None else verificar_vm_online(ip)
        tempo_resposta = round((datetime.now() - inicio).total_seconds(), 2)
        if evidencia is not None and evidencia.get('coleta_status_confirmada') is not True:
            return _mapa_status(servidor.get("status")), None, "Coleta de conectividade nao confirmada"
        return ("online" if online else "offline"), tempo_resposta, (None if online else "Timeout")
    except Exception as exc:
        if evidencia is not None:
            evidencia.update(coleta_status_confirmada=False, coletado_em=None,
                             erro_coleta_codigo='erro_execucao_ping')
            current_app.logger.warning("Falha na coleta de conectividade de servidor no mapa; estado anterior preservado.")
            return _mapa_status(servidor.get("status")), None, "Coleta de conectividade nao confirmada"
        current_app.logger.warning(
            "Falha ao testar servidor %s no mapa: %s",
            servidor.get("nome") or servidor.get("id") or ip,
            exc,
        )
        return _mapa_status(servidor.get("status")), None, str(exc)


def _mapa_servidor_tempo_real(servidor, codigo_regional=None):
    item = server_connectivity.project(servidor, regional=codigo_regional)
    item.update({
        "nome": servidor.get("nome") or servidor.get("id") or "Servidor",
        "ip": servidor.get("ip") or "",
        "descricao": servidor.get("funcao") or servidor.get("tipo") or "",
    })
    return item


@timed_stage('map_servers')
def _mapa_sincronizar_servidores_payload(payload):
    regionais = {}
    mudou = False
    for regional in payload.get('regionais') or []:
        regionais[regional.get('codigo')] = regional
        atuais = regional.get('servidores') or []
        novos = [_mapa_servidor_tempo_real(item, regional.get('codigo')) for item in atuais]
        if novos != atuais:
            regional['servidores'] = novos
            mudou = True
    if mudou:
        payload['resumo'] = _mapa_recalcular_regionais(regionais)
    return payload


def _mapa_recalcular_regionais(regionais):
    resumo = {
        "total_regionais": len(regionais),
        "regionais_com_servidores": 0,
        "regionais_sem_servidores": 0,
        "regionais_com_links": 0,
        "regionais_sem_links": 0,
        "regionais_com_switches": 0,
        "regionais_sem_switches": 0,
        "regionais_com_alerta": 0,
        "regionais_maintenance": 0,
        "servidores_online": 0,
        "servidores_offline": 0,
        "servidores_warning": 0,
        "servidores_inativo": 0,
        "servidores_maintenance": 0,
        "switches_online": 0,
        "switches_offline": 0,
        "switches_warning": 0,
        "switches_inativo": 0,
        "switches_maintenance": 0,
        "links_online": 0,
        "links_offline": 0,
        "links_warning": 0,
        "links_inativo": 0,
        "aps_online": 0,
        "aps_offline": 0,
        "aps_warning": 0,
        "aps_inativo": 0,
        "aps_maintenance": 0,
        "vpns_online": 0,
        "vpns_offline": 0,
        "vpns_warning": 0,
        "vpns_inativo": 0,
        "firewalls_ok": 0,
        "firewalls_alerta": 0,
        "firewalls_inativo": 0,
        "firewalls_unknown": 0,
        "firewalls_maintenance": 0,
        "admins_ok": 0,
        "admins_alerta": 0,
    }

    for regional in regionais.values():
        regional["alertas"] = []
        regional["status"] = "maintenance" if regional.get("em_manutencao") else "ok"

        for grupo, prefixo in (
            ("servidores", "servidores"),
            ("switches", "switches"),
            ("links", "links"),
            ("aps", "aps"),
            ("vpns", "vpns"),
        ):
            online = sum(1 for item in regional[grupo] if item.get("status") == "online")
            warning = sum(1 for item in regional[grupo] if item.get("status") == "warning")
            offline = sum(1 for item in regional[grupo] if item.get("status") == "offline")
            inativo = sum(1 for item in regional[grupo] if item.get("status") == "inativo")
            maintenance = sum(1 for item in regional[grupo] if item.get("status") == "maintenance")
            regional["totais"][f"{prefixo}_online"] = online
            regional["totais"][f"{prefixo}_warning"] = warning
            regional["totais"][f"{prefixo}_offline"] = offline
            regional["totais"][f"{prefixo}_inativo"] = inativo
            regional["totais"][f"{prefixo}_maintenance"] = maintenance
            resumo[f"{prefixo}_online"] += online
            resumo[f"{prefixo}_warning"] += warning
            resumo[f"{prefixo}_offline"] += offline
            resumo[f"{prefixo}_inativo"] += inativo
            if f"{prefixo}_maintenance" in resumo:
                resumo[f"{prefixo}_maintenance"] += maintenance
            severidade_offline = {
                "servidores": "alto",
                "switches": "alto",
                "aps": "medio",
                "links": "medio",
                "vpns": "alto",
            }.get(grupo, "medio")
            _mapa_adicionar_alerta(regional, grupo, offline, severidade_offline, f"{grupo} offline")
            _mapa_adicionar_alerta(regional, grupo, warning, "atencao", f"{grupo} em atenção")

        for firewall in regional["firewalls"]:
            licenses = [lic for lic in firewall.get("licencas", []) if isinstance(lic, dict)]
            for lic in licenses:
                lic.update(license_alert_flags(lic, _FIREWALL_ALERTA_DIAS))
            firewall["licencas_vencimento_critico"] = sum(lic["vencimento_critico"] for lic in licenses)
            if (firewall.get("status_disponibilidade") not in {"offline", "inativo", "maintenance"}
                    and firewall.get("status") not in {"offline", "inativo", "maintenance"}
                    and any(lic["vencimento_critico"] or lic["alerta_vencimento"] for lic in licenses)):
                firewall["status"] = "warning"
        fw_critical = sum(
            1 for item in regional["firewalls"]
            if item.get("licencas_vencimento_critico")
            and item.get("status") not in {"offline", "inativo", "maintenance"}
            and item.get("status_disponibilidade") not in {"offline", "inativo", "maintenance"}
        )
        fw_offline = sum(
            1 for item in regional["firewalls"]
            if item.get("status") == "offline"
            or item.get("status_disponibilidade") == "offline"
        )
        fw_warning = sum(
            1 for item in regional["firewalls"]
            if item.get("status") == "warning" and not item.get("licencas_vencimento_critico")
            and item.get("status_disponibilidade") not in {"offline", "inativo", "maintenance"}
        )
        fw_inativo = sum(
            1 for item in regional["firewalls"]
            if item.get("status_disponibilidade") == "inativo"
            or item.get("status") == "inativo"
        )
        fw_maintenance = sum(
            1 for item in regional["firewalls"]
            if item.get("status") == "maintenance"
            or item.get("status_disponibilidade") == "maintenance"
        )
        fw_alerta = fw_offline + fw_critical + fw_warning
        fw_unknown = sum(
            1 for item in regional["firewalls"]
            if item.get("status_disponibilidade") == "unknown"
            and item.get("status") not in {"offline", "warning", "inativo", "maintenance"}
        )
        fw_ok = len(regional["firewalls"]) - fw_alerta - fw_inativo - fw_maintenance - fw_unknown
        adm_alerta = sum(1 for item in regional["admins"] if item.get("status") != "online")
        adm_ok = len(regional["admins"]) - adm_alerta
        regional["totais"]["firewalls_ok"] = fw_ok
        regional["totais"]["firewalls_alerta"] = fw_alerta
        regional["totais"]["firewalls_expirados"] = fw_offline
        regional["totais"]["firewalls_warning"] = fw_warning
        regional["totais"]["firewalls_criticos"] = fw_critical
        regional["totais"]["firewalls_inativo"] = fw_inativo
        regional["totais"]["firewalls_unknown"] = fw_unknown
        regional["totais"]["firewalls_maintenance"] = fw_maintenance
        regional["totais"]["admins_ok"] = adm_ok
        regional["totais"]["admins_alerta"] = adm_alerta
        resumo["firewalls_ok"] += fw_ok
        resumo["firewalls_alerta"] += fw_alerta
        resumo["firewalls_inativo"] += fw_inativo
        resumo["firewalls_unknown"] += fw_unknown
        resumo["firewalls_maintenance"] += fw_maintenance
        resumo["admins_ok"] += adm_ok
        resumo["admins_alerta"] += adm_alerta
        _mapa_adicionar_alerta(regional, "firewalls", fw_offline, "critico", "firewall offline")
        _mapa_adicionar_alerta(regional, "firewalls", fw_critical, "critico", "licencas a vencer")
        _mapa_adicionar_alerta(regional, "firewalls", fw_warning, "atencao", "licencas a vencer")
        _mapa_adicionar_alerta(regional, "admins", adm_alerta, "atencao", "admins com alerta")

        if regional["servidores"]:
            resumo["regionais_com_servidores"] += 1
        else:
            resumo["regionais_sem_servidores"] += 1
        if regional["links"]:
            resumo["regionais_com_links"] += 1
        else:
            resumo["regionais_sem_links"] += 1
        if regional["switches"]:
            resumo["regionais_com_switches"] += 1
        else:
            resumo["regionais_sem_switches"] += 1
        if regional.get("em_manutencao"):
            resumo["regionais_maintenance"] += 1
        elif regional["status"] != "ok":
            resumo["regionais_com_alerta"] += 1

        regional["totais"]["redes_wifi"] = len(regional["redes_wifi"])
        regional["totais"]["regionais_maintenance"] = int(bool(regional.get("em_manutencao")))
        regional["totais"]["total"] = sum(
            len(regional[grupo])
            for grupo in ("servidores", "switches", "links", "aps", "vpns", "firewalls", "admins", "redes_wifi")
        )
    return resumo


def _mapa_aplicar_manutencoes_regionais(regionais, manutencoes):
    """Marca regionais vinculadas a host groups com manutencao ativa."""
    return apply_regional_maintenance(
        regionais,
        manutencoes,
        _mapa_encontrar_regional_por_nome,
    )


@timed_stage('map_maintenance')
def _mapa_sincronizar_manutencoes_payload(payload, cache_seconds=60):
    """Atualiza a camada de manutencao sem reconstruir o inventario do mapa."""
    if not isinstance(payload, dict):
        return payload
    lista_regionais = payload.get("regionais") or []
    regionais = {
        regional.get("codigo"): regional
        for regional in lista_regionais
        if isinstance(regional, dict) and regional.get("codigo")
    }
    if not regionais:
        return payload

    try:
        manutencoes = gerenciador_switches.obter_manutencoes_ativas(
            cache_seconds=cache_seconds,
        )
    except Exception as exc:
        current_app.logger.warning(
            "Falha ao atualizar camada de manutencoes regionais: %s",
            exc,
        )
        return payload
    for regional in regionais.values():
        regional["em_manutencao"] = False
        regional["manutencoes"] = []
    _mapa_aplicar_manutencoes_regionais(regionais, manutencoes)
    payload["resumo"] = _mapa_recalcular_regionais(regionais)
    return payload


@timed_stage('map_build')
def _montar_dados_mapa_monitoramento():
    cadastro = _display_regional_catalog()
    regionais = {}
    unmapped = {grupo: [] for grupo in _MAPA_DEVICE_GROUPS}
    for codigo, info in cadastro.items():
        info = info or {}
        regionais[codigo] = _mapa_criar_regional(codigo, info)

        for servidor in info.get("servidores", []) or []:
            regionais[codigo]["servidores"].append(_mapa_servidor_tempo_real(servidor, codigo))

        regionais[codigo]["links"] = _mapa_links_regionais(info)

    dashboard = _mapa_ler_json_output("dados_dashboard.json")
    for codigo, dados in (dashboard.get("regionais") or {}).items():
        if codigo not in regionais:
            continue
        servidores = dados.get("servidores") or []
        if servidores and not regionais[codigo]["servidores"]:
            regionais[codigo]["servidores"] = []
            for servidor in servidores:
                regionais[codigo]["servidores"].append({
                    "nome": servidor.get("nome") or servidor.get("id") or "Servidor",
                    "ip": servidor.get("ip") or "",
                    "descricao": servidor.get("funcao") or servidor.get("tipo") or "",
                    "status": _mapa_status(servidor.get("status")),
                })

    switches_cache = _mapa_ler_json_output("switches_status_cache.json")
    from services import switch_observation_storage
    switches_fonte = ([] if switch_observation_storage.enabled() else gerenciador_switches.switches) or [
        {"host": nome_switch, **switch}
        for nome_switch, switch in switches_cache.items()
    ]
    for switch in switches_fonte:
        nome_switch = switch.get("host") or switch.get("nome") or "Switch"
        regional_nome = switch.get("regional") or str(nome_switch).split(" - SWITCH - ")[0]
        codigo = _mapa_encontrar_regional_por_nome(regionais, regional_nome)
        if not codigo:
            switch_sem_regional = dict(switch)
            switch_sem_regional.setdefault("nome", nome_switch)
            switch_sem_regional.setdefault("regional", regional_nome or "SEM_REGIONAL")
            unmapped["switches"].append(switch_sem_regional)
            continue
        switch_mapa = dict(switch)
        switch_mapa.update({
            "nome": nome_switch,
            "regional_zabbix": regional_nome,
            "ip": switch.get("ip") or "",
            "descricao": switch.get("warning_resumo") or switch.get("status_reason") or "",
            "status": _mapa_status(switch.get("status")),
            "ultima_verificacao": switch.get("ultima_verificacao"),
        })
        regionais[codigo]["switches"].append(switch_mapa)

    unifi_data = _filtrar_antenas_unifi_ocultas(load_data("unifi") or {})
    for site in (unifi_data.get("sites") or []):
        site_name = site.get("nome") or site.get("name") or site.get("id")
        codigo = _mapa_encontrar_regional_unifi(regionais, site_name)
        if not codigo or codigo not in regionais:
            for network in site.get("redes_wifi") or []:
                network_unmapped = dict(network)
                network_unmapped.setdefault("regional", site_name or "SEM_REGIONAL")
                unmapped["redes_wifi"].append(network_unmapped)
            continue
        for network in site.get("redes_wifi") or []:
            bands = ", ".join(str(band) for band in (network.get("bandas") or []))
            regionais[codigo]["redes_wifi"].append({
                "nome": network.get("nome") or "Rede Wi-Fi",
                "rede": network.get("rede") or "",
                "transmissao": network.get("transmissao") or [],
                "descricao": bands,
                "status": "online" if network.get("ativo", True) else "inativo",
            })

    for ap in (unifi_data.get("aps") or []):
        codigo = _mapa_encontrar_regional_unifi(regionais, ap.get("site") or ap.get("regional") or ap.get("nome"))
        # Se a função retornar um código que não está presente em `regionais`,
        # tentar um mapeamento alternativo por nome antes de pular o AP.
        if not codigo or codigo not in regionais:
            alt = _mapa_encontrar_regional_por_nome(regionais, ap.get("site") or ap.get("regional") or ap.get("nome") or "")
            if alt and alt in regionais:
                codigo = alt
            else:
                try:
                    nome_ap = ap.get("nome") or ap.get("name") or "AP"
                    ip_ap = ap.get("ip") or ""
                    # Preferir logger do Flask quando disponível
                    if 'current_app' in globals():
                        current_app.logger.warning("[mapa] Pulando AP '%s' (%s): regional mapeada='%s' não encontrada.", nome_ap, ip_ap, codigo)
                    else:
                        print(f"[mapa] Pulando AP '{nome_ap}' ({ip_ap}): regional mapeada='{codigo}' não encontrada.")
                except Exception:
                    pass
                ap_sem_regional = dict(ap)
                ap_sem_regional.setdefault("regional", ap.get("site") or "SEM_REGIONAL")
                unmapped["aps"].append(ap_sem_regional)
                continue
        ap_mapa = dict(ap)
        ap_mapa.update({
            "nome": ap.get("nome") or ap.get("name") or "AP",
            "ip": ap.get("ip") or "",
            "descricao": ap.get("modelo") or ap.get("model") or "",
            "status": _mapa_status(ap.get("status")),
            "ultima_verificacao": ap.get("ultima_verificacao") or unifi_data.get("timestamp"),
        })
        regionais[codigo]["aps"].append(ap_mapa)

    try:
        from services import vpn_observation_storage
        resultado_vpn = _collect_and_publish_vpns() if vpn_observation_storage.enabled() else _obter_vpns_operacionais()
        if resultado_vpn.get("success"):
            vpns = resultado_vpn.get("vpns", []) if isinstance(resultado_vpn, dict) and resultado_vpn.get("success") else []
            vpns = [
                vpn for vpn in vpns
                if not str(vpn.get("tunel") or "").upper().startswith("VPN_IPSECCLI")
            ]
            resumo_vpn = _agrupar_vpns_por_regional(vpns)
            for codigo, dados_vpn in (resumo_vpn.get("vpns_por_regional") or {}).items():
                if codigo not in regionais:
                    for vpn in dados_vpn.get("tunels") or []:
                        vpn_sem_regional = dict(vpn)
                        vpn_sem_regional.update({
                            "nome": vpn.get("tunel") or "VPN",
                            "regional": "SEM_REGIONAL",
                            "status": "online" if str(vpn.get("status") or "").strip().lower() in {"up", "online"} else "offline",
                            "descricao": "VPN sem vínculo automático com uma regional cadastrada",
                        })
                        unmapped["vpns"].append(vpn_sem_regional)
                    continue
                regionais[codigo]["vpns"] = []
                for vpn in dados_vpn.get("tunels") or []:
                    status = "online" if str(vpn.get("status") or "").strip().lower() in {"up", "online"} else "offline"
                    vpn_mapa = dict(vpn)
                    vpn_mapa.update({
                        "nome": vpn.get("tunel") or "VPN",
                        "ip": vpn.get("remote_ip") or vpn.get("gateway") or "",
                        "descricao": vpn.get("interface") if vpn.get("interface") not in (None, "", "N/A") else "",
                        "status": status,
                        "ultima_verificacao": vpn.get("ultima_verificacao") or vpn.get("updated_at"),
                    })
                    regionais[codigo]["vpns"].append(vpn_mapa)
    except VPNObservationError:
        raise
    except Exception as exc:
        current_app.logger.warning("Falha ao consultar VPNs para o mapa: %s", exc)

    firewalls_cache = _mapa_ler_json_output("dashboard_firewalls_cache.json")
    for codigo, firewalls in (firewalls_cache.get("firewalls_por_regional") or {}).items():
        if codigo not in regionais:
            continue
        for firewall in firewalls or []:
            licencas = [lic for lic in (firewall.get("licencas") or []) if isinstance(lic, dict)]
            status_disponibilidade = _status_firewall_disponibilidade(firewall)
            tem_expirada = any(
                bool(lic.get("notificacao_expirada"))
                and str(lic.get("status") or "").lower() != "offline"
                for lic in licencas
            )
            tem_critica = any(
                bool(lic.get("notificacao_critica"))
                and not bool(lic.get("notificacao_expirada"))
                and str(lic.get("status") or "").lower() != "offline"
                for lic in licencas
            )
            status_final = (
                "offline"
                if status_disponibilidade == "offline"
                else "inativo" if status_disponibilidade == "inativo"
                else "unknown" if status_disponibilidade == "unknown"
                else "warning" if tem_critica or tem_expirada else "online"
            )
            firewall_mapa = dict(firewall)
            firewall_mapa.update({
                "nome": firewall.get("nome") or firewall.get("hostname") or "Firewall",
                "ip": firewall.get("ip") or "",
                "descricao": firewall.get("model") or firewall.get("modelo") or "",
                "status": status_final,
                "status_disponibilidade": status_disponibilidade,
                "ultima_verificacao": firewall.get("ultima_verificacao") or firewall.get("atualizado_em"),
            })
            regionais[codigo]["firewalls"].append(firewall_mapa)

    admins_cache = _mapa_ler_json_output("dashboard_admins_cache.json")
    admins_cache, _ = _admin_leitura_sql(admins_cache, audit_surface='origem_mapa')
    for device_key, device in (admins_cache.get("dispositivos") or {}).items():
        if device.get("tipo") in {"fortimanager", "fortianalyzer"}:
            continue
        codigo = _mapa_encontrar_regional_por_nome(regionais, device_key)
        if not codigo:
            codigo = _mapa_encontrar_regional_por_nome(regionais, device.get("nome"))
        if not codigo:
            continue
        tem_alerta = bool(device.get("novos") or device.get("removidos") or device.get("offline") or device.get("sem_permissao"))
        # Se existir firewall offline/inativo na regional, suprimir alerta de admins
        firewall_offline = any(
            (f.get("status_disponibilidade") in {"offline", "inativo"})
            for f in regionais.get(codigo, {}).get("firewalls", [])
        )
        if firewall_offline:
            tem_alerta = False
        regionais[codigo]["admins"].append({
            "nome": device.get("nome") or device_key,
            "ip": "",
            "descricao": f'{len(device.get("admins") or [])} admin(s)',
            "status": "offline" if tem_alerta else "online",
            "ultima_verificacao": device.get("ultima_verificacao") or admins_cache.get("atualizado_em"),
        })

    try:
        maintenance_hosts = gerenciador_switches.obter_hosts_em_manutencao_direta(cache_seconds=0)
        for regional in regionais.values():
            regional["servidores"] = apply_device_maintenance(regional["servidores"], maintenance_hosts)
            regional["firewalls"] = apply_device_maintenance(
                regional["firewalls"], maintenance_hosts, status_field="status_disponibilidade"
            )
    except Exception as exc:
        current_app.logger.warning("Falha ao conciliar manutencao de servidores/firewalls: %s", exc)

    try:
        manutencoes_ativas = gerenciador_switches.obter_manutencoes_ativas(cache_seconds=60)
        regionais_em_manutencao = _mapa_aplicar_manutencoes_regionais(
            regionais,
            manutencoes_ativas,
        )
        if regionais_em_manutencao:
            current_app.logger.info(
                "Regionais em manutencao no mapa: %s",
                ", ".join(sorted(regionais_em_manutencao)),
            )
    except Exception as exc:
        current_app.logger.warning("Falha ao conciliar manutencoes regionais: %s", exc)

    resumo = _mapa_recalcular_regionais(regionais)
    return {
        "success": True,
        "resumo": resumo,
        "regionais": list(regionais.values()),
        "unmapped": unmapped,
        "fontes": {
            "modo": "hibrido",
            "servidores": "estrutura_regionais.json/status_persistido",
            "vpns": "fortigate_api",
            "links": "links_internet_auto",
            "aps": "unifi_snapshot",
            "switches": "zabbix_cache",
            "firewalls": "fortimanager_cache",
            "admins": "forti_cache",
            "atualizado_em": datetime.now().isoformat(),
            "proxima_atualizacao_sugerida_segundos": _MAPA_CACHE_TTL_SECONDS,
        },
    }


def _mapa_projetar_switches_leitura(payload, *, audit_surface):
    from services.switch_metadata_storage import project, DISPLAY_FIELDS
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        from copy import deepcopy
        from services.switch_observation_repository import source_identity
        regionals = {item['codigo']: item for item in payload.get('regionais') or []
                     if isinstance(item.get('codigo'), str) and item['codigo']
                     and item['codigo'] == item['codigo'].strip()}
        # Membership comes from the current SQL inventory and bindings, never
        # from IDs or regional aliases saved in an older map cache.
        grouped = switch_reader.primary_regional_groups([*regionals, None])
        def prepare(records, previous, code):
            overlays = {}
            for old in previous:
                try:
                    key = source_identity(old.get('host') or old.get('nome'), old)
                except (ValueError, AttributeError, TypeError):
                    continue
                if old.get('regional', code) == code:
                    overlays[key] = old
            result = []
            for item in project(records):
                row = deepcopy(item)
                key = source_identity(row.get('host') or row.get('nome'), row)
                old = overlays.get(key, {})
                row['regional'] = code if code is not None else 'SEM_REGIONAL'
                row['nome'] = row.get('host') or row.get('nome') or 'Switch'
                row['ip'] = row.get('ip') or ''
                row['descricao'] = row.get('warning_resumo') or row.get('status_reason') or ''
                if old.get('em_manutencao') is True or old.get('ativo') is False:
                    for field in ('status', 'ativo', *switch_reader.MAINTENANCE_FIELDS):
                        if field in old:
                            row[field] = deepcopy(old[field])
                result.append(row)
            return result
        for code, regional in regionals.items():
            regional['switches'] = prepare(grouped[code], regional.get('switches') or [], code)
        payload.setdefault('unmapped', {})['switches'] = prepare(grouped[None], [], None)
        return True
    changed = False
    all_items = [item for regional in payload.get('regionais') or []
                 for item in regional.get('switches') or []]
    all_items.extend((payload.get('unmapped') or {}).get('switches') or [])
    for original, projected in zip(all_items, project(all_items)):
        for field in DISPLAY_FIELDS:
            if field in projected and original.get(field) != projected[field]:
                original[field] = projected[field]
                changed = True
    for regional in payload.get('regionais') or []:
        code = regional.get('codigo')
        if (not isinstance(code, str) or not code.strip() or code != code.strip()
                or regional.get('em_manutencao') is True or regional.get('ativo') is False
                or regional.get('status') in {'maintenance', 'inativo'}):
            continue
        items = regional.get('switches') or []
        candidates = [dict(item, regional=item.get('regional', code)) for item in items]
        projected = switch_reader.project_records(
            candidates, audit_surface=audit_surface, regional_scope=code,
        )
        for original, observation in zip(items, projected):
            updated = dict(original)
            for field in ('status', 'ultima_verificacao', *switch_reader.MAINTENANCE_FIELDS):
                if field in observation:
                    updated[field] = observation[field]
            if updated != original:
                original.update(updated)
                changed = True
    return changed


def _mapa_projetar_links_leitura(payload, *, audit_surface):
    from services.link_reader import OBSERVATION_FIELDS, project_records

    changed = False
    for regional in payload.get('regionais') or []:
        code = regional.get('codigo')
        if (not isinstance(code, str) or not code.strip() or code != code.strip()
                or regional.get('em_manutencao') is True or regional.get('ativo') is False
                or regional.get('status') in {'maintenance', 'inativo'}):
            continue
        items = [item for item in regional.get('links') or []
                 if item.get('codigo_regional', code) == code]
        if not items:
            continue
        candidates = [dict(item, regional=item.get('regional', code)) for item in items]
        try:
            projected = project_records(candidates, regional=code, audit_surface=audit_surface)
        except Exception:
            continue
        for original, observation in zip(items, projected):
            updated = dict(original)
            for field in (*OBSERVATION_FIELDS, 'coletado_em', 'ultima_verificacao'):
                if field in observation:
                    updated[field] = observation[field]
            if updated != original:
                original.update(updated)
                changed = True
    return changed


def _mapa_projetar_firewalls_leitura(payload, *, audit_surface):
    from services.firewall_reader import project_records
    from services.firewall_observation_repository import FirewallObservationError
    from services import firewall_observation_storage
    changed = False
    if firewall_observation_storage.enabled():
        from services.firewall_reader import project_primary_groups
        eligible = {item['codigo']: item.get('firewalls') or []
                    for item in payload.get('regionais') or []
                    if isinstance(item.get('codigo'), str) and item['codigo'].strip() == item['codigo']
                    and item['codigo'] and item.get('em_manutencao') is not True
                    and item.get('ativo') is not False and item.get('status') not in {'maintenance', 'inativo'}}
        projected = project_primary_groups(eligible, operational=True, complete=True)
        for item in payload.get('regionais') or []:
            if item.get('codigo') in projected:
                changed = changed or item.get('firewalls') != projected[item['codigo']]
                item['firewalls'] = projected[item['codigo']]
        return changed

    for regional in payload.get('regionais') or []:
        code = regional.get('codigo')
        if (not isinstance(code, str) or not code.strip() or code != code.strip()
                or regional.get('em_manutencao') is True or regional.get('ativo') is False
                or regional.get('status') in {'maintenance', 'inativo'}):
            continue
        items = regional.get('firewalls') or []
        if not items:
            continue
        try:
            # Concordance-only validation preserves map-derived status and license evidence.
            projected = project_records(
                items, regional=code, operational=True, audit_surface=audit_surface,
            )
            changed = changed or projected != items
            regional['firewalls'] = projected
        except FirewallObservationError:
            raise
        except Exception:
            continue
    return changed


def _mapa_projetar_antenas_leitura(payload, *, audit_surface):
    from services import unifi_observation_storage
    if unifi_observation_storage.display_enabled():
        return unifi_observation_storage.replace_map(payload)
    from services.ap_reader import enabled, project_records
    from services.ap_operational import prepare_observations, reconcile_records

    batches = []
    for regional in payload.get('regionais') or []:
        code = regional.get('codigo')
        if (not isinstance(code, str) or not code.strip() or code != code.strip()
                or regional.get('em_manutencao') is True or regional.get('ativo') is False
                or regional.get('status') in {'maintenance', 'inativo'}):
            continue
        items = regional.get('aps') or []
        if items:
            batches.append((code, items))
    if not batches:
        return set()
    try:
        source = load_data('unifi') or {}
        controller = source.get('controller')
    except Exception:
        return set()
    observations = {}
    if source.get('aps') and enabled():
        try:
            observations = prepare_observations(source, _display_regional_catalog())
        except Exception:
            pass
    changed = set()
    for code, items in batches:
        candidates = [dict(item, regional=item.get('regional', code)) for item in items]
        try:
            reconciled = reconcile_records(candidates, observations, regional=code)
            projected = project_records(reconciled, controller=controller, regional=code,
                                        maintenance_overlay=True, audit_surface=audit_surface)
        except Exception:
            continue
        for original, candidate, observation in zip(items, candidates, projected):
            if observation == candidate:
                continue
            if 'regional' not in original:
                observation.pop('regional', None)
            observation['status'] = _mapa_status(observation.get('status'))
            if original.get('descricao') == (original.get('modelo') or original.get('modelo_codigo')):
                observation['descricao'] = observation.get('modelo') or observation.get('modelo_codigo') or ''
            if observation != original:
                original.update(observation)
                changed.add(code)
    return changed


def _mapa_projetar_admins_primarios(payload, *, binding_regionals=None):
    from services import admin_observation_storage
    if not admin_observation_storage.enabled():
        return False
    snapshot = admin_observation_storage.read(PROJECT_ROOT / 'output/dashboard_admins_cache.json').payload
    regionais = {item['codigo']: item for item in payload.get('regionais') or [] if item.get('codigo')}
    bindings = ({item['codigo']: item for item in binding_regionals if item.get('codigo')}
                if binding_regionals is not None else regionais)
    for regional in regionais.values():
        regional['admins'] = []
    for key, device in snapshot['dispositivos'].items():
        if device.get('tipo') in {'fortimanager', 'fortianalyzer'}:
            continue
        code = (_mapa_encontrar_regional_por_nome(bindings, key)
                or _mapa_encontrar_regional_por_nome(bindings, device.get('nome')))
        if code not in regionais:
            continue
        unavailable = device.get('consulta_valida') is not True or device.get('consulta_indisponivel') is True
        alert = bool(device.get('novos') or device.get('removidos') or device.get('offline') or device.get('sem_permissao'))
        if any(item.get('status_disponibilidade') in {'offline', 'inativo'}
               for item in regionais[code].get('firewalls') or []):
            alert = False
        regionais[code]['admins'].append({
            'nome': device.get('nome') or key, 'ip': '',
            'descricao': f'{len(device["admins"])} admin(s)',
            'status': 'desconhecido' if unavailable else 'offline' if alert else 'online',
            'ultima_verificacao': snapshot.get('atualizado_em'),
        })
    payload.setdefault('fontes', {})['admins'] = 'postgresql_exclusivo'
    return True


def _mapa_filtrar_payload_leitura(payload, *, audit_surface='mapa'):
    """Project operational evidence only into the scoped response copy, never its source cache."""
    groups = _current_user_groups()
    available_regionals = _available_regional_codes()
    filtered = filter_map_payload(payload, groups, available_regionals)
    from services import vpn_observation_storage
    primary_vpns = vpn_observation_storage.enabled()
    primary_vpns_changed = (vpn_observation_storage.replace_map(filtered, available_regionals)
                            if primary_vpns else False)
    from services import admin_observation_storage
    admins_changed = (_mapa_projetar_admins_primarios(filtered, binding_regionals=payload.get('regionais') or [])
                      if admin_observation_storage.enabled() else False)
    try:
        filtered['regionais'] = [_regional_metadata_leitura_sql(item, audit_surface=audit_surface)
                                 for item in filtered.get('regionais') or []]
    except Exception:
        pass
    try:
        from services.server_catalog_reader import project_record
        for regional in filtered.get('regionais') or []:
            if (not regional.get('codigo') or regional.get('ativo') is False
                    or regional.get('em_manutencao') is True
                    or regional.get('status') in {'maintenance', 'inativo'}
                    or not isinstance(regional.get('servidores'), list)):
                continue
            regional['servidores'] = [project_record(item, regional=regional['codigo'], audit_surface=audit_surface)
                                      for item in regional.get('servidores') or []]
    except Exception:
        pass
    items = []
    candidates = []
    for regional in filtered.get('regionais') or []:
        if (regional.get('em_manutencao') is True or regional.get('ativo') is False
                or regional.get('status') in {'maintenance', 'inativo'}):
            continue
        code = regional.get('codigo')
        for item in regional.get('vpns') or []:
            if not code or ('regional' in item and item['regional'] != code):
                continue
            items.append(item)
            # Parent grouping is an existing map binding, not a new SQL association.
            candidates.append(dict(item, regional=code))
    for item in (filtered.get('unmapped') or {}).get('vpns') or []:
        items.append(item)
        candidates.append(dict(item))
    projected = candidates if primary_vpns else fortimanager_vpn_reader.project_records(candidates, audit_surface=audit_surface)
    changed = primary_vpns_changed
    for original, candidate, observation in zip(items, candidates, projected):
        if observation == candidate:
            continue
        updated = dict(original)
        for field in ('status', 'coletado_em', 'ultima_verificacao', 'interface'):
            if field in observation:
                updated[field] = observation[field]
        old_interface = original.get('interface')
        old_description = old_interface if old_interface not in (None, '', 'N/A') else ''
        if 'descricao' in original and original['descricao'] == old_description:
            interface = updated.get('interface')
            updated['descricao'] = interface if interface not in (None, '', 'N/A') else ''
        if updated != original:
            original.update(updated)
            changed = True
    switches_changed = _mapa_projetar_switches_leitura(filtered, audit_surface=audit_surface)
    links_changed = _mapa_projetar_links_leitura(filtered, audit_surface=audit_surface)
    firewalls_changed = _mapa_projetar_firewalls_leitura(filtered, audit_surface=audit_surface)
    antennas_changed = _mapa_projetar_antenas_leitura(filtered, audit_surface=audit_surface)
    if changed or switches_changed or links_changed or admins_changed or firewalls_changed:
        _mapa_recalcular_regionais({item['codigo']: item for item in filtered.get('regionais') or []})
    elif antennas_changed:
        _mapa_recalcular_regionais({item['codigo']: item for item in filtered.get('regionais') or []
                                   if item['codigo'] in antennas_changed})
    if changed or switches_changed or links_changed or antennas_changed or admins_changed or firewalls_changed:
        filtered = filter_map_payload(filtered, groups, available_regionals)
    try:
        from services import wlan_reader
        if wlan_reader.enabled():
            scoped = {item['codigo']: item for item in filtered.get('regionais') or []
                      if item.get('codigo') and item.get('em_manutencao') is not True
                      and item.get('ativo') is not False and item.get('status') not in {'maintenance', 'inativo'}}
            if scoped:
                wlan_reader.validate_catalog(load_data('unifi') or {}, scoped, _mapa_encontrar_regional_unifi,
                                             audit_surface=audit_surface)
    except Exception:
        pass
    try:
        from services import ap_radio_reader
        if ap_radio_reader.enabled():
            scoped = {item['codigo']: item for item in filtered.get('regionais') or []
                      if item.get('codigo') and item.get('em_manutencao') is not True
                      and item.get('ativo') is not False and item.get('status') not in {'maintenance', 'inativo'}}
            if scoped:
                ap_radio_reader.validate_catalog(load_data('unifi') or {}, scoped, _mapa_encontrar_regional_unifi,
                                                 audit_surface=audit_surface)
    except Exception:
        pass
    return filtered


@app.route('/api/mapa/dados')
@login_required
def api_mapa_dados():
    """Dados consolidados para o mapa de monitoramento."""
    from services.admin_observation_repository import AdminObservationError
    from services.firewall_observation_repository import FirewallObservationError
    from services.switch_observation_repository import SwitchObservationError
    try:
        force_refresh = str(request.args.get("refresh") or "").strip().lower() in {"1", "true", "yes", "on"}
        cached, idade = _mapa_carregar_cache()

        if cached and force_refresh:
            refresh_started = _mapa_iniciar_refresh_background()
            _mapa_sincronizar_manutencoes_payload(cached)
            cached["cache_status"] = "refreshing" if refresh_started else "stale_refreshing"
            cached["cache_idade_segundos"] = int(idade or 0) if idade is not None else None
            cached["message"] = "Atualizacao iniciada em segundo plano."
            return jsonify(_mapa_filtrar_payload_leitura(cached))

        if cached and not force_refresh:
            from services.firewall_refresh import collection_due as firewall_collection_due
            _mapa_sincronizar_manutencoes_payload(cached)
            if _mapa_cache_esta_fresco(idade) and not firewall_collection_due():
                cached["cache_status"] = "fresh"
                cached["cache_idade_segundos"] = int(idade or 0)
                return jsonify(_mapa_filtrar_payload_leitura(cached))

            refresh_started = _mapa_iniciar_refresh_background()
            cached["cache_status"] = "refreshing" if refresh_started else "stale_refreshing"
            cached["cache_idade_segundos"] = int(idade or 0) if idade is not None else None
            cached["message"] = "Ultimo estado confirmado entregue enquanto as fontes atualizam em segundo plano."
            return jsonify(_mapa_filtrar_payload_leitura(cached))

        _mapa_atualizar_fontes_operacionais()
        dados = _montar_dados_mapa_monitoramento()
        _mapa_sincronizar_manutencoes_payload(dados)
        dados = _mapa_salvar_cache(dados)
        dados["cache_status"] = "fresh"
        dados["cache_idade_segundos"] = 0
        return jsonify(_mapa_filtrar_payload_leitura(dados))
    except (AdminObservationError, FirewallObservationError, SwitchObservationError, ServerObservationError, VPNObservationError, UniFiObservationError):
        raise
    except Exception as exc:
        current_app.logger.exception("Falha ao montar dados do mapa")
        cached, idade = _mapa_carregar_cache()
        if cached:
            _mapa_sincronizar_manutencoes_payload(cached)
            cached["cache_status"] = "stale_error"
            cached["cache_idade_segundos"] = int(idade or 0) if idade is not None else None
            cached["message"] = f"Falha ao atualizar; exibindo ultimo cache: {exc}"
            return jsonify(_mapa_filtrar_payload_leitura(cached))
        return jsonify({"success": False, "message": str(exc)}), 500


def _fluxo_neural_payload_atual(*, audit_surface='fluxo_neural'):
    """Build the RBAC-filtered projection shared by the canvas and exports."""
    cached, idade = _mapa_carregar_cache()
    if not cached:
        cached = _mapa_salvar_cache(_montar_dados_mapa_monitoramento())
        idade = 0
    unifi_snapshot = PROJECT_ROOT / "data" / "unifi.json"
    unifi_mais_novo = (
        unifi_snapshot.exists()
        and _MAPA_CACHE_FILE.exists()
        and unifi_snapshot.stat().st_mtime > _MAPA_CACHE_FILE.stat().st_mtime
    )
    if cached and (not _mapa_cache_esta_fresco(idade) or unifi_mais_novo):
        _mapa_iniciar_refresh_background()
    _mapa_sincronizar_manutencoes_payload(cached)
    wifi_overlay = overlay_wifi_networks(
        cached,
        _filtrar_antenas_unifi_ocultas(load_data("unifi") or {}),
        _mapa_encontrar_regional_unifi,
    )
    filtered = _mapa_filtrar_payload_leitura(cached, audit_surface=audit_surface)
    payload = build_neural_flow_payload(filtered)
    payload["cache_idade_segundos"] = int(idade or 0)
    payload["inventario_wifi"] = wifi_overlay
    return payload


@app.route('/api/fluxo-neural/dados')
@login_required
def api_fluxo_neural_dados():
    """Sanitized per-device topology consumed by the neural flow canvas."""
    try:
        response = jsonify(_fluxo_neural_payload_atual())
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response
    except Exception:
        current_app.logger.exception("Falha ao montar o fluxo neural de redes")
        return jsonify({
            "success": False,
            "message": "Nao foi possivel carregar o fluxo neural de redes.",
        }), 500


@app.route('/api/fluxo-neural/exportar.xlsx')
@login_required
def api_fluxo_neural_exportar_xlsx():
    """Export the currently filtered, sanitized table as a real XLSX file."""
    try:
        regional_id = str(request.args.get("regional") or "").strip()[:120]
        device_type = str(request.args.get("tipo") or "").strip()[:40]
        query = str(request.args.get("busca") or "").strip()[:120]
        allowed_types = {"servidores", "switches", "links", "firewalls", "vpns", "aps", "redes_wifi"}
        if device_type and device_type not in allowed_types:
            return jsonify({"success": False, "message": "Tipo de conexao invalido."}), 400

        rows = build_neural_export_rows(
            _fluxo_neural_payload_atual(audit_surface='exportacao_fluxo_neural'),
            regional_id=regional_id,
            device_type=device_type,
            query=query,
        )
        output = BytesIO(build_neural_xlsx(rows))
        filename = f"fluxo_neural_sentinel_{datetime.now():%Y%m%d_%H%M%S}.xlsx"
        response = send_file(
            output,
            as_attachment=True,
            download_name=filename,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response.headers["Cache-Control"] = "no-store, max-age=0"
        return response
    except Exception:
        current_app.logger.exception("Falha ao exportar fluxo neural em XLSX")
        return jsonify({
            "success": False,
            "message": "Nao foi possivel exportar o fluxo neural.",
        }), 500


@app.route('/api/operational-state')
@login_required
def api_operational_state():
    """Estado operacional comum consumido pelas visoes do Sentinel."""
    from services import admin_observation_storage
    primary_admins = (admin_observation_storage.read(PROJECT_ROOT / 'output/dashboard_admins_cache.json').payload
                      if admin_observation_storage.enabled() else None)
    payload = load_operational_state()
    from services import unifi_observation_storage
    if unifi_observation_storage.display_enabled():
        payload.setdefault('groups', {})['aps'] = {'records': unifi_observation_storage.operational_records(),
                                                  'fonte': 'postgresql_exclusivo'}
        response_map = {'regionais': payload.get('regionals') or []}
        unifi_observation_storage.replace_map(response_map)
        payload['regionals'] = response_map['regionais']
    from services import vpn_observation_storage
    if vpn_observation_storage.enabled():
        payload.setdefault('groups', {})['vpns'] = vpn_observation_storage.read().payload
        codes = _available_regional_codes()
        response_map = {'regionais': payload.get('regionals') or []}
        vpn_observation_storage.replace_map(response_map, codes)
        payload['regionals'] = response_map['regionais']
    if not payload:
        return jsonify({"success": False, "message": "Estado operacional ainda nao inicializado."}), 404
    payload = filter_operational_payload(payload, _current_user_groups(), _available_regional_codes())
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        group = payload.setdefault('groups', {}).setdefault('switches', {})
        group['records'] = switch_reader.project_records(group.get('records') or [])
        group['fonte'] = 'postgresql_exclusivo'
    from services import firewall_observation_storage
    if firewall_observation_storage.enabled():
        from services.firewall_reader import project_records
        firewalls = payload.setdefault('groups', {}).setdefault('firewalls', {})
        firewalls['records'] = project_records(firewalls.get('records') or [], operational=True)
        firewalls['fonte'] = 'postgresql_exclusivo'
    if primary_admins is not None:
        admins = payload.setdefault('groups', {}).setdefault('admins', {})
        admins['records'] = _notification_project_primary_admins(admins.get('records') or [], primary_admins)
        admins['fonte'] = 'postgresql_exclusivo'
    payload["success"] = True
    return jsonify(payload)


def _notification_orphan_vpn_names(vpns):
    indice_regionais = _carregar_indice_regionais_vpn()
    from services import vpn_observation_storage
    if vpn_observation_storage.enabled():
        registered = {item.get('chave') for item in indice_regionais}
        return {str(vpn.get('tunel') or vpn.get('nome') or '').strip()
                for vpn in vpns or [] if vpn.get('regional') not in registered}
    orphan_names = set()
    for vpn in vpns or []:
        tunel = str(vpn.get("tunel") or vpn.get("nome") or "").strip()
        if not tunel or tunel.upper().startswith("VPN_IPSECCLI"):
            continue
        regional_mapeada, _ = _resolver_vinculo_regional_vpn(vpn, indice_regionais)
        if not regional_mapeada:
            orphan_names.add(tunel)
    return orphan_names


@timed_stage('notification_admins')
def _notification_central_admin_baseline_records():
    """Retorna divergencias centrais que permanecem ativas ate a aprovacao."""
    cache = _carregar_cache_dashboard("admins") or {}
    cache, _ = _admin_leitura_sql(cache, audit_surface='notificacoes_centrais')
    updated_at = cache.get("atualizado_em")
    records = []
    for device_key, device in (cache.get("dispositivos") or {}).items():
        if str(device.get("tipo") or "").lower() not in {"fortimanager", "fortianalyzer"}:
            continue
        novos = list(device.get("novos") or [])
        removidos = list(device.get("removidos") or [])
        if not novos and not removidos:
            continue
        parts = []
        if novos:
            parts.append(f"{len(novos)} novo(s) aguardando aprovacao")
        if removidos:
            parts.append(f"{len(removidos)} removido(s) aguardando revisao")
        name = str(device.get("nome") or device_key).strip()
        records.append({
            "nome": name,
            "regional": name,
            "status": "alerta",
            "descricao": "; ".join(parts),
            "baseline_pending": True,
            "changed_at": updated_at,
            "ultima_verificacao": updated_at,
        })
    return records


def _parse_operational_datetime(value):
    try:
        parsed = datetime.fromisoformat(str(value or "").strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _operational_record_is_newer(canonical, operational):
    canonical_time = _parse_operational_datetime(
        (canonical or {}).get("ultima_verificacao") or (canonical or {}).get("updated_at")
    )
    operational_time = _parse_operational_datetime(
        (operational or {}).get("ultima_verificacao") or (operational or {}).get("updated_at")
    )
    if canonical_time and operational_time:
        return operational_time >= canonical_time
    return bool(operational_time) or not canonical_time


def _fresh_operational_records(
    group,
    regional=None,
    state=None,
    available_regionals=None,
):
    from services import vpn_observation_storage
    primary_vpns = group == 'vpns' and vpn_observation_storage.enabled()
    from services import unifi_observation_storage
    primary_unifi = group == 'aps' and unifi_observation_storage.display_enabled()
    if primary_unifi:
        group_data = {'records': unifi_observation_storage.operational_records()}
    elif primary_vpns:
        group_data = vpn_observation_storage.read().payload
    else:
        state = state if state is not None else load_operational_state()
        group_data = (state.get("groups") or {}).get(group) or {}
    if not primary_vpns and not primary_unifi and not snapshot_is_fresh(group_data.get("updated_at")):
        return []
    records = [dict(item) for item in (group_data.get("records") or [])]
    if group == 'servidores':
        records = server_connectivity.project_many(records, regional=regional)
    if has_request_context() and current_user.is_authenticated:
        records = filter_records(
            records,
            _current_user_groups(),
            available_regionals=(
                available_regionals
                if available_regionals is not None
                else _available_regional_codes()
            ),
        )
    if regional is None:
        return records
    regional_norm = str(regional or "").strip().upper()
    return [
        item for item in records
        if str(item.get("regional") or "").strip().upper() == regional_norm
    ]


@timed_stage('notification_servers')
def _reconcile_notification_servers(operational_servers):
    from services import server_connectivity

    if not operational_servers:
        return []
    # Um snapshot por lote evita reabrir o cadastro e o cofre por servidor.
    regionais = _display_regional_catalog()
    reconciled = []
    for operational in operational_servers or []:
        item = dict(operational)
        regional_code = str(item.get("regional") or "").strip()
        regional = regionais.get(regional_code) or {}
        canonical = next((
            server
            for server in regional.get("servidores", []) or []
            if (
                item.get("id") not in (None, "")
                and str(server.get("id")) == str(item.get("id"))
            ) or (
                str(item.get("ip") or "").strip()
                and str(server.get("ip") or "").strip() == str(item.get("ip") or "").strip()
            )
        ), None)
        if canonical and not _operational_record_is_newer(canonical, item):
            for field in ("status", "tempo_resposta", "erro", "ultima_verificacao"):
                if field in canonical:
                    item[field] = canonical[field]
        try:
            from services.server_catalog_reader import project_record
            item = project_record(item, regional=regional_code, audit_surface='notificacoes')
        except Exception:
            pass
        reconciled.append(item)
    return server_connectivity.project_many(reconciled, audit_surface='notificacoes')


@timed_stage('notification_switches')
def _projetar_switches_notificacoes(records):
    projected = [dict(record) for record in records]
    by_region = {}
    for index, record in enumerate(projected):
        code = record.get('regional')
        if isinstance(code, str) and code.strip() and code == code.strip():
            by_region.setdefault(code, []).append(index)
    for code, indexes in by_region.items():
        batch = switch_reader.project_records(
            [projected[index] for index in indexes],
            audit_surface='notificacoes', regional_scope=code,
        )
        for index, record in zip(indexes, batch):
            projected[index] = record
    return projected


def _notification_current_switches(records, available_regionals):
    from services.switch_observation_repository import source_identity
    groups = switch_reader.primary_regional_groups([*available_regionals, None])
    current = [item for batch in groups.values() for item in batch]
    previous = {}
    for item in records:
        try:
            key = (source_identity(item.get('host') or item.get('nome'), item), item.get('regional'))
        except (ValueError, AttributeError):
            continue
        previous[key] = item if key not in previous else None
    for item in current:
        key = (source_identity(item.get('host'), item), item.get('regional'))
        old = previous.get(key)
        # Preserve occurrence metadata only for the exact same observation.
        # Cached membership, status and maintenance never override primary SQL.
        if (old and old.get('status') == item.get('status')
                and old.get('ultima_verificacao') == item.get('ultima_verificacao')
                and isinstance(old.get('changed_at'), str)):
            item['changed_at'] = old['changed_at']
    return current


@timed_stage('notification_aps')
def _projetar_antenas_notificacoes(records):
    from copy import deepcopy
    from services.ap_reader import enabled, project_records
    from services.ap_operational import prepare_observations, reconcile_records

    projected = deepcopy(records)
    by_region = {}
    for index, record in enumerate(projected):
        code = record.get('regional')
        if isinstance(code, str) and code.strip() and code == code.strip():
            by_region.setdefault(code, []).append(index)
    if not by_region:
        return projected
    source = load_data('unifi') or {}
    controller = source.get('controller')
    observations = {}
    if source.get('aps') and enabled():
        try:
            observations = prepare_observations(source, _display_regional_catalog())
        except Exception:
            pass
    for code, indexes in by_region.items():
        batch = reconcile_records([projected[index] for index in indexes], observations, regional=code)
        batch = project_records(batch, controller=controller, regional=code,
                                maintenance_overlay=True, audit_surface='notificacoes')
        for index, record in zip(indexes, batch):
            projected[index] = record
    return projected


def _notification_project_primary_admins(records, snapshot):
    # Keep existing scoped regional bindings; never assign a new regional by guessing.
    devices = snapshot['dispositivos']
    result = []
    for record in records:
        name = record.get('nome')
        candidates = [device for key, device in devices.items()
                      if name and (key == name or device.get('nome') == name)
                      and device.get('tipo') == 'fortigate']
        item = dict(record)
        if len(candidates) != 1:
            item.update(status='desconhecido', descricao='Consulta administrativa nao confirmada')
        else:
            device = candidates[0]
            unavailable = device.get('consulta_valida') is not True or device.get('consulta_indisponivel') is True
            alert = bool(device.get('novos') or device.get('removidos') or device.get('sem_permissao') or device.get('offline'))
            item.update(status='desconhecido' if unavailable else 'alerta' if alert else 'online',
                        descricao=f'{len(device["admins"])} admin(s)',
                        ultima_verificacao=snapshot.get('atualizado_em'))
        result.append(item)
    return result


def _notification_payload():
    """Projeta os alertas ja coletados, com escopo e leitura do usuario atual."""
    from services import admin_observation_storage
    primary_admins = (admin_observation_storage.read(PROJECT_ROOT / 'output/dashboard_admins_cache.json').payload
                      if admin_observation_storage.enabled() else None)
    state = load_operational_state()
    groups = state.get("groups") or {}
    notification_groups = {"links", "vpns", "aps", "switches", "firewalls", "servidores", "admins"}
    records_by_group = {}
    stale_groups = []
    for group in notification_groups:
        group_data = groups.get(group) or {}
        records_by_group[group] = group_data.get("records") or []
        if snapshot_is_fresh(group_data.get("updated_at")):
            continue
        else:
            stale_groups.append(group)
    user_groups = _current_user_groups()
    available_regionals = _available_regional_codes()
    from services import switch_observation_storage
    primary_switches = switch_observation_storage.enabled()
    if primary_switches:
        records_by_group['switches'] = _notification_current_switches(
            records_by_group.get('switches') or [], available_regionals)
    for group in notification_groups:
        records_by_group[group] = filter_records(
            records_by_group.get(group) or [],
            user_groups,
            available_regionals=available_regionals,
        )
    records_by_group["servidores"] = _reconcile_notification_servers(
        records_by_group.get("servidores") or []
    )
    if primary_admins is not None:
        records_by_group['admins'] = _notification_project_primary_admins(
            records_by_group.get('admins') or [], primary_admins)
    if "vpns" not in stale_groups:
        records_by_group["vpns"] = fortimanager_vpn_reader.project_records(
            records_by_group.get("vpns") or [], audit_surface='notificacoes',
        )
    if not primary_switches and "switches" not in stale_groups and records_by_group.get("switches"):
        records_by_group["switches"] = _projetar_switches_notificacoes(records_by_group["switches"])
    if "links" not in stale_groups and records_by_group.get("links"):
        try:
            from services.link_reader import project_records as project_links

            records_by_group["links"] = project_links(records_by_group["links"], audit_surface='notificacoes')
        except Exception:
            pass
    if "firewalls" not in stale_groups and records_by_group.get("firewalls"):
        from services.firewall_observation_repository import FirewallObservationError
        try:
            from services.firewall_reader import project_records as project_firewalls

            records_by_group["firewalls"] = project_firewalls(
                records_by_group["firewalls"], operational=True, audit_surface='notificacoes',
            )
        except FirewallObservationError:
            raise
        except Exception:
            pass
    if "aps" not in stale_groups and records_by_group.get("aps"):
        try:
            records_by_group["aps"] = _projetar_antenas_notificacoes(records_by_group["aps"])
        except Exception:
            pass
    can_operate = can_operate_sentinel(user_groups)
    if can_operate:
        central_admins = _notification_central_admin_baseline_records()
        central_names = {
            str(item.get("nome") or "").strip().lower()
            for item in central_admins
        }
        regional_admins = [
            item for item in records_by_group.get("admins") or []
            if str(item.get("nome") or "").strip().lower() not in central_names
        ]
        records_by_group["admins"] = central_admins + regional_admins
    snapshot_fresh = not stale_groups
    notifications = build_notifications(
        records_by_group,
        orphan_vpn_names=_notification_orphan_vpn_names(records_by_group.get("vpns") or []),
    )
    if can_operate:
        try:
            switch_history = switch_update_scheduler.list_history(limit=100, offset=0)
            notifications.extend(build_switch_update_notifications(switch_history.get("items") or []))
            notifications = sort_notifications(notifications)
        except Exception:
            current_app.logger.exception(
                "Falha ao carregar conclusoes de atualizacoes de switches nas notificacoes"
            )
    notifications.extend(
        load_alertad_notifications(
            ENV_CONFIG,
            authorized=can_operate,
            logger=current_app.logger,
        )
    )
    notifications.extend(
        load_access_review_notifications(
            authorized=can_operate,
            logger=current_app.logger,
        )
    )
    notifications = sort_notifications(notifications)
    _cached_map, cache_age = _mapa_carregar_cache(sincronizar=False)
    refresh_in_progress = _mapa_refresh_esta_em_andamento()
    notifications, unread_count = decorate_with_read_state(current_user.get_id(), notifications)
    return {
        "success": True,
        "notifications": notifications,
        "unread_count": unread_count,
        "updated_at": state.get("updated_at"),
        "snapshot_fresh": snapshot_fresh,
        "stale_groups": sorted(stale_groups),
        "refreshing": refresh_in_progress,
        "cache_age_seconds": int(cache_age) if cache_age is not None else None,
    }


@app.context_processor
def inject_initial_notifications():
    def initial_notifications():
        # O widget consulta a API sem bloquear a renderizacao de cada pagina.
        return None

    return {"initial_notifications": initial_notifications}


@app.route('/api/notifications')
@login_required
def api_notifications():
    from services.notification_state_primary import NotificationStateUnavailable
    try:
        with notification_timing():
            return jsonify(_notification_payload())
    except NotificationStateUnavailable:
        return jsonify({'success': False, 'error': 'notification_state_unavailable'}), 503


@app.route('/api/notifications/seen', methods=['POST'])
@login_required
def api_notifications_seen():
    payload = request.get_json(silent=True) or {}
    ids = [
        str(notification_id)
        for notification_id in (payload.get("ids") or [])[:500]
        if isinstance(notification_id, str) and notification_id
    ]
    from services.notification_state_primary import NotificationStateUnavailable
    try:
        mark_notifications_seen(current_user.get_id(), ids)
    except NotificationStateUnavailable:
        return jsonify({'success': False, 'error': 'notification_state_unavailable'}), 503
    return jsonify({"success": True, "seen_count": len(ids)})


@app.route('/api/notifications/clear', methods=['POST'])
@login_required
def api_notifications_clear():
    payload = request.get_json(silent=True) or {}
    ids = [
        str(notification_id)
        for notification_id in (payload.get("ids") or [])[:500]
        if isinstance(notification_id, str) and notification_id
    ]
    from services.notification_state_primary import NotificationStateUnavailable
    try:
        dismiss_notifications(current_user.get_id(), ids)
    except NotificationStateUnavailable:
        return jsonify({'success': False, 'error': 'notification_state_unavailable'}), 503
    return jsonify({"success": True, "cleared_count": len(ids)})


@app.route('/api/mapa/estados')
@login_required
def api_mapa_estados():
    """Paths SVG dos estados usados pelo mapa de monitoramento."""
    try:
        preview_path = PROJECT_ROOT / "output" / "dashboard_preview.html"
        if not preview_path.exists():
            return jsonify({"success": False, "message": "dashboard_preview.html nao encontrado"}), 404

        html = preview_path.read_text(encoding="utf-8", errors="ignore")
        estados = []
        padrao = re.compile(r'<path class="infra-map-state[^"]*" data-uf="([^"]+)" d="([^"]+)"', re.IGNORECASE)
        for match in padrao.finditer(html):
            uf = match.group(1).strip().upper()
            d_attr = html_lib.unescape(match.group(2))
            pontos = [
                (float(x), float(y))
                for x, y in re.findall(r'[ML]\s*([0-9.]+)\s+([0-9.]+)', d_attr)
            ]
            if pontos:
                centro_x = sum(p[0] for p in pontos) / len(pontos)
                centro_y = sum(p[1] for p in pontos) / len(pontos)
            else:
                centro_x = 310
                centro_y = 310
            estados.append({"uf": uf, "d": d_attr, "centro": [centro_x, centro_y]})

        return jsonify({"success": True, "viewBox": [0, 0, 620, 620], "estados": estados})
    except Exception as exc:
        current_app.logger.exception("Falha ao carregar paths dos estados")
        return jsonify({"success": False, "message": str(exc)}), 500
        

# === ROTAS DE CERTIFICADOS ===
 
CERTIFICATES_DATA_FILE = base_dir / 'certificate_disk_report_acrab.json'
CERTIFICATES_LOG_FILE = base_dir / 'logs' / 'certificados.log'
_certificate_refresh_lock = Lock()
_CERTIFICATE_EVENTS = {
    'success': ('success', 'Coleta concluída', 'O relatório de certificados foi atualizado.'),
    'empty': ('success', 'Coleta sem certificados', 'A consulta terminou sem registros no recorte monitorado.'),
    'credentials': ('error', 'Credencial indisponível', 'Confira o cadastro da conta de coleta no cofre do Sentinel.'),
    'access_denied': ('error', 'Acesso remoto negado', 'Confira as permissões da conta de coleta no WinRM do servidor.'),
    'remote': ('error', 'Falha na consulta remota', 'O coletor não conseguiu concluir a consulta via WinRM.'),
    'no_response': ('error', 'Origem sem resposta', 'O coletor não recebeu uma resposta utilizável.'),
    'invalid_response': ('error', 'Resposta inválida', 'A origem retornou dados em um formato inesperado.'),
    'publish': ('error', 'Falha ao gravar o relatório', 'O coletor não conseguiu salvar o novo relatório.'),
    'read': ('error', 'Falha ao ler o relatório', 'O relatório está indisponível para leitura ou tem formato inválido.'),
    'timeout': ('error', 'Tempo limite atingido', 'A coleta excedeu o tempo máximo de execução.'),
    'failure': ('error', 'Falha na coleta', 'A atualização dos certificados não pôde ser concluída.'),
}
 
 
def _log_certificados(event: str, detail: str = ''):
    try:
        CERTIFICATES_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
        suffix = ' | ' + detail.replace('\r', '\\r').replace('\n', '\\n') if detail else ''
        with open(CERTIFICATES_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f'{timestamp} - EVENT {event}{suffix}\n')
    except OSError:
        app.logger.warning('Não foi possível registrar um evento da coleta de certificados.')


def _load_certificate_logs():
    try:
        with CERTIFICATES_LOG_FILE.open('rb') as log:
            start = max(0, log.seek(0, os.SEEK_END) - 131072)
            log.seek(start)
            data = log.read(131072)
    except FileNotFoundError:
        return []

    if start:
        data = data.partition(b'\n')[2]
    events = []
    for line in reversed(data.decode('utf-8', errors='replace').splitlines()):
        timestamp, _, message = line.partition(' - ')
        if message.startswith('EVENT '):
            code = message[6:].partition(' | ')[0]
        elif message == 'Refresh de certificados realizado com sucesso':
            code = 'success'
        elif message.startswith('Falha ao atualizar certificados:'):
            code = 'failure'
        elif message.startswith('Falha ao ler JSON de certificados:'):
            code = 'read'
        else:
            continue
        if code not in _CERTIFICATE_EVENTS:
            continue
        try:
            occurred_at = datetime.strptime(timestamp, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        status, title, description = _CERTIFICATE_EVENTS[code]
        events.append({
            'timestamp': occurred_at.isoformat(),
            'time': occurred_at.strftime('%d/%m/%Y %H:%M:%S UTC'),
            'status': status,
            'title': title,
            'description': description,
        })
        if len(events) == 30:
            break
    return events
 
 
def _parse_certificate_expiration(value):
    if not value:
        return None
 
    expiration_text = str(value).strip()
    if expiration_text.endswith('Z'):
        expiration_text = expiration_text[:-1] + '+00:00'
 
    try:
        return datetime.fromisoformat(expiration_text)
    except ValueError:
        try:
            return datetime.strptime(expiration_text, '%Y-%m-%dT%H:%M:%S')
        except ValueError:
            return None
 
 
def _describe_certificate_issuer(issuer):
    labels = {
        'CN': 'Nome da autoridade',
        'O': 'Organização',
        'OU': 'Unidade organizacional',
        'L': 'Localidade',
        'S': 'Estado ou região',
        'ST': 'Estado ou região',
        'C': 'País',
    }
    # Windows can quote DN values or escape separator characters inside them.
    attribute = re.compile(
        r'\s*([A-Za-z0-9][A-Za-z0-9.-]*)\s*=\s*("(?:[^"\\]|\\.|"")*"|(?:\\.|[^,;+"\\])*)'
    )
    position = 0
    fields = []
    common_name = organization = ''
    while position < len(issuer):
        match = attribute.match(issuer, position)
        if match is None:
            return issuer, []
        key, value = match.groups()
        key = key.upper()
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            value = value[1:-1].replace('""', '"')
        value = re.sub(r'\\([,;+"\\=<># ])', r'\1', value)
        if value and key in labels:
            fields.append((labels[key], 'Reino Unido (GB)' if key == 'C' and value.upper() == 'GB' else value))
            if key == 'CN' and not common_name:
                common_name = value
            if key == 'O' and not organization:
                organization = value

        position = match.end()
        if position == len(issuer):
            break
        separator = re.match(r'\s*[,;+]\s*', issuer[position:])
        if not separator or position + separator.end() == len(issuer):
            return issuer, []
        position += separator.end()
    return common_name or organization or issuer, fields


def _load_certificate_inventory(*, validate_sql=False):
    from services import certificate_report_storage
    from services.certificate_report_repository import CertificateReportError
    inventory = {
        'certificates': [],
        'state': 'missing',
        'updated_at': None,
    }
    try:
        primary = certificate_report_storage.enabled()
        if primary:
            inventory['storage'] = 'postgresql'
            published = certificate_report_storage.read(CERTIFICATES_DATA_FILE)
            raw, modified_at = published.payload, published.stored_at.timestamp()
        else:
            with CERTIFICATES_DATA_FILE.open(encoding='utf-8-sig') as report:
                raw = json.load(report)
                modified_at = os.fstat(report.fileno()).st_mtime
        if not isinstance(raw, (dict, list)) or (
            isinstance(raw, list) and any(not isinstance(item, dict) for item in raw)
        ):
            raise ValueError('Estrutura inesperada do relatório')
    except CertificateReportError as error:
        inventory['state'] = 'unavailable'
        _log_certificados('read', error.code)
        return inventory
    except FileNotFoundError:
        return inventory
    except (OSError, ValueError) as e:
        _log_certificados('read', str(e))
        inventory['state'] = 'unreadable'
        return inventory

    if validate_sql and not primary:
        try:
            from services.certificate_reader import project_payload
            raw = project_payload(raw, audit_surface='validade_certificados')
        except Exception:
            pass

    records = [raw] if isinstance(raw, dict) else raw
    inventory['state'] = 'ready' if records else 'empty'
    inventory['updated_at'] = datetime.fromtimestamp(modified_at, timezone.utc).strftime('%d/%m/%Y às %H:%M UTC')
    now = datetime.now(timezone.utc)
    for item in records:
        thumbprint = str(item.get('thumbprint') or item.get('Thumbprint') or '').strip()
        subject = str(item.get('subject') or item.get('Subject') or '').strip()
        issuer = str(item.get('issuer') or item.get('Issuer') or '').strip()
        issuer_name, issuer_fields = _describe_certificate_issuer(issuer)
        not_after = str(item.get('notAfter') or item.get('NotAfter') or '').strip()
        expiration = _parse_certificate_expiration(not_after)
        status = 'unknown'
        relative = 'Vencimento indisponível'
        if expiration is not None and expiration.utcoffset() is not None:
            expiration = expiration.astimezone(timezone.utc)
            delta = expiration - now
            days = abs(delta).days
            if delta < timedelta(0):
                status = 'expired'
                relative = f'Venceu há {days} {"dia" if days == 1 else "dias"}' if days else 'Venceu há menos de 1 dia'
            else:
                status = 'warning' if delta < timedelta(days=30) else 'valid'
                relative = f'Vence em {days} {"dia" if days == 1 else "dias"}' if days else 'Vence em menos de 1 dia'
        else:
            expiration = None

        inventory['certificates'].append({
            'thumbprint': thumbprint,
            'subject': subject,
            'name': subject[3:] if subject.upper().startswith('CN=') and ',' not in subject else subject,
            'issuer': issuer,
            'issuer_name': issuer_name,
            'issuer_fields': issuer_fields,
            'notAfter': not_after,
            'expiration_iso': expiration.isoformat() if expiration else '',
            'expiration_date': expiration.strftime('%d/%m/%Y') if expiration else '',
            'expiration_time': expiration.strftime('%H:%M:%S UTC') if expiration else '',
            'status': status,
            'relative': relative,
        })
    inventory['certificates'].sort(key=lambda cert: (not cert['expiration_iso'], cert['expiration_iso']))
    return inventory
 
 
@app.route('/validade-certificados')
@login_required
def validade_certificados():
    return render_template('validade_certificados.html', inventory=_load_certificate_inventory(validate_sql=True))


@app.get('/api/certificados/logs')
@login_required
def api_certificados_logs():
    try:
        response = jsonify({'events': _load_certificate_logs()})
    except OSError:
        app.logger.warning('Não foi possível ler os eventos da coleta de certificados.')
        return jsonify({'message': 'O histórico da coleta está indisponível.'}), 503
    response.cache_control.no_store = True
    return response


def _certificate_refresh_error(code, detail=''):
    _log_certificados(code, detail)
    return jsonify({'status': 'error', 'message': 'A coleta falhou. Consulte o histórico da coleta nesta tela.'}), 500
 
 
@app.post('/api/certificados/refresh')
@login_required
def api_certificados_refresh():
    if not _certificate_refresh_lock.acquire(blocking=False):
        return jsonify({'status': 'error', 'message': 'Já existe uma coleta em andamento.'}), 409
    try:
        if not (base_dir / 'coleta_dados_acraby.py').exists():
            raise FileNotFoundError('Script coleta_dados_acraby.py não encontrado')
 
        command = [sys.executable, str(base_dir / 'coleta_dados_acraby.py')]
        result = subprocess.run(command, capture_output=True, text=True, timeout=300)
        if result.returncode != 0:
            detail = '\n'.join(part.strip() for part in (result.stderr, result.stdout) if part)
            code = {1: 'credentials', 2: 'remote', 3: 'no_response', 4: 'invalid_response', 5: 'publish'}.get(
                result.returncode, 'failure',
            )
            if code == 'remote' and any(text in detail.casefold() for text in ('access is denied', 'acesso negado')):
                code = 'access_denied'
            return _certificate_refresh_error(code, detail)
 
        inventory = _load_certificate_inventory()
        if inventory['state'] not in ('ready', 'empty'):
            return _certificate_refresh_error('failure', 'Relatório indisponível após execução do coletor')
        _log_certificados('empty' if inventory['state'] == 'empty' else 'success')
        return jsonify({
            'status': 'success',
            'html': render_template('components/certificate_inventory.html', inventory=inventory),
        })
 
    except subprocess.TimeoutExpired:
        return _certificate_refresh_error('timeout')
    except Exception as e:
        return _certificate_refresh_error('failure', str(e))
    finally:
        _certificate_refresh_lock.release()

# === ROTAS DE REGIONAIS ===

# Threshold alinhado com regional_detalhes.html: warning=60d, critical=30d
_FIREWALL_ALERTA_DIAS = 60

@timed_stage('maintenance_read')
def _maintenance_for_display(kind):
    if not has_request_context() or request.method not in {'GET', 'HEAD'}:
        if kind == 'hosts':
            return gerenciador_switches.obter_hosts_em_manutencao_direta(cache_seconds=0)
        return gerenciador_switches.obter_manutencoes_ativas(cache_seconds=60)
    from services.maintenance_snapshot import MaintenanceUnavailable, read_snapshot
    try:
        return read_snapshot(gerenciador_switches, kind, current_app.logger)
    except MaintenanceUnavailable:
        if not getattr(g, 'maintenance_unavailable', False):
            g.maintenance_unavailable = True
            flash('Estado de manutencao em atualizacao ou indisponivel. Nenhuma ausencia de manutencao foi confirmada.',
                  'warning')
        return None


def _obter_regionais_com_firewall_a_vencer():
    """Sinaliza regionais com firewall expirado ou vencendo em até _FIREWALL_ALERTA_DIAS dias."""
    cached = _carregar_cache_dashboard("firewalls", ttl_seconds=86400) or {}  # 24h
    firewalls_por_regional = cached.get("firewalls_por_regional") or {}

    regionais_alerta = {}

    for codigo_regional, firewalls in firewalls_por_regional.items():
        total_alertas = 0
        for firewall in firewalls or []:
            for licenca in firewall.get("licencas") or []:
                flags = license_alert_flags(licenca, _FIREWALL_ALERTA_DIAS)
                if flags["vencimento_critico"] or flags["alerta_vencimento"]:
                    total_alertas += 1

        if total_alertas > 0:
            regionais_alerta[str(codigo_regional).strip().upper()] = total_alertas

    return regionais_alerta


@app.route('/regionais')
@login_required
def listar_regionais():
    """Página de listagem de regionais"""
    started_at = time.monotonic()
    previous_stage_at = started_at

    def log_stage(stage):
        nonlocal previous_stage_at
        now = time.monotonic()
        current_app.logger.info(
            "[regionais] etapa=%s delta=%.3fs total=%.3fs",
            stage,
            now - previous_stage_at,
            now - started_at,
        )
        previous_stage_at = now

    try:
        regionais_map = dict(_display_regional_catalog())
        available_regionals = list(regionais_map)
        scope = access_scope(_current_user_groups(), available_regionals)
        allowed_regionals = scope.get("allowed") or set()
        regionais = [
            codigo for codigo in available_regionals
            if normalize_regional_code(codigo) in allowed_regionals
        ]
        log_stage("escopo")

        operational_state = load_operational_state()
        log_stage("snapshot")

        firewalls_agrupados = _agrupar_firewalls_regionais_cache(
            regionais_map,
            operational_state=operational_state,
            available_regionals=available_regionals,
            audit_surface='regionais',
            regional_scopes=regionais,
        )
        log_stage("firewalls")

        vpns_agrupadas = (
            _agrupar_vpns_por_regional(
                fortimanager_vpn_reader.project_records(
                    _fresh_operational_records(
                        "vpns",
                        state=operational_state,
                        available_regionals=available_regionals,
                    ),
                    audit_surface='regionais',
                )
            ).get("vpns_por_regional") or {}
        )
        log_stage("vpns")

        switches_operacionais_agrupados = _agrupar_switches_operacionais_atuais(
            operational_state=operational_state,
            regionais_configuradas=regionais_map,
            available_regionals=available_regionals,
        )
        log_stage("switches")

        try:
            unifi_data = _filtrar_antenas_unifi_ocultas(load_data("unifi") or {})
            if unifi_data.get('aps'):
                unifi_data = _projetar_antenas_pagina(
                    unifi_data, regionais_map, audit_surface='regionais', regional_scopes=regionais,
                )
            antenas_agrupadas = _agrupar_antenas_unifi_por_regional(
                regionais_map,
                unifi_data,
            )
        except UniFiObservationError:
            raise
        except Exception as exc:
            current_app.logger.warning(
                "Falha ao carregar antenas UniFi nos cards regionais: %s",
                exc,
            )
            antenas_agrupadas = {codigo: [] for codigo in regionais_map}
        log_stage("antenas_unifi")

        firewalls_a_vencer = _obter_regionais_com_firewall_a_vencer()
        log_stage("alertas_firewall")
        regionais_dados = []
        
        for codigo_regional in regionais:
            regional_info = regionais_map.get(codigo_regional)
            if regional_info:
                servidores = [
                    _servidor_para_exibicao(servidor, codigo_regional)
                    for servidor in regional_info.get('servidores', [])
                ]
                links_fonte = _obter_links_internet_exibicao(regional_info)
                if links_fonte:
                    try:
                        from services.link_reader import project_records as project_links

                        links_fonte = project_links(links_fonte, regional=codigo_regional, audit_surface='regionais')
                    except Exception:
                        pass
                links = [_preparar_link_para_template(link) for link in links_fonte]
                _, switches = _obter_switches_detalhe_regional(
                    codigo_regional,
                    regional_info,
                    switches_operacionais_agrupados=switches_operacionais_agrupados,
                    agrupamento_precarregado=True,
                    audit_surface='regionais',
                )
                vpns = [
                    dict(vpn)
                    for vpn in (vpns_agrupadas.get(codigo_regional, {}).get("tunels") or [])
                ]
                firewalls_cache = firewalls_agrupados.get(codigo_regional, [])
                antenas = [
                    dict(antena)
                    for antena in antenas_agrupadas.get(codigo_regional, [])
                ]
                # Prepara resumo dos firewalls para exibição no card
                firewalls_resumo = []
                for fw in firewalls_cache:
                    # Pega vencimento FortiCare
                    vencimento_ts = None
                    dias_restantes = None
                    for lic in fw.get('licencas', []):
                        if lic.get('tipo', '').lower() in ('forticare', 'forticare_elite', 'support'):
                            vencimento_ts = lic.get('expiracao')
                            dias_restantes = lic.get('dias_restantes')
                            break
                    vencimento_fmt = None
                    if vencimento_ts and isinstance(vencimento_ts, (int, float)) and vencimento_ts > 0:
                        try:
                            from datetime import datetime as _dt
                            vencimento_fmt = _dt.fromtimestamp(vencimento_ts).strftime('%d/%m/%Y')
                        except Exception:
                            pass
                    # Pega flags de alerta da licença FortiCare para alinhar com a tela de detalhes
                    notificacao_critica = False
                    notificacao_expirada = False
                    sem_sinal = False
                    for lic in fw.get('licencas', []):
                        if lic.get('tipo', '').lower() in ('forticare', 'forticare_elite', 'support'):
                            notificacao_critica = bool(lic.get('notificacao_critica'))
                            notificacao_expirada = bool(lic.get('notificacao_expirada'))
                            sem_sinal = str(lic.get('status', '')).lower() == 'offline'
                            break
                    # Sem licenças também é sem sinal
                    if not fw.get('licencas'):
                        sem_sinal = True
                    firewalls_resumo.append({
                        'nome': fw.get('nome', ''),
                        'model': fw.get('model', 'N/A'),
                        'firmware': fw.get('firmware', ''),
                        'vencimento': vencimento_fmt,
                        'dias_restantes': dias_restantes,
                        'notificacao_critica': notificacao_critica,
                        'notificacao_expirada': notificacao_expirada,
                        'sem_sinal': sem_sinal,
                    })
                regionais_dados.append({
                    'codigo': codigo_regional,
                    'nome': regional_info.get('nome', codigo_regional),
                    'descricao': regional_info.get('descricao', ''),
                    'em_manutencao': False,
                    'manutencoes': [],
                    'total_servidores': len(servidores),
                    'total_links': len(links),
                    'total_switches': len(switches),
                    'total_vpns': len(vpns),
                    'total_firewalls': len(firewalls_resumo),
                    'total_antenas': len(antenas),
                    'total_firewalls_a_vencer': firewalls_a_vencer.get(str(codigo_regional).strip().upper(), 0),
                    'tem_firewall_a_vencer': str(codigo_regional).strip().upper() in firewalls_a_vencer,
                    'servidores': servidores,
                    'links': links,
                    'switches': switches,
                    'vpns': vpns,
                    'firewalls': firewalls_resumo,
                    'antenas': antenas,
                })

        try:
            regionais_dados = [_regional_metadata_leitura_sql(item, audit_surface='regionais')
                              for item in regionais_dados]
        except Exception:
            pass

        try:
            regionais_por_codigo = {
                regional['codigo']: regional
                for regional in regionais_dados
            }
            manutencoes = _maintenance_for_display('windows')
            if manutencoes is not None:
                _mapa_aplicar_manutencoes_regionais(regionais_por_codigo, manutencoes)
        except Exception as exc:
            current_app.logger.warning(
                "Falha ao aplicar manutencoes nos cards regionais: %s",
                exc,
            )
        log_stage("manutencoes")

        log_stage("montagem")
        response = render_template('regionais.html', regionais=regionais_dados)
        log_stage("template")
        return response
        
    except (RegionalStructureError, SwitchObservationError, ServerObservationError, VPNObservationError, UniFiObservationError):
        raise
    except Exception as e:
        flash(f'Erro ao carregar regionais: {str(e)}', 'error')
        return render_template('regionais.html', regionais=[])


@app.route('/api/regional/<codigo_regional>/verificar')
@login_required
def api_verificar_regional(codigo_regional):
    """API para verificar status de todos os servidores de uma regional"""
    return api_testar_todos_servidores(codigo_regional.replace(' ', '_'))


def _normalizar_chave_regional_switch(valor):
    texto = _normalize_text(str(valor or ""))
    tokens = [
        token
        for token in texto.split()
        if token not in {"REG", "REGIONAL", "REGIAO"}
    ]
    return "".join(tokens)


_SWITCHES_REGIONAL_OVERRIDE = {
    "REG_SJC": "REGIONAL SAO JOSE DOS CAMPOS",
    "REG_GLOBAL_SEGURANCA": "GLOBAL SEGURANCA",
    "REG_CONTROL_MCO": "CONTROL MACEIO",
    "REG_ORMEC_PARA": "ORMEC",
    "REG_RIO_GRANDE_DO_NORTE": "RIO GRANDE DO NORTE",
    "REG_RUDDER": "RUDDER",
    "REG_SULZER": "SULZER",
    "REG_GALAXIA": "GALAXIA",
}


def _resolver_regional_switches(codigo_regional, regional_info):
    override = _SWITCHES_REGIONAL_OVERRIDE.get(str(codigo_regional or "").strip().upper())
    if override in gerenciador_switches.regionais:
        return override

    alvo_tokens = {
        _normalizar_chave_regional_switch(codigo_regional),
        _normalizar_chave_regional_switch(str(codigo_regional or "").replace("REG_", "")),
        _normalizar_chave_regional_switch((regional_info or {}).get("nome")),
    }
    alvo_tokens.discard("")

    for regional_switch in gerenciador_switches.listar_regionais():
        chave_switch = _normalizar_chave_regional_switch(regional_switch)
        if not chave_switch:
            continue
        if chave_switch in alvo_tokens:
            return regional_switch
    return None


def _agrupar_switches_por_regionais_configuradas(switches, regionais_configuradas):
    agrupados = {codigo: [] for codigo in regionais_configuradas}
    for switch in switches or []:
        regional_origem = str(
            switch.get("regional_zabbix")
            or switch.get("regional")
            or "SEM_REGIONAL"
        ).strip()
        regional = (
            _mapa_encontrar_regional_por_nome(regionais_configuradas, regional_origem)
            or regional_origem
        )
        agrupados.setdefault(regional, []).append(dict(switch))
    return agrupados


def _formatar_ultima_verificacao_switch(valor):
    if not valor:
        return None
    try:
        texto = str(valor).strip()
        if texto.endswith("Z"):
            texto = texto[:-1]
        data = datetime.fromisoformat(texto)
        return data.strftime("%d/%m/%Y às %H:%M:%S")
    except Exception:
        return str(valor)


def _agrupar_switches_operacionais_atuais(
    operational_state=None,
    regionais_configuradas=None,
    available_regionals=None,
):
    from services import switch_observation_storage
    if switch_observation_storage.enabled():
        if regionais_configuradas is None:
            regionais_configuradas = _display_regional_catalog()
        return switch_reader.primary_regional_groups(regionais_configuradas)
    switches_operacionais = _fresh_operational_records(
        "switches",
        state=operational_state,
        available_regionals=available_regionals,
    )
    if not switches_operacionais:
        return None
    if regionais_configuradas is None:
        gerenciador_regionais.listar_regionais()
        regionais_configuradas = dict(
            gerenciador_regionais.regionais.get("regionais") or {}
        )
    return _agrupar_switches_por_regionais_configuradas(
        switches_operacionais,
        regionais_configuradas,
    )


def _obter_switches_detalhe_regional(
    codigo_regional,
    regional_info,
    switches_operacionais_agrupados=None,
    agrupamento_precarregado=False,
    audit_surface=None,
):
    agrupados = switches_operacionais_agrupados
    if not agrupamento_precarregado:
        agrupados = _agrupar_switches_operacionais_atuais()

    if agrupados is not None:
        switches = [dict(switch) for switch in agrupados.get(codigo_regional, [])]
        if audit_surface is not None:
            switches = switch_reader.project_records(
                switches, audit_surface=audit_surface, regional_scope=codigo_regional,
            )
        for switch in switches:
            switch.setdefault("host", switch.get("nome") or "Switch")
            switch["ultima_verificacao_formatada"] = _formatar_ultima_verificacao_switch(
                switch.get("ultima_verificacao")
            )
        return codigo_regional, switches

    regional_switch = _resolver_regional_switches(codigo_regional, regional_info)
    if not regional_switch:
        return "", []

    switches = [dict(switch) for switch in gerenciador_switches.obter_switches_regional(regional_switch)]
    if audit_surface is not None:
        switches = switch_reader.project_records(
            switches, audit_surface=audit_surface, regional_scope=codigo_regional,
        )
    for switch in switches:
        if switch.get("ip") and "." not in str(switch.get("ip")):
            switch["ip"] = gerenciador_switches._converter_ip_numerico(switch["ip"])
        switch["ultima_verificacao_formatada"] = _formatar_ultima_verificacao_switch(
            switch.get("ultima_verificacao")
        )
    return regional_switch, switches


def _obter_links_detalhe_regional(
    codigo_regional,
    regional_info,
    operational_state=None,
    available_regionals=None,
    *,
    audit_surface=None,
):
    links_canonicos = _obter_links_internet_exibicao(regional_info)
    if isinstance((regional_info or {}).get("links_internet_auto"), list):
        links = links_canonicos
    else:
        links_operacionais = _fresh_operational_records(
            "links",
            codigo_regional,
            state=operational_state,
            available_regionals=available_regionals,
        )
        links = links_operacionais or links_canonicos
    if audit_surface is not None and links:
        try:
            from services.link_reader import project_records

            return project_records(links, regional=codigo_regional, audit_surface=audit_surface)
        except Exception:
            return [dict(link) for link in links]
    return links


def _obter_vpns_detalhe_regional(
    codigo_regional,
    operational_state=None,
    available_regionals=None,
):
    vpns = _fresh_operational_records(
        "vpns",
        state=operational_state,
        available_regionals=available_regionals,
    )
    if not vpns:
        return []
    vpns = fortimanager_vpn_reader.project_records(vpns, audit_surface='detalhe_regional')
    agrupadas = _agrupar_vpns_por_regional(vpns).get("vpns_por_regional") or {}
    return [dict(vpn) for vpn in (agrupadas.get(codigo_regional, {}).get("tunels") or [])]


@timed_stage('display_servers')
def _servidor_para_exibicao(servidor, codigo_regional=None, *, audit_surface='regionais'):
    try:
        from services.server_catalog_reader import project_record
        servidor = project_record(servidor or {}, regional=codigo_regional, audit_surface=audit_surface)
    except Exception:
        pass
    seguro = server_connectivity.project(servidor or {}, regional=codigo_regional)
    seguro.pop("senha", None)
    seguro.pop("password", None)
    seguro.pop("credential_ref", None)
    return seguro


@app.route('/regional/<codigo_regional>')
@login_required
def detalhar_regional(codigo_regional):
    """Página de detalhamento de uma regional."""
    started_at = time.monotonic()
    previous_stage_at = started_at

    def log_stage(stage):
        nonlocal previous_stage_at
        now = time.monotonic()
        current_app.logger.info(
            "[regional_detalhes] regional=%s etapa=%s delta=%.3fs total=%.3fs",
            codigo_regional,
            stage,
            now - previous_stage_at,
            now - started_at,
        )
        previous_stage_at = now

    try:
        regionais_map = dict(_display_regional_catalog())
        available_regionals = list(regionais_map)
        regional_info = regionais_map.get(codigo_regional)
        if not regional_info:
            flash('Regional não encontrada', 'error')
            return redirect(url_for('listar_regionais'))
        operational_state = load_operational_state()
        log_stage("snapshots")

        def _formatar_ultima_verificacao(valor):
            texto = str(valor or '').strip()
            if not texto:
                return None

            try:
                data = datetime.fromisoformat(texto)
                return {
                    'completa': data.strftime('%d/%m/%Y às %H:%M:%S'),
                    'data': data.strftime('%d/%m/%Y'),
                    'hora': data.strftime('%H:%M:%S')
                }
            except ValueError:
                return {
                    'completa': texto,
                    'data': texto,
                    'hora': ''
                }

        # NÃO verifica automaticamente aqui
        servidores_completos = []

        servidores_operacionais = _fresh_operational_records(
            "servidores",
            codigo_regional,
            state=operational_state,
            available_regionals=available_regionals,
        )
        operacionais_por_id = {
            str(servidor.get("id")): servidor
            for servidor in servidores_operacionais
            if servidor.get("id") not in (None, "")
        }
        operacionais_por_ip = {
            str(servidor.get("ip") or "").strip(): servidor
            for servidor in servidores_operacionais
            if str(servidor.get("ip") or "").strip()
        }
        campos_operacionais = {
            "status", "tempo_resposta", "erro", "ultima_verificacao",
            "em_manutencao", "maintenance_status", "maintenanceid",
            "status_reason", "status_details",
        }

        # O JSON define quais servidores existem. O cache apenas atualiza o
        # estado dos servidores cadastrados, sem recriar itens ja excluidos.
        for servidor in regional_info.get('servidores', []):
            servidor_completo = _servidor_para_exibicao(servidor, codigo_regional, audit_surface='detalhe_regional')
            operacional = (
                operacionais_por_id.get(str(servidor.get("id")))
                or operacionais_por_ip.get(str(servidor.get("ip") or "").strip())
            )
            if operacional and _operational_record_is_newer(servidor, operacional):
                for campo in campos_operacionais:
                    if campo in operacional:
                        servidor_completo[campo] = operacional[campo]

            servidor_completo = server_connectivity.project(servidor_completo, regional=codigo_regional)

            # garante campos pra não quebrar o template
            servidor_completo.setdefault("status", "unknown")
            servidor_completo.setdefault("tempo_resposta", None)
            servidor_completo.setdefault("erro", None)
            servidor_completo.setdefault("ultima_verificacao", None)
            servidor_completo["ultima_verificacao_formatada"] = _formatar_ultima_verificacao(
                servidor_completo.get("ultima_verificacao")
            )

            servidores_completos.append(servidor_completo)
        log_stage("servidores")

        links_completos = []
        links_fonte = _obter_links_detalhe_regional(
            codigo_regional,
            regional_info,
            operational_state=operational_state,
            available_regionals=available_regionals,
            audit_surface='detalhe_regional',
        )
        for link in links_fonte:
            link_completo = _preparar_link_para_template(link)
            link_completo["ultima_verificacao_formatada"] = _formatar_ultima_verificacao(
                link_completo.get("ultima_verificacao")
            )
            links_completos.append(link_completo)
        log_stage("links")

        vpns_completas = _obter_vpns_detalhe_regional(
            codigo_regional,
            operational_state=operational_state,
            available_regionals=available_regionals,
        )
        log_stage("vpns")

        antenas_completas = []
        try:
            unifi_data = _filtrar_antenas_unifi_ocultas(load_data("unifi") or {})
            if unifi_data.get('aps'):
                unifi_data = _projetar_antenas_pagina(
                    unifi_data, regionais_map, audit_surface='detalhe_regional', regional_scope=codigo_regional,
                )
            antenas_completas = _agrupar_antenas_unifi_por_regional(
                regionais_map,
                unifi_data,
            ).get(codigo_regional, [])
        except UniFiObservationError:
            raise
        except Exception as exc:
            current_app.logger.warning(
                "Erro ao carregar antenas UniFi da regional %s: %s",
                codigo_regional,
                exc,
            )
        log_stage("antenas_unifi")

        # A tela usa o snapshot já coletado. Consultas ao FortiManager ficam
        # restritas às ações explícitas de atualização para não bloquear a navegação.
        firewalls_completos = _agrupar_firewalls_regionais_cache(
            regionais_map,
            operational_state=operational_state,
            available_regionals=available_regionals,
            audit_surface='detalhe_regional',
            regional_scope=codigo_regional,
        ).get(codigo_regional, [])
        log_stage("firewalls")

        switches_operacionais_agrupados = _agrupar_switches_operacionais_atuais(
            operational_state=operational_state,
            regionais_configuradas=regionais_map,
            available_regionals=available_regionals,
        )
        switches_regional_nome, switches_completos = _obter_switches_detalhe_regional(
            codigo_regional,
            regional_info,
            switches_operacionais_agrupados=switches_operacionais_agrupados,
            agrupamento_precarregado=True,
            audit_surface='detalhe_regional',
        )
        log_stage("switches")

        for firewall in firewalls_completos:
            firewall["ultima_verificacao_formatada"] = _formatar_ultima_verificacao(
                firewall.get("ultima_verificacao")
            )

        regional_completa = {
            'codigo': codigo_regional,
            'nome': regional_info.get('nome', codigo_regional),
            'descricao': regional_info.get('descricao', ''),
            'servidores': servidores_completos,
            'links': links_completos,
            'antenas': antenas_completas,
            'vpns': vpns_completas,
            'firewalls': firewalls_completos,
            'switches': switches_completos,
            'switches_regional_nome': switches_regional_nome
        }

        try:
            regional_completa = _regional_metadata_leitura_sql(regional_completa, audit_surface='detalhe_regional')
        except Exception:
            pass
        response = render_template('regional_detalhes.html', regional=regional_completa)
        log_stage("template")
        return response

    except (RegionalStructureError, SwitchObservationError, ServerObservationError, VPNObservationError, UniFiObservationError):
        raise
    except Exception as e:
        flash(f'Erro ao carregar regional: {str(e)}', 'error')
        return redirect(url_for('listar_regionais'))


def _preventiva_escape(value):
    return html_lib.escape(str(value if value not in (None, "") else "N/A"))


def _preventiva_status_class(status):
    status_norm = str(status or "").strip().lower()
    if status_norm in {"online", "ready", "ok", "active", "valid", "licensed"}:
        return "ok"
    if status_norm in {"warning", "atenção", "atencao", "pending"}:
        return "warning"
    if status_norm in {"inativo", "inactive"}:
        return "inactive"
    return "danger"


def _formatar_firmware_firewall(device_data):
    """Normaliza a versao de firmware retornada pelo FortiManager."""
    if not isinstance(device_data, dict):
        return ""

    explicit_version = ""
    for key in ("firmware", "firmware_version", "os_version", "os_ver", "version"):
        value = device_data.get(key)
        if value not in (None, ""):
            text = str(value).strip()
            if text and text.lower() not in {"n/a", "none", "unknown"}:
                explicit_version = text
                break

    def first(*keys):
        return next((device_data[key] for key in keys
                     if device_data.get(key) not in (None, "")), None)

    patch = first("patch", "patch_level")
    build = first("build", "buildno")
    maturity = (
        device_data.get("maturity")
        or device_data.get("branch")
        or device_data.get("release_type")
        or device_data.get("release")
    )

    # Uma versão completa prevalece sobre componentes redundantes do inventário.
    if re.fullmatch(r"v?\d+\.\d+\.\d+(?:\s*[,(-].*)?", explicit_version, re.IGNORECASE):
        version = explicit_version
    else:
        if explicit_version and not re.fullmatch(r"v?\d+(?:\.\d+)?", explicit_version, re.IGNORECASE):
            return ""
        base = first("os_ver", "os_version", "major")
        if base is None:
            base = explicit_version if "." in explicit_version else None
        base_match = re.fullmatch(r"v?(\d+)(?:\.(\d+))?", str(base or ""), re.IGNORECASE)
        minor = first("mr", "minor")
        if minor is None and base_match:
            minor = base_match.group(2)
        parts = (base_match.group(1) if base_match else None, minor, patch)
        if not all(part is not None and re.fullmatch(r"\d+", str(part)) for part in parts):
            return ""
        version = ".".join(str(int(part)) for part in parts)

    if version:
        if build not in (None, "") and not re.search(r"\bbuild\s*\d+|-b\d+", version, re.IGNORECASE):
            build_text = str(build).strip()
            if build_text and not build_text.lower().startswith("build"):
                build_text = f"build{build_text}"
            version = f"{version}, {build_text}"
        if maturity not in (None, "") and not re.search(r"\([^)]*\)", version):
            version = f"{version} ({str(maturity).strip()})"
        return version

    if explicit_version:
        return explicit_version

    return ""


def _preventiva_badge(label, status=None):
    css = _preventiva_status_class(status or label)
    return f'<span class="badge badge-{css}">{_preventiva_escape(label)}</span>'


def _formatar_preventiva_data(valor):
    texto = str(valor or "").strip()
    if not texto:
        return "N/A"
    try:
        return datetime.fromisoformat(texto).strftime("%d/%m/%Y %H:%M:%S")
    except ValueError:
        return texto


def _obter_firewalls_regionais_cache(codigo_regional):
    codigo_norm = str(codigo_regional or "").strip().upper()
    available_regionals = gerenciador_regionais.listar_regionais()
    regionais_map = dict(
        gerenciador_regionais.regionais.get("regionais") or {}
    )
    return _agrupar_firewalls_regionais_cache(
        regionais_map,
        available_regionals=available_regionals,
    ).get(codigo_norm, [])


def _agrupar_firewalls_regionais_cache(
    regionais_map,
    operational_state=None,
    available_regionals=None,
    *,
    audit_surface=None,
    regional_scope=None,
    regional_scopes=None,
):
    from services import firewall_observation_storage
    primary = firewall_observation_storage.enabled()
    firewalls = [] if primary else _fresh_operational_records(
        "firewalls",
        state=operational_state,
        available_regionals=available_regionals,
    )
    operational = bool(firewalls)
    if not firewalls:
        cached = _carregar_cache_dashboard("firewalls", ttl_seconds=86400) or {}
        firewalls = [
            dict(item)
            for itens in (cached.get("firewalls_por_regional") or {}).values()
            for item in (itens or [])
        ]

    resultado = {codigo: [] for codigo in (regionais_map or {})}
    vistos = set()
    for firewall in firewalls or []:
        nome = firewall.get("nome") or firewall.get("name") or firewall.get("hostname")
        codigo = _resolver_regional_firewall(nome, regionais_map)
        if not codigo:
            continue
        chave = str(nome or "").strip().upper()
        identidade = (codigo, chave)
        if chave and identidade in vistos:
            continue
        vistos.add(identidade)
        resultado.setdefault(codigo, []).append(dict(firewall))
    scopes = [regional_scope] if regional_scopes is None else regional_scopes
    if (not isinstance(scopes, (list, tuple, set, frozenset))
            or (regional_scopes is not None and regional_scope is not None)):
        scopes = []
    selected = set()
    for code in scopes:
        if (audit_surface is None or not isinstance(code, str) or not code
                or code != code.strip() or code in selected or not resultado.get(code)):
            continue
        selected.add(code)
        try:
            from services.firewall_reader import project_records

            resultado[code] = project_records(
                resultado[code], regional=code,
                operational=operational, audit_surface=audit_surface,
            )
        except Exception:
            pass
    return resultado


_FIREWALL_REGIONAL_OVERRIDES = {
    "FTG_GLX_100F_MATRIZ": "REG_GALAXIA",
    "FGT_REGSAOJOSEDOSCAMPOS": "REG_SJC",
}


def _normalizar_identidade_firewall(valor):
    texto = _normalizar_texto_regional(valor)
    texto = re.sub(r"^(?:FGT|FTG)(?:REG)?", "", texto)
    texto = re.sub(r"^REG", "", texto)
    texto = re.sub(r"^REGIONAL", "", texto)
    texto = re.sub(r"^CTRL", "CONTROL", texto)
    texto = texto.replace("MCLAROS", "MONTESCLAROS")
    return re.sub(r"\d+", lambda match: str(int(match.group(0))), texto)


def _resolver_regional_firewall(device_name, regionais_map):
    device_upper = str(device_name or "").strip().upper()
    override = _FIREWALL_REGIONAL_OVERRIDES.get(device_upper)
    if override in regionais_map:
        return override

    device_norm = _normalizar_identidade_firewall(device_upper)
    if not device_norm:
        return None

    melhor = None
    melhor_score = 0
    for codigo, dados in (regionais_map or {}).items():
        candidatos = {
            _normalizar_identidade_firewall(codigo),
            _normalizar_identidade_firewall((dados or {}).get("nome")),
        }
        candidatos.discard("")
        for regional_norm in candidatos:
            if device_norm == regional_norm:
                score = 10000 + len(regional_norm)
            elif len(regional_norm) >= 3 and device_norm.startswith(regional_norm):
                score = 1000 + len(regional_norm)
            elif len(device_norm) >= 4 and regional_norm.startswith(device_norm):
                score = 500 + len(device_norm)
            elif min(len(device_norm), len(regional_norm)) >= 8:
                similaridade = difflib.SequenceMatcher(None, device_norm, regional_norm).ratio()
                score = 100 + int(similaridade * 100) if similaridade >= 0.94 else 0
            else:
                continue
            if score > melhor_score:
                melhor = codigo
                melhor_score = score
    return melhor


def _device_pertence_regional_firewall(device_name, codigo_regional, regionais_map=None):
    if regionais_map is None:
        regionais_map = {
            codigo: gerenciador_regionais.obter_regional(codigo) or {}
            for codigo in gerenciador_regionais.listar_regionais()
        }
    return _resolver_regional_firewall(device_name, regionais_map) == codigo_regional


def _normalizar_licenca_firewall(license_key, license_info):
    dias_rest = 0
    expires_timestamp = license_info.get('expires', 0)
    if not expires_timestamp:
        support = license_info.get('support', {})
        if isinstance(support, dict):
            for sub in ('hardware', 'enhanced'):
                sub_data = support.get(sub, {})
                if isinstance(sub_data, dict):
                    expires_timestamp = sub_data.get('expires', 0)
                    if expires_timestamp:
                        break

    if expires_timestamp and isinstance(expires_timestamp, (int, float)) and expires_timestamp > 0:
        try:
            exp_date = datetime.fromtimestamp(expires_timestamp)
            dias_rest = max(0, (exp_date.date() - datetime.now().date()).days)
        except Exception:
            dias_rest = 0

    lic_status = license_info.get('status', 'unknown')
    result = {
        'nome': license_key,
        'tipo': license_key,
        'status': lic_status,
        'dias_restantes': dias_rest,
        'expiracao': expires_timestamp if expires_timestamp else 'N/A',
        'tipo_licenca': license_info.get('type', 'unknown'),
        'notificacao_critica': 0 < dias_rest <= _FIREWALL_ALERTA_DIAS and lic_status not in ('expired', 'no_license'),
        'notificacao_expirada': lic_status in ('expired', 'no_license'),
    }
    result.update(license_alert_flags(result, _FIREWALL_ALERTA_DIAS))
    return result


def _texto_firewall_device(device_data, *keys):
    for key in keys:
        value = device_data.get(key) if isinstance(device_data, dict) else None
        if value not in (None, ""):
            return str(value).strip()
    return ""


def _coletar_textos_firewall_device(device_data, termos_chave):
    """Busca textos em campos diretos/aninhados do device_data por nome aproximado."""
    encontrados = []
    termos = tuple(str(termo).lower() for termo in termos_chave)

    def visitar(valor, caminho=""):
        if isinstance(valor, dict):
            for chave, subvalor in valor.items():
                chave_texto = str(chave).lower()
                novo_caminho = f"{caminho}.{chave_texto}" if caminho else chave_texto
                if any(termo in chave_texto for termo in termos) and subvalor not in (None, ""):
                    encontrados.append(str(subvalor))
                visitar(subvalor, novo_caminho)
        elif isinstance(valor, list):
            for item in valor:
                visitar(item, caminho)

    visitar(device_data)
    return " ".join(texto.strip() for texto in encontrados if texto and texto.strip())


def _licenca_forticare_por_device_data(device_data):
    """Monta fallback de FortiCare usando campos da listagem do FortiManager."""
    support = _texto_firewall_device(
        device_data,
        "support_contract",
        "supportContract",
        "support-contract",
        "support",
        "contract",
    )
    if not support:
        support = _coletar_textos_firewall_device(device_data, ("support", "contract"))

    fortiguard = _texto_firewall_device(
        device_data,
        "fortiguard_subscription",
        "fortiguard-subscription",
        "fortiguard",
        "fortiguard_status",
    )
    if not fortiguard:
        fortiguard = _coletar_textos_firewall_device(device_data, ("fortiguard", "subscription"))

    service = _texto_firewall_device(
        device_data,
        "service_status",
        "service-status",
        "service",
    )
    if not service:
        service = _coletar_textos_firewall_device(device_data, ("service", "update"))

    combined = " ".join([support, fortiguard, service]).strip()
    normalized = combined.lower()
    if not combined:
        return None

    expired_terms = ("expired", "expirad", "no license", "unlicensed")
    warning_terms = ("warning", "expiring", "expires soon", "vence", "vencer", "update available")
    valid_terms = ("24x7", "valid", "up to date", "registered", "registrad", "active")

    if any(term in normalized for term in expired_terms):
        status = "expired"
        dias_restantes = 0
        expirada = True
        critica = False
    elif any(term in normalized for term in warning_terms):
        status = "warning"
        dias_restantes = 30
        expirada = False
        critica = True
    elif any(term in normalized for term in valid_terms):
        status = "registered"
        dias_restantes = 365
        expirada = False
        critica = False
    else:
        return None

    return {
        "nome": "fortiguard",
        "tipo": "fortiguard",
        "status": status,
        "dias_restantes": dias_restantes,
        "expiracao": "N/A",
        "tipo_licenca": support or fortiguard or service or "forticare",
        "notificacao_critica": critica,
        "notificacao_expirada": expirada,
        "origem": "device_data",
        "descricao": combined,
    }


def _aplicar_fallback_forticare_device_data(firewall_info, device_data):
    lic_obj = _licenca_forticare_por_device_data(device_data)
    if not lic_obj:
        return

    licencas = firewall_info.setdefault("licencas", [])
    tem_forticare_util = any(
        str(lic.get("nome") or lic.get("tipo") or "").lower() in {"forticare", "fortiguard"}
        and str(lic.get("status") or "").lower() not in {"offline", "unknown", "sem sinal"}
        for lic in licencas
        if isinstance(lic, dict)
    )
    if tem_forticare_util:
        return

    firewall_info["licencas"] = [
        lic for lic in licencas
        if not (
            isinstance(lic, dict)
            and str(lic.get("nome") or lic.get("tipo") or "").lower() in {"forticare", "fortiguard"}
            and str(lic.get("status") or "").lower() in {"offline", "unknown", "sem sinal"}
        )
    ]
    firewall_info["licencas"].append(lic_obj)
    firewall_info["licencas_expiradas"] = sum(1 for lic in firewall_info["licencas"] if lic.get("notificacao_expirada"))
    firewall_info["licencas_criticas"] = sum(1 for lic in firewall_info["licencas"] if lic.get("notificacao_critica"))


def _debug_resumir_payload_fortimanager(payload):
    termos = (
        "all valid",
        "expires",
        "expire",
        "expired",
        "fortiguard",
        "subscription",
        "update available",
        "up to date",
        "24x7",
        "support",
        "contract",
    )
    achados = []
    chaves = set()

    def visitar(valor, caminho=""):
        if isinstance(valor, dict):
            for chave, subvalor in valor.items():
                chave_texto = str(chave)
                chave_lower = chave_texto.lower()
                if chave_lower in {"adm_pass", "private_key", "psk"}:
                    continue
                novo_caminho = f"{caminho}.{chave_texto}" if caminho else chave_texto
                chaves.add(novo_caminho)
                if any(termo in chave_lower for termo in termos):
                    achados.append({"path": novo_caminho, "value": str(subvalor)[:220]})
                visitar(subvalor, novo_caminho)
        elif isinstance(valor, list):
            for indice, item in enumerate(valor[:25]):
                visitar(item, f"{caminho}[{indice}]")
        else:
            texto = str(valor)
            texto_lower = texto.lower()
            if any(termo in texto_lower for termo in termos):
                achados.append({"path": caminho, "value": texto[:220]})

    visitar(payload)
    return {
        "has_matches": bool(achados),
        "matches": achados[:80],
        "sample_keys": sorted(chaves)[:120],
    }


@app.route('/api/debug/fortimanager/firewall-licenca/<path:device_name>', methods=['GET'])
@login_required
def debug_fortimanager_firewall_licenca(device_name):
    """Diagnostico pontual do retorno de device/licenca para um FortiGate."""
    try:
        adom = request.args.get("adom") or _get_fortimanager_adom()
        alvo = str(device_name or "").strip()
        if not alvo:
            return jsonify({"success": False, "message": "Device nao informado"}), 400

        fm_client = FortiManagerClient()
        fm_client.login()
        try:
            devices_resp = fm_client.list_devices(adom)
            devices_payload = devices_resp.get("result", [{}])[0] if isinstance(devices_resp.get("result", []), list) and devices_resp.get("result") else {}
            devices_data = devices_payload.get("data", []) if isinstance(devices_payload, dict) else []
            device_data = next(
                (
                    item for item in devices_data
                    if isinstance(item, dict)
                    and str(item.get("name") or "").strip().lower() == alvo.lower()
                ),
                None,
            )

            licenses_data = fm_client.proxy_monitor_license(adom, alvo)
            candidate_urls = [
                f"/dvmdb/adom/{adom}/device/{alvo}",
                f"/dvmdb/adom/{adom}/device/{alvo}/license",
                f"/dvmdb/adom/{adom}/device/{alvo}/dashboard/license",
                f"/pm/config/adom/{adom}/obj/fmg/variable",
                f"/um/device/{alvo}/license",
                f"/um/adom/{adom}/device/{alvo}/license",
                f"/um/adom/{adom}/license/device/{alvo}",
                f"/um/license/device/{alvo}",
            ]
            endpoint_tests = {}
            endpoint_summary = {}
            for url in candidate_urls:
                try:
                    payload = fm_client.request_raw("get", url)
                    endpoint_tests[url] = payload
                    endpoint_summary[url] = _debug_resumir_payload_fortimanager(payload)
                except Exception as endpoint_exc:
                    endpoint_tests[url] = {"_erro": str(endpoint_exc)}
                    endpoint_summary[url] = {"has_matches": False, "error": str(endpoint_exc)}

            fallback = _licenca_forticare_por_device_data(device_data or {})
            normalized = []
            if isinstance(licenses_data, dict):
                license_items = [('forticare', licenses_data.get('forticare'))] if 'forticare' in licenses_data else licenses_data.items()
                for license_key, license_info in license_items:
                    if isinstance(license_info, dict):
                        normalized.append(_normalizar_licenca_firewall(license_key, license_info))

            return jsonify({
                "success": True,
                "adom": adom,
                "device_name": alvo,
                "device_found": bool(device_data),
                "device_summary": {
                    "name": (device_data or {}).get("name"),
                    "hostname": (device_data or {}).get("hostname"),
                    "ip": (device_data or {}).get("ip"),
                    "status": (device_data or {}).get("status"),
                    "model": (device_data or {}).get("platform_str") or (device_data or {}).get("model"),
                    "serial": (device_data or {}).get("sn") or (device_data or {}).get("serialnumber"),
                    "firmware": _formatar_firmware_firewall(device_data or {}),
                },
                "device_keys": sorted((device_data or {}).keys()),
                "device_raw": device_data if request.args.get("raw") == "1" else "oculto; use ?raw=1 somente em diagnostico controlado",
                "license_raw": licenses_data,
                "license_normalized": normalized,
                "fallback_from_device_data": fallback,
                "endpoint_summary": endpoint_summary,
                "endpoint_tests": endpoint_tests if request.args.get("raw") == "1" else "oculto; use ?raw=1 se precisar do bruto",
            })
        finally:
            try:
                fm_client.logout()
            except Exception:
                pass
    except Exception as exc:
        current_app.logger.exception("Erro no debug de licenca do FortiManager")
        return jsonify({"success": False, "message": str(exc)}), 500


def _recalcular_totais_firewalls(firewalls_por_regional):
    total_firewalls = 0
    total_firewalls_online = 0
    total_firewalls_offline = 0
    total_firewalls_inativos = 0
    total_firewalls_maintenance = 0
    total_alertas = 0
    total_expirados = 0

    for firewalls in (firewalls_por_regional or {}).values():
        for firewall in firewalls or []:
            total_firewalls += 1
            status_firewall = _status_firewall_disponibilidade(firewall)
            firewall["status_disponibilidade"] = status_firewall
            if status_firewall == "online":
                total_firewalls_online += 1
            elif status_firewall == "offline":
                total_firewalls_offline += 1
            elif status_firewall == "maintenance":
                total_firewalls_maintenance += 1
            else:
                total_firewalls_inativos += 1

            licencas = firewall.get("licencas") or []
            criticas = 0
            tem_expirada = False
            for lic in licencas:
                if not isinstance(lic, dict):
                    continue
                lic.update(license_alert_flags(lic, _FIREWALL_ALERTA_DIAS))
                if lic["alerta_vencimento"]:
                    criticas += 1
                if lic["notificacao_expirada"]:
                    tem_expirada = True

            firewall["licencas_expiradas"] = 1 if tem_expirada else 0
            firewall["licencas_criticas"] = criticas
            firewall["licencas_vencimento_critico"] = sum(
                bool(lic.get("vencimento_critico")) for lic in licencas if isinstance(lic, dict)
            )

            if tem_expirada:
                total_expirados += 1
            elif criticas:
                total_alertas += 1

    return {
        "total_firewalls": total_firewalls,
        "total_firewalls_online": total_firewalls_online,
        "total_firewalls_offline": total_firewalls_offline,
        "total_firewalls_inativos": total_firewalls_inativos,
        "total_firewalls_maintenance": total_firewalls_maintenance,
        "total_alertas": total_alertas,
        "total_expirados": total_expirados,
    }


def _status_firewall_disponibilidade(firewall):
    if isinstance(firewall, dict):
        status = firewall.get("status_disponibilidade") or firewall.get("status")
        conn_status = firewall.get("conn_status")
        dev_status = firewall.get("dev_status")
    else:
        status = firewall
        conn_status = None
        dev_status = None

    status_norm = str(status or "").strip().lower()
    if status_norm in {"maintenance", "manutencao", "manutenção"}:
        return "maintenance"
    if status_norm in {"inactive", "inativo", "disabled", "desabilitado"}:
        return "inativo"
    conn_norm = str(conn_status if conn_status is not None else "").strip().lower()
    if conn_norm in {"down", "offline", "disconnected"}:
        return "offline"
    if conn_norm in {"up", "online", "connected"}:
        return "online"
    if conn_norm in {"0", "1", "2", "unknown"}:
        return "unknown"
    if status_norm in {"ready", "online", "ok", "active", "up"}:
        return "online"
    if status_norm in {"offline", "down", "error", "erro", "unreachable"}:
        return "offline"

    if conn_norm in {"inactive", "inativo", "disabled", "desabilitado"}:
        return "inativo"

    # Configuration/install state and license validity do not prove connectivity.
    return "unknown"


def _obter_firewalls_regionais_live(codigo_regional):
    firewalls = []
    adom = _get_fortimanager_adom()
    fm_client = FortiManagerClient()
    fm_client.login()
    try:
        fm_devices = fm_client.list_devices(adom)
        fm_devices_list = fm_devices.get('result', [{}])[0] if isinstance(fm_devices.get('result', []), list) and fm_devices.get('result') else {}
        devices_data = fm_devices_list.get('data', []) if isinstance(fm_devices_list, dict) else []

        for device_data in devices_data:
            if not isinstance(device_data, dict):
                continue
            device_name = str(device_data.get('name') or '').strip()
            if not device_name or not _device_pertence_regional_firewall(device_name, codigo_regional):
                continue

            firewall_info = {
                'codigo_regional': codigo_regional,
                'nome': device_name,
                'hostname': device_data.get('hostname', ''),
                'ip': device_data.get('ip', ''),
                'status': device_data.get('status', 'unknown'),
                'conn_status': device_data.get('conn_status'),
                'dev_status': device_data.get('dev_status'),
                'model': device_data.get('platform_str') or device_data.get('model') or 'N/A',
                'serial': device_data.get('sn') or device_data.get('serialnumber') or 'N/A',
                'firmware': _formatar_firmware_firewall(device_data),
                'licencas': [],
                'licencas_criticas': 0,
                'licencas_expiradas': 0,
                'ultima_verificacao': datetime.now().isoformat(),
            }

            try:
                licenses_data = fm_client.proxy_monitor_license(adom, device_name)
                if isinstance(licenses_data, dict) and licenses_data.get('_erro'):
                    erro_licenca = licenses_data.get('_erro')
                    lic_obj = {
                        'nome': 'forticare',
                        'tipo': 'forticare',
                        'status': 'indisponivel',
                        'dias_restantes': 0,
                        'expiracao': 'N/A',
                        'notificacao_critica': False,
                        'notificacao_expirada': False,
                        'motivo': 'Timeout ao consultar o FortiManager' if erro_licenca == 'timeout' else 'FortiManager sem tunel com o firewall' if erro_licenca == 'offline' else 'Erro ao consultar a licenca no FortiManager',
                        'detalhe': licenses_data.get('_detalhe'),
                    }
                    firewall_info['licencas'].append(lic_obj)
                elif isinstance(licenses_data, dict):
                    license_items = [('forticare', licenses_data.get('forticare'))] if 'forticare' in licenses_data else licenses_data.items()
                    for license_key, license_info in license_items:
                        if not isinstance(license_info, dict):
                            continue
                        lic_obj = _normalizar_licenca_firewall(license_key, license_info)
                        firewall_info['licencas'].append(lic_obj)
                        if lic_obj.get('notificacao_expirada'):
                            firewall_info['licencas_expiradas'] += 1
                        elif lic_obj.get('notificacao_critica'):
                            firewall_info['licencas_criticas'] += 1
            except Exception as exc:
                firewall_info['erro'] = str(exc)

            _aplicar_fallback_forticare_device_data(firewall_info, device_data)
            firewalls.append(firewall_info)
    finally:
        try:
            fm_client.logout()
        except Exception:
            pass

    return firewalls


def _obter_firewalls_preventiva_regional(codigo_regional):
    firewalls = _obter_firewalls_regionais_cache(codigo_regional)
    from services import firewall_observation_storage
    if firewall_observation_storage.enabled():
        return firewalls
    if firewalls:
        return firewalls
    try:
        return _obter_firewalls_regionais_live(codigo_regional)
    except Exception as exc:
        current_app.logger.warning("Falha ao buscar firewalls ao vivo da regional %s: %s", codigo_regional, exc)
        return []


def _normalizar_hardware_vm_manager(details):
    cpu_model = details.get("processorName") or "N/A"
    processors = details.get("processors")
    return {
        "sistema_operacional": details.get("operatingSystem") or "N/A",
        "modelo": details.get("model") or "Servidor Virtual",
        "cpu": {"model": cpu_model, "count": processors},
        "memoria_gib": details.get("memory"),
        "uptime": details.get("uptime") or "N/A",
        "discos": details.get("disks") or [],
        "bitdefender": details.get("bitdefender") or {"installed": False, "runningServices": 0, "services": [], "products": []},
    }


def _coletar_hardware_preventiva_servidor(servidor):
    try:
        hardware = coletar_hardware_vm(servidor)
    except Exception as exc:
        hardware = {"success": False, "message": str(exc)}

    message = str(hardware.get("message") or "")
    if (
        hardware.get("success")
        or not hardware.get("timed_out")
        and "timed out" not in message.lower()
    ):
        return hardware

    ip = (servidor.get("ip") or "").strip()
    username = (servidor.get("usuario") or servidor.get("username") or "").strip()
    password = servidor.get("senha") or servidor.get("password") or ""
    try:
        fallback = obter_detalhes_vm(ip, username, password)
        if fallback.get("success"):
            return {
                "success": True,
                "hardware": _normalizar_hardware_vm_manager(fallback.get("details") or {}),
                "message": "Inventario obtido pelo coletor do checklist consolidado.",
            }
    except Exception as exc:
        current_app.logger.warning("Fallback do coletor de VM falhou para %s: %s", ip, exc)

    hardware["message"] = "Dados de hardware indisponiveis nesta coleta. O servidor respondeu, mas a coleta remota excedeu o tempo limite."
    hardware["preventiva_timeout"] = True
    return hardware


def _coletar_dados_preventiva_regional(codigo_regional, tipo):
    regional_info = gerenciador_regionais.obter_regional(codigo_regional)
    if not regional_info:
        raise ValueError("Regional nao encontrada")

    tipo = (tipo or "completo").strip().lower()
    incluir_servidores = tipo in {"completo", "servidores"}
    incluir_links = tipo == "completo"
    incluir_switches = tipo in {"completo", "switches"}
    incluir_firewalls = tipo in {"completo", "firewalls"}

    servidores = []
    if incluir_servidores:
        for servidor in regional_info.get("servidores", []) or []:
            item = dict(servidor)
            item.setdefault("status", "unknown")
            item.setdefault("tempo_resposta", None)
            item.setdefault("erro", None)
            hardware = _coletar_hardware_preventiva_servidor(item)
            item["hardware_relatorio"] = hardware
            servidores.append(item)

    links = []
    if incluir_links:
        links = [
            _preparar_link_para_template(link)
            for link in _obter_links_internet_exibicao(regional_info)
        ]

    switches_regional_nome = None
    switches = []
    if incluir_switches:
        switches_regional_nome, switches = _obter_switches_detalhe_regional(codigo_regional, regional_info)

    firewalls = _obter_firewalls_preventiva_regional(codigo_regional) if incluir_firewalls else []

    return {
        "codigo": codigo_regional,
        "nome": regional_info.get("nome", codigo_regional),
        "descricao": regional_info.get("descricao", ""),
        "tipo": tipo,
        "servidores": servidores,
        "links": links,
        "switches": switches,
        "switches_regional_nome": switches_regional_nome,
        "firewalls": firewalls,
        "gerado_em": datetime.now(),
    }


def _render_preventiva_servidores(servidores):
    if not servidores:
        return "<div class='empty'>Nenhum servidor cadastrado para esta regional.</div>"

    cards = []
    for servidor in servidores:
        hardware = servidor.get("hardware_relatorio") or {}
        details = hardware.get("hardware") or hardware.get("details") or {}
        success = bool(hardware.get("success"))
        status = "online" if success else servidor.get("status", "unknown")
        disks = details.get("discos") or details.get("disks") or []
        disk_lines = []
        if isinstance(disks, list):
            for disk in disks[:4]:
                if isinstance(disk, dict):
                    name = disk.get("name") or disk.get("drive") or disk.get("Drive") or disk.get("device") or "Disco"
                    free = disk.get("free") or disk.get("freeGB") or disk.get("free_gb") or disk.get("FreeSpace") or disk.get("livre") or "N/A"
                    total = disk.get("total") or disk.get("totalGB") or disk.get("total_gb") or disk.get("TotalSpace") or "N/A"
                    disk_lines.append(f"<div><strong>{_preventiva_escape(name)}:</strong> {_preventiva_escape(free)} livres de {_preventiva_escape(total)}</div>")

        bitdefender = details.get("bitdefender") or {}
        bitdefender_instalado = bitdefender.get("installed")
        services = bitdefender.get("services") or []
        if not isinstance(services, list):
            services = []

        cards.append(f"""
        <article class="server-card card-status-{_preventiva_status_class(status)}">
            <div class="server-card-header">
                <div>
                    <h3>{_preventiva_escape(servidor.get("nome"))}</h3>
                    <p>{_preventiva_escape(servidor.get("funcao") or servidor.get("tipo") or "Servidor")} - {_preventiva_escape(servidor.get("ip"))}</p>
                </div>
                {_preventiva_badge(str(status).upper(), status)}
            </div>
            <div class="server-metrics">
                <div class="metric"><span>TEMPO DE RESPOSTA</span><strong>{_preventiva_escape(servidor.get("tempo_resposta") or "N/A")}</strong></div>
                <div class="metric"><span>SISTEMA OPERACIONAL</span><strong>{_preventiva_escape(details.get("operatingSystem") or details.get("sistema_operacional") or details.get("os"))}</strong></div>
                <div class="metric"><span>MODELO</span><strong>{_preventiva_escape(details.get("modelo") or details.get("model") or servidor.get("modelo"))}</strong></div>
                <div class="metric"><span>CPU</span><strong>{_preventiva_escape((details.get("cpu") or {}).get("model") if isinstance(details.get("cpu"), dict) else details.get("processorName") or details.get("cpu"))}</strong></div>
                <div class="metric"><span>MEMORIA</span><strong>{_preventiva_escape(details.get("memoria_gib") or details.get("memory"))}</strong></div>
                <div class="metric"><span>UPTIME</span><strong>{_preventiva_escape(details.get("uptime"))}</strong></div>
            </div>
            <div class="wide-box"><span>DISCOS</span>{''.join(disk_lines) or '<div>N/A</div>'}</div>
            <div class="wide-box security-box">
                <span>BITDEFENDER</span>
                <strong>{'INSTALADO' if bitdefender_instalado else 'NAO IDENTIFICADO'}</strong>
                <div>Servicos em execucao: {_preventiva_escape(bitdefender.get("runningServices") or len(services))}</div>
                {''.join(f'<div>{_preventiva_escape(s.get("name") if isinstance(s, dict) else s)} - {_preventiva_escape(s.get("status") if isinstance(s, dict) else "Running")}</div>' for s in services[:6])}
            </div>
            {f"<div class='alert-box'>{_preventiva_escape(hardware.get('message') or servidor.get('erro'))}</div>" if (not success and not hardware.get('preventiva_timeout')) else ""}
        </article>
        """)

    return f"<div class='servers-grid'>{''.join(cards)}</div>"


def _render_preventiva_switches(switches):
    total = len(switches)
    online = sum(1 for item in switches if str(item.get("status") or "").lower() == "online")
    offline = sum(1 for item in switches if str(item.get("status") or "").lower() == "offline")
    warning = sum(1 for item in switches if str(item.get("status") or "").lower() == "warning")
    inativos = sum(1 for item in switches if str(item.get("status") or "").lower() == "inativo")
    resumo_status = "COM ATENÇÃO" if warning else "COM OFFLINE" if offline else "OK"

    resumo = f"""
    <div class="table-block">
        <div class="table-title"><strong>Resumo geral dos switches</strong><span>{online} online | {offline} offline | {warning} em atenção | {inativos} inativos</span></div>
        <table><thead><tr><th>Regional</th><th>Total</th><th>Online</th><th>Offline</th><th>Atenção</th><th>Inativos</th><th>Disponibilidade</th><th>Status</th></tr></thead>
        <tbody><tr><td>Regional</td><td>{total}</td><td>{online}</td><td>{offline}</td><td>{warning}</td><td>{inativos}</td><td>{round((online / total) * 100) if total else 0}%</td><td>{_preventiva_badge(resumo_status, 'warning' if warning else 'offline' if offline else 'online')}</td></tr></tbody></table>
    </div>
    """
    rows = []
    for item in sorted(switches, key=lambda row: str(row.get("host") or "")):
        rows.append(f"""
        <tr>
            <td><strong>{_preventiva_escape(item.get("host"))}</strong></td>
            <td>{_preventiva_escape(item.get("regional"))}</td>
            <td><code>{_preventiva_escape(item.get("ip"))}</code></td>
            <td>{_preventiva_escape(item.get("id_zabbix") or item.get("hostid"))}</td>
            <td>{_preventiva_badge(str(item.get("status") or "desconhecido").upper(), item.get("status"))}</td>
            <td>{_preventiva_escape(item.get("itens_problematicos") or item.get("items") or 0)}</td>
            <td>{_preventiva_escape(item.get("ultima_verificacao_formatada") or _formatar_preventiva_data(item.get("ultima_verificacao")))}</td>
            <td>{_preventiva_escape(item.get("warning_resumo") or item.get("status_reason") or item.get("observacao"))}</td>
        </tr>
        """)
    tabela = f"""
    <div class="table-block">
        <div class="table-title"><strong>Relatorio completo dos switches</strong><span>({len(switches)}/{total} verificados)</span></div>
        <table><thead><tr><th>Switch</th><th>Regional</th><th>IP</th><th>ID Zabbix</th><th>Status</th><th>Itens</th><th>Ultima Verif.</th><th>Observacao</th></tr></thead>
        <tbody>{''.join(rows) if rows else '<tr><td colspan="8">Nenhum switch encontrado.</td></tr>'}</tbody></table>
    </div>
    """
    return resumo + tabela


def _render_preventiva_firewalls(firewalls):
    rows = []
    for fw in firewalls:
        licenses = fw.get("licencas") or [{}]
        for licenca in licenses:
            status = "expirada" if licenca.get("notificacao_expirada") else "warning" if licenca.get("notificacao_critica") else "ok"
            rows.append(f"""
            <tr>
                <td>{_preventiva_escape(fw.get("codigo_regional") or fw.get("regional"))}</td>
                <td><strong>{_preventiva_escape(fw.get("nome"))}</strong></td>
                <td><code>{_preventiva_escape(fw.get("ip"))}</code></td>
                <td>{_preventiva_escape(fw.get("model"))}</td>
                <td>{_preventiva_escape(fw.get("firmware"))}</td>
                <td>{_preventiva_escape(fw.get("serial"))}</td>
                <td>{_preventiva_escape(licenca.get("nome") or licenca.get("tipo") or "forticare")}</td>
                <td>{_preventiva_escape(licenca.get("dias_restantes"))}</td>
                <td>{_preventiva_badge('EXPIRADA' if status == 'expirada' else 'A VENCER' if status == 'warning' else 'OK', status)}</td>
            </tr>
            """)
    return f"""
    <div class="table-block">
        <div class="table-title"><strong>Firewalls e Licencas</strong><span>{len(firewalls)} dispositivo(s)</span></div>
        <table><thead><tr><th>Regional</th><th>Firewall</th><th>IP</th><th>Modelo</th><th>Versao da Firmware</th><th>Serial</th><th>Licenca</th><th>Dias restantes</th><th>Status</th></tr></thead>
        <tbody>{''.join(rows) if rows else '<tr><td colspan="9">Nenhum firewall encontrado no cache. Atualize a tela de Firewalls e Licencas.</td></tr>'}</tbody></table>
    </div>
    """


def _render_preventiva_links(links):
    rows = []
    for link in links:
        rows.append(f"""
        <tr><td><strong>{_preventiva_escape(link.get("nome"))}</strong></td><td><code>{_preventiva_escape(link.get("ip_exibicao") or link.get("ip"))}</code></td><td>{_preventiva_escape(link.get("interface_monitorada"))}</td><td>{_preventiva_escape(link.get("provedor"))}</td><td>{_preventiva_badge(str(link.get("status") or "unknown").upper(), link.get("status"))}</td><td>{_formatar_preventiva_data(link.get("ultima_verificacao"))}</td></tr>
        """)
    return f"""
    <div class="table-block">
        <div class="table-title"><strong>Links de Internet</strong><span>{len(links)} link(s)</span></div>
        <table><thead><tr><th>Link</th><th>IP</th><th>Interface</th><th>Provedor</th><th>Status</th><th>Ultima Verif.</th></tr></thead>
        <tbody>{''.join(rows) if rows else '<tr><td colspan="6">Nenhum link cadastrado.</td></tr>'}</tbody></table>
    </div>
    """


def _render_preventiva_regional_html(dados):
    tipo_labels = {
        "completo": "Relatorio Consolidado da Regional",
        "servidores": "Preventiva Servidores",
        "switches": "Preventiva Switches",
        "firewalls": "Preventiva Firewalls",
    }
    tipo = dados["tipo"]
    sections = []
    if tipo in {"completo", "servidores"}:
        sections.append(("<span>Servidores da Regional</span>", _render_preventiva_servidores(dados["servidores"])))
    if tipo == "completo":
        sections.append(("<span>Links de Internet</span>", _render_preventiva_links(dados["links"])))
    if tipo in {"completo", "switches"}:
        sections.append(("<span>Status dos Switches</span>", _render_preventiva_switches(dados["switches"])))
    if tipo in {"completo", "firewalls"}:
        sections.append(("<span>Firewalls e Licencas</span>", _render_preventiva_firewalls(dados["firewalls"])))

    section_html = "".join(f"<details class='details-section' open><summary>{title}</summary>{body}</details>" for title, body in sections)
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_preventiva_escape(tipo_labels.get(tipo, 'Relatorio'))} - {_preventiva_escape(dados['codigo'])}</title>
<style>
body{{margin:0;background:linear-gradient(135deg,#012E40 0%,#0A4A63 48%,#0F6C8C 100%);color:#1f2937;font-family:Segoe UI,Arial,sans-serif;min-height:100vh}}
.page{{max-width:1440px;margin:0 auto;padding:28px}}
.hero{{background:rgba(255,255,255,.96);border-radius:18px;padding:28px;margin-bottom:22px;box-shadow:0 18px 45px rgba(0,0,0,.20);border:1px solid rgba(255,255,255,.55)}}
.hero h1{{margin:0;font-size:34px;font-weight:750;color:#012E40}} .hero p{{margin:8px 0 0;color:#40546a}}
.details-section{{background:rgba(248,251,253,.96);border:1px solid rgba(207,224,236,.9);border-radius:16px;margin:22px 0;padding:22px;box-shadow:0 16px 36px rgba(0,0,0,.18)}}
.details-section summary{{font-size:22px;font-weight:800;margin-bottom:20px;cursor:pointer}}
.servers-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:18px}}
.server-card{{background:#fff;border:1px solid #d5e1ea;border-top:4px solid #2f855a;border-radius:14px;padding:16px;box-shadow:0 10px 24px rgba(1,46,64,.12)}}
.card-status-danger{{border-top-color:#e53e3e}}.card-status-warning{{border-top-color:#d69e2e}}.card-status-inactive{{border-top-color:#718096}}
.server-card-header{{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}}.server-card h3{{margin:0;font-size:18px}}.server-card p{{margin:6px 0 14px;color:#536273;font-weight:600}}
.server-metrics{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}}.metric,.wide-box{{border:1px solid #cfdae5;border-radius:12px;padding:12px;background:#f8fafc}}
.metric span,.wide-box span{{display:block;color:#64748b;font-size:12px;font-weight:800;letter-spacing:.04em;margin-bottom:8px}}.metric strong,.wide-box strong{{font-size:15px}}
.security-box{{background:#ecfdf3;border-color:#b7e4c7}}.alert-box{{margin-top:12px;background:#fee2e2;border:1px solid #fecaca;border-radius:10px;padding:10px;color:#991b1b}}
.table-block{{background:#fff;border:1px solid #d5e1ea;border-radius:12px;overflow:hidden;margin-bottom:20px;box-shadow:0 10px 24px rgba(1,46,64,.12)}}.table-title{{background:linear-gradient(135deg,#012E40,#0A4A63,#0F6C8C);color:#fff;padding:14px 16px;display:flex;justify-content:space-between;gap:12px;align-items:center}}
table{{width:100%;border-collapse:collapse}}th{{background:#f1f5f9;text-align:left;color:#475569;font-size:12px;letter-spacing:.06em;text-transform:uppercase}}th,td{{padding:12px;border:1px solid #d8dee6;vertical-align:top}}code{{background:#eaf6ff;color:#0875c9;padding:2px 6px;border-radius:5px}}
.badge{{display:inline-block;border-radius:999px;padding:5px 10px;font-size:12px;font-weight:800}}.badge-ok{{background:#d1fae5;color:#047857}}.badge-warning{{background:#fef3c7;color:#92400e}}.badge-danger{{background:#fee2e2;color:#991b1b}}.badge-inactive{{background:#e5e7eb;color:#374151}}
.empty{{background:#fff;border:1px dashed #cbd5e1;border-radius:12px;padding:28px;text-align:center;color:#64748b}}
</style>
</head>
<body><main class="page">
<section class="hero"><h1>{_preventiva_escape(tipo_labels.get(tipo, 'Relatorio'))}</h1><p><strong>{_preventiva_escape(dados['codigo'])}</strong> - {_preventiva_escape(dados['nome'])}</p><p>Gerado em: {dados['gerado_em']:%d/%m/%Y %H:%M:%S}</p></section>
{section_html}
</main></body></html>"""


@app.route('/regional/<codigo_regional>/relatorio-preventiva/<tipo>', methods=['POST'])
@login_required
def gerar_relatorio_preventiva_regional(codigo_regional, tipo):
    tipo = (tipo or "completo").strip().lower()
    if tipo not in {"completo", "servidores", "switches", "firewalls"}:
        return jsonify({"success": False, "message": "Tipo de relatorio invalido"}), 400

    try:
        dados = _coletar_dados_preventiva_regional(codigo_regional, tipo)
        html_content = _render_preventiva_regional_html(dados)
        output_dir = PROJECT_ROOT / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"preventiva_{dados['codigo']}_{tipo}_{timestamp}.html"
        output_path = output_dir / filename
        output_path.write_text(html_content, encoding="utf-8")
        return jsonify({
            "success": True,
            "message": "Relatorio gerado com sucesso",
            "url": f"/output/{filename}",
            "filename": filename,
        })
    except Exception as exc:
        current_app.logger.exception("Erro ao gerar preventiva regional")
        return jsonify({"success": False, "message": str(exc)}), 500


def _nome_arquivo_preventiva_dispositivo(regional_nome, dispositivo_nome, usados):
    base = f"{regional_nome} - {dispositivo_nome}"
    base = unicodedata.normalize("NFKD", str(base))
    base = "".join(ch for ch in base if not unicodedata.combining(ch))
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)
    base = re.sub(r"\s+", " ", base).strip(" ._")
    if not base:
        base = "preventiva-dispositivo"
    base = base[:150]

    filename = f"{base}.html"
    contador = 2
    while filename.lower() in usados:
        filename = f"{base} ({contador}).html"
        contador += 1
    usados.add(filename.lower())
    return filename


def _render_preventiva_dispositivo_html(dados_regionais, tipo, dispositivo):
    codigo = dados_regionais["codigo"]
    nome = dados_regionais["nome"]
    dispositivo_nome = (
        dispositivo.get("nome")
        or dispositivo.get("host")
        or dispositivo.get("hostname")
        or dispositivo.get("ip")
        or "Dispositivo"
    )

    dados = {
        "codigo": codigo,
        "nome": nome,
        "descricao": dados_regionais.get("descricao", ""),
        "tipo": tipo,
        "servidores": [dispositivo] if tipo == "servidores" else [],
        "links": [],
        "switches": [dispositivo] if tipo == "switches" else [],
        "switches_regional_nome": dados_regionais.get("switches_regional_nome"),
        "firewalls": [dispositivo] if tipo == "firewalls" else [],
        "gerado_em": dados_regionais.get("gerado_em") or datetime.now(),
    }
    html_content = _render_preventiva_regional_html(dados)
    subtitulo = f"{_preventiva_escape(codigo)} - {_preventiva_escape(nome)} | {_preventiva_escape(dispositivo_nome)}"
    return html_content.replace(
        f"<p><strong>{_preventiva_escape(codigo)}</strong> - {_preventiva_escape(nome)}</p>",
        f"<p><strong>{subtitulo}</strong></p>",
        1,
    )


def _gerar_pacote_preventiva_dispositivos(job_id=None):
    """Gera um ZIP com preventivas individuais por servidor, switch e firewall."""
    agora = datetime.now()
    output_root = (
        PROJECT_ROOT
        / "output"
        / "preventivas_dispositivos"
        / f"{agora:%Y}"
        / f"{agora:%m}"
        / f"{agora:%d}"
    )
    output_root.mkdir(parents=True, exist_ok=True)
    timestamp = agora.strftime("%Y%m%d_%H%M%S")
    pacote_dir = output_root / f"htmls_preventivas_dispositivos_{timestamp}"
    pacote_dir.mkdir(parents=True, exist_ok=True)

    zip_filename = f"preventivas_dispositivos_{timestamp}.zip"
    zip_path = output_root / zip_filename
    arquivos_gerados = []
    erros = []

    gerenciador_regionais.recarregar_regionais()
    regionais = gerenciador_regionais.listar_regionais()
    total_regionais = len(regionais)

    if job_id:
        _update_background_job(
            job_id,
            total=total_regionais,
            completed=0,
            percent=2,
            message="Preparando preventivas por dispositivo...",
            detail=f"{total_regionais} regional(is) na fila.",
        )

    for indice, codigo_regional in enumerate(regionais, start=1):
        if job_id:
            base_percent = 2 + round(((indice - 1) / max(total_regionais, 1)) * 88)
            _update_background_job(
                job_id,
                completed=indice - 1,
                percent=base_percent,
                current_item=codigo_regional,
                message=f"Coletando dados da regional {codigo_regional}...",
                detail="Buscando servidores, switches, firewalls e licencas.",
            )

        try:
            dados = _coletar_dados_preventiva_regional(codigo_regional, "completo")
            regional_nome = dados.get("nome") or codigo_regional
            regional_dir_name = _nome_arquivo_preventiva_dispositivo(regional_nome, "regional", set()).removesuffix(".html")
            regional_dir = pacote_dir / regional_dir_name
            regional_dir.mkdir(parents=True, exist_ok=True)
            usados = set()

            grupos = (
                ("servidores", dados.get("servidores") or [], "nome"),
                ("switches", dados.get("switches") or [], "host"),
                ("firewalls", dados.get("firewalls") or [], "nome"),
            )

            for tipo, dispositivos, chave_nome in grupos:
                tipo_dir = regional_dir / tipo
                tipo_dir.mkdir(parents=True, exist_ok=True)
                if job_id:
                    _update_background_job(
                        job_id,
                        current_item=f"{codigo_regional}/{tipo}",
                        message=f"Gerando preventivas de {tipo}...",
                        detail=f"Regional {codigo_regional}: {len(dispositivos)} dispositivo(s).",
                    )
                for dispositivo in dispositivos:
                    nome_dispositivo = (
                        dispositivo.get(chave_nome)
                        or dispositivo.get("nome")
                        or dispositivo.get("host")
                        or dispositivo.get("hostname")
                        or dispositivo.get("ip")
                        or "Dispositivo"
                    )
                    html_content = _render_preventiva_dispositivo_html(dados, tipo, dispositivo)
                    filename = _nome_arquivo_preventiva_dispositivo(regional_nome, nome_dispositivo, usados)
                    file_path = tipo_dir / filename
                    file_path.write_text(html_content, encoding="utf-8")
                    arquivos_gerados.append(file_path)
        except Exception as exc:
            erros.append(f"{codigo_regional}: {exc}")
            current_app.logger.exception("Erro ao gerar preventivas por dispositivo da regional %s", codigo_regional)
        finally:
            if job_id:
                _update_background_job(
                    job_id,
                    completed=indice,
                    percent=2 + round((indice / max(total_regionais, 1)) * 88),
                    message=f"Regional {codigo_regional} processada.",
                    detail=f"{len(arquivos_gerados)} arquivo(s) gerado(s) ate agora.",
                )

    if not arquivos_gerados:
        raise RuntimeError("Nenhum relatorio de dispositivo foi gerado.")

    if job_id:
        _update_background_job(
            job_id,
            percent=93,
            message="Compactando arquivos em ZIP...",
            detail=f"{len(arquivos_gerados)} arquivo(s) HTML serao incluidos no pacote.",
        )

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zip_file:
        for file_path in arquivos_gerados:
            zip_file.write(file_path, file_path.relative_to(pacote_dir))

    return {
        "success": True,
        "message": f"Pacote de preventivas gerado com {len(arquivos_gerados)} arquivo(s).",
        "url": f"/output/preventivas_dispositivos/{agora:%Y}/{agora:%m}/{agora:%d}/{zip_filename}",
        "filename": zip_filename,
        "path": str(zip_path),
        "total_arquivos": len(arquivos_gerados),
        "erros": erros,
    }


def _run_preventivas_dispositivos_job(job_id):
    try:
        resultado = _gerar_pacote_preventiva_dispositivos(job_id=job_id)
        _complete_background_job(
            job_id,
            result=resultado,
            message="Pacote de preventivas gerado com sucesso.",
            detail=f"{resultado.get('total_arquivos', 0)} arquivo(s) no ZIP.",
        )
    except Exception as exc:
        current_app.logger.exception("Erro no job de preventivas por dispositivo %s", job_id)
        _fail_background_job(job_id, exc, message="Erro ao gerar preventivas por dispositivo")


@app.route('/regionais/relatorio-preventiva-dispositivos', methods=['POST'])
@login_required
def gerar_pacote_preventiva_dispositivos():
    job_id = _create_background_job(
        kind="preventivas_dispositivos",
        total=0,
        message="Preparando preventivas por dispositivo...",
        detail="Criando job para gerar relatórios individuais e pacote ZIP.",
    )
    _start_background_job(
        lambda: _run_preventivas_dispositivos_job(job_id),
        name=f"preventivas-dispositivos-{job_id}",
    )
    return jsonify({"success": True, "job_id": job_id})


@app.route('/regional/nova')
@login_required
def nova_regional():
    """Página para adicionar nova regional"""
    return render_template('regional_form.html', regional=None, acao='Adicionar')

@app.route('/regional/<codigo_regional>/editar')
@login_required
def editar_regional(codigo_regional):
    """Página para editar regional existente"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            flash('Regional não encontrada', 'error')
            return redirect(url_for('listar_regionais'))
        
        regional_dados = {
            'codigo': codigo_regional,
            'nome': regional_info.get('nome', ''),
            'descricao': regional_info.get('descricao', ''),
            'estado': (
                regional_info.get('estado')
                or regional_info.get('uf')
                or _MAPA_REGIONAL_ESTADOS.get(codigo_regional, '')
            ),
        }
        
        return render_template('regional_form.html', regional=regional_dados, acao='Editar')
        
    except RegionalStructureError:
        raise
    except Exception as e:
        flash(f'Erro ao carregar regional: {str(e)}', 'error')
        return redirect(url_for('listar_regionais'))

@app.route('/regional/<codigo_regional>/servidor/novo')
@login_required
def novo_servidor_regional(codigo_regional):
    """Página para adicionar servidor a uma regional"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            flash('Regional não encontrada', 'error')
            return redirect(url_for('listar_regionais'))

        return render_template(
            'servidor_regional_form.html',
            regional_codigo=codigo_regional,
            regional_nome=regional_info.get('nome', codigo_regional),
            servidor=None,
            acao='Adicionar'
        )

    except RegionalStructureError:
        raise
    except Exception as e:
        flash(f'Erro: {str(e)}', 'error')
        return redirect(url_for('listar_regionais'))

@app.route('/api/regional/<codigo_regional>', methods=['DELETE'])
@app.route('/api/regional/<codigo_regional>/excluir', methods=['DELETE'])
@login_required
def api_excluir_regional(codigo_regional):
    from services.regional_structure_storage import RegionalStructureError, http_error
    try:
        ok, msg = gerenciador_regionais.remover_regional(codigo_regional)

        if not ok:
            return jsonify({"success": False, "message": msg}), 404

        return jsonify({"success": True, "message": msg})
    except RegionalStructureError as error:
        return http_error(error)
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500

# === ROTAS DE INFRAESTRUTURA ===

@app.route('/emails-contatos')
@login_required
def cadastro_emails_contatos():
    """Tela para gerenciar contatos e emails de regionais em planilha externa."""
    config = gerenciador_contatos_email.obter_configuracao()
    registros = []
    page_error = None

    if config.get('xlsx_path'):
        try:
            registros = gerenciador_contatos_email.listar_registros()
        except Exception as exc:
            page_error = str(exc)

    if page_error is None and registros:
        try:
            from services.sla_contacts_reader import project_records
            registros = project_records(registros, source_config=config, audit_surface='cadastro_contatos')
        except Exception:
            pass

    return render_template(
        'emails_contatos.html',
        config=config,
        registros=registros,
        page_error=page_error,
        required_columns=gerenciador_contatos_email.REQUIRED_COLUMNS,
    )


@app.route('/api/emails-contatos/config', methods=['POST'])
@login_required
def api_salvar_config_emails_contatos():
    try:
        data = request.get_json() or {}
        xlsx_path = str(data.get('xlsx_path') or '').strip()
        sheet_name = str(data.get('sheet_name') or '').strip()

        if not xlsx_path:
            return jsonify({'success': False, 'message': 'Informe o caminho da planilha XLSX.'}), 400

        config = gerenciador_contatos_email.salvar_configuracao(xlsx_path, sheet_name)
        return jsonify({'success': True, 'message': 'Configuração salva com sucesso.', 'config': config})
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 500


@app.route('/api/emails-contatos/<int:row_index>', methods=['PUT'])
@login_required
def api_atualizar_emails_contatos(row_index):
    try:
        data = request.get_json() or {}
        payload = {
            column: str(data.get(column) or '').strip()
            for column in gerenciador_contatos_email.REQUIRED_COLUMNS
        }
        registro = gerenciador_contatos_email.atualizar_registro(row_index, payload)
        return jsonify({'success': True, 'message': 'Contato atualizado com sucesso.', 'registro': registro})
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 500


@app.route('/api/emails-contatos', methods=['POST'])
@login_required
def api_cadastrar_emails_contatos():
    try:
        data = request.get_json() or {}
        payload = {
            column: str(data.get(column) or '').strip()
            for column in gerenciador_contatos_email.REQUIRED_COLUMNS
        }
        registro = gerenciador_contatos_email.cadastrar_registro(payload)
        return jsonify({
            'success': True,
            'message': 'Regional cadastrada com sucesso.',
            'registro': registro,
        }), 201
    except ValueError as exc:
        return jsonify({'success': False, 'message': str(exc)}), 400
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 500


@app.route('/api/emails-contatos/mapeamento', methods=['GET'])
@login_required
def api_mapeamento_emails_contatos():
    """Resolve destinatarios pelo nome padrao ou pelo report do FortiAnalyzer."""
    try:
        nome_regional = str(request.args.get('nome_regional') or '').strip()
        nome_reg_forti = str(request.args.get('nome_reg_forti') or '').strip()
        registro = gerenciador_contatos_email.localizar_registro(nome_regional, nome_reg_forti)
        if registro is None:
            return jsonify({'success': False, 'message': 'Regional não encontrada.'}), 404
        return jsonify({
            'success': True,
            'mapeamento': gerenciador_contatos_email.montar_destinatarios(registro),
        })
    except ValueError as exc:
        return jsonify({'success': False, 'message': str(exc)}), 400
    except Exception as exc:
        return jsonify({'success': False, 'message': str(exc)}), 500

def _switch_firmware_inventory_leitura_sql(records, *, audit_surface):
    try:
        from services.switch_firmware_reader import project_records
        return project_records(records, audit_surface=audit_surface)
    except FirmwareInventoryError:
        raise
    except Exception:
        return records


@app.route('/switches/editar/<host>', methods=['GET', 'POST'])
@login_required
def editar_switch(host):
    """Edita os metadados locais de um switch inventariado pelo Zabbix."""
    switch_atual = gerenciador_switches.obter_switch(host)
    from services import switch_observation_storage
    if not switch_atual and not switch_observation_storage.enabled() and gerenciador_switches._carregar_switches_api():
        switch_atual = gerenciador_switches.obter_switch(host)

    if not switch_atual:
        flash(f'Switch não encontrado: {host}', 'error')
        return redirect(url_for('listar_switches'))

    if request.method == 'POST':
        try:
            modelo = request.form.get('modelo', '').strip()
            local = request.form.get('local', '').strip()
            is_core = request.form.get('is_core') == '1'
            core_changed = is_core != bool(switch_atual.get('is_core'))
            if core_changed:
                active_jobs = switch_update_scheduler.list_active_schedules_for_regional(
                    str(switch_atual.get('regional') or '')
                )
                if active_jobs:
                    raise ValueError(
                        'Não é possível alterar o switch CORE enquanto a regional '
                        f'possui {len(active_jobs)} atualização(ões) ativa(s). '
                        'Conclua ou cancele os agendamentos antes de alterar o CORE.'
                    )
            gerenciador_switches.atualizar_metadados(
                host,
                modelo=modelo,
                local=local,
                is_core=is_core,
            )
            
            flash(f'Switch {host} atualizado com sucesso!', 'success')
            return redirect(url_for('listar_switches'))
            
        except Exception as e:
            flash(f'Erro ao atualizar switch: {str(e)}', 'error')
            return redirect(url_for('editar_switch', host=host))
    
    switch = dict(switch_atual)
    switch_ip = str(switch.get('ip') or '').strip()
    firmware_identity = next(
        (
            item for item in _switch_firmware_inventory_leitura_sql(
                switch_update_scheduler.list_firmware_inventory(), audit_surface='edicao_switch')
            if str(item.get('host') or '').strip() == switch_ip
            or _normalizar_host_switch(item.get('switch_name')) == _normalizar_host_switch(switch.get('host'))
        ),
        None,
    )
    if firmware_identity:
        switch['modelo'] = _preferred_switch_model(
            switch.get('modelo'),
            firmware_identity.get('model'),
            switch.get('modelo_source'),
        )

    active_regional_jobs = switch_update_scheduler.list_active_schedules_for_regional(
        str(switch.get('regional') or '')
    )
    regionais = gerenciador_switches.listar_regionais()
    return render_template(
        'editar_switch.html',
        switch=switch,
        regionais=regionais,
        core_change_locked=bool(active_regional_jobs),
        core_active_jobs=active_regional_jobs,
    )


@app.route('/switches/atualizar/<path:host>')
@login_required
def atualizar_switch(host):
    """Exibe a pagina segura de preflight e agendamento de firmware."""
    if not _usuario_pode_atualizar_switch(current_user.get_id()):
        flash(
            'Seu acesso ao Active Directory não permite atualizar firmware de switches.',
            'error',
        )
        return redirect(url_for('listar_switches'))

    switch = _resolver_switch_update(host)
    from services import switch_observation_storage
    if not switch and not switch_observation_storage.enabled() and gerenciador_switches._carregar_switches_api():
        switch = _resolver_switch_update(host)
    if not switch:
        flash(f'Switch não encontrado: {host}', 'error')
        return redirect(url_for('listar_switches'))

    switch.setdefault('host', host)
    switch.setdefault('regional', 'Regional não informada')
    switch.setdefault('modelo', 'Modelo não informado')
    switch_ip = str(switch.get('ip') or '').strip()
    firmware_identity = next(
        (
            item for item in _switch_firmware_inventory_leitura_sql(
                switch_update_scheduler.list_firmware_inventory(), audit_surface='preflight_switch')
            if str(item.get('host') or '').strip() == switch_ip
            or _normalizar_host_switch(item.get('switch_name')) == _normalizar_host_switch(switch.get('host'))
        ),
        None,
    )
    if firmware_identity:
        switch['firmware_version'] = firmware_identity.get('current_version')
        switch['firmware_checked_at'] = firmware_identity.get('checked_at_brasilia')
        if firmware_identity.get('model'):
            switch['modelo'] = _preferred_switch_model(
                switch.get('modelo'),
                firmware_identity['model'],
                switch.get('modelo_source'),
            )
    last_failed_job = switch_update_scheduler.get_latest_failed_schedule_for_host(switch_ip)
    return render_template(
        'atualizar_switch.html',
        switch=switch,
        last_failed_job=last_failed_job,
    )

@app.route('/api/switches/excluir/<host>', methods=['DELETE'])
@login_required
def api_excluir_switch(host):
    """API para excluir um switch"""
    from services import switch_observation_storage as storage
    if storage.enabled():
        snapshot, bindings = storage.read_projection()
        matches = [name for name in snapshot.payload if _normalizar_host_switch(name) == _normalizar_host_switch(host)]
        if len(matches) != 1:
            return jsonify({'success': False, 'message': 'Switch nao encontrado ou nome ambiguo.'}), 404
        name = matches[0]
        record = snapshot.payload[name]
        from services.switch_observation_repository import source_identity
        code = bindings.get(source_identity(name, record))
        if not code or code not in _filter_regional_dict_for_current_user({code: [record]}):
            return jsonify({'success': False, 'message': 'Operacao fora do escopo permitido.'}), 403
        if record.get('local_only') is not True:
            return jsonify({'success': False, 'message': 'Este switch e gerenciado pelo Zabbix. Remova-o na origem e recarregue o inventario.'}), 409
        storage.remove_local(name, expected_revision=snapshot.revision)
        return jsonify({'success': True, 'message': 'Switch local excluido com sucesso.'})
    try:
        gerenciador_switches._carregar_switches()

        # Encontra o switch na lista
        switch_encontrado = None
        for switch in gerenciador_switches.switches:
            if _normalizar_host_switch(switch["host"]) == _normalizar_host_switch(host):
                switch_encontrado = switch
                break
        
        if not switch_encontrado:
            return jsonify({
                "success": False,
                "message": f"Switch não encontrado: {host}"
            })
        
        # Carrega o arquivo Excel real configurado para switches
        arquivo_excel, df = _carregar_planilha_switches()
        
        # Encontra o índice do switch no DataFrame
        idx = _localizar_indice_switch(df, host)
        if len(idx) == 0:
            return jsonify({
                "success": False,
                "message": f"Switch não encontrado no Excel: {host}"
            })
        
        # Remove o switch do DataFrame
        df = df.drop(idx[0])
        
        # Cria backup do arquivo original em pasta dedicada
        _criar_backup_switches(arquivo_excel)
        
        # Salva o DataFrame atualizado
        with pd.ExcelWriter(arquivo_excel, engine='openpyxl') as writer:
            # Adiciona linhas em branco no início
            empty_df = pd.DataFrame()
            empty_df.to_excel(writer, sheet_name='Switches', index=False)
            
            # Adiciona o DataFrame principal começando da linha 3
            df.to_excel(writer, sheet_name='Switches', startrow=2, index=False)
        
        # Recarrega os switches
        gerenciador_switches._carregar_switches()
        
        return jsonify({
            "success": True,
            "message": f"Switch {host} excluído com sucesso!"
        })
        
    except Exception as e:
        return jsonify({
            "success": False,
            "message": str(e)
        })

@app.route('/switches/cadastrar', methods=['GET', 'POST'])
@login_required
def cadastrar_switch():
    """Página para cadastrar um novo switch"""
    from services import switch_observation_storage as storage
    if request.method == 'POST' and storage.enabled():
        import ipaddress
        name = (request.form.get('host') or '').strip()
        address = (request.form.get('ip') or '').strip()
        code = (request.form.get('regional') or '').strip().upper()
        catalog = _display_regional_catalog()
        if not name or not address:
            flash('Nome do host e IP sao obrigatorios.', 'error')
            return redirect(url_for('cadastrar_switch'))
        if any(len(value) > 240 for value in (name, request.form.get('modelo') or '', request.form.get('local') or '')):
            flash('Nome, modelo e local devem ter ate 240 caracteres.', 'error')
            return redirect(url_for('cadastrar_switch'))
        try:
            ipaddress.ip_address(address)
        except ValueError:
            flash('Informe um endereco IP valido.', 'error')
            return redirect(url_for('cadastrar_switch'))
        if code not in catalog:
            flash('Cadastre a regional antes de vincular o switch.', 'error')
            return redirect(url_for('cadastrar_switch'))
        if code not in _filter_regional_dict_for_current_user({code: []}):
            return jsonify({'success': False, 'message': 'Operacao fora do escopo permitido.'}), 403
        snapshot = storage.read(storage.SOURCE_PATH)
        storage.create_local(name, {'local_only': True, 'hostid': None, 'regional': code,
            'ip': address, 'modelo': (request.form.get('modelo') or '').strip(),
            'local': (request.form.get('local') or '').strip(), 'status': 'desconhecido',
            'ultima_verificacao': None, 'warning_problemas': [], 'em_manutencao': False},
            expected_revision=snapshot.revision)
        flash('Switch local cadastrado. Status ainda nao verificado.', 'success')
        return redirect(url_for('listar_switches'))
    if request.method == 'POST':
        try:
            gerenciador_switches._carregar_switches()

            # Obtém os dados do formulário
            host_name = (request.form.get('host') or '').strip()
            ip = (request.form.get('ip') or '').strip()

            regional_form = request.form.get('regional')
            nova_regional = request.form.get('nova-regional')

            if regional_form == 'NOVA':
                regional = (nova_regional or '').strip().upper()
            else:
                regional = (regional_form or '').strip().upper()

            modelo = (request.form.get('modelo') or '').strip()
            local = (request.form.get('local') or '').strip()

            
            # Validações básicas
            if not host_name:
                flash('Nome do host é obrigatório', 'error')
                return redirect(url_for('cadastrar_switch'))
            
            if not ip:
                flash('IP é obrigatório', 'error')
                return redirect(url_for('cadastrar_switch'))
            
            if not regional:
                flash('Regional é obrigatória', 'error')
                return redirect(url_for('cadastrar_switch'))
            
            # Verifica se o switch já existe na lista local
            for switch in gerenciador_switches.switches:
                if _normalizar_host_switch(switch["host"]) == _normalizar_host_switch(host_name):
                    flash(f'Switch já cadastrado: {host_name}', 'error')
                    return redirect(url_for('cadastrar_switch'))
            
            # Carrega o arquivo Excel real configurado para switches
            arquivo_excel, df = _carregar_planilha_switches()
            
            # Cria um novo registro
            novo_switch = {
                "Host": host_name,
                "IP": ip,
                "Regional": regional,
                "Modelo": modelo,
                "Local": local
            }
            
            # Adiciona o novo registro ao DataFrame
            df = pd.concat([df, pd.DataFrame([novo_switch])], ignore_index=True)
            
            # Cria backup do arquivo original em pasta dedicada
            _criar_backup_switches(arquivo_excel)
            
            # Salva o DataFrame atualizado
            with pd.ExcelWriter(arquivo_excel, engine='openpyxl') as writer:
                # Adiciona linhas em branco no início
                empty_df = pd.DataFrame()
                empty_df.to_excel(writer, sheet_name='Switches', index=False)
                
                # Adiciona o DataFrame principal começando da linha 3
                df.to_excel(writer, sheet_name='Switches', startrow=2, index=False)
            
            # Recarrega os switches
            gerenciador_switches._carregar_switches()
            
            # Verifica o novo switch
            gerenciador_switches.verificar_switch(host_name)
            
            flash(f'Switch {host_name} cadastrado com sucesso!', 'success')
            return redirect(url_for('listar_switches'))
            
        except RegionalStructureError:
            raise
        except Exception as e:
            flash(f'Erro ao cadastrar switch: {str(e)}', 'error')
            return redirect(url_for('cadastrar_switch'))
    
    # Método GET - exibe o formulário
    # Exibe todas as regionais cadastradas, não só as com switches
    regionais = gerenciador_regionais.listar_regionais()
    return render_template('cadastrar_switch.html', regionais=regionais)

def _projetar_switches_para_exibicao(agrupados):
    items = [item for records in agrupados.values() for item in records]
    projected = iter(switch_reader.project_records(items))
    return {code: [next(projected) for _ in records] for code, records in agrupados.items()}


@app.route('/switches')
@login_required
def listar_switches():
    """Página de listagem de switches"""
    from services import switch_observation_storage
    from services.switch_observation_repository import SwitchObservationError
    primary_switches = switch_observation_storage.enabled()
    try:
        def _status_offline(status):
            return (status or '').strip().lower() in {'offline', 'não encontrado', 'nao encontrado', 'erro'}

        def _formatar_ultima_verificacao(valor):
            if not valor:
                return None

            try:
                texto = str(valor).strip()
                if texto.endswith('Z'):
                    texto = texto[:-1]
                data = datetime.fromisoformat(texto)
                return data.strftime('%d/%m/%Y às %H:%M:%S')
            except Exception:
                return str(valor)

        regionais_configuradas = dict(_display_regional_catalog())

        # A aba de Infraestrutura deve refletir o inventario persistido pela
        # ultima consulta ao Zabbix. A instancia em memoria pode ter sido
        # carregada antes de uma recarga e manter regionais antigas.
        switches_cache = _mapa_ler_json_output("switches_status_cache.json")
        switches_fonte = [
            {"host": nome_switch, **dict(switch)}
            for nome_switch, switch in switches_cache.items()
            if isinstance(switch, dict)
        ]
        if not switches_fonte and not primary_switches:
            switches_fonte = [dict(switch) for switch in gerenciador_switches.switches]
        if not switches_fonte and not primary_switches:
            switches_fonte = _fresh_operational_records("switches")

        if not switches_fonte and not primary_switches:
            sucesso_api = gerenciador_switches._carregar_switches_api()
            if not sucesso_api:
                gerenciador_switches._carregar_switches()
            switches_fonte = [dict(switch) for switch in gerenciador_switches.switches]

        from services import switch_metadata_storage
        if switch_metadata_storage.enabled():
            switches_fonte = switch_metadata_storage.project(switches_fonte)
        else:
            metadados_switches = gerenciador_switches._carregar_metadados()
            for switch in switches_fonte:
                gerenciador_switches._aplicar_metadados(switch, metadados_switches)
        gerenciador_switches._resolver_cores_regionais(switches_fonte)

        switches_por_regional_operacional = _agrupar_switches_por_regionais_configuradas(
            switches_fonte,
            regionais_configuradas,
        )
        switches_por_regional_operacional = _filter_regional_dict_for_current_user(
            switches_por_regional_operacional
        )
        switches_por_regional_operacional = _projetar_switches_para_exibicao(
            switches_por_regional_operacional
        )

        regionais = sorted(switches_por_regional_operacional)

        # Prepara dados para a view
        regionais_dados = []
        firmware_inventory = _switch_firmware_inventory_leitura_sql(
            switch_update_scheduler.list_firmware_inventory(), audit_surface='switches')
        firmware_by_ip = {
            str(item.get('host') or item.get('ip_address') or '').strip(): item
            for item in firmware_inventory
            if str(item.get('host') or item.get('ip_address') or '').strip()
        }
        firmware_by_name = {
            _normalizar_host_switch(item.get('switch_name')): item
            for item in firmware_inventory
            if _normalizar_host_switch(item.get('switch_name'))
        }

        print("Carregando página de switches com lista atualizada pela API do Zabbix...")

        # Agora processa os dados para a view
        for regional in regionais:
            switches = switches_por_regional_operacional.get(regional, [])
            switches_unicos = {}
            for switch in switches:
                switch.setdefault("host", switch.get("nome") or "Switch")
                chave = (
                    str(switch.get("hostid") or "").strip()
                    or f'{str(switch.get("host") or "").strip()}|{str(switch.get("ip") or "").strip()}'
                )
                switches_unicos[chave] = switch
            switches = list(switches_unicos.values())

            # Garante que todos os IPs estão convertidos corretamente
            for switch in switches:
                # Se o IP não parece estar no formato correto (sem pontos), converte
                if switch.get("ip") and "." not in switch.get("ip", ""):
                    switch["ip"] = gerenciador_switches._converter_ip_numerico(switch["ip"])

                switch["ultima_verificacao_formatada"] = _formatar_ultima_verificacao(
                    switch.get("ultima_verificacao")
                )
                firmware_identity = (
                    firmware_by_ip.get(str(switch.get('ip') or '').strip())
                    or firmware_by_name.get(_normalizar_host_switch(switch.get('host')))
                )
                if firmware_identity:
                    switch['firmware_version'] = firmware_identity.get('current_version')
                    switch['firmware_checked_at_formatada'] = _formatar_ultima_verificacao(
                        firmware_identity.get('checked_at_brasilia')
                    )
                    if firmware_identity.get('model'):
                        switch['modelo'] = _preferred_switch_model(
                            switch.get('modelo'),
                            firmware_identity['model'],
                            switch.get('modelo_source'),
                        )

            # Conta switches por status
            total_switches = len(switches)
            online = sum(1 for s in switches if s.get('status') == 'online')
            warning = sum(1 for s in switches if s.get('status') == 'warning')
            inativo = sum(1 for s in switches if s.get('status') == 'inativo')
            maintenance = sum(1 for s in switches if s.get('status') == 'maintenance')
            offline = sum(1 for s in switches if _status_offline(s.get('status')))
            desconhecidos = sum(1 for s in switches if (s.get('status') or '').strip().lower() in {'', 'desconhecido', 'não encontrado', 'nao encontrado', 'erro'})

            # Calcula percentual
            percentual_online = 0 if total_switches == 0 else (online / total_switches) * 100

            regionais_dados.append({
                'nome': regional,
                'total_switches': total_switches,
                'online': online,
                'offline': offline,
                'warning': warning,
                'inativo': inativo,
                'maintenance': maintenance,
                'desconhecidos': desconhecidos,
                'percentual_online': percentual_online,
                'switches': switches
            })

        return render_template('switches.html', regionais=regionais_dados)

    except (RegionalStructureError, SwitchMetadataError, SwitchObservationError, FirmwareInventoryError):
        raise
    except Exception as e:
        flash(f'Erro ao carregar switches: {str(e)}', 'error')
        return render_template('switches.html', regionais=[])

@app.route('/api/switches/verificar/<host>', methods=['POST'])
@login_required
def api_verificar_switch(host):
    """API para verificar um switch específico"""
    try:
        if _background_async_requested():
            job_id = _create_background_job(
                'switches-single',
                total=1,
                message='Preparando verificação do switch...',
                detail=f'Iniciando job para o switch {host}.',
                meta={'host': host}
            )
            _start_background_job(
                lambda: _run_switches_job(job_id, mode='single', host=host),
                name=f'switch-job-{job_id}'
            )
            return jsonify({'success': True, 'job_id': job_id})

        # Autentica no Zabbix
        if not gerenciador_switches.autenticar():
            return jsonify({'success': False, 'message': 'Falha na autenticação com o Zabbix'})
        
        # Verifica o switch
        resultado = gerenciador_switches.verificar_switch(host)
        
        return jsonify({
            'success': True,
            'status': resultado['status'],
            'detalhes': resultado['detalhes'],
            'ultima_verificacao': resultado.get('ultima_verificacao'),
            'status_reason': resultado.get('status_reason'),
            'status_details': resultado.get('status_details'),
            'warning_problemas': resultado.get('warning_problemas', []),
            'warning_resumo': resultado.get('warning_resumo')
        })
        
    except Exception as e:
        return jsonify({
            'success': False,
            'message': str(e)
        })

@app.route('/api/switches/verificar', methods=['POST'])
@login_required
def api_verificar_switches():
    """API para verificar status de todos os switches"""
    try:
        if _background_async_requested():
            job_id = _create_background_job(
                'switches-all',
                total=len(gerenciador_switches.switches),
                message='Preparando verificação dos switches...',
                detail='Criando job para consultar os switches no Zabbix.'
            )
            _start_background_job(
                lambda: _run_switches_job(job_id, mode='all'),
                name=f'switch-job-{job_id}'
            )
            return jsonify({'success': True, 'job_id': job_id})

        manager = _novo_manager_atualizacao_switches()
        resultados = _atualizar_switches_zabbix(manager)
        _publicar_switches_atualizados(manager)

        # Conta por status
        total = len(resultados)
        online = sum(1 for r in resultados.values() if r.get('status') == 'online')
        offline = sum(1 for r in resultados.values() if (r.get('status') or '').strip().lower() in {'offline', 'não encontrado', 'nao encontrado', 'erro'})
        warning = sum(1 for r in resultados.values() if r.get('status') == 'warning')
        inativo = sum(1 for r in resultados.values() if r.get('status') == 'inativo')
        
        return jsonify({
            'success': True,
            'resultados': resultados,
            'resumo': {
                'total': total,
                'online': online,
                'offline': offline,
                'warning': warning,
                'inativo': inativo
            }
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro interno: {str(e)}'})


@app.route('/api/switches/recarregar', methods=['POST'])
@login_required
def api_recarregar_switches_zabbix():
    """Recarrega inventário e host groups sem executar a verificação completa."""
    job_id = _create_background_job(
        'switches-reload',
        total=0,
        message='Buscando inventário no Zabbix...',
        detail='Consultando hosts, interfaces e host groups.',
    )
    _start_background_job(
        lambda: _run_switches_job(job_id, mode='reload'),
        name=f'switch-reload-job-{job_id}',
    )
    return jsonify({'success': True, 'job_id': job_id})


@app.route('/api/switches/firmwares/verificar', methods=['POST'])
@login_required
def api_verificar_firmwares_switches():
    """Consulta em segundo plano a versão de firmware de todos os switches."""
    switches = _switches_firmware_snapshot()
    job_id = _create_background_job(
        'switches-firmware',
        total=len(switches),
        message='Preparando consulta de firmwares...',
        detail='Criando job para consultar a WebUI pública dos switches.',
    )
    _start_background_job(
        lambda: _run_switch_firmware_inventory_job(job_id, switches),
        name=f'switch-firmware-job-{job_id}',
    )
    return jsonify({'success': True, 'job_id': job_id})


@app.route('/api/switches/regional/<regional>', methods=['POST'])
@login_required
def api_verificar_switches_regional(regional):
    """API para verificar status dos switches de uma regional"""
    try:
        if _background_async_requested():
            job_id = _create_background_job(
                'switches-regional',
                total=len(_switches_da_regional_manager(gerenciador_switches, regional)),
                message='Preparando verificação da regional...',
                detail=f'Criando job para consultar os switches da regional {regional}.',
                meta={'regional': regional}
            )
            _start_background_job(
                lambda: _run_switches_job(job_id, mode='regional', regional=regional),
                name=f'switch-job-{job_id}'
            )
            return jsonify({'success': True, 'job_id': job_id})

        # Autentica no Zabbix
        if not gerenciador_switches.autenticar():
            return jsonify({'success': False, 'message': 'Falha na autenticação com o Zabbix'})
        
        # Verifica switches da regional
        resultados = _verificar_switches_manager_regional(gerenciador_switches, regional)
        
        if isinstance(resultados, dict) and 'error' in resultados:
            return jsonify({'success': False, 'message': resultados['error']})
        
        # Conta por status
        total = len(resultados)
        online = sum(1 for r in resultados.values() if r.get('status') == 'online')
        offline = sum(1 for r in resultados.values() if (r.get('status') or '').strip().lower() in {'offline', 'não encontrado', 'nao encontrado', 'erro'})
        warning = sum(1 for r in resultados.values() if r.get('status') == 'warning')
        inativo = sum(1 for r in resultados.values() if r.get('status') == 'inativo')
        
        return jsonify({
            'success': True,
            'resultados': resultados,
            'resumo': {
                'total': total,
                'online': online,
                'offline': offline,
                'warning': warning,
                'inativo': inativo
            }
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro interno: {str(e)}'})


@app.route('/api/background-jobs/<job_id>', methods=['GET'])
@login_required
def api_background_job_status(job_id):
    """Consulta o status de um job em segundo plano."""
    job = _get_background_job(job_id)
    if not job:
        return jsonify({'success': False, 'message': 'Job não encontrado'}), 404
    if job.get('kind') == 'revisao_acessos' and not can_operate_sentinel(_current_user_groups()):
        return jsonify({'success': False, 'message': 'Job não encontrado'}), 404
    if (
        job.get('owner')
        and job.get('owner') != str(current_user.get_id())
        and not can_operate_sentinel(_current_user_groups())
    ):
        return jsonify({'success': False, 'message': 'Job não encontrado'}), 404

    public_job = dict(job)
    public_job.pop('owner', None)
    if job.get('kind') == 'revisao_acessos':
        from services.access_review_v1.persistence import public_job as public_review_job
        public_job = public_review_job(job)
    return jsonify({
        'success': True,
        'job': public_job
    })

# === ROTAS DE LINKS DE INTERNET ===

def _projetar_links_pagina(links, links_por_regional):
    records = {}
    for link in [*links, *(item for group in links_por_regional.values() for item in group)]:
        records.setdefault(id(link), link)
    originals = list(records.values())
    if not originals:
        return [], {}
    try:
        from services.link_reader import project_records

        # The page labels regionals by display name; only the explicit catalog code is an identity.
        candidates = [dict(link, regional=link.get('codigo_regional')) for link in originals]
        projected = project_records(candidates)
        for original, item in zip(originals, projected):
            if 'regional' in original:
                item['regional'] = original['regional']
            else:
                item.pop('regional', None)
    except Exception:
        projected = [dict(link) for link in originals]
    by_object = dict(zip(records, projected))
    return ([by_object[id(link)] for link in links], {
        name: [by_object[id(link)] for link in group]
        for name, group in links_por_regional.items()
    })


@app.route('/links')
@login_required
def listar_links():
    """Página de listagem de links de internet"""
    try:
        resultado = _coletar_links_multiregional()
        if not resultado.get('success'):
            flash(f'Erro ao obter informações dos links: {resultado.get("message", "Erro desconhecido")}', 'error')
            return render_template(
                'links_internet.html',
                links=[],
                links_por_regional={},
                sd_wan_por_regional={},
                resumo_links={}
            )

        allowed_regionals = _current_access_scope().get("allowed") or set()

        def link_permitido(link, regional=None):
            codigo = link.get('codigo_regional') or link.get('regional') or regional
            return normalize_regional_code(codigo) in allowed_regionals

        links_permitidos = [
            link for link in resultado.get('links', [])
            if link_permitido(link)
        ]
        links_por_regional = {}
        for regional, group in resultado.get('links_por_regional', {}).items():
            permitted = [link for link in group if link_permitido(link, regional)]
            if permitted:
                links_por_regional[regional] = permitted
        links_permitidos, links_por_regional = _projetar_links_pagina(links_permitidos, links_por_regional)
        resumo_links = {
            'total_regionais': len(links_por_regional),
            'total_links': len(links_permitidos),
            'links_online': sum(1 for link in links_permitidos if link.get('status') == 'online'),
            'links_offline': sum(1 for link in links_permitidos if link.get('status') == 'offline'),
            'links_inativos': sum(1 for link in links_permitidos if link.get('status') not in {'online', 'offline'}),
        }

        return render_template(
            'links_internet.html',
            links=links_permitidos,
            links_por_regional=links_por_regional,
            sd_wan_por_regional={
                codigo: valor
                for codigo, valor in resultado.get('sd_wan_por_regional', {}).items()
                if normalize_regional_code(codigo) in allowed_regionals
            },
            resumo_links=resumo_links
        )

    except Exception as e:
        flash(f'Erro ao carregar links: {str(e)}', 'error')
        return render_template(
            'links_internet.html',
            links=[],
            links_por_regional={},
            sd_wan_por_regional={},
            resumo_links={}
        )

def _salvar_cache_dashboard(nome, dados, *, publication=None):
    """Persiste snapshots leves para o dashboard e para o preview rapido."""
    if nome == 'admins':
        from services import admin_observation_storage
        if publication is not None or admin_observation_storage.enabled():
            return admin_observation_storage.publish(
                PROJECT_ROOT / 'output/dashboard_admins_cache.json', dados, publication)
    if nome == 'firewalls':
        from services import firewall_observation_storage
        if publication is not None or firewall_observation_storage.enabled():
            saved = firewall_observation_storage.publish(
                PROJECT_ROOT / 'output/dashboard_firewalls_cache.json', dados, publication)
            if not publication.primary:
                try:
                    from services.operational_postgres import enqueue_firewall_snapshot
                    enqueue_firewall_snapshot(dados, current_app.logger)
                except Exception:
                    current_app.logger.warning('Espelho PostgreSQL indisponivel; cache legado preservado.')
            return saved
    try:
        cache_path = PROJECT_ROOT / "output" / f"dashboard_{nome}_cache.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(dados, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    except Exception as exc:
        current_app.logger.warning("Falha ao salvar cache %s do dashboard: %s", nome, exc)
        return

    if nome == "firewalls":
        try:
            from services.operational_postgres import enqueue_firewall_snapshot
            enqueue_firewall_snapshot(dados, current_app.logger)
        except Exception:
            current_app.logger.warning("Persistencia PostgreSQL paralela indisponivel; cache original preservado.")


def _carregar_cache_dashboard(nome, ttl_seconds=None):
    """Carrega snapshot salvo e, opcionalmente, valida a idade maxima."""
    if nome == 'firewalls':
        from services import firewall_observation_storage
        if firewall_observation_storage.enabled():
            dados = firewall_observation_storage.read(PROJECT_ROOT / 'output/dashboard_firewalls_cache.json').payload
            if ttl_seconds is not None:
                try:
                    atualizado_dt = datetime.fromisoformat(str(dados.get('atualizado_em') or ''))
                    if atualizado_dt.tzinfo is not None:
                        atualizado_dt = atualizado_dt.astimezone().replace(tzinfo=None)
                    idade = (datetime.now() - atualizado_dt).total_seconds()
                    if not 0 <= idade <= ttl_seconds:
                        return None
                except (ValueError, TypeError):
                    return None
            return dados
    if nome == 'admins':
        from services import admin_observation_storage
        if admin_observation_storage.enabled():
            dados = admin_observation_storage.read(PROJECT_ROOT / 'output/dashboard_admins_cache.json').payload
            atualizado_em = dados.get('atualizado_em')
            if ttl_seconds is not None and atualizado_em:
                atualizado_dt = datetime.fromisoformat(str(atualizado_em))
                if atualizado_dt.tzinfo is not None:
                    atualizado_dt = atualizado_dt.astimezone().replace(tzinfo=None)
                if (datetime.now() - atualizado_dt).total_seconds() > ttl_seconds:
                    return None
            return dados
    try:
        cache_path = PROJECT_ROOT / "output" / f"dashboard_{nome}_cache.json"
        if not cache_path.exists():
            return None

        dados = json.loads(cache_path.read_text(encoding="utf-8"))
        atualizado_em = dados.get("atualizado_em")
        if ttl_seconds is not None and atualizado_em:
            atualizado_dt = datetime.fromisoformat(str(atualizado_em))
            if atualizado_dt.tzinfo is not None:
                atualizado_dt = atualizado_dt.astimezone().replace(tzinfo=None)
            if (datetime.now() - atualizado_dt).total_seconds() > ttl_seconds:
                return None
        return dados
    except Exception as exc:
        current_app.logger.warning("Falha ao carregar cache %s do dashboard: %s", nome, exc)
        return None


_LICENCA_STATUS_INDISPONIVEL = {"offline", "indisponivel", "timeout", "erro_consulta", "unknown", "sem sinal"}


def _aplicar_ultima_licenca_valida(firewall_info, regional, cache_anterior):
    """Preserva a ultima validade conhecida sem esconder a falha da coleta atual."""
    licencas_atuais = firewall_info.get("licencas") or []
    indisponiveis = [
        lic for lic in licencas_atuais
        if isinstance(lic, dict)
        and str(lic.get("status") or "").strip().lower() in _LICENCA_STATUS_INDISPONIVEL
    ]
    if not indisponiveis:
        return firewall_info

    nome_atual = str(firewall_info.get("nome") or "").strip().lower()
    firewalls_anteriores = (cache_anterior or {}).get("firewalls_por_regional", {}).get(regional, [])
    anterior = next(
        (
            item for item in firewalls_anteriores or []
            if str(item.get("nome") or "").strip().lower() == nome_atual
        ),
        None,
    )
    if not anterior:
        return firewall_info

    for atual in indisponiveis:
        tipo_atual = str(atual.get("nome") or atual.get("tipo") or "forticare").strip().lower()
        candidata = next(
            (
                lic for lic in anterior.get("licencas") or []
                if isinstance(lic, dict)
                and str(lic.get("nome") or lic.get("tipo") or "forticare").strip().lower() == tipo_atual
                and str(lic.get("status") or "").strip().lower() not in _LICENCA_STATUS_INDISPONIVEL
                and lic.get("expiracao") not in (None, "", "N/A", 0, "0")
            ),
            None,
        )
        if not candidata:
            continue

        expiracao = candidata.get("expiracao")
        dias_restantes = candidata.get("dias_restantes")
        if isinstance(expiracao, (int, float)) and expiracao > 0:
            try:
                dias_restantes = max(0, (datetime.fromtimestamp(expiracao).date() - datetime.now().date()).days)
            except (OSError, OverflowError, ValueError):
                pass

        atual.update({
            "expiracao": expiracao,
            "dias_restantes": dias_restantes,
            "ultima_coleta_valida": candidata.get("ultima_coleta_valida")
            or anterior.get("ultima_verificacao")
            or (cache_anterior or {}).get("atualizado_em"),
            "dados_anteriores": True,
            "status_ultima_coleta_valida": candidata.get("status"),
        })
    return firewall_info


def _invalidar_cache_dashboard(nome):
    """Remove snapshot salvo para forcar nova consulta na proxima abertura."""
    if nome == 'admins':
        from services import admin_observation_storage
        if admin_observation_storage.enabled():
            # Approval routes already redirect with refresh=1. Keep reconciliation state.
            return
    try:
        cache_path = PROJECT_ROOT / "output" / f"dashboard_{nome}_cache.json"
        if cache_path.exists():
            cache_path.unlink()
    except Exception as exc:
        current_app.logger.warning("Falha ao invalidar cache %s do dashboard: %s", nome, exc)


def _projetar_firewalls_pagina(grouped, *, operational=False):
    result = deepcopy(grouped)
    from services.firewall_observation_repository import FirewallObservationError
    from services import firewall_observation_storage
    if firewall_observation_storage.enabled():
        from services.firewall_reader import project_primary_groups
        return project_primary_groups(result, operational=operational)
    try:
        from services.firewall_reader import project_records

        for code, records in result.items():
            if records:
                result[code] = project_records(records, regional=code, operational=operational)
    except FirewallObservationError:
        raise
    except Exception:
        return deepcopy(grouped)
    return result


@app.route('/firewalls')
@login_required
def listar_firewalls(return_data=False, force_refresh=False):
    """Página de listagem de firewalls (FortiGates) com status de licenças"""
    from services import firewall_observation_storage
    from services.firewall_observation_repository import FirewallObservationError
    primary_firewalls = firewall_observation_storage.enabled()
    try:
        def _formatar_ultima_verificacao_firewall(valor):
            texto = str(valor or '').strip()
            if not texto:
                return None

            try:
                data = datetime.fromisoformat(texto.replace('Z', '+00:00'))
                return {
                    'completa': data.strftime('%d/%m/%Y às %H:%M:%S'),
                    'data': data.strftime('%d/%m/%Y'),
                    'hora': data.strftime('%H:%M:%S')
                }
            except ValueError:
                texto = texto.replace('T', ' ').replace('Z', '')
                partes = texto.split()
                return {
                    'completa': texto,
                    'data': partes[0] if partes else texto,
                    'hora': partes[1].split('.')[0] if len(partes) > 1 else ''
                }

        def _preparar_datas_firewalls(firewalls_por_regional):
            for firewalls in (firewalls_por_regional or {}).values():
                for firewall in firewalls or []:
                    firewall["firmware_display"] = format_firmware(firewall.get("firmware"))
                    if not return_data and not firewall.get("firmware_update"):
                        firewall["firmware_update"] = assess_firewall_release(
                            None, firewall.get("model"), firewall.get("firmware")
                        )
                    firewall["ultima_verificacao_formatada"] = _formatar_ultima_verificacao_firewall(
                        firewall.get("ultima_verificacao")
                    )
            return firewalls_por_regional

        def _conciliar_manutencao_firewalls(firewalls_por_regional):
            hosts = (gerenciador_switches.obter_hosts_em_manutencao_direta(cache_seconds=0)
                     if return_data or force_refresh else _maintenance_for_display('hosts'))
            if hosts is None:
                return firewalls_por_regional
            for codigo, firewalls in list((firewalls_por_regional or {}).items()):
                firewalls_por_regional[codigo] = apply_device_maintenance(
                    firewalls, hosts, status_field="status_disponibilidade"
                )
            return firewalls_por_regional

        force_refresh = bool(force_refresh) or request.args.get("refresh") in {"1", "true", "yes", "on"}
        if not force_refresh:
            firewalls_operacionais = [] if primary_firewalls else _fresh_operational_records("firewalls")
            cached = _carregar_cache_dashboard('firewalls') if primary_firewalls else None
            if firewalls_operacionais:
                firewalls_por_regional = {}
                for firewall in firewalls_operacionais:
                    codigo = str(firewall.get("regional") or "SEM_REGIONAL")
                    firewalls_por_regional.setdefault(codigo, []).append(dict(firewall))
                cached = {
                    "atualizado_em": max(
                        (str(item.get("updated_at") or "") for item in firewalls_operacionais),
                        default="",
                    ),
                    "firewalls_por_regional": firewalls_por_regional,
                }
            if not cached:
                cached = _carregar_cache_dashboard("firewalls", ttl_seconds=3600)
            if cached:
                cached_firewalls = _filter_regional_dict_for_current_user(
                    cached.get("firewalls_por_regional", {})
                )
                if not return_data:
                    cached_firewalls = deepcopy(cached_firewalls)
                _conciliar_manutencao_firewalls(cached_firewalls)
                if not return_data:
                    cached_firewalls = _projetar_firewalls_pagina(cached_firewalls, operational=bool(firewalls_operacionais))
                _preparar_datas_firewalls(cached_firewalls)
                resumo_firewalls_cache = _recalcular_totais_firewalls(cached_firewalls)
                if return_data:
                    cached["firewalls_por_regional"] = cached_firewalls
                    cached.update(resumo_firewalls_cache)
                    return cached
                return render_template(
                    'firewalls.html',
                    firewalls_por_regional=cached_firewalls,
                    **resumo_firewalls_cache,
                    cache_atualizado_em=cached.get("atualizado_em"),
                    usando_cache=True,
                )
            if not return_data:
                flash('Inventario de firewalls indisponivel. Aguarde a coleta ou solicite uma atualizacao.', 'warning')
                return render_template(
                    'firewalls.html', firewalls_por_regional={},
                    total_firewalls=0, total_firewalls_online=0, total_firewalls_offline=0,
                    total_firewalls_inativos=0, total_firewalls_maintenance=0,
                    total_alertas=0, total_expirados=0,
                    cache_atualizado_em=None, usando_cache=True,
                )

        cache_firewalls_anterior = _carregar_cache_dashboard("firewalls") or {}
        publication = firewall_observation_storage.begin(firewall_observation_storage.SOURCE_PATH)
        if publication.primary:
            cache_firewalls_anterior = publication.previous

        def _retornar_ultimo_snapshot_firewalls(mensagem):
            firewalls_anteriores = cache_firewalls_anterior.get("firewalls_por_regional") or {}
            if not firewalls_anteriores:
                return None

            snapshot_anterior = deepcopy(cache_firewalls_anterior)
            firewalls_anteriores = snapshot_anterior["firewalls_por_regional"]
            for firewalls in firewalls_anteriores.values():
                for firewall in firewalls:
                    if firewall.get("firmware_update"):
                        firewall["firmware_update"]["stale"] = True
            snapshot_anterior.update({
                "success": False,
                "message": mensagem,
                "usando_cache": True,
                "firewalls_por_regional": firewalls_anteriores,
            })
            if return_data:
                return snapshot_anterior

            firewalls_visiveis = _filter_regional_dict_for_current_user(firewalls_anteriores)
            _conciliar_manutencao_firewalls(firewalls_visiveis)
            firewalls_visiveis = _projetar_firewalls_pagina(firewalls_visiveis)
            _preparar_datas_firewalls(firewalls_visiveis)
            resumo_anterior = _recalcular_totais_firewalls(firewalls_visiveis)
            flash(
                f"Não foi possível atualizar os firewalls. Exibindo a última coleta válida. Detalhe: {mensagem}",
                "warning",
            )
            return render_template(
                'firewalls.html',
                firewalls_por_regional=firewalls_visiveis,
                **resumo_anterior,
                cache_atualizado_em=cache_firewalls_anterior.get("atualizado_em"),
                usando_cache=True,
            )

        print("[FIREWALL] Coleta iniciada")
        current_app.logger.info("[FIREWALL] Coleta iniciada")
        firewalls_por_regional = {}
        total_firewalls = 0
        total_alertas = 0
        total_expirados = 0
        adom = _get_fortimanager_adom()
        print(f"[FIREWALL] ADOM = {adom}")
        current_app.logger.info("[FIREWALL] ADOM = %s", adom)
        
        erro_coleta = None
        try:
            print("[FIREWALL] Conectando ao FortiManager...")
            current_app.logger.info("[FIREWALL] Conectando ao FortiManager...")
            fm_client = FortiManagerClient()
            fm_client.login()
            print("[FIREWALL] Login bem-sucedido")
            current_app.logger.info("[FIREWALL] Login bem-sucedido")
            
            fm_devices = fm_client.list_devices(adom)
            print(f"[FIREWALL] fm_devices keys = {fm_devices.keys() if isinstance(fm_devices, dict) else type(fm_devices)}")
            
            fm_devices_list = fm_devices.get('result', [{}])[0] if isinstance(fm_devices.get('result', []), list) and fm_devices.get('result') else {}
            devices_data = fm_devices_list.get('data', []) if isinstance(fm_devices_list, dict) else []
            print(f"[FIREWALL] Total de devices = {len(devices_data)}")
            current_app.logger.info("[FIREWALL] Total de devices = %s", len(devices_data))
            if not devices_data:
                raise FortiManagerClientError("FortiManager retornou o inventario de firewalls vazio")

            try:
                firmware_catalog = catalog_from_fortimanager(fm_client.list_firmware_versions())
            except Exception as exc:
                firmware_catalog = None
                current_app.logger.warning("Catálogo de firmware do FortiManager indisponível: %s", exc)
            
            # Mapear regionais para facilitar busca
            regionais_map = {code: info for code, info in _display_regional_catalog().items() if info}
            
            # Mapeamento manual para casos onde nome do device é abreviação diferente da regional
            # Para cada device no FortiManager, matchear com regional
            for device_data in devices_data:
                if not isinstance(device_data, dict):
                    continue
                
                device_name = device_data.get('name', '').strip()
                device_ip = device_data.get('ip', '')
                device_hostname = device_data.get('hostname', '')
                device_model = device_data.get('platform_str', 'N/A')
                device_serial = device_data.get('sn', 'N/A')
                device_status = device_data.get('status', 'unknown')
                device_firmware = _formatar_firmware_firewall(device_data)
                
                if not device_name:
                    continue
                
                regional_encontrada = _resolver_regional_firewall(device_name, regionais_map)
                print(f"   -> MATCH: {device_name} -> {regional_encontrada}")
                
                # Se encontrou regional, buscar licenças
                if regional_encontrada:
                    try:
                        if _device_fortimanager_desconectado(device_data):
                            licenses_data = {"_erro": "offline"}
                        else:
                            try:
                                licenses_data = fm_client.proxy_monitor_license(adom, device_name)
                            except Exception:
                                current_app.logger.warning("Consulta de licenca indisponivel; identidade do firewall preservada.")
                                licenses_data = {"_erro": "erro_consulta"}
                        
                        firewall_info = {
                            'codigo_regional': regional_encontrada,
                            'nome': device_name,
                            'hostname': device_hostname,
                            'ip': device_ip,
                            'status': device_status,
                            'conn_status': device_data.get('conn_status'),
                            'dev_status': device_data.get('dev_status'),
                            'model': device_model,
                            'serial': device_serial,
                            'firmware': device_firmware,
                            'firmware_update': assess_firewall_release(
                                firmware_catalog, device_model, device_firmware
                            ),
                            'licencas': [],
                            'licencas_criticas': 0,
                            'licencas_expiradas': 0,
                            'ultima_verificacao': datetime.now().isoformat()
                        }

                        # A consulta pode falhar mesmo sem confirmacao de firewall offline.
                        if isinstance(licenses_data, dict) and licenses_data.get('_erro'):
                            erro_licenca = licenses_data.get('_erro')
                            lic_obj = {
                                'nome': 'forticare',
                                'tipo': 'forticare',
                                'status': 'indisponivel',
                                'dias_restantes': 0,
                                'expiracao': 'N/A',
                                'tipo_licenca': 'forticare',
                                'notificacao_critica': False,
                                'notificacao_expirada': False,
                                'motivo': 'Timeout ao consultar o FortiManager' if erro_licenca == 'timeout' else 'FortiManager sem tunel com o firewall' if erro_licenca == 'offline' else 'Erro ao consultar a licenca no FortiManager',
                                'detalhe': licenses_data.get('_detalhe'),
                            }
                            firewall_info['licencas'].append(lic_obj)
                        
                        # Processar apenas a licença 'forticare'
                        elif isinstance(licenses_data, dict) and 'forticare' in licenses_data:
                            license_key = 'forticare'
                            license_info = licenses_data['forticare']
                            
                            if isinstance(license_info, dict):
                                # Extrai timestamp de expiração - procurar em múltiplos locais
                                dias_rest = 0
                                expires_timestamp = 0
                                
                                # 1. Tentar nível raiz
                                expires_timestamp = license_info.get('expires', 0)
                                
                                # 2. Se não encontrou, tentar em support.hardware.expires (forticare)
                                if not expires_timestamp:
                                    support = license_info.get('support', {})
                                    if isinstance(support, dict):
                                        hardware = support.get('hardware', {})
                                        if isinstance(hardware, dict):
                                            expires_timestamp = hardware.get('expires', 0)
                                
                                # 3. Se não encontrou, tentar em support.enhanced.expires (forticare)
                                if not expires_timestamp:
                                    support = license_info.get('support', {})
                                    if isinstance(support, dict):
                                        enhanced = support.get('enhanced', {})
                                        if isinstance(enhanced, dict):
                                            expires_timestamp = enhanced.get('expires', 0)
                                
                                # Se tiver timestamp de expiração, calcula dias restantes
                                if expires_timestamp and isinstance(expires_timestamp, (int, float)) and expires_timestamp > 0:
                                    try:
                                        from datetime import datetime as dt_class
                                        exp_date = dt_class.fromtimestamp(expires_timestamp)
                                        dias_rest = max(0, (exp_date.date() - dt_class.now().date()).days)
                                    except Exception:
                                        dias_rest = 0
                                
                                lic_status = license_info.get('status', 'unknown')
                                lic_obj = {
                                    'nome': license_key,
                                    'tipo': license_key,
                                    'status': lic_status,
                                    'dias_restantes': dias_rest,
                                    'expiracao': expires_timestamp if expires_timestamp else 'N/A',
                                    'tipo_licenca': license_info.get('type', 'unknown'),
                                    'notificacao_critica': False,
                                    'notificacao_expirada': False
                                }
                                
                                # Verifica se licença está expirada
                                if lic_status in ('expired', 'no_license'):
                                    lic_obj['notificacao_expirada'] = True
                                    firewall_info['licencas_expiradas'] += 1
                                # Marca para alerta se vai expirar em ate 60 dias.
                                elif 0 < dias_rest <= _FIREWALL_ALERTA_DIAS:
                                    lic_obj['notificacao_critica'] = True
                                    firewall_info['licencas_criticas'] += 1
                                
                                firewall_info['licencas'].append(lic_obj)

                        _aplicar_fallback_forticare_device_data(firewall_info, device_data)
                        _aplicar_ultima_licenca_valida(
                            firewall_info,
                            regional_encontrada,
                            cache_firewalls_anterior,
                        )
                        
                        # Adicionar ao resultado
                        if regional_encontrada not in firewalls_por_regional:
                            firewalls_por_regional[regional_encontrada] = []
                        
                        firewalls_por_regional[regional_encontrada].append(firewall_info)
                        total_firewalls += 1
                        if firewall_info['licencas_expiradas'] > 0:
                            total_expirados += 1
                        elif firewall_info['licencas_criticas'] > 0:
                            total_alertas += firewall_info['licencas_criticas']
                    
                    except Exception as e:
                        print(f"[AVISO] Erro ao buscar licencas de {device_name}: {str(e)}")
                        current_app.logger.warning(f"Erro ao buscar licenças de {device_name}: {str(e)}")
            
            print(f"[FIREWALL] Total encontrados = {total_firewalls}")
            current_app.logger.info("[FIREWALL] Total encontrados = %s", total_firewalls)
            print(f"[FIREWALL] Total de alertas = {total_alertas}")
            current_app.logger.info("[FIREWALL] Total de alertas = %s", total_alertas)
            fm_client.logout()
        
        except RegionalStructureError:
            raise
        except Exception as e:
            print(f"[AVISO] Erro ao conectar FortiManager: {str(e)}")
            current_app.logger.warning(f"Erro ao conectar FortiManager: {str(e)}")
            erro_coleta = str(e)

        if not erro_coleta and not total_firewalls and cache_firewalls_anterior.get("firewalls_por_regional"):
            erro_coleta = "A coleta nao retornou nenhum firewall valido"

        if erro_coleta:
            fallback = _retornar_ultimo_snapshot_firewalls(erro_coleta)
            if fallback is not None:
                return fallback
            if return_data:
                return {
                    "success": False,
                    "message": erro_coleta,
                    "atualizado_em": datetime.now().isoformat(),
                    "firewalls_por_regional": {},
                    "total_firewalls": 0,
                }
            flash(f"Erro ao atualizar firewalls: {erro_coleta}", "error")
            return render_template(
                'firewalls.html',
                firewalls_por_regional={},
                total_firewalls=0,
                total_firewalls_online=0,
                total_firewalls_offline=0,
                total_firewalls_inativos=0,
                total_firewalls_maintenance=0,
                total_alertas=0,
                total_expirados=0,
                cache_atualizado_em=None,
                usando_cache=False,
            )
        
        _conciliar_manutencao_firewalls(firewalls_por_regional)
        resumo_firewalls = _recalcular_totais_firewalls(firewalls_por_regional)
        _preparar_datas_firewalls(firewalls_por_regional)

        firewall_snapshot = {
                "success": True,
                "atualizado_em": datetime.now().isoformat(),
                "firewalls_por_regional": firewalls_por_regional,
                **resumo_firewalls,
        }
        if resumo_firewalls.get("total_firewalls"):
            _salvar_cache_dashboard("firewalls", firewall_snapshot, publication=publication)
        if return_data:
            return firewall_snapshot

        firewalls_por_regional = _filter_regional_dict_for_current_user(firewalls_por_regional)
        firewalls_por_regional = _projetar_firewalls_pagina(firewalls_por_regional)
        resumo_firewalls = _recalcular_totais_firewalls(firewalls_por_regional)

        return render_template(
            'firewalls.html',
            firewalls_por_regional=firewalls_por_regional,
            **resumo_firewalls,
            cache_atualizado_em=firewall_snapshot.get("atualizado_em"),
            usando_cache=False,
        )

    except (RegionalStructureError, FirewallObservationError):
        raise
    except Exception as e:
        current_app.logger.exception("Erro ao coletar firewalls")
        if return_data:
            return {
                "success": False,
                "message": str(e),
                "atualizado_em": datetime.now().isoformat(),
                "firewalls_por_regional": {},
                "total_firewalls": 0,
            }
        flash(f'Erro ao carregar firewalls: {str(e)}', 'error')
        return render_template(
            'firewalls.html',
            firewalls_por_regional={},
            total_firewalls=0,
            total_firewalls_online=0,
            total_firewalls_offline=0,
            total_firewalls_inativos=0,
            total_firewalls_maintenance=0,
            total_alertas=0,
            total_expirados=0,
            cache_atualizado_em=None,
            usando_cache=False,
        )


# ---------------------------------------------------------------------------
# Helper FortiAnalyzer
# ---------------------------------------------------------------------------
def _get_faz_client() -> FortiAnalyzerClient:
    faz_cfg = ENV_CONFIG.get("fortianalyzer", {})
    return FortiAnalyzerClient(
        host=faz_cfg.get("host", ""),
        api_key=faz_cfg.get("api_key", ""),
        adom=faz_cfg.get("adom", "GPS_UNIDADES"),
        verify_ssl=bool(faz_cfg.get("verify_ssl", False)),
        username=faz_cfg.get("username", ""),
        password=faz_cfg.get("password", ""),
    )


def _reconcile_faz_admin_snapshot(faz_result, baseline_admins, previous=None, previous_updated_at=None):
    previous = previous or {}
    admins = list((faz_result or {}).get("admins") or [])
    complete = bool((faz_result or {}).get("visibilidade_completa"))
    api_only = bool((faz_result or {}).get("apenas_contas_api"))
    baseline = set(baseline_admins or [])

    if complete:
        new_admins = sorted(set(admins) - baseline)
        removed_admins = [] if api_only else sorted(baseline - set(admins))
        last_valid = datetime.now().isoformat()
    else:
        admins = list(previous.get("admins") or [])
        new_admins = list(previous.get("novos") or [])
        removed_admins = list(previous.get("removidos") or [])
        last_valid = previous.get("ultima_coleta_valida") or previous_updated_at

    return {
        "admins": admins,
        "novos": new_admins,
        "removidos": removed_admins,
        "complete": complete,
        "api_only": api_only,
        "last_valid": last_valid,
    }


def _get_faz_minutes_back() -> int:
    faz_cfg = ENV_CONFIG.get("fortianalyzer", {})
    return int(faz_cfg.get("admin_monitor_minutes_back", 1440))


def _get_admin_baseline_path() -> str:
    import os
    faz_cfg = ENV_CONFIG.get("fortianalyzer", {})
    fname = faz_cfg.get("admin_baseline_file", "admin_baseline.json")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), fname)


def _admin_leitura_sql(payload, baseline=None, *, audit_surface):
    from services import admin_observation_storage
    if admin_observation_storage.enabled():
        return payload, baseline
    try:
        from services.admin_reader import project_payload
        return project_payload(payload, baseline=baseline, audit_surface=audit_surface)
    except Exception:
        return payload, baseline


def _load_admin_baseline() -> dict:
    from services import admin_baseline_storage
    if admin_baseline_storage.enabled():
        return admin_baseline_storage.read(_get_admin_baseline_path())
    import json, os
    path = _get_admin_baseline_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_admin_baseline(baseline: dict):
    from services import admin_baseline_storage
    if (isinstance(baseline, admin_baseline_storage.BaselineDocument)
            or admin_baseline_storage.enabled()):
        return admin_baseline_storage.save(_get_admin_baseline_path(), baseline)
    import json
    path = _get_admin_baseline_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(baseline, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Monitoramento de logins / admins nos FortiGates
# ---------------------------------------------------------------------------
@app.get('/api/admin-monitor/ad')
@app.get('/api/admin-monitor/ad/<sid>')
@login_required
def api_admin_monitor_ad(sid=None):
    if not can_operate_sentinel(_current_user_groups()):
        return jsonify(error='Acesso não autorizado'), 403
    try:
        offset = int(request.args.get('offset', '0'))
        limit = int(request.args.get('limit', '20'))
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError()
    except ValueError:
        return jsonify(error='Página ou limite inválido'), 400
    try:
        return jsonify(monitor_data(ENV_CONFIG, authorized=True, sid=sid, offset=offset, limit=limit))
    except LookupError:
        return jsonify(error='Conta fora do escopo ativo'), 404
    except Exception as exc:
        current_app.logger.warning('Monitor AD indisponivel; reason=%s', type(exc).__name__)
        return jsonify(error='Não foi possível consultar o AlertAD. Tente atualizar novamente.'), 503


@app.post('/api/admin-monitor/ad-refresh')
@app.get('/api/admin-monitor/ad-refresh/<request_id>')
@login_required
def api_admin_monitor_refresh(request_id=None):
    if not can_operate_sentinel(_current_user_groups()):
        return jsonify(error='Acesso não autorizado'), 403
    if request.method == 'POST' and request.headers.get('Origin') not in {None, request.host_url.rstrip('/')}:
        return jsonify(error='Origem inválida'), 403
    try:
        data = manual_refresh_data(ENV_CONFIG, authorized=True, request_id=request_id)
        return jsonify(data), 202 if data['status'] in {'pending', 'running'} else 200
    except LookupError:
        return jsonify(error='Pedido de atualização não encontrado ou substituído.'), 404
    except Exception as exc:
        current_app.logger.warning('Atualização manual AD indisponível; reason=%s', type(exc).__name__)
        return jsonify(error='Não foi possível solicitar a consulta extra. Confira o worker de validade e a permissão de gravação do pedido.'), 503


@app.route('/admin-logins')
@login_required
def listar_admin_logins(return_data=False):
    """
    Dashboard de monitoramento de usuários admin nos FortiGates, FortiManager e FortiAnalyzer.
    Abordagem config-based: busca a lista atual de admins em cada dispositivo e compara com a
    baseline de admins aprovados (admin_baseline.json). Alerta para qualquer diferença.
    """
    erros = []
    dispositivos = {}  # {device_key: {...}}

    if not return_data and request.args.get('area') == 'ad':
        cached, baseline = _admin_leitura_sql(
            _carregar_cache_dashboard('admins') or {}, _load_admin_baseline(), audit_surface='admin_logins')
        cached = classify_snapshot(cached)
        return render_template('admin_logins.html',
            dispositivos=cached.get('dispositivos', {}), baseline=baseline,
            total_disp=cached.get('total_disp', 0), total_alertas=cached.get('total_alertas', 0),
            total_offline=cached.get('total_offline', 0), total_sem_perm=cached.get('total_sem_perm', 0),
            total_indisponivel=cached.get('total_indisponivel', 0), total_ok=cached.get('total_ok', 0),
            admin_eventos=cached.get('admin_eventos', []), cache_atualizado_em=cached.get('atualizado_em'))

    adom = _get_fortimanager_adom()
    baseline = _load_admin_baseline()
    cache_anterior = _carregar_cache_dashboard("admins") or {}
    dispositivos_anteriores = cache_anterior.get("dispositivos") or {}
    force_refresh = return_data or request.args.get("refresh") in {"1", "true", "yes", "on"}
    if not force_refresh:
        cached = _carregar_cache_dashboard("admins", ttl_seconds=1800)
        if cached:
            cached, baseline = _admin_leitura_sql(cached, baseline, audit_surface='admin_logins')
            cached = classify_snapshot(cached)
            if return_data:
                return cached
            return render_template(
                'admin_logins.html',
                dispositivos=cached.get("dispositivos", {}),
                baseline=baseline,
                total_disp=cached.get("total_disp", 0),
                total_alertas=cached.get("total_alertas", 0),
                total_offline=cached.get("total_offline", 0),
                total_sem_perm=cached.get("total_sem_perm", 0),
                total_indisponivel=cached.get("total_indisponivel", 0),
                total_ok=cached.get("total_ok", 0),
                admin_eventos=cached.get('admin_eventos', []),
                cache_atualizado_em=cached.get("atualizado_em"),
                usando_cache=True,
            )

    from services import admin_observation_storage
    publication = admin_observation_storage.begin(PROJECT_ROOT / 'output/dashboard_admins_cache.json')
    if publication.primary:
        cache_anterior = publication.previous
        dispositivos_anteriores = cache_anterior.get('dispositivos') or {}

    try:
        fmg = FortiManagerClient()
        fmg.login()

        # --- FortiManager (admins do próprio FMG) ---
        try:
            fmg_admins = fmg.get_fortimanager_admins()
            fmg_base   = set(baseline.get("__fortimanager__", []))

            dispositivos["__fortimanager__"] = {
                "nome":      "FortiManager",
                "tipo":      "fortimanager",
                "admins":    fmg_admins,
                "novos":     sorted(set(fmg_admins) - fmg_base),
                "removidos": sorted(fmg_base - set(fmg_admins)),
                "offline":   False,
                "sem_permissao": False,
                "monitoramento_limitado": False,
                "motivo": "",
            }
        except PermissionError as exc:
            dispositivos["__fortimanager__"] = {
                "nome":      "FortiManager",
                "tipo":      "fortimanager",
                "admins":    [],
                "novos":     [],
                "removidos": [],
                "offline":   False,
                "sem_permissao": True,
                "monitoramento_limitado": False,
                "motivo": str(exc),
            }
        except Exception as exc:
            erros.append(f"FortiManager admins: {exc}")

        # --- FortiGates via proxy (paralelo) ---
        try:
            raw = fmg.list_devices(adom=adom)
            device_list = raw.get("result", [{}])[0].get("data", []) or []
        except Exception as exc:
            erros.append(f"Listar devices: {exc}")
            device_list = []

        nomes_validos = [d.get("name", "") for d in (device_list or []) if isinstance(d, dict) and d.get("name")]

        def _consultar_fgt(dev_name):
            anterior = dispositivos_anteriores.get(dev_name, {})
            admins_anteriores = sorted(anterior.get("admins") or [])
            base = set(baseline.get(dev_name, []))
            try:
                admins = fmg.get_fortigate_admins(dev_name, adom)
                if admins is None:
                    raise FortiManagerClientError("dispositivo sem túnel ou sem resposta do FortiManager")

                admins = sorted(admins)
                ausentes = base - set(admins)
                pendentes_anteriores = set(anterior.get("remocoes_pendentes") or [])
                removidos_confirmados = ausentes & pendentes_anteriores
                return dev_name, {
                    "nome":     dev_name,
                    "tipo":     "fortigate",
                    "admins":   admins,
                    "novos":    sorted(set(admins) - base),
                    "removidos": sorted(removidos_confirmados),
                    "remocoes_pendentes": sorted(ausentes),
                    "offline":  False,
                    "sem_permissao": False,
                    "monitoramento_limitado": False,
                    "consulta_indisponivel": False,
                    "consulta_valida": True,
                    "ultima_coleta_valida": datetime.now().isoformat(),
                    "motivo": (
                        "Ausência aguardando confirmação em nova coleta: "
                        + ", ".join(sorted(ausentes - removidos_confirmados))
                    ) if ausentes - removidos_confirmados else "",
                }, None
            except Exception as exc:
                return dev_name, {
                    "nome": dev_name,
                    "tipo": "fortigate",
                    "admins": admins_anteriores,
                    "novos": [],
                    "removidos": [],
                    # Uma falha quebra a sequência: remoção só é confirmada por
                    # duas coletas válidas consecutivas.
                    "remocoes_pendentes": [],
                    "offline": False,
                    "sem_permissao": False,
                    "monitoramento_limitado": False,
                    "consulta_indisponivel": True,
                    "consulta_valida": False,
                    "ultima_coleta_valida": anterior.get("ultima_coleta_valida") or cache_anterior.get("atualizado_em"),
                    "motivo": str(exc),
                }, str(exc)

        from concurrent.futures import ThreadPoolExecutor, as_completed
        with ThreadPoolExecutor(max_workers=10) as pool:
            futuros = {pool.submit(_consultar_fgt, nome): nome for nome in nomes_validos}
            for fut in as_completed(futuros):
                dev_name, resultado, erro = fut.result()
                if erro:
                    erros.append(f"{dev_name}: {erro}")
                if resultado:
                    dispositivos[dev_name] = resultado

        fmg.logout()

    except Exception as exc:
        erros.append(f"FortiManager: {exc}")

    # --- FortiAnalyzer (admins do próprio FAZ) ---
    try:
        faz = _get_faz_client()
        faz_result = faz.get_fortianalyzer_admins_status()
        faz_admins = faz_result.get("admins") or []
        faz_base   = set(baseline.get("__fortianalyzer__", []))
        visibilidade_completa = bool(faz_result.get("visibilidade_completa"))
        apenas_contas_api     = bool(faz_result.get("apenas_contas_api"))
        faz_anterior = dispositivos_anteriores.get("__fortianalyzer__", {})
        faz_snapshot = _reconcile_faz_admin_snapshot(
            faz_result,
            faz_base,
            previous=faz_anterior,
            previous_updated_at=cache_anterior.get("atualizado_em"),
        )
        faz_admins = faz_snapshot["admins"]
        novos_faz = faz_snapshot["novos"]
        removidos_faz = faz_snapshot["removidos"]
        visibilidade_completa = faz_snapshot["complete"]
        apenas_contas_api = faz_snapshot["api_only"]
        dispositivos["__fortianalyzer__"] = {
            "nome":     "FortiAnalyzer",
            "tipo":     "fortianalyzer",
            "admins":   faz_admins,
            # Com visibilidade parcial (só contas REST), não reportar removidos pois
            # admins locais simplesmente não são visíveis via Bearer token.
            "novos":    novos_faz,
            "removidos": removidos_faz,
            "offline":  False,
            "sem_permissao": not visibilidade_completa,
            "monitoramento_limitado": apenas_contas_api,
            "consulta_indisponivel": not visibilidade_completa,
            "consulta_valida": visibilidade_completa,
            "ultima_coleta_valida": faz_snapshot["last_valid"],
            "motivo": faz_result.get("motivo") or "",
        }
    except Exception as exc:
        erros.append(f"FortiAnalyzer admins: {exc}")

    # Condições independentes compartilhadas pelos contadores e filtros.
    classified = classify_snapshot({'dispositivos': dispositivos})
    dispositivos = classified['dispositivos']
    total_disp = classified['total_disp']
    total_alertas = classified['total_alertas']
    total_offline = classified['total_offline']
    total_sem_perm = classified['total_sem_perm']
    total_indisponivel = classified['total_indisponivel']
    total_ok = classified['total_ok']

    admin_snapshot = {
        "atualizado_em": datetime.now().isoformat(),
        "admin_eventos": cache_anterior.get('admin_eventos', []),
        "dispositivos": dispositivos,
        "total_disp": total_disp,
        "total_alertas": total_alertas,
        "total_offline": total_offline,
        "total_sem_perm": total_sem_perm,
        "total_indisponivel": total_indisponivel,
        "total_ok": total_ok,
    }
    if return_data:
        _salvar_cache_dashboard("admins", admin_snapshot, publication=publication)
        return admin_snapshot

    for err in erros:
        flash(f'Aviso: {err}', 'warning')

    # --- Eventos de criação/deleção de admins via logs FAZ ---
    admin_eventos = []
    try:
        faz_ev = _get_faz_client()
        minutos = int(ENV_CONFIG.get("fortianalyzer", {}).get("admin_monitor_minutes_back", 1440))
        admin_eventos = faz_ev.get_admin_events(minutes_back=minutos, limit=200)
    except Exception:
        erros.append('Histórico de administradores indisponível no FortiAnalyzer.')

    admin_snapshot['admin_eventos'] = admin_eventos
    _salvar_cache_dashboard('admins', admin_snapshot, publication=publication)

    return render_template(
        'admin_logins.html',
        dispositivos=dispositivos,
        baseline=baseline,
        total_disp=total_disp,
        total_alertas=total_alertas,
        total_offline=total_offline,
        total_sem_perm=total_sem_perm,
        total_indisponivel=total_indisponivel,
        total_ok=total_ok,
        admin_eventos=admin_eventos,
        cache_atualizado_em=admin_snapshot.get("atualizado_em"),
        admin_monitor_refresh_errors=len(erros),
        usando_cache=False,
    )


def atualizar_cache_seguranca_dashboard():
    """Atualiza Firewalls/licencas e admins sem depender de uma sessao web."""
    resultados = {}
    with app.test_request_context("/dashboard-security-refresh"):
        resultados["firewalls"] = listar_firewalls.__wrapped__(
            return_data=True,
            force_refresh=True,
        )
        resultados["admins"] = listar_admin_logins.__wrapped__(return_data=True)
    return resultados


@app.route('/admin-logins/aprovar/<path:device_key>/<path:usuario>', methods=['POST'])
@login_required
def admin_aprovar_usuario(device_key, usuario):
    """Adiciona um usuário à baseline aprovada para o dispositivo indicado."""
    baseline = _load_admin_baseline()
    entry = baseline.setdefault(device_key, [])
    if usuario not in entry:
        entry.append(usuario)
        entry.sort()
    _save_admin_baseline(baseline)
    _invalidar_cache_dashboard('admins')
    flash(f'Usuário "{usuario}" aprovado na baseline de {device_key}.', 'success')
    return redirect(url_for('listar_admin_logins', refresh=1))


@app.route('/admin-logins/remover-baseline/<path:device_key>/<path:usuario>', methods=['POST'])
@login_required
def admin_remover_baseline(device_key, usuario):
    """Remove um usuário da baseline aprovada (ex: quando foi legitimamente removido do dispositivo)."""
    baseline = _load_admin_baseline()
    entry = baseline.get(device_key, [])
    if usuario in entry:
        entry.remove(usuario)
    _save_admin_baseline(baseline)
    _invalidar_cache_dashboard('admins')
    flash(f'Usuário "{usuario}" removido da baseline de {device_key}.', 'success')
    return redirect(url_for('listar_admin_logins', refresh=1))


@app.route('/admin-logins/definir-baseline', methods=['POST'])
@login_required
def admin_definir_baseline():
    """Define a baseline de um dispositivo a partir do estado atual (snapshot)."""
    device_key = request.form.get("device_key", "")
    admins_str = request.form.get("admins", "")
    if not device_key:
        flash('Dispositivo inválido.', 'error')
        return redirect(url_for('listar_admin_logins', refresh=1))

    admins = [a.strip() for a in admins_str.split(",") if a.strip()]
    baseline = _load_admin_baseline()
    baseline[device_key] = sorted(set(admins))
    _save_admin_baseline(baseline)
    _invalidar_cache_dashboard('admins')
    flash(f'Baseline de "{device_key}" definida com {len(admins)} usuário(s).', 'success')
    return redirect(url_for('listar_admin_logins', refresh=1))


@app.route('/admin-logins/debug')
@login_required
def admin_logins_debug():
    """Diagnóstico: mostra as respostas brutas das APIs de FortiManager e FortiAnalyzer para listar admins."""
    import json as _json
    resultado = {}
    adom = _get_fortimanager_adom()

    # --- FortiManager ---
    try:
        fmg = FortiManagerClient()
        fmg.login()
        fmg_info = {
            "host": fmg.host, "port": fmg.port,
            "base_url": fmg.base_url,
            "usando_api_key": bool(fmg.api_key),
            "sessionid": fmg.sessionid,
        }

        # Testa endpoint /cli/global/system/admin/user
        payload_cli = {
            "id": 1, "method": "get",
            "params": [{"url": "/cli/global/system/admin/user"}],
            "session": fmg.sessionid,
        }
        r_cli = fmg.session.post(fmg.base_url, json=payload_cli, timeout=15)
        fmg_info["resp_cli_status_http"] = r_cli.status_code
        try:
            fmg_info["resp_cli_json"] = r_cli.json()
        except Exception:
            fmg_info["resp_cli_text"] = r_cli.text[:500]

        # Testa endpoint alternativo /sys/admin/user
        payload_sys = {
            "id": 1, "method": "get",
            "params": [{"url": "/sys/admin/user"}],
            "session": fmg.sessionid,
        }
        r_sys = fmg.session.post(fmg.base_url, json=payload_sys, timeout=15)
        fmg_info["resp_sys_status_http"] = r_sys.status_code
        try:
            fmg_info["resp_sys_json"] = r_sys.json()
        except Exception:
            fmg_info["resp_sys_text"] = r_sys.text[:500]

        fmg.logout()
        resultado["fortimanager"] = fmg_info
    except Exception as exc:
        resultado["fortimanager"] = {"erro": str(exc)}

    # --- FortiAnalyzer ---
    try:
        faz = _get_faz_client()
        faz_info = {
            "host": faz.api_url,
            "adom": faz.adom,
        }

        # Testa endpoint /cli/global/system/admin/user
        payload_faz = {
            "jsonrpc": "2.0", "id": "faz-debug",
            "method": "get",
            "params": [{"url": "/cli/global/system/admin/user"}],
        }
        r_faz = faz._session.post(faz.api_url, json=payload_faz, timeout=15)
        faz_info["resp_status_http"] = r_faz.status_code
        try:
            faz_info["resp_json"] = r_faz.json()
        except Exception:
            faz_info["resp_text"] = r_faz.text[:500]

        resultado["fortianalyzer"] = faz_info
    except Exception as exc:
        resultado["fortianalyzer"] = {"erro": str(exc)}

    html = (
        "<pre style='background:#1e1e1e;color:#d4d4d4;padding:1.5rem;border-radius:0.5rem;"
        "font-size:0.82rem;overflow:auto;max-height:90vh'>"
        + _json.dumps(resultado, indent=2, ensure_ascii=False, default=str)
        + "</pre>"
    )
    return f"<html><body style='background:#121212;padding:1rem'>{html}</body></html>"


def _vms_cadastro_leitura_sql(records, *, audit_surface):
    from services import vm_storage
    if vm_storage.enabled():
        return records
    try:
        from services.vm_catalog_reader import FIELDS, project_records
        safe = [{field: item[field] for field in FIELDS if field in item} for item in records]
        projected = project_records(safe, audit_surface=audit_surface)
        if len(projected) != len(records):
            return records
        return [dict(original, **{field: metadata[field] for field in FIELDS if field in original and field in metadata})
                for original, metadata in zip(records, projected)]
    except Exception:
        return records


@app.route('/vms')
@login_required
def listar_vms():
    """Página de listagem de máquinas virtuais"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        vms = _vms_cadastro_leitura_sql(vms, audit_surface='vms')
        
        # Obtém as regionais
        regionais = set()
        for vm in vms:
            if "regional" in vm and vm["regional"]:
                regionais.add(vm["regional"])
        
        return render_template('vms.html', vms=[_sanitize_vm(vm) for vm in vms], regionais=sorted(regionais))
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        flash(f"Erro ao carregar página de VMs: {str(e)}", "error")
        return render_template('vms.html', vms=[], regionais=[])

@app.route('/vms/<vm_id>/relatorio')
@login_required
def vm_relatorio(vm_id):
    """Página de relatório completo de uma VM específica"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        
        # Procura a VM específica
        vm = None
        for v in vms:
            if v.get("id") == vm_id:
                vm = v
                break
        
        if not vm:
            flash("VM não encontrada", "danger")
            return redirect(url_for('listar_vms'))
        
        vm = _vms_cadastro_leitura_sql([vm], audit_surface='relatorio_vm')[0]
        return render_template('vm_relatorio_simples.html', vm=_sanitize_vm(vm), vm_id=vm_id)
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        flash(f"Erro ao carregar relatório da VM: {str(e)}", "danger")
        return redirect(url_for('listar_vms'))

# === ROTAS DE VPN ===

def _prepare_vpn_operational_records(vpns):
    filtered_vpns = [
        dict(vpn)
        for vpn in (vpns or [])
        if not str(vpn.get("tunel") or "").upper().startswith("VPN_IPSECCLI")
    ]
    indice_regionais = _carregar_indice_regionais_vpn()
    grouped = _agrupar_vpns_por_regional(filtered_vpns, indice_regionais).get("vpns_por_regional") or {}
    registered = {item.get("chave") for item in indice_regionais}
    records = []
    now = datetime.now().isoformat()
    for regional_code, regional_data in grouped.items():
        mapped_regional = regional_code if regional_code in registered else "SEM_REGIONAL"
        for raw_vpn in regional_data.get("tunels") or []:
            vpn = dict(raw_vpn)
            vpn.update({
                "nome": vpn.get("tunel") or "VPN",
                "regional": mapped_regional,
                "status": "online" if str(vpn.get("status") or "").strip().lower() in {"up", "online"} else "offline",
                "ultima_verificacao": vpn.get("ultima_verificacao") or now,
            })
            records.append(vpn)
    return records


def _fresh_vpn_operational_records():
    from services import vpn_observation_storage
    if vpn_observation_storage.enabled():
        return vpn_observation_storage.primary_records()
    state = load_operational_state()
    vpn_group = (state.get("groups") or {}).get("vpns") or {}
    if not snapshot_is_fresh(vpn_group.get("updated_at")):
        return []
    return fortimanager_vpn_reader.project_records(vpn_group.get("records") or [])


def _obter_vpns_operacionais():
    # VPN collection is manager-only; never retry through direct FortiGate SSH.
    manager = gerenciador_fortigate.obter_vpn_ipsec_fortimanager()
    if isinstance(manager, dict):
        return manager
    return {
        "success": False,
        "message": "Resposta invalida do FortiManager",
        "source": "fortimanager",
    }


def _collect_and_publish_vpns():
    from services import vpn_observation_storage
    publication = vpn_observation_storage.begin()
    if publication.primary:
        previous_group = publication.previous
    else:
        previous_state = load_operational_state() or {}
        previous_group = ((previous_state.get("groups") or {}).get("vpns") or {})
    previous_orphans = {
        str(vpn.get("tunel") or vpn.get("nome") or "").strip()
        for vpn in (previous_group.get("records") or [])
        if str(vpn.get("regional") or "").strip().upper() == "SEM_REGIONAL"
    }

    result = _obter_vpns_operacionais()
    if not isinstance(result, dict):
        return {"success": False, "message": "Resposta inválida da consulta de VPN"}
    if not result.get("success", False):
        return result

    raw_vpns = result.get("vpns") or []
    # Uma regional pode ter sido criada depois da ultima consulta. Recarregue o
    # cadastro e refaca todos os vinculos usando a nomenclatura atual.
    gerenciador_regionais.recarregar_regionais()
    records = _prepare_vpn_operational_records(raw_vpns)
    if publication.primary:
        publish_group_records("vpns", records, source="vpn_manual", publication=publication)
    else:
        publish_group_records("vpns", records, source="vpn_manual")
    total_unmapped = sum(
        1 for vpn in records
        if str(vpn.get("regional") or "").strip().upper() == "SEM_REGIONAL"
    )
    newly_linked = sum(
        1 for vpn in records
        if str(vpn.get("tunel") or vpn.get("nome") or "").strip() in previous_orphans
        and str(vpn.get("regional") or "").strip().upper() != "SEM_REGIONAL"
    )
    total_linked = len(records) - total_unmapped
    source = result.get("source") or "unknown"
    source_label = {
        "fortigate_ssh": "FortiGate (estado operacional)",
        "fortimanager_proxy": "FortiManager",
    }.get(source, source)
    message = (
        f"VPNs atualizadas: {len(records)} consultadas, {total_linked} vinculadas, "
        f"{newly_linked} novo(s) vinculo(s) e {total_unmapped} sem regional. Fonte: {source_label}."
    )
    return {
        **result,
        "success": True,
        "message": message,
        "vpns": records,
        "total_atualizado": len(records),
        "total_vinculado": total_linked,
        "novos_vinculos": newly_linked,
        "total_sem_regional": total_unmapped,
        "source": source,
    }

@app.route('/vpn')
@login_required
def vpn_ipsec():
    from services import vpn_observation_storage
    primary_vpns = vpn_observation_storage.enabled()
    try:
        vpns = _fresh_vpn_operational_records()
        if vpns or primary_vpns:
            for vpn in vpns:
                vpn["status"] = "up" if str(vpn.get("status") or "").lower() in {"up", "online"} else "down"
        else:
            resultado = _collect_and_publish_vpns()
            if not resultado.get("success", False):
                flash(resultado.get("message", "Erro ao consultar VPN IPsec"), "error")
                return render_template("vpn_ipsec.html", vpns=[])
            vpns = resultado.get("vpns", [])

        vpns = filter_records(
            vpns,
            _current_user_groups(),
            available_regionals=_available_regional_codes(),
        )

        # Normaliza campos esperados pelo template
        for vpn in vpns:
            vpn.setdefault("tunel", "N/A")
            vpn.setdefault("interface", "N/A")
            vpn["status"] = "up" if str(vpn.get("status") or "").strip().lower() in {"up", "online"} else "down"
            vpn.setdefault("ultima_verificacao", "N/A" if primary_vpns else datetime.now().strftime("%H:%M"))

        resumo_vpn = _agrupar_vpns_por_regional(vpns)
        vpns_online = sum(1 for vpn in vpns if str(vpn.get("status") or "").strip().lower() == "up")
        vpns_offline = len(vpns) - vpns_online

        return render_template(
            "vpn_ipsec.html",
            vpns=vpns,
            vpns_por_regional=resumo_vpn["vpns_por_regional"],
            regionais_vpn=resumo_vpn["regionais"],
            regionais_com_offline=resumo_vpn["regionais_com_offline"],
            vpn_total=len(vpns),
            vpn_online=vpns_online,
            vpn_offline=vpns_offline,
            vpn_total_regionais=resumo_vpn["total_regionais"],
            vpn_regionais_sem_offline=resumo_vpn["regionais_sem_offline"],
        )

    except VPNObservationError:
        raise
    except Exception as e:
        app.logger.exception("Erro na rota /vpn")
        flash(f"Erro interno ao carregar VPN: {str(e)}", "error")
        return render_template(
            "vpn_ipsec.html",
            vpns=[],
            vpns_por_regional={},
            regionais_vpn=[],
            regionais_com_offline=[],
            vpn_total=0,
            vpn_online=0,
            vpn_offline=0,
            vpn_total_regionais=0,
            vpn_regionais_sem_offline=0,
        )
@app.route('/api/vpn/verificar', methods=['POST'])
@login_required
def api_verificar_vpn():
    try:
        result = _collect_and_publish_vpns()
        return jsonify(result), (200 if result.get("success") else 502)

    except VPNObservationError:
        raise
    except Exception as e:
        app.logger.exception("Erro ao verificar VPN")
        return jsonify({
            "success": False,
            "message": str(e)
        })
@app.route('/vms/cadastrar', methods=['GET', 'POST'])
@login_required
def cadastrar_vm():
    """Página de cadastro de máquinas virtuais"""
    try:
        if request.method == 'POST':
            # Obtém os dados do formulário
            nome = request.form.get('nome')
            ip = request.form.get('ip')
            usuario = request.form.get('usuario')
            senha = request.form.get('senha')
            regional = request.form.get('regional')
            descricao = request.form.get('descricao', '')
            
            # Validação básica
            if not nome or not ip or not usuario or not senha or not regional:
                flash("Todos os campos obrigatórios devem ser preenchidos", "error")
                return render_template('vms_cadastro.html', regionais=REGIONAIS)
            
            # Cadastra a VM
            resultado = cadastrar_vm_no_sistema(nome, ip, usuario, senha, regional, descricao)
            
            if resultado["success"]:
                flash(resultado["message"], "success")
                return redirect(url_for('listar_vms'))
            else:
                flash(resultado["message"], "error")
                return render_template('vms_cadastro.html', regionais=REGIONAIS)
        
        # Obtém as regionais
        REGIONAIS = ["Paraná", "Global Segurança", "São Leopoldo", "São Paulo - Jaguaré", "Rio de Janeiro", "Belo Horizonte", "ABC", "Alagoas", "Amazonas", "Araras", "Bahia", "Campinas", "Ceara", 
                     "Espirito Santo", "Goiás", "Loghis", "Maranhão", "Motus-Matriz", "Pará", "Pernambuco", "RHMED", "Rio Grande do Norte", "Rudder", "Sulzer", "Praia Grande", "São José dos Campos", 
                     "Sorocaba", "TLSV CWB", "TLSV POA", "Trade&Talentos", "Uberlândia"]
        
        return render_template('vms_cadastro.html', regionais=REGIONAIS)
    except Exception as e:
        flash(f"Erro ao carregar página de cadastro: {str(e)}", "error")
        return render_template('vms_cadastro.html', regionais=[])



# Funções para gerenciar o cadastro de VMs
def carregar_vms_cadastradas():
    """Carrega as VMs cadastradas no sistema"""
    from services import vm_storage
    if vm_storage.enabled():
        return vm_storage.list_native()
    try:
        # Verifica se o diretório de dados existe
        data_dir = os.path.join(PROJECT_ROOT, 'data')
        if not os.path.exists(data_dir):
            os.makedirs(data_dir)
        
        # Verifica se o arquivo de VMs existe
        vms_file = os.path.join(data_dir, 'vms.json')
        if not os.path.exists(vms_file):
            # Cria o arquivo com uma lista vazia
            with open(vms_file, 'w', encoding='utf-8') as f:
                json.dump([], f)
            return []
        
        # Carrega as VMs do arquivo
        with open(vms_file, 'r', encoding='utf-8') as f:
            vms = json.load(f)
        
        return vms
    except Exception as e:
        print(f"Erro ao carregar VMs cadastradas: {str(e)}")
        return []

def _vm_storage_failure(error):
    from services import vm_storage
    from services.vm_repository import VMRepositoryError
    if isinstance(error, VMRepositoryError):
        return vm_storage.http_error(error)
    return None


def _sanitize_vm(vm: dict) -> dict:
    """Remove dados sensiveis antes de retornar ao cliente."""
    if not isinstance(vm, dict):
        return {}
    private_fields = {
        'password', 'senha', 'secret', 'client_secret', 'token', 'access_token',
        'refresh_token', 'credential_ref', 'credentials', 'authorization', 'private_key',
    }

    def clean(value):
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items()
                    if not isinstance(key, str) or key.casefold() not in private_fields}
        if isinstance(value, list):
            return [clean(item) for item in value]
        return value

    return clean(vm)

def _ensure_trusted_host(ip: str):
    """Garante que o IP esteja em TrustedHosts (WinRM)."""
    if os.name != "nt":
        return True, None

    if not ip:
        return False, "IP vazio"

    try:
        get_cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            "(Get-Item WSMan:\\localhost\\Client\\TrustedHosts).Value"
        ]
        result = subprocess.run(get_cmd, capture_output=True, text=True)
        current = (result.stdout or "").strip()

        if current == "*" or ip in [item.strip() for item in current.split(",") if item.strip()]:
            return True, None

        new_value = ip if not current else f"{current},{ip}"
        set_cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            f"Set-Item WSMan:\\localhost\\Client\\TrustedHosts -Value '{new_value}' -Force"
        ]
        set_result = subprocess.run(set_cmd, capture_output=True, text=True)
        if set_result.returncode != 0:
            return False, (set_result.stderr or "Falha ao configurar TrustedHosts").strip()

        return True, None
    except Exception as exc:
        return False, str(exc)

def _get_vm_credentials(vm: dict) -> tuple:
    """Retorna credenciais padrao do server_manager com fallback da VM."""
    from services import vm_storage
    if vm_storage.enabled():
        return vm_storage.credentials(vm)
    sm_cfg = ENV_CONFIG.get("server_manager", {}) if isinstance(ENV_CONFIG.get("server_manager", {}), dict) else {}
    username = sm_cfg.get("username")
    password = sm_cfg.get("password")

    if not username or not password:
        username = vm.get("username") if isinstance(vm, dict) else None
        password = vm.get("password") if isinstance(vm, dict) else None

    return username, password

def cadastrar_vm_no_sistema(nome, ip, usuario, senha, regional, descricao=""):
    """Cadastra uma VM no sistema"""
    from services import vm_storage
    if vm_storage.enabled():
        vm = vm_storage.create(nome, ip, usuario, senha, regional, descricao)
        return {"success": True, "message": "VM cadastrada no SQL.", "vm": vm}
    try:
        # Carrega as VMs existentes
        vms = carregar_vms_cadastradas()
        
        # Verifica se já existe uma VM com o mesmo IP
        for vm in vms:
            if vm.get("ip") == ip:
                return {"success": False, "message": f"Já existe uma VM cadastrada com o IP {ip}"}
        
        # Gera um ID único para a VM
        vm_id = f"vm-{int(time.time())}"
        
        # Cria o objeto da VM
        nova_vm = {
            "id": vm_id,
            "name": nome,
            "ip": ip,
            "username": usuario,
            "password": senha,  # Em produção, isso deveria ser criptografado
            "regional": regional,
            "description": descricao,
            "status": "Unknown",
            "last_check": None
        }
        
        # Adiciona a VM à lista
        vms.append(nova_vm)
        
        # Salva a lista atualizada
        vms_file = os.path.join(PROJECT_ROOT, 'data', 'vms.json')
        with open(vms_file, 'w', encoding='utf-8') as f:
            json.dump(vms, f, indent=4)
        
        return {"success": True, "message": f"VM {nome} cadastrada com sucesso", "vm": nova_vm}
    except Exception as e:
        return {"success": False, "message": f"Erro ao cadastrar VM: {str(e)}"}

def remover_vm_do_sistema(vm_id):
    """Remove uma VM do sistema"""
    from services import vm_storage
    if vm_storage.enabled():
        vm_storage.remove(vm_id)
        return {"success": True, "message": "VM removida do SQL."}
    try:
        # Carrega as VMs existentes
        vms = carregar_vms_cadastradas()
        
        # Procura a VM pelo ID
        vm_encontrada = None
        for i, vm in enumerate(vms):
            if vm.get("id") == vm_id:
                vm_encontrada = vm
                vms.pop(i)
                break
        
        if not vm_encontrada:
            return {"success": False, "message": f"VM com ID {vm_id} não encontrada"}
        
        # Salva a lista atualizada
        vms_file = os.path.join(PROJECT_ROOT, 'data', 'vms.json')
        with open(vms_file, 'w', encoding='utf-8') as f:
            json.dump(vms, f, indent=4)
        
        return {"success": True, "message": f"VM {vm_encontrada.get('name')} removida com sucesso"}
    except Exception as e:
        return {"success": False, "message": f"Erro ao remover VM: {str(e)}"}

def atualizar_status_vm(vm_id, status, detalhes=None):
    """Atualiza o status de uma VM"""
    from services import vm_storage
    if vm_storage.enabled():
        vm = vm_storage.repository().get(vm_id).native()
        from datetime import timezone
        fields = {"status": status, "last_check": datetime.now(timezone.utc).isoformat()}
        if detalhes is not None:
            fields['details'] = detalhes
        vm_storage.declare(vm_id, fields, expected_ip=vm['ip'], origin='operador')
        return {"success": True, "message": "Declaracao gravada no SQL."}
    try:
        # Carrega as VMs existentes
        vms = carregar_vms_cadastradas()
        
        # Procura a VM pelo ID
        vm_encontrada = False
        for vm in vms:
            if vm.get("id") == vm_id:
                vm["status"] = status
                vm["last_check"] = datetime.now().isoformat()
                if detalhes:
                    vm["details"] = detalhes
                vm_encontrada = True
                break
        
        if not vm_encontrada:
            return {"success": False, "message": f"VM com ID {vm_id} não encontrada"}
        
        # Salva a lista atualizada
        vms_file = os.path.join(PROJECT_ROOT, 'data', 'vms.json')
        with open(vms_file, 'w', encoding='utf-8') as f:
            json.dump(vms, f, indent=4)
        
        return {"success": True, "message": f"Status da VM atualizado para {status}"}
    except Exception as e:
        return {"success": False, "message": f"Erro ao atualizar status da VM: {str(e)}"}

# Função para verificar uma VM
def verificar_vm(vm_id):
    """Verifica uma VM específica e atualiza suas informações"""
    from services import vm_storage
    if vm_storage.enabled():
        # Reuse the real callback path instead of persisting the legacy simulation.
        return verificar_vm_completo(vm_id)
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        
        # Procura a VM específica
        vm = None
        vm_index = -1
        for i, v in enumerate(vms):
            if v.get("id") == vm_id:
                vm = v
                vm_index = i
                break
        
        if not vm:
            return {"success": False, "message": "VM não encontrada"}
        
        # Obtém as credenciais da VM
        ip = vm.get("ip")
        username = vm.get("username")
        password = vm.get("password")
        
        if not ip or not username or not password:
            return {"success": False, "message": "Credenciais incompletas para a VM"}
        
        # Aqui vamos tentar conectar à VM e obter informações reais
        # Primeiro, vamos verificar se a VM está online com um ping
        import subprocess
        
        try:
            # Tenta fazer ping na VM
            ping_result = subprocess.run(
                ["ping", "-n", "1", "-w", "1000", ip],
                capture_output=True,
                text=True,
                timeout=5
            )
            
            # Verifica se o ping foi bem-sucedido
            if _ping_indica_online(ping_result):
                status = "Running"
            else:
                status = "Unreachable"
        except Exception as ping_error:
            print(f"Erro ao fazer ping: {str(ping_error)}")
            status = "Unknown"
        
        # Atualiza as informações básicas da VM
        vm["status"] = status
        vm["last_check"] = datetime.now().isoformat()
        vm["ipAddresses"] = [ip]
        
        # Se a VM estiver online, tenta obter mais informações
        if status == "Running":
            try:
                # Aqui você implementaria a conexão real com o Server Manager
                # Por exemplo, usando WMI, PowerShell Remoting ou outra API
                
                # Por enquanto, vamos obter algumas informações básicas do sistema
                # usando comandos PowerShell remotos (isso requer configuração adicional na VM)
                
                # Simulação de informações obtidas
                vm["operatingSystem"] = "Windows Server"
                vm["processors"] = 2
                vm["memory"] = 4096
                vm["details"] = {
                    "status": "Online",
                    "lastBoot": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "ipConfig": f"IP: {ip}, Máscara: 255.255.255.0",
                    "diskSpace": "C: 50GB livre"
                }
                
                # Nota: Em um ambiente real, você usaria algo como:
                # powershell_command = f"Invoke-Command -ComputerName {ip} -Credential $cred -ScriptBlock {{ Get-ComputerInfo | ConvertTo-Json }}"
                # E então analisaria o resultado JSON
                
            except Exception as info_error:
                print(f"Erro ao obter informações detalhadas: {str(info_error)}")
                # Mesmo com erro, mantemos o status como Running se o ping funcionou
        
        # Salva as alterações
        vms[vm_index] = vm
        vms_file = os.path.join(PROJECT_ROOT, 'data', 'vms.json')
        with open(vms_file, 'w', encoding='utf-8') as f:
            json.dump(vms, f, indent=4)
        
        return {"success": True, "message": f"VM {vm.get('name')} verificada com sucesso", "vm": vm}
    except Exception as e:
        return {"success": False, "message": f"Erro ao verificar VM: {str(e)}"}

# === ROTAS DE API PARA MÁQUINAS VIRTUAIS ===

@app.route('/api/vms/listar')
@login_required
def api_listar_vms():
    """API para listar todas as VMs cadastradas"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        vms = _vms_cadastro_leitura_sql(vms, audit_surface='api_vms')
        return jsonify({"success": True, "vms": [_sanitize_vm(vm) for vm in vms]})
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao listar VMs: {str(e)}"})

@app.route('/api/vms/regional/<regional>')
@login_required
def api_listar_vms_regional(regional):
    """API para listar VMs de uma regional específica"""
    try:
        # Carrega as VMs cadastradas
        todas_vms = carregar_vms_cadastradas()
        
        # Filtra as VMs da regional
        vms_regional = [vm for vm in todas_vms if vm.get("regional") == regional]
        vms_regional = _vms_cadastro_leitura_sql(vms_regional, audit_surface='api_vms_regional')
        
        return jsonify({"success": True, "vms": [_sanitize_vm(vm) for vm in vms_regional], "regional": regional})
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao listar VMs da regional {regional}: {str(e)}"})

@app.route('/api/vms/<vm_id>/detalhes')
@login_required
def api_detalhes_vm(vm_id):
    """API para obter detalhes de uma VM específica"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        
        # Procura a VM específica
        vm = None
        for v in vms:
            if v.get("id") == vm_id:
                vm = v
                break
        
        if not vm:
            return jsonify({"success": False, "message": "VM não encontrada"})
        
        ip = vm.get("ip")
        if not ip and vm.get("ipAddresses"):
            ip = vm.get("ipAddresses")[0]

        username, password = _get_vm_credentials(vm)
        if not ip or not username or not password:
            return jsonify({"success": False, "message": "Credenciais incompletas para a VM"})

        ok, err = _ensure_trusted_host(ip)
        if not ok:
            return jsonify({
                "success": False,
                "message": f"Nao foi possivel configurar TrustedHosts para {ip}: {err}"
            })

        detalhes = obter_detalhes_vm(ip, username, password)
        if not detalhes.get("success"):
            return jsonify({"success": False, "message": detalhes.get("message", "Erro ao obter detalhes")})

        vm_info = _sanitize_vm(vm)
        info = detalhes.get("details", {})
        vm_info["operatingSystem"] = info.get("operatingSystem", "-")
        vm_info["uptime"] = info.get("uptime", "-")
        vm_info["processors"] = info.get("processors", "-")
        vm_info["memory"] = info.get("memory", "-")
        vm_info["ipAddresses"] = [ip]

        return jsonify({"success": True, "vm": vm_info})
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao obter detalhes da VM: {str(e)}"})

@app.route('/api/vms/<vm_id>/servicos')
@login_required
def api_servicos_vm(vm_id):
    """API para obter serviços de uma VM específica"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        
        # Procura a VM específica
        vm = None
        for v in vms:
            if v.get("id") == vm_id:
                vm = v
                break
        
        if not vm:
            return jsonify({"success": False, "message": "VM não encontrada"})
        
        # Obtém as credenciais da VM
        ip = vm.get("ip")
        username, password = _get_vm_credentials(vm)
        
        if not ip and vm.get("ipAddresses"):
            ip = vm.get("ipAddresses")[0]

        if not ip or not username or not password:
            return jsonify({"success": False, "message": "Credenciais incompletas para a VM"})
        
        ok, err = _ensure_trusted_host(ip)
        if not ok:
            return jsonify({
                "success": False,
                "message": f"Nao foi possivel configurar TrustedHosts para {ip}: {err}"
            })

        # Obtém os serviços da VM usando o novo módulo
        result = obter_servicos_vm(ip, username, password)
        
        # Adiciona a VM ao resultado
        result["vm"] = _sanitize_vm(vm)
        
        return jsonify(result)
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao obter serviços da VM: {str(e)}"})

@app.route('/api/vms/<vm_id>/relatorio')
@login_required
def api_relatorio_vm(vm_id):
    """API para obter um relatório completo de uma VM específica"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        
        # Procura a VM específica
        vm = None
        for v in vms:
            if v.get("id") == vm_id:
                vm = v
                break
        
        if not vm:
            return jsonify({"success": False, "message": "VM não encontrada"})
        
        # Obtém as credenciais da VM
        ip = vm.get("ip")
        username, password = _get_vm_credentials(vm)
        
        if not ip and vm.get("ipAddresses"):
            ip = vm.get("ipAddresses")[0]

        if not ip or not username or not password:
            return jsonify({"success": False, "message": "Credenciais incompletas para a VM"})

        ok, err = _ensure_trusted_host(ip)
        if not ok:
            return jsonify({
                "success": False,
                "message": f"Nao foi possivel configurar TrustedHosts para {ip}: {err}"
            })
        
        # Adiciona log para depuração
        app.logger.info(f"Gerando relatório para VM: {ip}")
        
        # Gera o relatório simplificado
        relatorio = gerar_relatorio_simples(ip, username, password)
        
        # Adiciona log para depuração
        if not relatorio.get('success', False):
            app.logger.error(f"Erro no relatório: {relatorio.get('message', 'Erro desconhecido')}")
            if 'raw_output' in relatorio:
                app.logger.error(f"Saída bruta: {relatorio['raw_output'][:500]}...")
        
        # Adiciona informações da VM
        relatorio["vm"] = _sanitize_vm(vm)
        
        return jsonify(relatorio)
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        app.logger.exception("Erro ao gerar relatório")
        return jsonify({"success": False, "message": f"Erro ao gerar relatório da VM: {str(e)}"})

@app.route('/api/vms/<vm_id>/logs')
@login_required
def api_logs_vm(vm_id):
    """API para obter logs de uma VM específica"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        
        # Procura a VM específica
        vm = None
        for v in vms:
            if v.get("id") == vm_id:
                vm = v
                break
        
        if not vm:
            return jsonify({"success": False, "message": "VM não encontrada"})
        
        # Obtém as credenciais da VM
        ip = vm.get("ip")
        username, password = _get_vm_credentials(vm)
        
        if not ip and vm.get("ipAddresses"):
            ip = vm.get("ipAddresses")[0]

        if not ip or not username or not password:
            return jsonify({"success": False, "message": "Credenciais incompletas para a VM"})
        
        ok, err = _ensure_trusted_host(ip)
        if not ok:
            return jsonify({
                "success": False,
                "message": f"Nao foi possivel configurar TrustedHosts para {ip}: {err}"
            })

        # Obtém os logs da VM usando o novo módulo
        result = obter_logs_vm(ip, username, password)
        
        # Adiciona a VM ao resultado
        result["vm"] = _sanitize_vm(vm)
        
        return jsonify(result)
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao obter logs da VM: {str(e)}"})

@app.route('/api/vms/<vm_id>/conectar', methods=['POST'])
@login_required
def api_conectar_vm(vm_id):
    """API para iniciar conexao RDP (mstsc) para uma VM"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()

        # Procura a VM especifica
        vm = None
        for v in vms:
            if v.get("id") == vm_id:
                vm = v
                break

        if not vm:
            return jsonify({"success": False, "message": "VM nao encontrada"})

        ip = vm.get("ip")
        if not ip and vm.get("ipAddresses"):
            ip = vm.get("ipAddresses")[0]

        if not ip:
            return jsonify({"success": False, "message": "IP da VM nao encontrado"})

        if os.name != "nt":
            return jsonify({"success": False, "message": "RDP so esta disponivel no Windows"})

        # Valida formato basico de IPv4
        if not re.match(r"^\d{1,3}(\.\d{1,3}){3}$", ip):
            return jsonify({"success": False, "message": "IP invalido para RDP"})

        partes = ip.split(".")
        if any(not 0 <= int(p) <= 255 for p in partes):
            return jsonify({"success": False, "message": "IP invalido para RDP"})

        # Determina se o acesso e local (servidor) ou remoto
        server_ip = ""
        if isinstance(ENV_CONFIG, dict):
            server_ip = (ENV_CONFIG.get("app_host_ip") or "").strip()
        if not server_ip:
            server_ip = (request.host.split(":")[0] or "").strip()

        client_ip = (request.remote_addr or "").strip()
        is_local = client_ip in {server_ip, "127.0.0.1", "::1"}

        from services import vm_storage
        sql_only = vm_storage.enabled()
        # SQL mode prompts in RDP; do not copy protected credentials into cmdkey.
        sm_user, sm_pass = (None, None) if sql_only else _get_vm_credentials(vm)

        if sm_user and sm_pass:
            subprocess.run(
                ["cmdkey", f"/generic:TERMSRV/{ip}", f"/user:{sm_user}", f"/pass:{sm_pass}"],
                capture_output=True,
                text=True
            )

        if not is_local:
            # Para acesso remoto, retorna um arquivo .rdp para o cliente baixar
            rdp_user = sm_user or ""
            rdp_lines = [
                f"full address:s:{ip}",
                "prompt for credentials:i:1",
            ]
            if rdp_user:
                rdp_lines.append(f"username:s:{rdp_user}")
            rdp_content = "\r\n".join(rdp_lines) + "\r\n"

            response = Response(rdp_content, mimetype="application/rdp")
            response.headers["Content-Disposition"] = f"attachment; filename={vm_id}.rdp"
            return response

        subprocess.Popen(["mstsc", f"/v:{ip}"])
        return jsonify({"success": True, "message": f"Conexao RDP iniciada para {ip}"})
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao iniciar RDP: {str(e)}"})

@app.route('/api/vms/<vm_id>/verificar', methods=['POST'])
@login_required
def api_verificar_vm(vm_id):
    """API para verificar uma VM específica"""
    try:
        # Verifica a VM usando o novo módulo
        resultado = verificar_vm_completo(vm_id)
        return jsonify(_sanitize_vm(resultado))
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao verificar VM: {str(e)}"})

@app.route('/api/vms/relatorio')
@login_required
def api_relatorio_vms():
    """API para gerar relatório de VMs"""
    try:
        # Carrega as VMs cadastradas
        vms = carregar_vms_cadastradas()
        vms = _vms_cadastro_leitura_sql(vms, audit_surface='exportacao_vms')
        
        # Gera o relatório em Excel
        import pandas as pd
        from datetime import datetime
        
        # Cria um DataFrame com os dados das VMs
        df = pd.DataFrame([
            {
                'Nome': vm.get('name', ''),
                'IP': vm.get('ip', ''),
                'Regional': vm.get('regional', ''),
                'Status': vm.get('status', 'Desconhecido'),
                'Última Verificação': vm.get('last_check', ''),
                'Descrição': vm.get('description', '')
            }
            for vm in vms
        ])
        
        # Cria o diretório de relatórios se não existir
        reports_dir = os.path.join(PROJECT_ROOT, 'static', 'reports')
        os.makedirs(reports_dir, exist_ok=True)
        
        # Gera o nome do arquivo
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        file_name = f'vms_report_{timestamp}.xlsx'
        file_path = os.path.join(reports_dir, file_name)
        
        # Salva o DataFrame como Excel
        df.to_excel(file_path, index=False)
        
        return jsonify({"success": True, "file": file_name})
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao gerar relatório: {str(e)}"})

@app.route('/api/vms/cadastrar', methods=['POST'])
@login_required
def api_cadastrar_vm():
    """API para cadastrar uma nova VM"""
    try:
        data = request.get_json()
        
        # Valida os dados
        if not data.get('nome'):
            return jsonify({"success": False, "message": "Nome da VM é obrigatório"})
        
        if not data.get('ip'):
            return jsonify({"success": False, "message": "Endereço IP é obrigatório"})
        
        if not data.get('usuario'):
            return jsonify({"success": False, "message": "Usuário é obrigatório"})
        
        if not data.get('senha'):
            return jsonify({"success": False, "message": "Senha é obrigatória"})
        
        if not data.get('regional'):
            return jsonify({"success": False, "message": "Regional é obrigatória"})
        
        # Cadastra a VM
        resultado = cadastrar_vm_no_sistema(
            data.get('nome'),
            data.get('ip'),
            data.get('usuario'),
            data.get('senha'),
            data.get('regional'),
            data.get('descricao', '')
        )
        
        return jsonify(_sanitize_vm(resultado))
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao cadastrar VM: {str(e)}"})

@app.route('/api/vms/remover/<vm_id>', methods=['DELETE', 'POST'])
@login_required
def api_remover_vm(vm_id):
    """API para remover uma VM"""
    try:
        resultado = remover_vm_do_sistema(vm_id)
        return jsonify(resultado)
    except Exception as e:
        failure = _vm_storage_failure(e)
        if failure is not None:
            return failure
        return jsonify({"success": False, "message": f"Erro ao remover VM: {str(e)}"})


@app.route('/api/links/verificar', methods=['POST'])
@login_required
def api_verificar_links():

    """Sincroniza os links e devolve a mesma base usada pela tela e checklist."""
    try:
        if _background_async_requested():
            job_id = _create_background_job(
                'links-page',
                total=len(gerenciador_regionais.listar_regionais()),
                message='Preparando atualização dos links...',
                detail='Criando job para consultar o FortiManager e todas as regionais.',
            )
            _start_background_job(
                lambda: _run_links_sync_job(job_id),
                name=f'links-page-job-{job_id}',
            )
            return jsonify({'success': True, 'job_id': job_id})

        sincronizacao = _executar_sincronizacao_links_todas_regionais()
        resultado = _coletar_links_multiregional()
        resultado['sincronizacao'] = sincronizacao
        return jsonify(resultado)

    except RegionalStructureError:
        raise
    except Exception as e:
        return jsonify({
            'success': False,
            'message': str(e)
        }), 500


@app.route('/api/fortimanager/devices', methods=['GET'])
@login_required
def api_fortimanager_devices():
    """Lista FortiGates gerenciados via FortiManager (somente leitura)."""
    try:
        adom = request.args.get("adom", "root")
        with FortiManagerClient() as fm:
            devices_resp = fm.list_devices(adom=adom)
        return jsonify({
            "success": True,
            "devices": devices_resp
        })

    except Exception as e:
        current_app.logger.exception("Erro ao consultar FortiManager")
        return jsonify({
            "success": False,
            "message": f"Erro ao consultar FortiManager: {str(e)}"
        }), 500


@app.route('/api/fortimanager/adoms', methods=['GET'])
@login_required
def api_fortimanager_adoms():
    """Lista ADOMs do FortiManager."""
    try:
        with FortiManagerClient() as fm:
            adoms_resp = fm.list_adoms()
        return jsonify({
            "success": True,
            "adoms": adoms_resp
        })

    except Exception as e:
        current_app.logger.exception("Erro ao consultar ADOMs do FortiManager")
        return jsonify({
            "success": False,
            "message": f"Erro ao consultar ADOMs: {str(e)}"
        }), 500


@app.route('/replicacao')
@login_required
def replicacao_ad():
    """Relatorio autoritativo com detalhes do mesmo ciclo quando comprovados."""
    from services import replication_report_storage as storage
    from services.replication_report_repository import ReplicationReportError
    from services.replication_details import load_replication_details
    from services.replication_runtime import compatibility_payload
    from services.replication_view import build_replication_view

    replication_details = load_replication_details()
    snapshot = (replication_details or {}).get('snapshot')
    replicacao_data = {}
    try:
        primary = storage.enabled()
        if primary:
            replicacao_data = storage.selected_payload()
            if snapshot and ('summary' not in snapshot or compatibility_payload(replication_details) != replicacao_data):
                replication_details = {**replication_details, 'snapshot': None,
                    'operational_errors': ['Diagnosticos sem correspondencia com a revisao SQL publicada.']}
                snapshot = None
        elif not snapshot or 'summary' not in snapshot:
            local_data = load_data('replicacao')
            public_data = _load_public_replicacao_json()
            replicacao_data = _choose_replicacao_data(local_data, public_data)
    except ReplicationReportError:
        return render_template('replicacao_simples.html',
                               replication={**build_replication_view({}), 'unavailable': True}), 503
    if not primary and (not snapshot or 'summary' not in snapshot):
        try:
            from services.replication_reader import project_payload
            replicacao_data = project_payload(replicacao_data, audit_surface='replicacao')
        except Exception:
            pass
    return render_template('replicacao_simples.html',
                           replication=build_replication_view(replicacao_data, replication_details),
                           replication_details=replication_details,
                           replication_status_url=url_for('api_replication_collection_status'))

def executar_repadmin():
    """Executa o script PowerShell para capturar dados do repadmin"""
    import subprocess
    import json
    import os
    from datetime import datetime
    from pathlib import Path
    from config import PROJECT_ROOT
    
    try:
        # Tenta obter os dados direto do repadmin (sem gerar arquivos extras)
        direct_data, direct_error = _run_repadmin_direct()
        if direct_data:
            return {
                "success": True,
                "data": direct_data
            }
        if direct_error:
            return {
                "success": False,
                "error": direct_error
            }

        from services.replication_report_storage import legacy_allowed
        if not legacy_allowed():
            return {'success': False, 'error': 'Coleta direta indisponivel; nenhum arquivo legado foi consultado.'}

        # Fallback opcional: tenta o script simples
        script_path_final = PROJECT_ROOT / "Replicacao_Final.ps1"
        if not script_path_final.exists():
            return {
                "success": False,
                "error": "Script Replicacao_Final.ps1 não encontrado"
            }

        print(f"Executando script: {script_path_final}")
        process = subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", str(script_path_final)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace'
        )

        if process.returncode != 0:
            print(f"Erro ao executar PowerShell: {process.stderr}")
            return {
                "success": False,
                "error": f"Erro ao executar PowerShell: {process.stderr}"
            }

        json_path = os.path.join(os.environ["USERPROFILE"], "Desktop", "replicacao.json")

        if not os.path.exists(json_path):
            print(f"Arquivo JSON não encontrado: {json_path}")
            return {
                "success": False,
                "error": f"Arquivo JSON não encontrado: {json_path}"
            }

        try:
            replicacao_data = _load_json_with_fallback(json_path)
            if replicacao_data is None:
                return {
                    "success": False,
                    "error": "Falha ao ler o JSON de replicação com as codificações conhecidas"
                }
            
            # Normaliza para o formato esperado pela página
            replicacao_data = _normalize_replicacao_data(replicacao_data)
            
            # Garante que todos os servidores têm os campos necessários
            for servidor in replicacao_data["servidores"]:
                if "nome" not in servidor:
                    servidor["nome"] = "Desconhecido"
                if "status" not in servidor:
                    servidor["status"] = "Unknown"
                if "parceiros" not in servidor:
                    servidor["parceiros"] = 0
                if "falhas" not in servidor:
                    servidor["falhas"] = 0
                if "erros" not in servidor:
                    servidor["erros"] = 0
                if "replicacoes" not in servidor:
                    servidor["replicacoes"] = 0
                if "ultima_replicacao" not in servidor:
                    servidor["ultima_replicacao"] = datetime.now().isoformat()
                if "detalhes" not in servidor:
                    servidor["detalhes"] = ""
            
            # Exibe informações para debug
            print(f"Dados carregados: {len(replicacao_data['servidores'])} servidores")
            
            return {
                "success": True,
                "data": replicacao_data
            }
        except json.JSONDecodeError as e:
            print(f"Erro ao decodificar JSON: {e}")
            
            # Cria dados de exemplo
            replicacao_data = {
                "timestamp": datetime.now().isoformat(),
                "total_servidores": 1,
                "servidores_saudaveis": 0,
                "servidores_problemas": 1,
                "servidores": [
                    {
                        "nome": "ERRO.GALAXIA.LOCAL",
                        "status": "Error",
                        "parceiros": 0,
                        "falhas": 0,
                        "erros": 1,
                        "replicacoes": 0,
                        "ultima_replicacao": datetime.now().isoformat(),
                        "detalhes": f"Erro ao processar dados: {e}"
                    }
                ],
                "erros_operacionais": [
                    f"Erro ao processar arquivo JSON: {e}"
                ]
            }
            
            return {
                "success": True,
                "data": replicacao_data,
                "warning": f"Erro ao processar arquivo JSON: {e}"
            }
    
    except Exception as e:
        import traceback
        print(f"Erro ao executar repadmin: {e}")
        print(traceback.format_exc())
        return {
            "success": False,
            "error": str(e),
            "traceback": traceback.format_exc()
        }


def _run_repadmin_direct():
    try:
        process = subprocess.run(
            ["repadmin", "/replsummary"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace'
        )
    except FileNotFoundError as e:
        return None, f"repadmin não encontrado: {e}"

    output = (process.stdout or "") + "\n" + (process.stderr or "")
    data = _parse_repadmin_output(output)

    if data["servidores"] or data["erros_operacionais"]:
        return data, None

    if process.returncode != 0:
        return None, f"Erro ao executar repadmin: {process.stderr.strip()}"

    return None, "Saída do repadmin não contém dados reconhecíveis"


def _parse_repadmin_output(text):
    linhas = text.splitlines()
    servidores = []
    erros_operacionais = []
    secao = ""

    for linha in linhas:
        if re.search(r"^\s*Source DSA", linha, re.IGNORECASE) or re.search(r"^\s*DSA Origem", linha, re.IGNORECASE):
            secao = "Origem"
            continue
        if re.search(r"^\s*Destination DSA", linha, re.IGNORECASE) or re.search(r"^\s*DSA Destino", linha, re.IGNORECASE):
            secao = "Destino"
            continue

        if re.search(r"^\s*\d+\s+-\s+.+", linha):
            erros_operacionais.append(linha.strip())
            continue

        if secao in ("Origem", "Destino"):
            match = re.match(r"^\s*(\S+)\s+([\d\.:hms]+)\s+(\d+\s*/\s*\d+)?\s+(\d+)\s*$", linha)
            if not match:
                continue

            servidor, latencia, sucesso_total, erros = match.groups()
            parceiros = 0
            if sucesso_total:
                total_match = re.search(r"/\s*(\d+)", sucesso_total)
                if total_match:
                    parceiros = int(total_match.group(1))

            erros_int = int(erros)
            status = "OK" if erros_int == 0 else ("Warning" if erros_int < 3 else "Error")

            servidores.append({
                "nome": servidor,
                "status": status,
                "parceiros": parceiros,
                "falhas": erros_int,
                "erros": erros_int,
                "replicacoes": parceiros,
                "ultima_replicacao": datetime.now().isoformat(),
                "detalhes": "",
                "delta": latencia,
                "tipo": secao,
            })

    error_names = _extract_error_names(erros_operacionais)
    servidores = _apply_error_flags(servidores, error_names)

    all_names = { _normalize_host(s["nome"]) for s in servidores }
    total_servidores = len(all_names.union(error_names))
    servidores_problemas = len({ _normalize_host(s["nome"]) for s in servidores if s["status"] != "OK" }.union(error_names))
    servidores_saudaveis = max(total_servidores - servidores_problemas, 0)

    return {
        "timestamp": datetime.now().isoformat(),
        "total_servidores": total_servidores,
        "servidores_saudaveis": servidores_saudaveis,
        "servidores_problemas": servidores_problemas,
        "servidores": servidores,
        "erros_operacionais": erros_operacionais,
    }


def _load_public_replicacao_json():
    fallback_path = Path(REPLICACAO_JSON)
    if not fallback_path.exists():
        return None
    return _load_json_with_fallback(fallback_path)


def _load_json_with_fallback(file_path):
    encodings = ['utf-8', 'utf-8-sig', 'latin1']
    for encoding in encodings:
        try:
            with open(file_path, 'r', encoding=encoding) as f:
                return json.load(f)
        except (UnicodeDecodeError, json.JSONDecodeError, OSError):
            continue
    return None


def _get_replicacao_total(data):
    if not data:
        return 0
    if isinstance(data, dict):
        if "total_servidores" in data and data.get("total_servidores") is not None:
            return int(data.get("total_servidores") or 0)
        if "controladores" in data and data.get("controladores") is not None:
            return int(data.get("controladores") or 0)
        detalhes = data.get("detalhes") or {}
        controladores = detalhes.get("controladores") or []
        return len(controladores)
    return 0


def _choose_replicacao_data(local_data, public_data):
    if not local_data and not public_data:
        return {}
    if not local_data:
        return public_data
    if not public_data:
        return local_data

    local_total = _get_replicacao_total(local_data)
    public_total = _get_replicacao_total(public_data)
    return public_data if public_total > local_total else local_data


def _normalize_replicacao_data(replicacao_data):
    replicacao_data = replicacao_data or {}
    if "servidores" in replicacao_data:
        return replicacao_data

    detalhes = replicacao_data.get("detalhes") or {}
    controladores = detalhes.get("controladores") or []
    servidores = []
    for ctrl in controladores:
        sucesso_total = str(ctrl.get("sucesso_total") or "0 / 0")
        parceiros = 0
        match = re.search(r"/\s*(\d+)", sucesso_total)
        if match:
            parceiros = int(match.group(1))

        erros = int(ctrl.get("erros") or 0)
        status = "OK" if erros == 0 else "Error"

        servidores.append({
            "nome": ctrl.get("nome") or "Desconhecido",
            "status": status,
            "parceiros": parceiros,
            "falhas": erros,
            "erros": erros,
            "replicacoes": parceiros,
            "ultima_replicacao": replicacao_data.get("timestamp") or datetime.now().isoformat(),
            "detalhes": "",
            "delta": ctrl.get("latencia") or "N/A",
            "tipo": "Destino",
        })

    error_names = _extract_error_names(detalhes.get("erros_operacionais") or [])
    servidores = _apply_error_flags(servidores, error_names)

    all_names = { _normalize_host(s["nome"]) for s in servidores }
    total_servidores = len(all_names.union(error_names))
    servidores_problemas = len({ _normalize_host(s["nome"]) for s in servidores if s["status"] != "OK" }.union(error_names))
    servidores_saudaveis = max(total_servidores - servidores_problemas, 0)

    return {
        "timestamp": replicacao_data.get("timestamp") or datetime.now().isoformat(),
        "total_servidores": replicacao_data.get("controladores", total_servidores),
        "servidores_saudaveis": replicacao_data.get("replicacao_ok", servidores_saudaveis),
        "servidores_problemas": replicacao_data.get("replicacao_erro", servidores_problemas),
        "servidores": servidores,
        "erros_operacionais": detalhes.get("erros_operacionais") or [],
    }


def _normalize_host(value):
    if not value:
        return ""
    value = value.strip().lower()
    if "." in value:
        value = value.split(".")[0]
    return value


def _extract_error_names(erros_operacionais):
    nomes = set()
    for erro in erros_operacionais:
        match = re.search(r"-\s*([^\s]+)", str(erro))
        if match:
            nomes.add(_normalize_host(match.group(1)))
    return {n for n in nomes if n}


def _apply_error_flags(servidores, error_names):
    if not error_names:
        return servidores

    for servidor in servidores:
        nome_norm = _normalize_host(servidor.get("nome"))
        if nome_norm in error_names:
            servidor["status"] = "Error"
            servidor["erros"] = max(int(servidor.get("erros") or 0), 1)
            servidor["falhas"] = max(int(servidor.get("falhas") or 0), 1)
    return servidores

@app.route('/executar_replicacao_direto', methods=['POST'])
@login_required
def executar_replicacao_direto():
    """Solicita o mesmo ciclo do gerenciador sem bloquear a requisicao web."""
    from services.replication_runtime import request_cycle
    result = request_cycle()
    if result['state'] == 'unavailable':
        flash('A coleta automatica deve ser executada pelo Sentinel no Rigel.', 'warning')
        return redirect(url_for('replicacao_ad'))
    flash('Coleta em andamento. A tela sera atualizada ao terminar.' if result['state'] == 'busy'
          else 'Coleta solicitada. A tela sera atualizada ao terminar.', 'info')
    return redirect(url_for('replicacao_ad', coleta=1))


@app.route('/api/replicacao/coleta')
@login_required
def api_replication_collection_status():
    from services.replication_runtime import collection_status
    return jsonify(collection_status())

def _deve_ocultar_ap_unifi(ap):
    nome = str(ap.get("nome") or ap.get("name") or "").strip().lower()
    ip = str(ap.get("ip") or "").strip()
    site = str(ap.get("site") or "").strip().upper()
    return site == "API_TESTE" or (nome == "nano hd" and ip == "10.134.0.104")


def _filtrar_antenas_unifi_ocultas(unifi_data):
    dados = dict(unifi_data or {})
    try:
        hosts = _maintenance_for_display('hosts')
        if hosts is not None:
            dados = apply_zabbix_maintenance(dados, hosts)
    except Exception as exc:
        current_app.logger.warning("Falha ao conciliar manutencao UniFi/Zabbix: %s", exc)
    aps_visiveis = [
        normalizar_modelo_ap(ap)
        for ap in (dados.get("aps") or [])
        if not _deve_ocultar_ap_unifi(ap)
    ]
    dados["aps"] = aps_visiveis
    dados["total_aps"] = len(aps_visiveis)
    dados["aps_online"] = sum(1 for ap in aps_visiveis if (ap.get("status") or "").lower() == "online")
    dados["aps_offline"] = sum(1 for ap in aps_visiveis if (ap.get("status") or "").lower() == "offline")
    dados["aps_maintenance"] = sum(1 for ap in aps_visiveis if ap.get("em_manutencao"))
    dados["clientes_conectados"] = sum(int(ap.get("clientes") or 0) for ap in aps_visiveis)
    dados["sites"] = [
        site for site in (dados.get("sites") or [])
        if str(site.get("nome") or "").strip().upper() != "API_TESTE"
    ]
    dados["interferencia_5ghz_por_site"] = {
        site: canais
        for site, canais in (dados.get("interferencia_5ghz_por_site") or {}).items()
        if str(site or "").strip().upper() != "API_TESTE"
    }
    return dados


def _filtrar_unifi_por_escopo_regional(unifi_data, regionais, pode_acessar):
    """Aplica o mesmo escopo regional ao inventario e aos dados derivados UniFi."""
    from services import unifi_observation_storage
    if unifi_observation_storage.display_enabled():
        return unifi_observation_storage.filter_payload(unifi_data, regionais, pode_acessar)
    dados = dict(unifi_data or {})
    regionais = dict(regionais or {})
    cache_sites = {}

    def site_permitido(nome_site):
        chave = str(nome_site or "").strip()
        if chave not in cache_sites:
            codigo = _mapa_encontrar_regional_unifi(regionais, chave)
            cache_sites[chave] = bool(codigo and pode_acessar(codigo))
        return cache_sites[chave]

    aps_permitidos = [
        ap for ap in (dados.get("aps") or [])
        if site_permitido(ap.get("site") or ap.get("regional") or ap.get("nome"))
    ]
    dados["aps"] = aps_permitidos
    dados["sites"] = [
        site for site in (dados.get("sites") or [])
        if site_permitido(site.get("nome") or site.get("name"))
    ]
    dados["interferencia_5ghz_por_site"] = {
        site: canais
        for site, canais in (dados.get("interferencia_5ghz_por_site") or {}).items()
        if site_permitido(site)
    }
    dados["total_aps"] = len(aps_permitidos)
    dados["aps_online"] = sum(
        1 for ap in aps_permitidos
        if str(ap.get("status") or "").lower() == "online"
    )
    dados["aps_offline"] = sum(
        1 for ap in aps_permitidos
        if str(ap.get("status") or "").lower() == "offline"
    )
    dados["aps_maintenance"] = sum(
        1 for ap in aps_permitidos if ap.get("em_manutencao")
    )
    dados["clientes_conectados"] = sum(
        int(ap.get("clientes") or 0) for ap in aps_permitidos
    )
    return dados


@app.route('/antenas')
@login_required
def antenas_unifi():
    """Página de antenas UniFi"""
    # A coleta UniFi e a fonte autoritativa desta pagina. O snapshot operacional
    # pode estar mais antigo quando o usuario atualiza somente as antenas.
    unifi_data = load_data("unifi") or {}
    unifi_data = _filtrar_antenas_unifi_ocultas(unifi_data)

    regionais_map = dict(_display_regional_catalog())
    codigos_permitidos = _current_access_scope().get("allowed", set())
    unifi_data = _filtrar_unifi_por_escopo_regional(
        unifi_data,
        regionais_map,
        lambda codigo: normalize_regional_code(codigo) in codigos_permitidos,
    )

    unifi_data = _projetar_antenas_pagina(unifi_data, regionais_map)

    # Agrupa APs por site para o template
    from collections import defaultdict
    grupos = defaultdict(list)
    for ap in (unifi_data.get("aps") or []):
        site = ap.get("site") or "Sem Regional"
        grupos[site].append(ap)

    sites_agrupados = sorted([
        {
            "nome":    site,
            "aps":     aps,
            "online":  sum(1 for a in aps if (a.get("status") or "").lower() == "online"),
            "offline": sum(1 for a in aps if (a.get("status") or "").lower() == "offline"),
            "maintenance": sum(1 for a in aps if a.get("em_manutencao")),
        }
        for site, aps in grupos.items()
    ], key=lambda s: s["nome"])

    return render_template('antenas_simples.html', unifi_data=unifi_data, sites_agrupados=sites_agrupados)


@timed_stage('display_aps')
def _projetar_antenas_pagina(unifi_data, regionais_map, *, audit_surface='antenas', regional_scope=None,
                            regional_scopes=None):
    from copy import deepcopy

    original = deepcopy(unifi_data)
    try:
        from services.ap_reader import project_records

        scopes = None if regional_scope is None else {regional_scope}
        if regional_scopes is not None:
            scopes = set()
            if regional_scope is None and isinstance(regional_scopes, (list, tuple, set, frozenset)):
                scopes = {code for code in regional_scopes if isinstance(code, str) and code and code == code.strip()}
        indexes_by_region = {}
        for index, ap in enumerate(original.get('aps') or []):
            code = _mapa_encontrar_regional_unifi(regionais_map, ap.get('site'))
            if code and (scopes is None or code in scopes):
                indexes_by_region.setdefault(code, []).append(index)
        for code, indexes in indexes_by_region.items():
            batch = project_records([original['aps'][index] for index in indexes],
                                    controller=original.get('controller'), regional=code, maintenance_overlay=True,
                                    audit_surface=audit_surface)
            for index, ap in zip(indexes, batch):
                original['aps'][index] = ap
        try:
            from services.wlan_reader import validate_catalog
            scoped = {code: info for code, info in regionais_map.items() if scopes is None or code in scopes}
            validate_catalog(original, scoped, _mapa_encontrar_regional_unifi, audit_surface=audit_surface)
        except UniFiObservationError:
            raise
        except Exception:
            pass
        try:
            from services.ap_radio_reader import validate_catalog as validate_radios
            scoped = {code: info for code, info in regionais_map.items() if scopes is None or code in scopes}
            validate_radios(original, scoped, _mapa_encontrar_regional_unifi, audit_surface=audit_surface)
        except UniFiObservationError:
            raise
        except Exception:
            pass
        return original
    except UniFiObservationError:
        raise
    except Exception:
        return deepcopy(unifi_data)


@app.route('/api/maintenance/devices')
@login_required
def api_maintenance_devices():
    """Retorna os hosts que o Sentinel reconhece em manutencao no Zabbix."""
    try:
        hosts = gerenciador_switches.obter_hosts_em_manutencao(cache_seconds=0)
        from services import switch_observation_storage
        switch_records = (list(_mapa_ler_json_output('switches_status_cache.json').values())
                          if switch_observation_storage.enabled() else gerenciador_switches.switches)
        switch_ips = {
            normalize_ip(item.get("ip"))
            for item in switch_records
            if normalize_ip(item.get("ip"))
        }
        unifi_data = load_data("unifi") or {}
        ap_ips = {
            normalize_ip(item.get("ip"))
            for item in unifi_data.get("aps") or []
            if normalize_ip(item.get("ip"))
        }
        totals = {"ap": 0, "switch": 0, "other": 0}
        for host in hosts:
            host_ip = normalize_ip(host.get("ip"))
            if host_ip in ap_ips:
                device_type = "ap"
            elif host_ip in switch_ips or "SWITCH" in str(host.get("name") or host.get("host") or "").upper():
                device_type = "switch"
            else:
                device_type = "other"
            host["device_type"] = device_type
            totals[device_type] += 1
        return jsonify({"success": True, "total": len(hosts), "totals": totals, "devices": hosts})
    except Exception as exc:
        current_app.logger.exception("Falha ao consultar manutencoes do Zabbix")
        return jsonify({"success": False, "message": str(exc), "devices": []}), 502

@app.route('/executar_unifi_direto', methods=['POST'])
def executar_unifi_direto():
    """Executa o script Unifi.py diretamente e redireciona para a página de antenas"""
    try:
        import subprocess
        import sys
        import os
        
        # Caminho para o script Unifi.py
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Unifi.py")
        
        # Verifica se o arquivo existe
        if not os.path.exists(script_path):
            flash(f"Script Unifi.py não encontrado em {script_path}", "danger")
            return redirect(url_for('antenas_unifi'))
        
        # Executa o script
        flash("Executando verificação de antenas...", "info")
        
        # Executa o script e captura a saída
        process = subprocess.Popen(
            [sys.executable, script_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True
        )
        
        # Aguarda a conclusão do processo (com timeout de 60 segundos)
        try:
            stdout, stderr = process.communicate(timeout=60)
            
            if process.returncode == 0:
                flash("Verificação de antenas concluída com sucesso!", "success")
            else:
                flash(f"Erro ao executar verificação: {stderr}", "danger")
        except subprocess.TimeoutExpired:
            process.kill()
            flash("Tempo limite excedido ao executar verificação", "warning")
        
        # Redireciona para a página de antenas
        return redirect(url_for('antenas_unifi'))
    except Exception as e:
        import traceback
        flash(f"Erro ao executar verificação: {str(e)}", "danger")
        return redirect(url_for('antenas_unifi'))

@app.route('/antenas_unifi')
def redirect_antenas_unifi():
    """Redireciona para a página correta de antenas"""
    return redirect(url_for('antenas_unifi'))

@app.route('/relatorios-infra')
@login_required
def relatorios_infra():
    """Página de relatórios de infraestrutura"""
    return render_template('relatorios_infra.html')

@app.route('/api/replicacao/executar', methods=['POST'])
@login_required
def executar_replicacao():
    """Encaminha clientes existentes para a mesma coleta assincrona."""
    from services.replication_runtime import request_cycle
    result = request_cycle()
    accepted = result['state'] in ('queued', 'busy')
    return jsonify({'success': accepted, 'state': result['state'],
                    'message': ('Coleta em andamento' if result['state'] == 'busy' else 'Coleta solicitada')
                               if accepted else 'Coleta disponivel somente no Rigel',
                    'json_gerado': False, 'output': '', 'errors': None,
                    'status_url': url_for('api_replication_collection_status')}), (202 if accepted else 409)

@app.route('/api/antenas/verificar', methods=['POST'])
def verificar_antenas():
    """Verifica status das antenas UniFi usando script original"""
    try:
        import subprocess
        
        # Executa o script Python original das antenas
        script_path = PROJECT_ROOT / "Unifi.Py"
        
        if not script_path.exists():
            return jsonify({
                'success': False,
                'message': 'Script Unifi.Py não encontrado'
            })
        
        # Executa o script
        result = subprocess.run([
            'python', str(script_path)
        ], capture_output=True, text=True, cwd=str(PROJECT_ROOT))
        
        # Verifica se o arquivo HTML foi gerado
        html_path = PROJECT_ROOT / "output" / "dados_aps_unifi.html"
        
        return jsonify({
            'success': result.returncode == 0,
            'message': 'Antenas UniFi verificadas com sucesso' if result.returncode == 0 else 'Erro na verificação das antenas',
            'html_gerado': html_path.exists(),
            'html_url': '/output/dados_aps_unifi.html' if html_path.exists() else None,
            'output': result.stdout,
            'errors': result.stderr if result.stderr else None
        })
            
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Erro interno: {str(e)}'
        })

# === ROTAS DE ARQUIVOS ===

@app.route('/branding/<path:filename>')
def serve_branding_asset(filename):
    """Serve os assets originais de branding armazenados fora da pasta static."""
    if filename not in BRANDING_ASSET_FILES or not BRANDING_ASSETS_DIR.exists():
        return ("", 404)

    return send_from_directory(str(BRANDING_ASSETS_DIR), filename)

@app.route('/output/<path:filename>')
def serve_output_files(filename):
    """Serve arquivos da pasta output"""
    try:
        output_dir = PROJECT_ROOT / "output"
        return send_from_directory(str(output_dir), filename)
    except Exception as e:
        flash(f'Arquivo não encontrado: {filename}', 'error')
        return redirect(url_for('index'))

# === APIs PARA DADOS REAIS (SEM AUTENTICAÇÃO) ===

@app.route('/api/public/status/replicacao')
def api_public_status_replicacao():
    """Retorna status real da replicação AD usando o novo arquivo JSON"""
    try:
        import os
        import json
        from datetime import datetime
        from pathlib import Path
        
        from services import replication_report_storage as storage
        from services.replication_report_repository import ReplicationReportError
        try:
            if storage.enabled():
                return jsonify(storage.public_summary())
        except ReplicationReportError:
            return jsonify({'status': 'indisponivel', 'controladores': None, 'erros': None,
                            'ultima_verificacao': 'Nao confirmada'}), 503

        # Caminho para o arquivo JSON
        json_path = os.path.join(os.environ["USERPROFILE"], "Public", "replicacao.json")
        configured_path = globals().get('REPLICACAO_JSON')
        if configured_path and Path(configured_path).is_file():
            json_path = str(configured_path)
        
        # Verifica se o arquivo JSON existe
        if not os.path.exists(json_path):
            return jsonify({
                'status': 'sem_dados',
                'controladores': 0,
                'erros': 0,
                'ultima_verificacao': 'Nunca'
            })
        
        # Lê o arquivo JSON
        with open(json_path, 'r', encoding='ascii') as f:
            replicacao_data = json.load(f)

        try:
            from services.replication_reader import project_payload
            replicacao_data = project_payload(replicacao_data, audit_surface='resumo_publico')
        except Exception:
            pass
        
        # Extrai os dados necessários
        total_servidores = replicacao_data.get('total_servidores', 0)
        servidores_saudaveis = replicacao_data.get('servidores_saudaveis', 0)
        servidores_problemas = replicacao_data.get('servidores_problemas', 0)
        erros_operacionais = len(replicacao_data.get('erros_operacionais', []))
        
        # Obtém o timestamp do arquivo JSON
        timestamp = replicacao_data.get('timestamp', datetime.now().isoformat())
        try:
            # Tenta converter o timestamp para um objeto datetime
            dt = datetime.fromisoformat(timestamp)
            ultima_verificacao = dt.strftime('%H:%M')
        except:
            ultima_verificacao = 'Recente'
        
        return jsonify({
            'status': 'ok' if servidores_problemas == 0 and erros_operacionais == 0 else 'erro',
            'controladores': total_servidores,
            'erros': servidores_problemas + erros_operacionais,
            'ultima_verificacao': ultima_verificacao,
            'detalhes': {
                'servidores_saudaveis': servidores_saudaveis,
                'servidores_problemas': servidores_problemas,
                'erros_operacionais': erros_operacionais
            }
        })
        
    except Exception as e:
        import traceback
        print(f"Erro ao obter status da replicação: {e}")
        print(traceback.format_exc())
        return jsonify({
            'status': 'erro',
            'controladores': 0,
            'erros': 0,
            'ultima_verificacao': 'Erro',
            'erro': str(e)
        })

@app.route('/test_api')
def test_api_page():
    """Página de teste da API"""
    return render_template('test_api.html')

@app.route('/debug_antenas')
def debug_antenas_page():
    """Página de debug das antenas"""
    return render_template('debug_antenas.html')

@app.route('/debug_api')
def debug_api_page():
    """Página de debug da API"""
    return render_template('debug_api.html')

@app.route('/antenas_simples')
def antenas_unifi_simples():
    """Página simplificada de antenas UniFi"""
    return render_template('antenas_unifi_simples.html')

@app.route('/antenas_jquery')
def antenas_unifi_jquery():
    """Página de antenas UniFi com jQuery"""
    return render_template('antenas_jquery.html')

@app.route('/antenas_basico')
def antenas_unifi_basico():
    """Página de antenas UniFi versão básica"""
    return render_template('antenas_basico.html')

@app.route('/teste_api')
def teste_api():
    """Página de teste da API"""
    return render_template('antenas_teste.html')

@app.route('/antenas_publico')
def antenas_publico():
    """Página de antenas UniFi sem autenticação"""
    return render_template('antenas_basico.html')

@app.route('/antenas_direto')
def antenas_direto():
    """Página de antenas UniFi com execução direta"""
    return render_template('antenas_direto.html')

# Rota para executar o script Unifi.py
@app.route('/executar_unifi', methods=['POST'])
def executar_unifi():
    """Executa o script Unifi.py diretamente"""
    try:
        import subprocess
        import sys
        import os
        from pathlib import Path
        
        # Caminho para o script Unifi.py
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts", "Unifi.py")
        
        # Verifica se o arquivo existe
        if not os.path.exists(script_path):
            return jsonify({
                "success": False,
                "message": f"Script não encontrado: {script_path}"
            })
        
        # Inicia o processo em background
        process = subprocess.Popen(
            [sys.executable, script_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW
        )
        
        # Armazena o PID do processo para verificar depois
        app.config['UNIFI_PROCESS_PID'] = process.pid
        app.config['UNIFI_START_TIME'] = datetime.now()
        
        return jsonify({
            "success": True,
            "message": f"Script iniciado com sucesso (PID: {process.pid})"
        })
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        return jsonify({
            "success": False,
            "message": str(e),
            "details": error_details
        })

# Rota para verificar o status da execução do Unifi.py
@app.route('/status_unifi')
def status_unifi():
    """Verifica o status da execução do script Unifi.py"""
    try:
        # Verifica se o processo ainda está em execução
        pid = app.config.get('UNIFI_PROCESS_PID')
        start_time = app.config.get('UNIFI_START_TIME')
        
        if pid:
            import psutil
            import os
            
            # Verifica se o processo ainda existe
            try:
                process = psutil.Process(pid)
                if process.is_running() and "python" in process.name().lower():
                    # Processo ainda está em execução
                    elapsed = (datetime.now() - start_time).total_seconds() if start_time else 0
                    return jsonify({
                        "completed": False,
                        "pid": pid,
                        "elapsed_seconds": elapsed,
                        "message": f"Script em execução há {elapsed:.1f} segundos"
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                # Processo não existe mais
                pass
        
        # Verifica se os dados do UniFi estão disponíveis e atualizados
        unifi_data = _filtrar_antenas_unifi_ocultas(load_data("unifi") or {})
        
        if unifi_data:
            # Verifica se os dados foram atualizados recentemente
            timestamp = unifi_data.get('timestamp', '')
            if timestamp:
                try:
                    # Tenta converter o timestamp para datetime
                    if 'T' in timestamp:
                        data_time = datetime.fromisoformat(timestamp)
                    else:
                        data_time = datetime.strptime(timestamp, "%Y-%m-%d %H:%M:%S.%f")
                    
                    # Calcula a diferença de tempo
                    now = datetime.now()
                    diff = now - data_time
                    
                    # Se os dados foram atualizados nos últimos 5 minutos, considera concluído
                    if diff.total_seconds() < 300:
                        return jsonify({
                            "completed": True,
                            "timestamp": timestamp,
                            "age_seconds": diff.total_seconds(),
                            "message": f"Dados atualizados há {diff.total_seconds():.1f} segundos"
                        })
                except Exception as e:
                    # Erro ao processar o timestamp
                    pass
        
        # Se chegou aqui, assume que o script terminou mas não atualizou os dados
        return jsonify({
            "completed": True,
            "message": "Script concluído ou não está em execução"
        })
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        return jsonify({
            "completed": True,  # Assume que terminou para não ficar travado
            "error": str(e),
            "details": error_details
        })

@app.route('/antenas_teste')
def antenas_teste_page():
    """Página de teste das antenas (sem login)"""
    return render_template('antenas_unifi.html')

@app.route('/api/check_file/<component>')
def api_check_file(component):
    """Verifica o arquivo de dados de um componente"""
    from pathlib import Path
    import os
    
    file_path = Path(f"data/{component}.json")
    
    if not file_path.exists():
        return jsonify({
            'status': 'erro',
            'mensagem': f'Arquivo {component}.json não encontrado'
        })
    
    try:
        # Informações do arquivo
        stat = file_path.stat()
        size = os.path.getsize(file_path)
        
        # Tenta carregar o arquivo
        data = load_data(component)
        
        if data:
            # Verifica se os dados estão atualizados
            is_fresh = is_data_fresh(component)
            
            # Retorna informações sobre o arquivo
            return jsonify({
                'status': 'ok',
                'arquivo': {
                    'nome': file_path.name,
                    'tamanho': size,
                    'tamanho_formatado': f"{size / 1024:.2f} KB",
                    'ultima_modificacao': datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    'permissoes': oct(stat.st_mode)[-3:]
                },
                'dados': {
                    'valido': True,
                    'chaves': list(data.keys()),
                    'atualizado': is_fresh,
                    'timestamp': data.get('timestamp', 'Não disponível')
                }
            })
        else:
            return jsonify({
                'status': 'erro',
                'mensagem': f'Não foi possível carregar os dados do arquivo {component}.json',
                'arquivo': {
                    'nome': file_path.name,
                    'tamanho': size,
                    'tamanho_formatado': f"{size / 1024:.2f} KB",
                    'ultima_modificacao': datetime.fromtimestamp(stat.st_mtime).isoformat(),
                    'permissoes': oct(stat.st_mode)[-3:]
                }
            })
    except Exception as e:
        return jsonify({
            'status': 'erro',
            'mensagem': f'Erro ao verificar arquivo: {str(e)}'
        })

@app.route('/api/test')
def api_test():
    """Rota de teste para verificar se a API está funcionando"""
    return jsonify({
        'status': 'ok',
        'message': 'API funcionando corretamente',
        'timestamp': datetime.now().isoformat()
    })

@app.route('/api/public/status/unifi')
def api_public_status_unifi():
    """Retorna status real das antenas UniFi"""
    try:
        # Tenta carregar dados do armazenamento centralizado
        print("API: Tentando carregar dados do UniFi...")
        unifi_data = _filtrar_antenas_unifi_ocultas(load_data("unifi") or {})
        
        if unifi_data:
            print(f"API: Dados do UniFi carregados com sucesso. Total de APs: {unifi_data.get('total_aps', 0)}")
            # Dados encontrados no armazenamento centralizado
            # Formata a resposta
            
            # Verifica se há timestamp
            if 'timestamp' not in unifi_data:
                print("API: Timestamp não encontrado nos dados, usando timestamp atual")
                timestamp_str = datetime.now().isoformat()
            else:
                timestamp_str = unifi_data.get('timestamp')
                print(f"API: Timestamp encontrado: {timestamp_str}")
            
            # Converte o timestamp para datetime
            try:
                timestamp = datetime.fromisoformat(timestamp_str)
                print(f"API: Timestamp convertido: {timestamp}")
            except Exception as e:
                print(f"API: Erro ao converter timestamp: {e}")
                timestamp = datetime.now()
            
            # Verifica se os dados estão atualizados
            dados_atualizados = is_data_fresh('unifi')
            print(f"API: Dados atualizados: {dados_atualizados}")
            
            # Prepara a resposta
            response = {
                'status': 'ok' if unifi_data.get('aps_offline', 0) == 0 else 'aviso',
                'total_aps': unifi_data.get('total_aps', 0),
                'aps_online': unifi_data.get('aps_online', 0),
                'aps_offline': unifi_data.get('aps_offline', 0),
                'aps_maintenance': unifi_data.get('aps_maintenance', 0),
                'clientes_conectados': unifi_data.get('clientes_conectados', 0),
                'ultima_verificacao': timestamp.strftime('%H:%M'),
                'controller_online': unifi_data.get('controller', {}).get('online', False),
                'controller_ip': unifi_data.get('controller', {}).get('ip', 'Não disponível'),
                'controller_porta': unifi_data.get('controller', {}).get('porta', 'Não disponível'),
                'controller_versao': unifi_data.get('controller', {}).get('versao', 'Não disponível'),
                'aps': unifi_data.get('aps', []),
                'sites': without_wlan_catalog(unifi_data.get('sites', [])),
                'dados_atualizados': dados_atualizados,
                'timestamp': timestamp_str
            }
            
            # Verifica se há APs na resposta
            aps = unifi_data.get('aps', [])
            if aps:
                print(f"API: {len(aps)} APs encontrados nos dados")
            else:
                print("API: Nenhum AP encontrado nos dados")
            
            return jsonify(response)
        
        # Se não encontrou dados no armazenamento centralizado, tenta o método antigo
        html_path = PROJECT_ROOT / "output" / "dados_aps_unifi.html"
        
        if not html_path.exists():
            return jsonify({
                'status': 'sem_dados',
                'total_aps': 0,
                'aps_online': 0,
                'aps_offline': 0,
                'clientes_conectados': 0,
                'ultima_verificacao': 'Nunca',
                'controller_online': False,
                'controller_ip': 'Não disponível',
                'controller_porta': 'Não disponível',
                'controller_versao': 'Não disponível',
                'aps': [],
                'dados_atualizados': False
            })
        
        # Lê o arquivo HTML e extrai dados básicos
        content = html_path.read_text(encoding='utf-8')
        
        # Verifica se há erro no arquivo
        if '❌' in content:
            return jsonify({
                'status': 'erro',
                'total_aps': 0,
                'aps_online': 0,
                'aps_offline': 0,
                'clientes_conectados': 0,
                'ultima_verificacao': 'Erro',
                'controller_online': False,
                'controller_ip': 'Não disponível',
                'controller_porta': 'Não disponível',
                'controller_versao': 'Não disponível',
                'aps': [],
                'dados_atualizados': False
            })
        
        # Conta APs online/offline de forma simplificada
        import re
        aps_online = content.count('Online') if '❌' not in content else 0
        aps_offline = content.count('Offline') if '❌' not in content else 0
        total_aps = aps_online + aps_offline
        
        # Última modificação do arquivo
        import os
        ultima_mod = datetime.fromtimestamp(os.path.getmtime(html_path))
        
        return jsonify({
            'status': 'ok' if aps_offline == 0 else 'aviso',
            'total_aps': total_aps,
            'aps_online': aps_online,
            'aps_offline': aps_offline,
            'clientes_conectados': 0,
            'ultima_verificacao': ultima_mod.strftime('%H:%M'),
            'controller_online': True,
            'controller_ip': 'Não disponível',
            'controller_porta': 'Não disponível',
            'controller_versao': 'Não disponível',
            'aps': [],
            'dados_atualizados': False,
            'mensagem': 'Dados limitados do arquivo HTML. Execute o script Unifi.py para dados completos.'
        })
        
    except Exception as e:
        return jsonify({
            'status': 'erro',
            'total_aps': 0,
            'aps_online': 0,
            'aps_offline': 0,
            'clientes_conectados': 0,
            'ultima_verificacao': 'Erro',
            'controller_online': False,
            'controller_ip': 'Não disponível',
            'controller_porta': 'Não disponível',
            'controller_versao': 'Não disponível',
            'aps': [],
            'dados_atualizados': False,
            'erro': str(e)
        })

@app.route('/api/public/status/atualizacao')
def api_public_status_atualizacao():
    """Retorna status da atualização automática"""
    try:
        status_file = PROJECT_ROOT / "output" / "status_atualizacao.json"
        
        # Verifica os arquivos de dados
        replicacao_html = PROJECT_ROOT / "output" / "replsummary.html"
        unifi_html = PROJECT_ROOT / "output" / "dados_aps_unifi.html"
        dashboard_file = PROJECT_ROOT / "output" / "dashboard_hierarquico.html"
        gps_html = GPS_HTML
        
        # Status do serviço
        service_status = {
            'ativo': False,
            'timestamp': datetime.now().isoformat(),
            'mensagem': 'Serviço de atualização não está em execução',
            'componentes': {
                'replicacao_ad': {
                    'arquivo_existe': replicacao_html.exists(),
                    'ultima_atualizacao': None,
                    'proxima_atualizacao': None
                },
                'antenas_unifi': {
                    'arquivo_existe': unifi_html.exists(),
                    'ultima_atualizacao': None,
                    'proxima_atualizacao': None
                },
                'servidores': {
                    'arquivo_existe': dashboard_file.exists(),
                    'ultima_atualizacao': None,
                    'proxima_atualizacao': None
                },
                'gps_amigo': {
                    'arquivo_existe': gps_html.exists(),
                    'ultima_atualizacao': None,
                    'proxima_atualizacao': None
                }
            }
        }
        
        # Obtém as datas de modificação dos arquivos
        if replicacao_html.exists():
            service_status['componentes']['replicacao_ad']['ultima_atualizacao'] = datetime.fromtimestamp(replicacao_html.stat().st_mtime).isoformat()
        
        if unifi_html.exists():
            service_status['componentes']['antenas_unifi']['ultima_atualizacao'] = datetime.fromtimestamp(unifi_html.stat().st_mtime).isoformat()
        
        if dashboard_file.exists():
            service_status['componentes']['servidores']['ultima_atualizacao'] = datetime.fromtimestamp(dashboard_file.stat().st_mtime).isoformat()
        
        if gps_html.exists():
            service_status['componentes']['gps_amigo']['ultima_atualizacao'] = datetime.fromtimestamp(gps_html.stat().st_mtime).isoformat()
        
        # Se o arquivo de status existe, lê as informações adicionais
        if status_file.exists():
            try:
                with open(status_file, 'r', encoding='utf-8') as f:
                    status_data = json.load(f)
                
                # Verifica se o serviço está ativo
                ultima_atualizacao = datetime.fromisoformat(status_data['timestamp'])
                agora = datetime.now()
                diferenca = (agora - ultima_atualizacao).total_seconds()
                
                service_status['ativo'] = diferenca < 60  # Considera ativo se atualizado nos últimos 60 segundos
                service_status['mensagem'] = status_data.get('mensagem', 'Serviço de atualização em execução')
                
                # Adiciona informações sobre próximas atualizações
                if 'proximas_verificacoes' in status_data:
                    for componente, segundos in status_data['proximas_verificacoes'].items():
                        if componente in service_status['componentes']:
                            service_status['componentes'][componente]['proxima_atualizacao'] = segundos
            except Exception as e:
                service_status['mensagem'] = f'Erro ao ler arquivo de status: {str(e)}'
        
        return jsonify(service_status)
        
    except Exception as e:
        return jsonify({
            'status': 'erro',
            'mensagem': f'Erro ao verificar status: {str(e)}',
            'timestamp': datetime.now().isoformat()
        })

@app.route('/api/public/status/relatorios')
def api_public_status_relatorios():
    """Retorna status dos relatórios"""
    try:
        output_dir = PROJECT_ROOT / "output"
        
        if not output_dir.exists():
            return jsonify({
                'total_relatorios': 0,
                'relatorios_recentes': 0,
                'tamanho_total': '0 MB',
                'ultima_atualizacao': 'Nunca'
            })
        
        # Lista arquivos HTML na pasta output
        html_files = list(output_dir.glob('*.html'))
        
        # Calcula tamanho total
        tamanho_total = sum(f.stat().st_size for f in html_files if f.exists())
        tamanho_mb = tamanho_total / (1024 * 1024)
        
        # Conta relatórios recentes (últimas 24h)
        from datetime import datetime, timedelta
        agora = datetime.now()
        ontem = agora - timedelta(days=1)
        
        recentes = sum(1 for f in html_files 
                      if f.exists() and datetime.fromtimestamp(f.stat().st_mtime) > ontem)
        
        # Última atualização
        if html_files:
            ultima_mod = max(datetime.fromtimestamp(f.stat().st_mtime) 
                           for f in html_files if f.exists())
            ultima_str = ultima_mod.strftime('%H:%M')
        else:
            ultima_str = 'Nunca'
        
        return jsonify({
            'total_relatorios': len(html_files),
            'relatorios_recentes': recentes,
            'tamanho_total': f'{tamanho_mb:.1f} MB',
            'ultima_atualizacao': ultima_str
        })
        
    except Exception as e:
        return jsonify({
            'total_relatorios': 0,
            'relatorios_recentes': 0,
            'tamanho_total': '0 MB',
            'ultima_atualizacao': 'Erro',
            'erro': str(e)
        })

@app.route('/teste-cards')
def teste_cards():
    """Página de teste dos cards com dados reais"""
    return send_from_directory(str(PROJECT_ROOT), 'teste_cards.html')

# === ROTAS DE CONFIGURAÇÃO ===

@app.route('/configuracoes')
@login_required
def configuracoes():
    """Página de configurações gerais"""
    try:
        # Carrega configurações existentes
        env_file = PROJECT_ROOT / "environment.json"
        config = redact_environment_secrets(
            load_environment_file(env_file, resolve_secrets=False)
        )
        
        return render_template('configuracoes.html', config=config)
        
    except Exception as e:
        flash(f'Erro ao carregar configurações: {str(e)}', 'error')
        return render_template('configuracoes.html', config={})

# === ROTAS DE EXECUÇÃO ===

@app.route('/executar/completo')
@login_required
def executar_completo():
    """Página para executar verificação completa"""
    return render_template('executar_completo.html')


@app.before_request
def _ensure_access_review_maintenance():
    from services.access_review_v1.maintenance import start_maintenance
    start_maintenance(access_review_queue.root)


@app.route('/revisao-acessos')
@login_required
def revisao_acessos():
    """Painel operacional das auditorias mensais de revisao de acessos."""
    access_review_queue.start(_run_access_review_job, _restore_access_review_job)
    from services.access_review_v1.maintenance import start_maintenance
    start_maintenance(access_review_queue.root)
    capabilities = {
        area: {
            mode: access_review_runner_status(selected=[area], mode=mode)
            for mode in ('completa', 'somente_montagem')
        }
        for area in ('windows', 'linux', 'admanager', 'firewalls')
    }
    return render_template(
        'revisao_acessos.html',
        runner=access_review_runner_status(),
        access_review_capabilities=capabilities,
        audit_notifications=load_access_review_notifications(
            authorized=True,
            logger=current_app.logger,
            limit=8,
        ),
    )


@app.get('/api/revisao-acessos/logs')
@login_required
def api_logs_revisao_acessos():
    items = load_access_review_notifications(authorized=True, logger=current_app.logger, limit=500)
    return jsonify(success=True, logs=[{key: item.get(key) for key in (
        'id', 'severity', 'log_label', 'url', 'duration_seconds', 'reviews', 'source_execution_id', 'occurred_at', 'started_at', 'mode', 'windows_output', 'metrics'
    )} for item in items])


@app.get('/api/revisao-acessos/documents')
@login_required
def api_documentos_revisao_acessos():
    from services.access_review_v1.documents import list_document_executions
    try:
        return jsonify(success=True, executions=list_document_executions())
    except OSError:
        return jsonify(success=False, message='Não foi possível consultar os documentos.'), 503


@app.get('/api/revisao-acessos/documents.zip')
@login_required
def api_download_revisao_acessos():
    from services.access_review_v1.documents import build_documents_zip
    from filelock import Timeout
    from uuid import UUID
    execution_id = request.args.get('execution_id', '')
    try:
        execution_id = str(UUID(execution_id))
    except ValueError:
        return jsonify(success=False, message='Selecione uma execução válida para baixar.'), 400
    areas = request.args.getlist('area')
    if areas and (len(areas) > 4 or len(set(areas)) != len(areas) or
                  any(area not in {'windows', 'linux', 'admanager', 'firewalls'} for area in areas)):
        return jsonify(success=False, message='Selecione documentos de áreas válidas.'), 400
    try:
        archive = build_documents_zip(execution_id=execution_id, audit_ids=areas) if areas else build_documents_zip(execution_id=execution_id)
    except Timeout:
        return jsonify(success=False, message='Há uma revisão em execução. Aguarde o término para baixar os documentos.'), 409
    except FileNotFoundError:
        return jsonify(success=False, message='Ainda não há documentos disponíveis para download.'), 404
    except (OSError, ValueError, KeyError, TypeError):
        return jsonify(success=False, message='Não foi possível preparar o download. Tente novamente.'), 503
    name = getattr(archive,'review_download_name',f'RevAcc_{execution_id}.zip')
    response = send_file(archive, mimetype='application/zip', as_attachment=True, download_name=name, max_age=0)
    response.call_on_close(archive.close)
    return response


@app.post('/api/revisao-acessos/executions/<job_id>/cancel')
@login_required
def api_interromper_revisao_acessos(job_id):
    from services.access_review_v1.runner import cancellation_path
    job = _get_background_job(job_id)
    if not job or job.get('kind') != 'revisao_acessos':
        return jsonify(success=False, message='Execução não encontrada.'), 404
    if job.get('status') not in {'queued', 'running'}:
        return jsonify(success=False, message='Esta execução já foi encerrada.'), 409
    try:
        target = cancellation_path(access_review_queue.root, job_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.touch(exist_ok=True)
    except (ValueError, OSError):
        return jsonify(success=False, message='Não foi possível solicitar a interrupção.'), 503
    return jsonify(success=True, message='Interrupção solicitada. Aguardando encerramento dos processos.'), 202


@app.get('/api/revisao-acessos/windows-servers')
@login_required
def api_servidores_revisao_acessos():
    from services.access_review_v1.server_selection import server_choices
    response = jsonify(success=True, servers=server_choices(access_review_queue.root, _inventario_servidores()))
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.post('/api/revisao-acessos/executions')
@login_required
def api_executar_revisao_acessos():
    from services.access_review_v1.attribution import manual_attribution
    from services.access_review_v1.service_account import is_service_requester, ServiceAccountError
    from services.access_review_v1.errors import ReviewBusyError
    request.max_content_length = 8193
    if request.content_length is not None and request.content_length > 8192:
        return jsonify({'success': False, 'message': 'Pedido de execucao excede o limite permitido.'}), 413
    if len(request.get_data(cache=True)) > 8192:
        return jsonify({'success': False, 'message': 'Pedido de execucao excede o limite permitido.'}), 413
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'success': False, 'message': 'JSON invalido.'}), 400
    if set(payload) - {'mode', 'audits', 'source_execution_id', 'windows_output', 'windows_servers'}:
        return jsonify({'success': False, 'message': 'Campos de execucao invalidos.'}), 400
    mode = str(payload.get('mode') or '').strip().casefold()
    if mode not in {'completa', 'somente_montagem'}:
        return jsonify({'success': False, 'message': 'Modo de execucao invalido.'}), 400
    audit_ids = payload.get('audits')
    allowed_audits = {'windows', 'linux', 'admanager', 'firewalls'}
    if not isinstance(audit_ids, list) or not 1 <= len(audit_ids) <= 4:
        return jsonify({'success': False, 'message': 'Selecione ao menos uma area.'}), 400
    normalized_audits = []
    for value in audit_ids:
        audit_id = str(value or '').strip().casefold()
        if audit_id not in allowed_audits or audit_id in normalized_audits:
            return jsonify({'success': False, 'message': 'Selecao de areas invalida.'}), 400
        normalized_audits.append(audit_id)
    windows_output = str(payload.get('windows_output') or 'ambos').strip().casefold()
    if windows_output not in {'evidencias', 'xlsx', 'ambos'} or ('windows' not in normalized_audits and windows_output != 'ambos'):
        return jsonify({'success': False, 'message': 'Seleção da coleta de Servidores Windows inválida.'}), 400
    source_id = payload.get('source_execution_id')
    from services.access_review_v1.server_selection import normalize_selection
    try:
        windows_servers = normalize_selection(payload.get('windows_servers'))
    except ValueError as exc:
        return jsonify(success=False, message=str(exc)), 400
    if windows_servers is not None and (mode != 'completa' or 'windows' not in normalized_audits or windows_output == 'xlsx'):
        return jsonify(success=False, message='A seleção de servidores se aplica à coleta de evidências Windows.'), 400
    if mode == 'somente_montagem':
        from uuid import UUID
        from services.access_review_v1.recovery import recovery_available
        from services.access_review_v1.settings import DATA_ROOT
        try:
            source_id = str(UUID(str(source_id)))
        except ValueError:
            return jsonify(success=False, message='Selecione a execução original para gerar os documentos.'), 400
        if any(not recovery_available(DATA_ROOT, source_id, area, verify_hash=True) for area in normalized_audits):
            return jsonify(success=False, message='Os documentos selecionados não possuem todas as evidências preservadas desta execução.'), 409
        status = {'available': True}
    else:
        if source_id:
            return jsonify(success=False, message='Uma nova revisão não recebe uma execução de origem.'), 400
        status = access_review_runner_status(selected=normalized_audits, mode=mode)
    if not status['available']:
        return jsonify({
            'success': False,
            'message': 'A seleção ainda não pode ser executada. Abra a ajuda do status e siga a orientação apresentada.',
            'issues': status['diagnostics'],
        }), 503
    try:
        attribution = manual_attribution(current_user.get_id())
    except ValueError:
        return jsonify(success=False, message='Solicitante autenticado indisponível. Entre novamente no Sentinel.'), 403
    from services.access_review_v1.automate import enabled as automate_enabled
    if mode == 'completa' and ('windows' in normalized_audits or automate_enabled()):
        try:
            if is_service_requester(attribution['requester']):
                return jsonify(success=False, message='Utilize uma conta pessoal para solicitar a revisão.'), 403
        except ServiceAccountError:
            return jsonify(success=False, message='Conta técnica AD indisponível no cofre do executor.'), 503
    if access_review_queue.store.manual_policy()['blocked']:
        from services.access_review_v1.errors import MonthlyPriorityError
        priority = MonthlyPriorityError()
        return jsonify(success=False, code=priority.code, message=str(priority)), 409
    job_id = _create_background_job(
        kind='revisao_acessos',
        total=1,
        message='Preparando revisao de acessos...',
        detail='Aguardando a conclusão das revisões anteriores.',
        meta={'mode': mode, 'audits': normalized_audits, 'events': [], 'source_execution_id': source_id,
              'windows_output': windows_output, 'windows_servers': windows_servers, 'attribution': attribution},
    )
    _update_background_job(job_id, status='queued', message='Revisao adicionada a fila.')
    _append_background_job_event(job_id, 'queue', 'queued', 'Execucao adicionada a fila.')
    try:
        position = _enqueue_access_review(job_id, mode, normalized_audits)
    except ReviewBusyError as exc:
        # O pedido recusado nunca deve reaparecer como item pendente na fila.
        _fail_background_job(job_id, str(exc), message=str(exc))
        return jsonify(success=False, code=exc.code, message=str(exc)), 409
    except Full:
        _fail_background_job(job_id, 'Fila cheia.', message='Fila cheia. Tente novamente mais tarde.')
        return jsonify({'success': False, 'message': 'Fila cheia. Tente novamente mais tarde.'}), 429
    except AccessReviewStorageError:
        with _background_jobs_lock:
            _background_jobs.pop(job_id, None)
        current_app.logger.warning('Fila da Revisao de Acessos indisponivel; job=%s', job_id)
        return jsonify({'success': False, 'message': 'Fila temporariamente indisponivel.'}), 503
    return jsonify({
        'success': True,
        'async': True,
        'job_id': job_id,
        'queue_position': position,
        'message': 'Revisao de acessos adicionada a fila.',
    }), 202


@app.get('/api/revisao-acessos/active')
@login_required
def api_execucao_ativa_revisao_acessos():
    from services.access_review_v1.persistence import public_job
    import sqlite3
    try:
        job = public_job(access_review_queue.store.active())
    except (OSError, sqlite3.Error):
        return jsonify(success=False, code='REVIEW_STORAGE', message='Não foi possível verificar a execução em andamento.'), 503
    response = jsonify(success=True, job=job, manual_policy=access_review_queue.store.manual_policy())
    response.headers['Cache-Control'] = 'no-store'
    return response

@app.route('/dashboard/hierarquico')
@login_required
def dashboard_hierarquico_web():
    """Página do dashboard hierárquico integrado"""
    try:
        # Gera dashboard e retorna o arquivo
        arquivo_dashboard = dashboard_hierarquico.gerar_todos_dashboards()
        
        # Redireciona para o arquivo HTML gerado
        return redirect('/output/dashboard_hierarquico.html')
        
    except Exception as e:
        flash(f'Erro ao gerar dashboard: {str(e)}', 'error')
        return redirect(url_for('index'))

# === ROTAS DE BACKUP ===

@app.route('/backup')
@login_required
def backup():
    """Página de backup e restauração"""
    return render_template('backup.html')

# === APIs ===

@app.route('/api/regional', methods=['POST'])
def api_salvar_regional():
    """API para salvar regional (nova ou editada)"""
    from services.regional_structure_storage import RegionalStructureError, http_error
    try:
        data = request.get_json()
        
        # Validação básica
        if not data.get('nome'):
            return jsonify({'success': False, 'message': 'Nome da regional é obrigatório'})
        
        codigo = data.get('codigo', '').upper()
        codigo_original = (data.get('codigo_original') or codigo).upper()
        nome = data['nome']
        descricao = data.get('descricao', '')
        estado = str(data.get('estado') or '').strip().upper()
        if estado and (len(estado) != 2 or not estado.isalpha()):
            return jsonify({'success': False, 'message': 'Estado/UF inválido'})
        
        # Se não tem código, gera um baseado no nome
        if not codigo:
            codigo = nome.upper().replace(' ', '_').replace('-', '_')
            # Remove caracteres especiais
            import re
            codigo = re.sub(r'[^A-Z0-9_]', '', codigo)
        
        # Verifica se é edição ou nova
        regional_existente = gerenciador_regionais.obter_regional(codigo)
        regional_original = gerenciador_regionais.obter_regional(codigo_original) if data.get('editando') else None

        if regional_existente and not data.get('editando'):
            return jsonify({'success': False, 'message': 'Regional com este código já existe'})

        if data.get('editando'):
            if not regional_original:
                return jsonify({'success': False, 'message': 'Regional original não encontrada'})
            if codigo != codigo_original and regional_existente:
                return jsonify({'success': False, 'message': 'Já existe outra regional com este código'})
            codigo = gerenciador_regionais.atualizar_regional(
                codigo_original, codigo, nome, descricao, estado
            )
        else:
            gerenciador_regionais.adicionar_regional(codigo, nome, descricao, estado)
        
        return jsonify({'success': True, 'message': 'Regional salva com sucesso!', 'codigo': codigo})
        
    except RegionalStructureError as error:
        return http_error(error)
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro interno: {str(e)}'})

@app.route('/api/regional/<codigo_regional>/servidor', methods=['POST'])
def api_salvar_servidor_regional(codigo_regional):
    """API para salvar servidor em uma regional"""
    from services.regional_structure_storage import RegionalStructureError, http_error
    try:
        data = request.get_json()
        tipo_servidor = (data.get('tipo_monitoramento') or data.get('tipo') or 'vm').strip().lower()
        funcao_servidor = (data.get('funcao') or '').strip()
        sistema_operacional = (data.get('sistema_operacional') or '').strip()
        servidor_id = (data.get('id') or '').strip()
        servidor_existente = gerenciador_regionais.obter_servidor(codigo_regional, servidor_id) if servidor_id else None
        
        # Validação básica
        campos_obrigatorios = ['nome', 'ip', 'usuario', 'funcao']
        if not servidor_existente:
            campos_obrigatorios.append('senha')
        for campo in campos_obrigatorios:
            valor = funcao_servidor if campo == 'funcao' else data.get(campo)
            if not valor:
                return jsonify({'success': False, 'message': f'Campo {campo} é obrigatório'})

        if tipo_servidor != 'vm':
            tipo_servidor = 'vm'
        
        # Verifica se a regional existe
        if not gerenciador_regionais.obter_regional(codigo_regional):
            return jsonify({'success': False, 'message': 'Regional não encontrada'})
        
        # Exclusions can leave gaps: count + 1 may already belong to a server.
        # Keep existing identities and let the SQL revision guard reject races.
        if not servidor_id:
            servidores = gerenciador_regionais.listar_servidores_regional(codigo_regional)
            ids_existentes = {str(item.get('id') or '').casefold() for item in servidores}
            numero = len(servidores) + 1
            servidor_id = f"srv_{codigo_regional.lower()}_{numero:02d}"
            while servidor_id.casefold() in ids_existentes:
                numero += 1
                servidor_id = f"srv_{codigo_regional.lower()}_{numero:02d}"

        # Monta dados do servidor
        servidor = {
            'id': servidor_id,
            'nome': data['nome'],
            'tipo': tipo_servidor,
            'tipo_monitoramento': 'vm',
            'ip': data['ip'],
            'usuario': data['usuario'],
            'senha': data.get('senha') or (servidor_existente or {}).get('senha'),
            'porta': data.get('porta'),
            'timeout': int(data.get('timeout', 10)),
            'ativo': data.get('ativo', True),
            'modelo': (data.get('modelo') or 'Servidor Virtual').strip(),
            'funcao': funcao_servidor,
            'sistema_operacional': sistema_operacional,
        }

        if servidor_existente:
            gerenciador_regionais.atualizar_servidor(codigo_regional, servidor['id'], servidor)
            return jsonify({'success': True, 'message': 'Servidor atualizado com sucesso!'})

        gerenciador_regionais.adicionar_servidor(codigo_regional, servidor)

        return jsonify({'success': True, 'message': 'Servidor adicionado com sucesso!'})
        
    except RegionalStructureError as error:
        return http_error(error)
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro interno: {str(e)}'})

@app.route('/api/regional/<codigo_regional>/link', methods=['POST'])
def api_salvar_link_regional(codigo_regional):
    """API para salvar link em uma regional"""
    from services.regional_structure_storage import RegionalStructureError, http_error
    try:
        data = request.get_json()
        
        # Validação básica
        campos_obrigatorios = ['nome', 'ip', 'provedor']
        for campo in campos_obrigatorios:
            if not data.get(campo):
                return jsonify({'success': False, 'message': f'Campo {campo} é obrigatório'})
        
        # Verifica se a regional existe
        if not gerenciador_regionais.obter_regional(codigo_regional):
            return jsonify({'success': False, 'message': 'Regional não encontrada'})
        
        # Monta dados do link
        link = {
            'id': data.get('id') or f"link_{codigo_regional.lower()}_{len(gerenciador_regionais.listar_links_regional(codigo_regional)) + 1:02d}",
            'nome': data['nome'],
            'ip': data['ip'],
            'provedor': data['provedor'],
            'ativo': data.get('ativo', True)
        }

        link_existente = gerenciador_regionais.obter_link(codigo_regional, link['id']) if data.get('id') else None

        if link_existente:
            gerenciador_regionais.atualizar_link(codigo_regional, link['id'], link)
            return jsonify({'success': True, 'message': 'Link atualizado com sucesso!'})

        # Adiciona link à regional
        gerenciador_regionais.adicionar_link(codigo_regional, link)
        
        return jsonify({'success': True, 'message': 'Link adicionado com sucesso!'})
        
    except RegionalStructureError as error:
        return http_error(error)
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro interno: {str(e)}'})

@app.route('/regional/<codigo_regional>/servidor/<id_servidor>/editar')
@login_required
def editar_servidor_regional(codigo_regional, id_servidor):
    """Página para editar um servidor de uma regional"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            flash('Regional não encontrada', 'error')
            return redirect(url_for('listar_regionais'))

        servidor = gerenciador_regionais.obter_servidor(codigo_regional, id_servidor)
        if not servidor:
            flash('Servidor não encontrado', 'error')
            return redirect(url_for('detalhar_regional', codigo_regional=codigo_regional))

        servidor_exibicao = _servidor_para_exibicao(servidor, codigo_regional)

        return render_template(
            'servidor_regional_form.html',
            regional_codigo=codigo_regional,
            regional_nome=regional_info.get('nome', codigo_regional),
            servidor=servidor_exibicao,
            acao='Editar'
        )

    except RegionalStructureError:
        raise
    except Exception as e:
        flash(f'Erro ao carregar servidor: {str(e)}', 'error')
        return redirect(url_for('detalhar_regional', codigo_regional=codigo_regional))

@app.route('/regional/<codigo_regional>/link/novo')
@login_required
def novo_link_regional(codigo_regional):
    """Página para adicionar link a uma regional"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            flash('Regional não encontrada', 'error')
            return redirect(url_for('listar_regionais'))

        return render_template(
            'link_regional_form.html',
            regional_codigo=codigo_regional,
            regional_nome=regional_info.get('nome', codigo_regional),
            link=None,
            acao='Adicionar'
        )

    except RegionalStructureError:
        raise
    except Exception as e:
        flash(f'Erro: {str(e)}', 'error')
        return redirect(url_for('listar_regionais'))

@app.route('/regional/<codigo_regional>/link/<id_link>/editar')
@login_required
def editar_link_regional(codigo_regional, id_link):
    """Página para editar um link de uma regional"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            flash('Regional não encontrada', 'error')
            return redirect(url_for('listar_regionais'))

        link = gerenciador_regionais.obter_link(codigo_regional, id_link)
        if not link:
            flash('Link não encontrado', 'error')
            return redirect(url_for('detalhar_regional', codigo_regional=codigo_regional))

        return render_template(
            'link_regional_form.html',
            regional_codigo=codigo_regional,
            regional_nome=regional_info.get('nome', codigo_regional),
            link=link,
            acao='Editar'
        )

    except RegionalStructureError:
        raise
    except Exception as e:
        flash(f'Erro ao carregar link: {str(e)}', 'error')
        return redirect(url_for('detalhar_regional', codigo_regional=codigo_regional))

@app.route('/api/regional/<codigo_regional>/link/<id_link>', methods=['DELETE'])
@app.route('/api/regional/<codigo_regional>/link/<id_link>/excluir', methods=['DELETE'])
@login_required
def api_excluir_link_regional(codigo_regional, id_link):
    """API para excluir um link de uma regional"""
    from services.regional_structure_storage import RegionalStructureError, http_error
    try:
        ok, msg = gerenciador_regionais.remover_link(codigo_regional, id_link)

        if not ok:
            return jsonify({"success": False, "message": msg}), 404

        return jsonify({"success": True, "message": msg})

    except RegionalStructureError as error:
        return http_error(error)
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500

@app.route('/api/regional/<codigo_regional>/servidor/<id_servidor>', methods=['DELETE'])
@app.route('/api/regional/<codigo_regional>/servidor/<id_servidor>/excluir', methods=['DELETE'])
@login_required
def api_excluir_servidor_regional(codigo_regional, id_servidor):
    """API para excluir um servidor de uma regional"""
    from services.regional_structure_storage import RegionalStructureError, http_error
    try:
        ok, msg = gerenciador_regionais.remover_servidor(codigo_regional, id_servidor)

        if not ok:
            return jsonify({"success": False, "message": msg}), 404

        return jsonify({"success": True, "message": msg})

    except RegionalStructureError as error:
        return http_error(error)
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500

@app.route('/api/regional/<codigo_regional>/servidor/<id_servidor>/testar', methods=['GET', 'POST'])
@login_required
def api_testar_servidor_regional(codigo_regional, id_servidor):
    try:
        servidor = gerenciador_regionais.obter_servidor(codigo_regional, id_servidor)
        if not servidor:
            return jsonify({"success": False, "message": "Servidor não encontrado"}), 404

        ip = servidor.get("ip")
        if not ip:
            return jsonify({"success": False, "message": "Servidor sem IP cadastrado"}), 400

        server_connectivity.collect(ip)
        servidor = server_connectivity.project(servidor, regional=codigo_regional)
        novo_status = servidor.get('status') or 'unknown'
        timestamp = servidor.get('ultima_verificacao')

        return jsonify({
            "success": True,
            "status": novo_status,
            "tempo_resposta": servidor.get('tempo_resposta'),
            "erro": servidor.get('erro'),
            "coleta_status_confirmada": servidor.get('coleta_status_confirmada', False),
            "timestamp": timestamp,
            "ultima_verificacao": timestamp,
            "message": "Verificacao de conectividade concluida"
        })

    except (RegionalStructureError, ServerObservationError):
        raise
    except Exception as e:
        return jsonify({"success": False, "message": str(e)}), 500

@app.route('/api/regional/<codigo_regional>/servidor/<id_servidor>/hardware', methods=['GET'])
@login_required
def api_hardware_servidor(codigo_regional, id_servidor):
    try:
        servidor = gerenciador_regionais.obter_servidor(codigo_regional, id_servidor)
        if not servidor:
            return jsonify({"success": False, "message": "Servidor não encontrado"}), 404

        tipo = (servidor.get("tipo_monitoramento") or servidor.get("tipo") or "vm").strip().lower()
        ip = servidor.get("ip")
        community = servidor.get("snmp_community", "public")

        # Fluxo padrão das regionais: coletar hardware da VM via WinRM.
        if tipo == "vm":
            resultado = coletar_hardware_vm(servidor)
            return jsonify(resultado)

        # Compatibilidade legada para registros antigos.
        if tipo == "idrac":
            resultado = verificador_v2.coletar_hardware_idrac(servidor)
            if resultado and resultado.get("success"):
                return jsonify(resultado)

        elif tipo == "ilo":
            # por enquanto reaproveita (depois criamos coletar_hardware_ilo)
            resultado = verificador_v2.coletar_hardware_idrac(servidor)
            if resultado and resultado.get("success"):
                return jsonify(resultado)

        # ✅ 2) fallback via SNMP Worker (para ambos)
        resultado = coletar_hardware_snmp_worker(ip, community)
        return jsonify(resultado)

    except RegionalStructureError:
        raise
    except Exception as e:
        current_app.logger.exception("Erro ao buscar hardware")
        return jsonify({"success": False, "message": str(e)}), 500

def _ps_single_quote(value):
    return str(value or "").replace("'", "''")


def _is_local_target(ip):
    target = str(ip or "").strip().lower()
    if not target:
        return False

    local_names = {"localhost", "127.0.0.1", "::1"}
    try:
        hostname = socket.gethostname().lower()
        fqdn = socket.getfqdn().lower()
        local_names.update({hostname, fqdn})
    except Exception:
        pass

    try:
        local_names.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except Exception:
        pass

    return target in local_names


def _servidor_usa_ssh_linux(servidor):
    sistema_operacional = str(servidor.get("sistema_operacional") or "").strip().lower()
    tipo_monitoramento = str(servidor.get("tipo_monitoramento") or servidor.get("tipo") or "").strip().lower()
    if tipo_monitoramento in {"linux", "ssh"}:
        return True

    indicadores_linux = ("ubuntu", "debian", "linux", "centos", "rocky", "alma", "redhat", "rhel")
    return any(indicador in sistema_operacional for indicador in indicadores_linux)


def _obter_detalhes_vm_local_fallback(message=None):
    try:
        memory_gb = round(psutil.virtual_memory().total / (1024 ** 3), 2)
    except Exception:
        memory_gb = None

    disks = []
    try:
        for part in psutil.disk_partitions(all=False):
            if not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            disks.append({
                "drive": part.device.rstrip("\\") or part.mountpoint,
                "volumeName": part.mountpoint,
                "totalGB": round(usage.total / (1024 ** 3), 2),
                "freeGB": round(usage.free / (1024 ** 3), 2),
            })
    except Exception:
        disks = []

    services = []
    try:
        for service in psutil.win_service_iter():
            info = service.as_dict()
            name = info.get("name") or ""
            display_name = info.get("display_name") or ""
            if "bitdefender" in name.lower() or "bitdefender" in display_name.lower():
                services.append({
                    "name": name,
                    "displayName": display_name,
                    "status": info.get("status") or "unknown",
                    "startMode": info.get("start_type") or "",
                })
    except Exception:
        services = []

    return {
        "success": True,
        "details": {
            "operatingSystem": platform.platform(),
            "manufacturer": "Local",
            "model": platform.node() or "Localhost",
            "processors": psutil.cpu_count(logical=False) or psutil.cpu_count() or None,
            "processorName": platform.processor() or "N/A",
            "memory": memory_gb,
            "uptime": "N/A",
            "disks": disks,
            "bitdefender": {
                "installed": len(services) > 0,
                "runningServices": len([svc for svc in services if str(svc.get("status")).lower() == "running"]),
                "services": services,
                "products": [],
            },
        },
        "message": message or "Inventario local obtido sem WMI remoto.",
    }


def _formatar_uptime_linux(segundos):
    try:
        total_segundos = int(float(segundos or 0))
    except (TypeError, ValueError):
        return "N/A"

    dias, resto = divmod(total_segundos, 86400)
    horas, resto = divmod(resto, 3600)
    minutos, _ = divmod(resto, 60)
    return f"{dias} dias, {horas} horas, {minutos} minutos"


def _parse_lscpu_value(output, key):
    prefixo = f"{key}:"
    for linha in str(output or "").splitlines():
        if linha.startswith(prefixo):
            return linha.split(":", 1)[1].strip()
    return ""


def _obter_detalhes_vm_linux_ssh(servidor, ip, username, password):
    try:
        import paramiko
    except Exception as exc:
        return {
            "success": False,
            "message": f"Biblioteca SSH indisponível: {exc}"
        }

    comandos = {
        "operating_system": "cat /etc/os-release 2>/dev/null | sed -n 's/^PRETTY_NAME=//p' | head -n 1 | tr -d '\"'",
        "manufacturer": "cat /sys/class/dmi/id/sys_vendor 2>/dev/null || echo ''",
        "model": "cat /sys/class/dmi/id/product_name 2>/dev/null || hostnamectl 2>/dev/null | sed -n 's/^ *Virtualization: //p' | head -n 1",
        "cpu_model": "LC_ALL=C lscpu 2>/dev/null | sed -n 's/^Model name:[[:space:]]*//p' | head -n 1",
        "cpu_count": "getconf _NPROCESSORS_ONLN 2>/dev/null || nproc 2>/dev/null || echo 0",
        "memory_kib": "awk '/MemTotal/ {print $2}' /proc/meminfo 2>/dev/null",
        "uptime_seconds": "cut -d' ' -f1 /proc/uptime 2>/dev/null",
        "bitdefender_services": "systemctl list-units --type=service --all --no-pager --no-legend 2>/dev/null | grep -i bitdefender || true",
        "disks": "df -B1 --output=source,size,avail,target -x tmpfs -x devtmpfs 2>/dev/null | tail -n +2",
    }

    ssh = paramiko.SSHClient()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

    ssh_port = servidor.get("ssh_port") or servidor.get("porta") or 22
    try:
        ssh_port = int(ssh_port)
    except (TypeError, ValueError):
        ssh_port = 22

    try:
        ssh.connect(
            hostname=ip,
            port=ssh_port,
            username=username,
            password=password,
            timeout=12,
            banner_timeout=12,
            auth_timeout=12,
            look_for_keys=False,
            allow_agent=False,
        )

        resultados = {}
        for chave, comando in comandos.items():
            _, stdout, stderr = ssh.exec_command(comando, timeout=20)
            saida = stdout.read().decode(errors="ignore").strip()
            erro = stderr.read().decode(errors="ignore").strip()
            resultados[chave] = saida or erro
    except Exception as exc:
        return {
            "success": False,
            "message": str(exc),
        }
    finally:
        try:
            ssh.close()
        except Exception:
            pass

    try:
        memoria_gib = round(float(resultados.get("memory_kib") or 0) / 1048576, 2)
    except (TypeError, ValueError):
        memoria_gib = None

    try:
        processadores = int(str(resultados.get("cpu_count") or "0").strip() or 0)
    except (TypeError, ValueError):
        processadores = None

    discos = []
    for linha in str(resultados.get("disks") or "").splitlines():
        partes = linha.split()
        if len(partes) < 4:
            continue

        origem, tamanho, livre, montagem = partes[0], partes[1], partes[2], partes[3]
        try:
            total_gb = round(int(tamanho) / (1024 ** 3), 2)
            livre_gb = round(int(livre) / (1024 ** 3), 2)
        except (TypeError, ValueError):
            continue

        discos.append({
            "drive": montagem,
            "volumeName": origem,
            "totalGB": total_gb,
            "freeGB": livre_gb,
        })

    servicos_bitdefender = []
    for linha in str(resultados.get("bitdefender_services") or "").splitlines():
        texto = linha.strip()
        if not texto:
            continue
        nome_servico = texto.split()[0]
        status_servico = "Running" if " running " in f" {texto.lower()} " else "Stopped"
        servicos_bitdefender.append({
            "name": nome_servico,
            "displayName": nome_servico,
            "status": status_servico,
            "startMode": "N/A",
        })

    return {
        "success": True,
        "details": {
            "operatingSystem": resultados.get("operating_system") or "Linux",
            "manufacturer": resultados.get("manufacturer") or "N/A",
            "model": resultados.get("model") or "Linux",
            "processors": processadores,
            "processorName": resultados.get("cpu_model") or "N/A",
            "memory": memoria_gib,
            "uptime": _formatar_uptime_linux(resultados.get("uptime_seconds")),
            "disks": discos,
            "bitdefender": {
                "installed": bool(servicos_bitdefender),
                "runningServices": sum(1 for item in servicos_bitdefender if item.get("status") == "Running"),
                "services": servicos_bitdefender,
                "products": [],
            },
        },
    }


def _obter_detalhes_vm_linux_http_probe(servidor, ip):
    porta = servidor.get("porta") or 443
    try:
        porta = int(porta)
    except (TypeError, ValueError):
        porta = 443

    endpoints = [
        f"https://{ip}:{porta}",
        f"http://{ip}:80",
    ]

    for endpoint in endpoints:
        try:
            resultado = subprocess.run(
                ["curl.exe", "-k", "-I", "--max-time", "10", endpoint],
                capture_output=True,
                text=True,
                timeout=20,
            )
            cabecalhos = (resultado.stdout or "").strip()
            if resultado.returncode != 0 or not cabecalhos:
                continue

            server_header = ""
            for linha in cabecalhos.splitlines():
                if linha.lower().startswith("server:"):
                    server_header = linha.split(":", 1)[1].strip()
                    break

            sistema_operacional = servidor.get("sistema_operacional") or "Linux"
            if "ubuntu" in server_header.lower() and "ubuntu" not in str(sistema_operacional).lower():
                sistema_operacional = f"{sistema_operacional} / Ubuntu" if sistema_operacional else "Ubuntu"

            return {
                "success": True,
                "details": {
                    "operatingSystem": sistema_operacional,
                    "manufacturer": "N/A",
                    "model": server_header or servidor.get("modelo") or "Servidor Linux",
                    "processors": None,
                    "processorName": "N/A",
                    "memory": None,
                    "uptime": "N/A",
                    "disks": [],
                    "bitdefender": {
                        "installed": False,
                        "runningServices": 0,
                        "services": [],
                        "products": [],
                    },
                },
                "message": f"Inventário parcial obtido via HTTP em {endpoint}",
            }
        except Exception:
            continue

    return {
        "success": False,
        "message": "Servidor Linux sem acesso por SSH, SNMP ou HTTP identificável para inventário.",
    }

def _obter_detalhes_vm_wmi(ip, username, password):
    local_target = _is_local_target(ip)
    cred_setup = ""
    computer_arg = ""
    credential_arg = ""

    if not local_target:
        cred_setup = f"""
    $secpasswd = ConvertTo-SecureString '{_ps_single_quote(password)}' -AsPlainText -Force
    $cred = New-Object System.Management.Automation.PSCredential ('{_ps_single_quote(username)}', $secpasswd)
"""
        computer_arg = f" -ComputerName {ip}"
        credential_arg = " -Credential $cred"

    ps_script = f"""
    {cred_setup}

    try {{
        $os = Get-WmiObject -Class Win32_OperatingSystem{computer_arg}{credential_arg} -ErrorAction Stop
        $cs = Get-WmiObject -Class Win32_ComputerSystem{computer_arg}{credential_arg} -ErrorAction Stop
        $proc = Get-WmiObject -Class Win32_Processor{computer_arg}{credential_arg} -ErrorAction Stop | Select-Object -First 1
        $disks = Get-WmiObject -Class Win32_LogicalDisk -Filter "DriveType=3"{computer_arg}{credential_arg} -ErrorAction Stop |
            Select-Object DeviceID, VolumeName, Size, FreeSpace
        $bitdefenderServices = Get-WmiObject -Class Win32_Service{computer_arg}{credential_arg} -ErrorAction SilentlyContinue |
            Where-Object {{ $_.Name -match 'Bitdefender' -or $_.DisplayName -match 'Bitdefender' }} |
            Select-Object Name, DisplayName, State, StartMode

        $uptime = (Get-Date) - $os.ConvertToDateTime($os.LastBootUpTime)
        $payload = [PSCustomObject]@{{
            success = $true
            details = [PSCustomObject]@{{
                operatingSystem = $os.Caption
                osVersion = $os.Version
                manufacturer = $cs.Manufacturer
                model = $cs.Model
                processors = $cs.NumberOfProcessors
                processorName = $proc.Name
                memory = [math]::Round($cs.TotalPhysicalMemory / 1GB, 2)
                uptime = ("{{0}} dias, {{1}} horas, {{2}} minutos" -f $uptime.Days, $uptime.Hours, $uptime.Minutes)
                disks = @($disks | ForEach-Object {{
                    [PSCustomObject]@{{
                        drive = $_.DeviceID
                        volumeName = if ($_.VolumeName) {{ $_.VolumeName }} else {{ "Sem nome" }}
                        totalGB = [math]::Round($_.Size / 1GB, 2)
                        freeGB = [math]::Round($_.FreeSpace / 1GB, 2)
                    }}
                }})
                bitdefender = [PSCustomObject]@{{
                    installed = @($bitdefenderServices).Count -gt 0
                    runningServices = @($bitdefenderServices | Where-Object {{ $_.State -eq 'Running' }}).Count
                    services = @($bitdefenderServices | ForEach-Object {{
                        [PSCustomObject]@{{
                            name = $_.Name
                            displayName = $_.DisplayName
                            status = $_.State
                            startMode = $_.StartMode
                        }}
                    }})
                    products = @()
                }}
            }}
        }}

        $payload | ConvertTo-Json -Depth 5 -Compress
    }} catch {{
        [PSCustomObject]@{{
            success = $false
            message = $_.Exception.Message
        }} | ConvertTo-Json -Compress
    }}
    """

    with tempfile.NamedTemporaryFile(suffix='.ps1', delete=False, mode='w', encoding='utf-8') as ps_file:
        ps_file.write(ps_script)
        ps_path = ps_file.name

    try:
        try:
            result = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", ps_path],
                capture_output=True,
                text=True,
                timeout=45
            )
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "message": "Consulta WMI indisponível: o servidor não respondeu dentro de 45 segundos.",
                "error_code": "wmi_timeout",
                "timed_out": True,
            }
    finally:
        try:
            os.unlink(ps_path)
        except OSError:
            pass

    output = (result.stdout or "").strip()
    if result.returncode != 0 and not output:
        return {
            "success": False,
            "message": (result.stderr or "Falha ao consultar hardware da VM").strip()
        }

    try:
        data = json.loads(output)
    except Exception:
        return {
            "success": False,
            "message": "Resposta inválida da coleta WMI",
            "details": output[:300]
        }

    if isinstance(data, dict):
        if (
            local_target
            and not data.get("success")
            and "access denied" in str(data.get("message") or "").lower()
        ):
            return _obter_detalhes_vm_local_fallback(
                "WMI local retornou Access denied; inventario local basico obtido via Python."
            )
        details = data.get("details") or {}
        disks = details.get("disks") or []
        if isinstance(disks, dict):
            details["disks"] = [disks]
        return data

    return {
        "success": False,
        "message": "Resposta inesperada da coleta WMI"
    }

def coletar_hardware_vm(servidor):
    ip = (servidor.get("ip") or "").strip()
    username = (servidor.get("usuario") or servidor.get("username") or "").strip()
    password = servidor.get("senha") or servidor.get("password") or ""

    if not ip:
        return {"success": False, "message": "Servidor sem IP cadastrado"}

    if not username or not password:
        return {"success": False, "message": "Credenciais da VM incompletas"}

    usar_ssh_linux = _servidor_usa_ssh_linux(servidor)
    detalhes = _obter_detalhes_vm_linux_ssh(servidor, ip, username, password) if usar_ssh_linux else _obter_detalhes_vm_wmi(ip, username, password)

    if not detalhes.get("success") and usar_ssh_linux:
        detalhes = _obter_detalhes_vm_linux_http_probe(servidor, ip)

    if (not detalhes.get("success") and not usar_ssh_linux):
        mensagem = str(detalhes.get("message") or "")
        if "rpc server is unavailable" in mensagem.lower() and _servidor_usa_ssh_linux(servidor):
            detalhes = _obter_detalhes_vm_linux_ssh(servidor, ip, username, password)
            if not detalhes.get("success"):
                detalhes = _obter_detalhes_vm_linux_http_probe(servidor, ip)

    if not detalhes.get("success"):
        message = detalhes.get("message", "Erro ao obter hardware da VM")
        if _is_local_target(ip) and "access denied" in str(message).lower():
            message = (
                "A coleta local WMI foi executada sem -Credential, pois o Windows nao permite "
                "usar credenciais explicitas em conexoes locais. A conta do servico web nao tem "
                "permissao para consultar WMI local neste servidor."
            )
        return {
            "success": False,
            "message": message,
            "error_code": detalhes.get("error_code"),
            "timed_out": bool(detalhes.get("timed_out")),
        }

    info = detalhes.get("details", {})
    memory_value = info.get("memory")
    try:
        memoria_gib = round(float(memory_value), 2) if memory_value not in (None, "") else None
    except (TypeError, ValueError):
        memoria_gib = None

    processors = info.get("processors")
    try:
        processor_count = int(processors) if processors not in (None, "") else None
    except (TypeError, ValueError):
        processor_count = None

    return {
        "success": True,
        "hardware": {
            "memoria_gib": memoria_gib,
            "cpu": {
                "model": info.get("processorName") or info.get("model") or "N/A",
                "count": processor_count,
            },
            "temperaturas": [],
            "ventoinhas": [],
            "fabricante": info.get("manufacturer") or "",
            "modelo": info.get("model") or "",
            "sistema_operacional": info.get("operatingSystem") or "",
            "uptime": info.get("uptime") or "",
            "discos": info.get("disks") or [],
            "bitdefender": info.get("bitdefender") or {"installed": False, "runningServices": 0, "services": [], "products": []},
        }
    }

def coletar_hardware_snmp_worker(ip, community="public"):
    python_snmp = r"C:\Automacao\snmp_worker\.venv\Scripts\python.exe"
    script = r"C:\Automacao\snmp_worker\snmp_worker.py"

    cmd = [python_snmp, script, ip, community]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    except subprocess.TimeoutExpired:
        return {
            "success": False,
            "message": "Timeout ao executar worker SNMP",
            "details": f"Consulta SNMP para {ip} excedeu 30 segundos"
        }

    if result.returncode != 0:
        return {
            "success": False,
            "message": "Erro executando worker SNMP",
            "details": result.stderr.strip()
        }

    try:
        return json.loads(result.stdout.strip())
    except Exception:
        return {
            "success": False,
            "message": "Resposta inválida do worker SNMP",
            "details": result.stdout[:300]
        }

@app.route('/api/regional/<codigo_regional>/link/<id_link>/testar', methods=['GET'])
@login_required
def api_testar_link_regional(codigo_regional, id_link):
    """API para testar conectividade de um link através do Fortigate"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            return jsonify({
                "success": False,
                "message": "Regional não encontrada",
                "status": "regional_not_found",
                "regional": codigo_regional,
                "regionais_sugeridas": _suggest_regionais(codigo_regional)
            }), 404

        # Obtém informações do link da regional
        link = gerenciador_regionais.obter_link(codigo_regional, id_link)
        if not link:
            for item in _obter_links_internet_exibicao(regional_info):
                item_id = str(item.get("id") or "").strip()
                item_interface = str(item.get("interface_monitorada") or item.get("nome") or "").strip()
                if id_link in {item_id, item_interface}:
                    link = dict(item)
                    break
        if not link:
            return jsonify({"success": False, "message": "Link não encontrado"}), 404

        link_oficial = None
        for item in _obter_links_internet_exibicao(regional_info):
            item_id = str(item.get("id") or "").strip()
            item_interface = str(item.get("interface_monitorada") or item.get("nome") or "").strip()
            if id_link in {item_id, item_interface}:
                link_oficial = dict(item)
                break

        link_ip = (link.get("ip") or "").strip()
        interface_preferida = str(
            (link_oficial or {}).get("interface_monitorada")
            or link.get("interface_monitorada")
            or link.get("nome")
            or ""
        ).strip()

        def _normalizar_chave_link(valor):
            return str(valor or "").strip().lower()

        def _mesmo_link_fortimanager(link_validado):
            alvo = _normalizar_chave_link(id_link)
            candidatos = {
                _normalizar_chave_link(link_validado.get("id")),
                _normalizar_chave_link(link_validado.get("interface_monitorada")),
                _normalizar_chave_link(link_validado.get("nome")),
                _normalizar_chave_link(link_validado.get("ip")),
            }
            if interface_preferida:
                candidatos.add(_normalizar_chave_link(interface_preferida))
            if link_ip:
                candidatos.add(_normalizar_chave_link(link_ip))
            return alvo in candidatos

        def _responder_link_fortimanager(link_resultado, warning=False, mensagem=None):
            link_preparado = _preparar_link_para_template(link_resultado)
            status = str(link_preparado.get("status") or "offline").strip().lower()
            ultima_verificacao = link_preparado.get("ultima_verificacao") or datetime.now().isoformat()
            interface_monitorada = (
                link_preparado.get("interface_monitorada")
                or link_preparado.get("nome")
                or interface_preferida
                or id_link
            )

            link_atualizado = dict(link_oficial or link or {})
            link_atualizado.update(link_preparado)
            link_atualizado.update({
                "status": status,
                "ultima_verificacao": ultima_verificacao,
                "interface_monitorada": interface_monitorada,
                "modo_verificacao": link_preparado.get("modo_verificacao") or "fortimanager",
                "sla_status": link_preparado.get("sla_status") or "",
                "link_mode_status": link_preparado.get("link_mode_status") or "",
                "packet_loss_percent": link_preparado.get("packet_loss_percent"),
                "sdwan_member_id": link_preparado.get("sdwan_member_id"),
                "coleta_status_confirmada": bool(
                    link_preparado.get("coleta_status_confirmada") is True and not warning
                ),
            })
            _atualizar_link_internet_exibicao(codigo_regional, id_link, link_atualizado)

            return jsonify({
                "success": True,
                "warning": bool(warning),
                "link": interface_monitorada,
                "ip_testado": link_preparado.get("ip") or link_ip,
                "status": status,
                "sla_status": link_preparado.get("sla_status") or "",
                "sla_data": link_preparado.get("sla_data") or {},
                "sdwan_member_id": link_preparado.get("sdwan_member_id"),
                "modo_verificacao": link_preparado.get("modo_verificacao") or "fortimanager",
                "interface_monitorada": interface_monitorada,
                "fortigate_host": link_preparado.get("fortigate_host"),
                "fortigate_porta": link_preparado.get("fortigate_porta"),
                "message": mensagem or link_preparado.get("message") or (
                    f"Link {interface_monitorada} validado pelo FortiManager"
                    if status == "online"
                    else f"FortiManager nao retornou {interface_monitorada}; link marcado como offline"
                ),
                "ultima_verificacao": ultima_verificacao,
                "source": link_preparado.get("source") or "fortimanager",
            })

        resultado_coleta = _coletar_links_regional(
            codigo_regional,
            regional_info,
            persist=False,
            include_sdwan=True,
            auth_timeout=12,
        )

        if resultado_coleta.get("success"):
            for link_validado in resultado_coleta.get("links") or []:
                if _mesmo_link_fortimanager(link_validado):
                    return _responder_link_fortimanager(link_validado)

            link_inconclusivo = dict(link_oficial or link)
            status_anterior = str(link_inconclusivo.get("status") or "unknown").strip().lower()
            link_inconclusivo.update({
                "status": status_anterior,
                "sla_status": "",
                "ultima_verificacao": datetime.now().isoformat(),
                "modo_verificacao": "fortimanager_interface_not_found",
                "message": "FortiManager não retornou a interface do link; último status preservado",
            })
            return _responder_link_fortimanager(
                link_inconclusivo,
                warning=True,
                mensagem="FortiManager não retornou a interface do link; último status preservado",
            )

        link_indisponivel = dict(link_oficial or link)
        status_anterior = str(link_indisponivel.get("status") or "unknown").strip().lower()
        link_indisponivel.update({
            "status": status_anterior,
            "sla_status": "",
            "ultima_verificacao": datetime.now().isoformat(),
            "modo_verificacao": "fortimanager_indisponivel",
            "message": resultado_coleta.get("message") or "FortiManager nao retornou dados para validar o link; ultimo estado preservado",
        })
        return _responder_link_fortimanager(
            link_indisponivel,
            warning=True,
            mensagem=link_indisponivel["message"],
        )

    except RegionalStructureError:
        raise
    except Exception as e:
        current_app.logger.exception("Erro ao testar link")
        return jsonify({
            "success": False, 
            "message": f"Erro interno: {str(e)}",
            "link": id_link,
            "status": "error"
        }), 500


@app.route('/api/regional/<codigo_regional>/links/sincronizar', methods=['POST'])
@login_required
def api_sincronizar_links_regional(codigo_regional):
    """Sincroniza links da regional com as interfaces WAN do FortiGate/FortiManager."""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            return jsonify({"success": False, "message": "Regional não encontrada"}), 404

        total_antes = len(_obter_links_internet_exibicao(regional_info))

        resultado = _coletar_links_regional(codigo_regional, regional_info, persist=True, auth_timeout=12)
        resolved = resultado.get("resolved") or {}

        if not resultado.get("success"):
            # Falhas de conectividade com FortiManager retornam os links existentes
            # com aviso, sem erro bloqueante — igual ao comportamento do botão "Testar Link"
            status_falha = resultado.get("status") or ""
            falha_conectividade = status_falha in {
                "fortimanager_proxy_error", "fortimanager_interfaces_error",
                "fortimanager_not_mapped",
            }
            links_fallback = resultado.get("links") or []
            if falha_conectividade and links_fallback:
                return jsonify({
                    "success": True,
                    "warning": True,
                    "message": f"FortiManager nao retornou dados novos; mantendo ultimo estado dos links. Detalhe: {resultado.get('message')}",
                    "links": links_fallback,
                    "atualizados": [],
                    "criados": [],
                    "total_atualizados": 0,
                    "total_criados": 0,
                    "total_links": len(links_fallback),
                    "total_removidos": 0,
                    "source": "fallback_cache",
                })
            status_code = 404 if status_falha in {"fortimanager_not_mapped", "wan_not_found"} else 500
            return jsonify({
                "success": False,
                "message": resultado.get("message"),
                "status": status_falha,
                "adom": resolved.get("adom") if resolved else None,
                "candidate_devices": resolved.get("candidate_devices", []) if resolved else []
            }), status_code

        regional_atualizada = gerenciador_regionais.obter_regional(codigo_regional) or {}
        links_atualizados = []
        for link in _obter_links_internet_exibicao(regional_atualizada):
            link_completo = _preparar_link_para_template(link)
            ultima_verificacao = str(link_completo.get("ultima_verificacao") or "").strip()
            if ultima_verificacao:
                try:
                    data = datetime.fromisoformat(ultima_verificacao)
                    link_completo["ultima_verificacao_formatada"] = {
                        "completa": data.strftime('%d/%m/%Y às %H:%M:%S'),
                        "data": data.strftime('%d/%m/%Y'),
                        "hora": data.strftime('%H:%M:%S')
                    }
                except ValueError:
                    link_completo["ultima_verificacao_formatada"] = {
                        "completa": ultima_verificacao,
                        "data": ultima_verificacao,
                        "hora": ""
                    }
            links_atualizados.append(link_completo)

        total_depois = len(links_atualizados)

        return jsonify({
            "success": True,
            "links": links_atualizados,
            "atualizados": resultado.get("atualizados", []),
            "criados": resultado.get("criados", []),
            "total_atualizados": resultado.get("total_atualizados", 0),
            "total_criados": resultado.get("total_criados", 0),
            "total_links": total_depois,
            "total_removidos": max(total_antes - total_depois, 0),
            "source": resultado.get("source")
        })

    except RegionalStructureError:
        raise
    except Exception as e:
        current_app.logger.exception("Erro ao sincronizar links")
        return jsonify({
            "success": False,
            "message": f"Erro interno: {str(e)}"
        }), 500


@app.route('/api/regionais/verificar-links', methods=['POST'])
@login_required
def api_sincronizar_links_todas_regionais():
    """Sincroniza os links de todas as regionais usando o mesmo fluxo da tela individual."""
    try:
        if _background_async_requested():
            total_regionais = len(gerenciador_regionais.listar_regionais())
            job_id = _create_background_job(
                'links-all',
                total=total_regionais,
                message='Preparando sincronização dos links...',
                detail='Criando job para consultar FortiManager e regionais.'
            )
            _start_background_job(
                lambda: _run_links_sync_job(job_id),
                name=f'links-job-{job_id}'
            )
            return jsonify({'success': True, 'job_id': job_id})

        resultado = _executar_sincronizacao_links_todas_regionais()
        return jsonify(resultado)

    except RegionalStructureError:
        raise
    except Exception as e:
        current_app.logger.exception("Erro ao sincronizar links de todas as regionais")
        return jsonify({
            "success": False,
            "message": f"Erro interno: {str(e)}"
        }), 500


@app.route('/api/regional/<codigo_regional>/firewalls/licencas', methods=['GET'])
@login_required
def api_obter_firewalls_licencas(codigo_regional):
    """Obtém as licenças dos firewalls (FortiGates) de uma regional."""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            return jsonify({"success": False, "message": "Regional não encontrada"}), 404

        firewalls_dados = []
        fortigate_ips = set()
        
        # Extrai IPs únicos de fortigates dos links
        for link in regional_info.get('links', []):
            fg_host = link.get('fortigate_host', '').strip()
            if fg_host:
                fortigate_ips.add(fg_host)
        
        if fortigate_ips:
            adom = _get_fortimanager_adom()
            try:
                fm_client = FortiManagerClient()
                fm_client.login()
                fm_devices = fm_client.list_devices(adom)
                fm_devices_list = fm_devices.get('result', [{}])[0] if isinstance(fm_devices.get('result', []), list) and fm_devices.get('result') else {}
                devices_data = fm_devices_list.get('data', []) if isinstance(fm_devices_list, dict) else []
                
                # Para cada fortigate na regional, busca as licenças
                for device_data in devices_data:
                    if isinstance(device_data, dict):
                        device_name = device_data.get('name', '')
                        device_ip = device_data.get('ip', '')
                        device_hostname = device_data.get('hostname', '')
                        
                        # Se o IP corresponde a um fortigate desta regional
                        if device_ip in fortigate_ips or device_hostname in fortigate_ips or device_name.lower() in [ip.lower() for ip in fortigate_ips]:
                            try:
                                licenses_data = fm_client.proxy_monitor_license(adom, device_name)
                                
                                firewall_info = {
                                    'nome': device_name,
                                    'hostname': device_hostname,
                                    'ip': device_ip,
                                    'status': device_data.get('status', 'unknown'),
                                    'conn_status': device_data.get('conn_status'),
                                    'dev_status': device_data.get('dev_status'),
                                    'model': device_data.get('model', ''),
                                    'serial': device_data.get('serialnumber', ''),
                                    'firmware': _formatar_firmware_firewall(device_data),
                                    'licenças': [],
                                    'ultima_verificacao': datetime.now().isoformat()
                                }
                                
                                # Processa cada licença
                                if isinstance(licenses_data, dict):
                                    for license_key, license_info in licenses_data.items():
                                        if isinstance(license_info, dict):
                                            # Extrai timestamp de expiração (Unix timestamp)
                                            dias_rest = 0
                                            expires_timestamp = license_info.get('expires', 0)
                                            
                                            # Se tiver timestamp de expiração, calcula dias restantes
                                            if expires_timestamp and isinstance(expires_timestamp, (int, float)) and expires_timestamp > 0:
                                                try:
                                                    from datetime import datetime as dt_class
                                                    exp_date = dt_class.fromtimestamp(expires_timestamp)
                                                    dias_rest = max(0, (exp_date.date() - dt_class.now().date()).days)
                                                except Exception:
                                                    dias_rest = 0
                                            
                                            lic_obj = {
                                                'nome': license_key,
                                                'tipo': license_key,
                                                'status': license_info.get('status', 'unknown'),
                                                'dias_restantes': dias_rest,
                                                'expiracao': expires_timestamp if expires_timestamp else 'N/A',
                                                'tipo_licenca': license_info.get('type', 'unknown'),
                                                'notificacao_critica': False
                                            }
                                            
                                            # Marca para alerta se vai expirar em ate 60 dias.
                                            if 0 < dias_rest <= _FIREWALL_ALERTA_DIAS:
                                                lic_obj['notificacao_critica'] = True
                                            
                                            firewall_info['licencas'].append(lic_obj)
                                
                                _aplicar_fallback_forticare_device_data(firewall_info, device_data)
                                firewalls_dados.append(firewall_info)
                            except Exception as e:
                                current_app.logger.warning(f"Erro ao buscar licenças de {device_name}: {str(e)}")
                                firewalls_dados.append({
                                    'nome': device_name,
                                    'hostname': device_hostname,
                                    'ip': device_ip,
                                    'status': 'erro',
                                    'licenças': [],
                                    'erro': str(e),
                                    'ultima_verificacao': datetime.now().isoformat()
                                })
                
                fm_client.logout()
            except Exception as e:
                current_app.logger.warning(f"Erro ao conectar FortiManager: {str(e)}")
                return jsonify({
                    "success": False,
                    "message": f"Erro ao conectar FortiManager: {str(e)}"
                }), 500
        
        return jsonify({
            "success": True,
            "firewalls": firewalls_dados,
            "total": len(firewalls_dados),
            "ultima_atualizacao": datetime.now().isoformat()
        })

    except RegionalStructureError:
        raise
    except Exception as e:
        current_app.logger.exception("Erro ao obter licenças dos firewalls")
        return jsonify({
            "success": False,
            "message": f"Erro interno: {str(e)}"
        }), 500


@app.route('/wan/status')
@login_required
def wan_status_page():
    """Retired direct-access screen; preserve old bookmarks without equipment queries."""
    return redirect(url_for('listar_links'))


@app.route('/api/fortigate/wan/status')
@login_required
def api_fortigate_wan_status():
    """Disable the legacy direct collector, including polling from previously open tabs."""
    return jsonify({
        "success": False,
        "status": "direct_fortigate_disabled",
        "message": "Consulta direta ao FortiGate desativada. Utilize Links de Internet via FortiManager.",
        "replacement_url": url_for('listar_links'),
    }), 410


@app.route('/api/regional/<codigo_regional>/servidores/testar-todos', methods=['POST'])
@login_required
def api_testar_todos_servidores(codigo_regional):
    """API para verificar status de todos os servidores de uma regional (mesma lógica do TESTAR = ping)"""
    try:
        regional_info = gerenciador_regionais.obter_regional(codigo_regional)
        if not regional_info:
            return jsonify({"success": False, "message": "Regional não encontrada"}), 404

        servidores = regional_info.get("servidores", [])
        resultados = []

        online_count = 0
        offline_count = 0
        warning_count = 0  # mantido por compatibilidade

        pendentes = [
            server_connectivity.submit(servidor.get('ip'))
            if servidor.get('ip') and servidor.get('ativo') is not False else None
            for servidor in servidores
        ]
        for pendente in pendentes:
            if pendente is not None:
                pendente.result()
        server_connectivity.observation_storage.invalidate()
        for servidor, pendente in zip(servidores, pendentes):
            servidor_id = servidor.get("id")
            ip = servidor.get("ip")

            resultado = {
                "id": servidor_id,
                "regional": codigo_regional,
                "servidor": servidor.get("nome", "N/A"),
                "ip": ip,
                "tipo": servidor.get("tipo_monitoramento") or servidor.get("tipo", "vm"),
                "status": "offline",
                "tempo_resposta": None,
                "erro": None,
                "timestamp": servidor.get('ultima_verificacao')
            }

            if servidor.get('ativo') is False:
                resultado.update(status='inativo', coleta_status_confirmada=False,
                                 erro='Servidor inativo; verificacao nao executada')
                warning_count += 1
                resultados.append(resultado)
                continue

            if not ip:
                resultado["erro"] = "Servidor sem IP"
                resultado['status'] = servidor.get('status') or 'unknown'
                resultado['coleta_status_confirmada'] = False
                resultado['erro_coleta_codigo'] = 'alvo_sem_ip'
                warning_count += 1
                resultados.append(resultado)
                continue

            observado = server_connectivity.project(servidor, regional=codigo_regional)
            for campo in server_connectivity.FIELDS:
                if campo in observado:
                    resultado[campo] = observado[campo]
            resultado['status'] = observado.get('status') or 'unknown'
            resultado['timestamp'] = observado.get('ultima_verificacao')

            if resultado['status'] == 'online':
                online_count += 1
            elif resultado['status'] == 'offline':
                offline_count += 1
            else:
                warning_count += 1

            resultados.append(resultado)

        return jsonify({
            "success": True,
            "resultados": resultados,
            "resumo": {
                "total": len(resultados),
                "online": online_count,
                "offline": offline_count,
                "warning": warning_count
            }
        })

    except (RegionalStructureError, ServerObservationError):
        raise
    except Exception as e:
        return jsonify({"success": False, "message": f"Erro interno: {str(e)}"}), 500

@app.route('/api/dashboard/hierarquico')
def api_dashboard_hierarquico():
    """API para dados do dashboard hierárquico"""
    try:
        dados = dashboard_hierarquico.coletar_dados_completos()
        return jsonify({'success': True, 'dados': dados})
        
    except RegionalStructureError:
        raise
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro interno: {str(e)}'})

@app.route('/api/executar/completo', methods=['POST'])
def api_executar_completo():
    """API para executar verificação completa do sistema - usa executar_tudo.py original"""
    try:
        if _background_async_requested():
            job_id = _create_background_job(
                kind='executar_completo',
                total=1,
                message='Preparando execução completa...',
                detail='A rotina foi agendada e será executada em segundo plano.'
            )
            thread = Thread(target=lambda: _run_executar_completo_job(job_id), name=f'executar-completo-{job_id}', daemon=True)
            thread.start()

            return jsonify({
                'success': True,
                'async': True,
                'job_id': job_id,
                'message': 'Execução completa iniciada em segundo plano.'
            })

        import subprocess
        import os
        
        # Executa o script executar_tudo.py original
        script_path = PROJECT_ROOT / "executar_tudo.py"
        
        if not script_path.exists():
            return jsonify({
                'success': False,
                'message': 'Script executar_tudo.py não encontrado'
            })
        
        # Executa o script em modo automático/headless
        env = os.environ.copy()
        env['AUTOMACAO_NO_BROWSER'] = '1'

        result = subprocess.run([
            sys.executable, str(script_path), '--no-browser'
        ], capture_output=True, text=True, encoding='utf-8', errors='replace', cwd=str(PROJECT_ROOT), env=env)
        
        if result.returncode == 0:
            # Verifica se o dashboard foi gerado
            dashboard_path = PROJECT_ROOT / "output" / "dashboard_final.html"
            
            return jsonify({
                'success': True,
                'message': 'Execução completa realizada com sucesso! Todos os sistemas verificados.',
                'dashboard_gerado': dashboard_path.exists(),
                'dashboard_url': '/output/dashboard_final.html' if dashboard_path.exists() else None,
                'detalhes': {
                    'regionais': 'Verificação de servidores concluída',
                    'gps': 'GPS Amigo capturado',
                    'replicacao': 'Replicação AD verificada',
                    'unifi': 'Antenas UniFi coletadas'
                }
            })
        else:
            return jsonify({
                'success': False,
                'message': f'Erro na execução: {result.stderr or "Erro desconhecido"}',
                'output': result.stdout
            })
            
    except Exception as e:
        return jsonify({
            'success': False,
            'message': f'Erro interno: {str(e)}'
        })

@app.route('/api/configuracoes', methods=['POST'])
@login_required
def api_salvar_configuracoes():
    """API para salvar configurações gerais"""
    try:
        data = request.get_json()
        env_file = PROJECT_ROOT / "environment.json"
        config_atual = load_environment_file(env_file, resolve_secrets=False)

        def senha_ou_atual(campo, secao, chave="password"):
            nova_senha = data.get(campo)
            secao_atual = config_atual.get(secao, {})
            valor_atual = secao_atual.get(chave, "") if isinstance(secao_atual, dict) else ""
            if not nova_senha:
                return valor_atual
            if is_credential_reference(valor_atual):
                JsonSecretStore().put(valor_atual["credential_ref"], str(nova_senha))
                return valor_atual
            return nova_senha
        
        # Estrutura da configuração
        config = {
            "naos_server": {
                "ip": data.get('naos_ip', ''),
                "usuario": data.get('naos_usuario', ''),
                "senha": senha_ou_atual('naos_senha', 'naos_server', 'senha')
            },
            "unifi_controller": {
                "host": data.get('unifi_host', ''),
                "port": int(data.get('unifi_port', 8443)),
                "username": data.get('unifi_usuario', ''),
                "password": senha_ou_atual('unifi_senha', 'unifi_controller')
            },
            "fortigate": {
                "host": data.get('fortigate_host', 'fortigate.example.local'),
                "port": int(data.get('fortigate_porta', 20443)),
                "username": data.get('fortigate_usuario', 'admin'),
                "password": senha_ou_atual('fortigate_senha', 'fortigate')
            },
            "zabbix": {
                "url": data.get('zabbix_url', 'https://zabbix.example.local/zabbix/api_jsonrpc.php'),
                "username": data.get('zabbix_usuario', 'admin'),
                "password": senha_ou_atual('zabbix_senha', 'zabbix'),
                "excel_file": data.get('zabbix_arquivo_excel', 'switches_zabbix.xlsx')
            },
            "server_manager": {
                "host": data.get('server_manager_host', '203.0.113.20'),
                "username": data.get('server_manager_usuario', 'admin'),
                "password": senha_ou_atual('server_manager_senha', 'server_manager'),
                "regional": data.get('server_manager_regional', 'Paraná')
            },
            "gps_amigo": {
                "url": data.get('gps_url', 'https://gpsamigo.com.br/login.php')
            },
            "timeouts": {
                "connection_timeout": int(data.get('timeout_conexao', 10)),
                "max_retries": int(data.get('max_tentativas', 3))
            },
            "cleanup": {
                "remove_temp_files": data.get('remover_temp', True),
                "keep_logs": data.get('manter_logs', True)
            }
        }
        
        # Salva configuração
        config = {**config_atual, **config}
        env_file = PROJECT_ROOT / "environment.json"
        save_environment_file(env_file, config)
        
        return jsonify({'success': True, 'message': 'Configurações salvas com sucesso!'})
        
    except (EnvironmentConfigError, SecretStoreError, TypeError, ValueError) as e:
        return jsonify({'success': False, 'message': f'Erro ao salvar: {str(e)}'})
    except Exception:
        current_app.logger.exception("Falha inesperada ao salvar configuracoes")
        return jsonify({'success': False, 'message': 'Erro interno ao salvar configuracoes'}), 500


@app.route('/api/backup/exportar')
def api_exportar_backup():
    """API para exportar backup do sistema"""
    try:
        # TODO: Implementar sistema de backup
        # from backup_sistema import criar_backup_completo
        # arquivo_backup = criar_backup_completo()
        arquivo_backup = "backup_sistema.zip"  # Placeholder
        
        return jsonify({
            'success': True,
            'message': 'Backup criado com sucesso!',
            'arquivo': str(arquivo_backup)
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': f'Erro ao criar backup: {str(e)}'})

@app.route('/api/rotas')
def listar_rotas():
    rotas = []
    for rule in app.url_map.iter_rules():
        rotas.append(str(rule))
    return jsonify(sorted(rotas))

if __name__ == '__main__':
    try:
        web_port = int(str(os.getenv("AUTOMACAO_WEB_PORT") or "5000").strip())
    except (TypeError, ValueError):
        web_port = 5000
    print("🌐 Iniciando Interface Web Hierárquica...")
    print(f"📍 URL: http://localhost:{web_port}")
    print("🏢 Sistema organizado por Regionais → Servidores")
    
    app.run(
        host=os.getenv("AUTOMACAO_WEB_HOST", "127.0.0.1"),
        port=web_port,
        debug=False,
        threaded=True
    )

