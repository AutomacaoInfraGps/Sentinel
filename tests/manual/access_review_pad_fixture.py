"""Coletor Linux fictício usado somente no pacote de prova do executor PAD."""
import argparse
import json
import os
from pathlib import Path

from playwright.sync_api import sync_playwright

from access_review_progress import publish_progress
from auditoria_linux_real import collect_grafana_users, extract_table
from collection_completion import commit_collection
from document_metadata import collection_metadata
from paginated_users import collect_users


def show_users(page, system):
    rows = ''.join(
        f'<tr><td>{system}-ficticio-{n:02d}</td><td>Viewer</td>'
        f'<td>Registro sintetico de validacao do executor PAD - exemplo {n:02d}</td></tr>'
        for n in range(1, 19)
    )
    page.set_content(f'''<title>Sentinel - {system} ficticio</title>
        <style>body{{font:17px sans-serif}}td,th{{padding:5px 20px}}</style>
        <h1>Sentinel - Auditoria de {system} ficticio</h1><main role="tabpanel">
        <table><thead><tr><th>Login</th><th>Role</th><th>Descricao</th></tr></thead>
        <tbody>{rows}</tbody></table></main>''')


def capture(page, path, *, full_page):
    page.screenshot(path=path, full_page=full_page, timeout=6000)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--credentials', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    output = args.output
    root = Path(os.environ['SENTINEL_ACCESS_REVIEW_HOME'])
    directory = root / 'dados' / 'execucoes' / 'Linux'
    package = Path(__file__).resolve().parents[4]
    if not (package / 'PROVA-EXECUTOR.txt').is_file():
        raise RuntimeError('O coletor ficticio exige o pacote de prova.')
    if (args.credentials.resolve() != package / 'instance/access_review/credentials/credentials.json'
            or json.loads(args.credentials.read_text(encoding='utf-8')) != {}):
        raise RuntimeError('Manifesto ficticio fora da instancia da prova.')
    metadata = collection_metadata()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel='msedge', headless=False, timeout=12000)
        try:
            page = browser.new_page(viewport={'width': 1200, 'height': 960})
            publish_progress('linux_zabbix_users', 27)
            show_users(page, 'Zabbix')
            zabbix, zabbix_images = collect_users(
                page, lambda: page.locator('table'), extract_table, capture, output, 'p005')
            publish_progress('linux_grafana_users', 52)
            show_users(page, 'Grafana')
            grafana, grafana_images = collect_grafana_users(page, output, timeout_seconds=5, capture=capture)
        finally:
            browser.close()

    if len(zabbix) != 18 or len(grafana) != 18:
        raise RuntimeError('Contagem de usuarios ficticios divergente.')
    evidence = {'zabbix': zabbix_images, 'grafana': grafana_images}
    (directory / 'Dados-AuditoriaLinux.json').write_text(json.dumps({
        'zabbix': zabbix, 'grafana': grafana, 'evidencias': evidence, 'metadados_documento': metadata,
    }), encoding='utf-8')
    commit_collection({'capturas': zabbix_images + grafana_images, 'evidencias': evidence,
                       'metadados_documento': metadata, 'finalizacao': 'CONCLUIDA'},
                      output, directory, root, 'linux')


if __name__ == '__main__':
    main()
