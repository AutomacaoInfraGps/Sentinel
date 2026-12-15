from pathlib import Path
from datetime import datetime
import os
import socket
import sys
import threading


def _configure_stdio():
    os.environ.setdefault("PYTHONUTF8", "1")
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")

    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if not stream:
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def _is_port_in_use(host: str = "127.0.0.1", port: int = 5000) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        return sock.connect_ex((host, port)) == 0


def _resolve_web_port() -> int:
    raw_port = str(os.environ.get("AUTOMACAO_WEB_PORT") or "5000").strip()
    try:
        port = int(raw_port)
    except (TypeError, ValueError):
        return 5000
    return port if 1 <= port <= 65535 else 5000


def _environment_flag(name: str) -> bool:
    return str(os.environ.get(name) or "").strip().lower() in {
        "1", "true", "yes", "on"
    }


def _waitress_proxy_options(host: str) -> dict:
    if not _environment_flag("SENTINEL_TRUST_PROXY"):
        return {}
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError(
            "SENTINEL_TRUST_PROXY exige AUTOMACAO_WEB_HOST em loopback"
        )
    return {
        "trusted_proxy": "127.0.0.1",
        "trusted_proxy_count": 1,
        "trusted_proxy_headers": {"x-forwarded-for", "x-forwarded-proto"},
        "clear_untrusted_proxy_headers": True,
    }


def main():
    _configure_stdio()
    port = _resolve_web_port()
    host = str(os.environ.get("AUTOMACAO_WEB_HOST") or "0.0.0.0").strip()
    project_dir = Path(__file__).resolve().parent
    log_dir = project_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "web_service.log"

    if _is_port_in_use(port=port):
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] Serviço web já está ativo na porta {port}; nova instância não será iniciada\n")
        print(f"Serviço web já está ativo na porta {port}. Use o script de restart para reiniciar a instância em execução.")
        return

    try:
        from waitress import serve
        from web_config import app

        try:
            from services.operational_sla_contacts import start_contact_sync_worker
            start_contact_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional de contatos SLA.')

        try:
            from services.operational_admins import start_admin_sync_worker
            start_admin_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional de admins.')

        try:
            from services.operational_replication import start_replication_sync_worker
            start_replication_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional de replicacao AD.')

        try:
            from services.operational_notification_state import start_notification_state_sync_worker
            start_notification_state_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional do estado de notificacoes.')

        try:
            from services.operational_switch_firmware import start_firmware_sync_worker
            start_firmware_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional de firmware de switches.')

        try:
            from services.operational_regional_metadata import start_regional_metadata_sync_worker
            start_regional_metadata_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional dos metadados regionais.')

        try:
            from services.operational_ap_radios import start_ap_radio_sync_worker
            start_ap_radio_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional dos radios UniFi.')

        try:
            from services.operational_server_connectivity import start_server_connectivity_sync_worker
            start_server_connectivity_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional de conectividade dos servidores.')

        try:
            from services.operational_fortimanager_vpns import start_fortimanager_vpn_sync_worker
            start_fortimanager_vpn_sync_worker(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar o espelhamento opcional das VPNs FortiManager.')

        try:
            from services.server_connectivity_reader import start_reader
            start_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de conectividade dos servidores.')

        try:
            from services.server_catalog_reader import start_reader as start_server_catalog_reader
            start_server_catalog_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional do cadastro de servidores.')

        try:
            from services.replication_reader import start_reader as start_replication_reader
            start_replication_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de replicacao; cache local preservado.')

        try:
            from services.admin_reader import start_reader as start_admin_reader
            start_admin_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de admins; cache local preservado.')

        try:
            from services.regional_metadata_reader import start_reader as start_regional_metadata_reader
            start_regional_metadata_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de metadados regionais; cadastro local preservado.')

        try:
            from services.switch_firmware_reader import start_reader as start_switch_firmware_reader
            start_switch_firmware_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional do inventario de firmware; fonte local preservada.')

        try:
            from services.sla_contacts_reader import start_reader as start_sla_contacts_reader
            start_sla_contacts_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional do cadastro de contatos; planilha local preservada.')

        try:
            from services.vm_catalog_reader import start_reader as start_vm_catalog_reader
            start_vm_catalog_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional do cadastro de VMs; fonte local preservada.')

        try:
            from services.certificate_reader import start_reader as start_certificate_reader
            start_certificate_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de certificados; relatorio local preservado.')

        try:
            from services.notification_state_reader import start_reader as start_notification_state_reader
            start_notification_state_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional do estado do sino; JSON local preservado.')

        try:
            from services.fortimanager_vpn_reader import start_reader as start_fortimanager_vpn_reader
            start_fortimanager_vpn_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de VPNs FortiManager; fallback local preservado.')

        try:
            from services.switch_reader import start_reader as start_switch_reader
            start_switch_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de switches; fallback local preservado.')

        try:
            from services.link_reader import start_reader as start_link_reader
            start_link_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de links; fallback local preservado.')

        try:
            from services.firewall_reader import start_reader as start_firewall_reader
            start_firewall_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de firewalls; fallback local preservado.')

        try:
            from services.ap_reader import start_reader as start_ap_reader
            start_ap_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a leitura opcional de antenas; fallback local preservado.')

        try:
            from services.wlan_reader import start_reader as start_wlan_reader
            start_wlan_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a validacao opcional de WLANs; fallback local preservado.')

        try:
            from services.ap_radio_reader import start_reader as start_ap_radio_reader
            start_ap_radio_reader(app.logger)
        except Exception:
            app.logger.warning('Nao foi possivel iniciar a validacao opcional RF; fallback local preservado.')

        try:
            import gerenciador_atualizacoes
            threading.Thread(target=gerenciador_atualizacoes.start_update_threads, daemon=True).start()
        except Exception as exc:
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(f"[{datetime.now().isoformat()}] Falha ao iniciar gerenciador de atualizações: {exc}\n")

        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] Iniciando serviço web em {host}:{port}\n")

        serve(
            app,
            listen=f"{host}:{port}",
            threads=8,
            channel_timeout=1200,
            **_waitress_proxy_options(host),
        )
    except Exception as exc:
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] Erro no serviço web: {exc}\n")
        raise


if __name__ == "__main__":
    main()
