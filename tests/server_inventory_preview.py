"""Local UI fixture. Synthetic data only; never imports the real application."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, jsonify, render_template


ROOT = Path(__file__).resolve().parents[1]
app = Flask(__name__, template_folder=str(ROOT / 'templates'), static_folder=str(ROOT / 'static'))
app.secret_key = 'synthetic-preview-only'


def rows():
    return [dict(id=str(i), nome=name, regional=f'REG_{site.upper()}', regional_nome=site,
                 ip=f'192.0.2.{i}', status=status, modelo='Servidor virtual', funcao='Aplicacao',
                 sistema_operacional=os, ultima_verificacao=datetime.now(timezone.utc).isoformat(),
                 coleta_status_confirmada=True)
            for i, (name, site, os, status) in enumerate([
                ('Atlas', 'Araras', 'Windows Server 2022', 'online'),
                ('Orion', 'Araras', 'Ubuntu 24.04 LTS', 'offline'),
                ('Meridiano', 'Campinas', 'Windows Server 2019', 'online'),
                ('Servidor-com-nome-extremamente-longo-de-homologacao', 'Campinas', 'Debian GNU/Linux 12', 'maintenance'),
                ('Helios', 'Curitiba', 'Windows Server 2022', 'online'),
                ('Delta', 'Curitiba', '', 'unknown'),
            ], 1)]


def preview_url(endpoint, **kwargs):
    if endpoint == 'static':
        return '/static/' + kwargs['filename']
    return {'servidores': '/servidores', 'api_inventario_servidores': '/api/servidores/inventario',
            'api_notifications': '/api/notifications'}.get(endpoint, '/' + endpoint.replace('_', '-'))


@app.context_processor
def context():
    return dict(url_for=preview_url, csrf_token=lambda: 'fixture', sofia_enabled=False,
                current_user=SimpleNamespace(is_authenticated=True, nome='Homologacao', username='preview',
                                             email='preview@example.invalid', grupos=['admin']),
                sentinel_access={'operator': True, 'corporate': True, 'full_view': True, 'allowed': set()})


@app.route('/servidores', endpoint='servidores')
def preview():
    return render_template('servidores_infra.html', inventory=rows())


@app.route('/api/servidores/inventario')
def inventory():
    return jsonify(success=True, servidores=rows())


@app.route('/api/regional/<code>/servidor/<identifier>/hardware')
def hardware(code, identifier):
    return jsonify(success=True, hardware={
        'modelo': 'Virtual Machine', 'fabricante': 'Microsoft Corporation', 'memoria_gib': 32,
        'cpu': {'model': 'Intel Xeon Platinum 8370C', 'count': 4}, 'uptime': '12 dias, 7 horas',
        'sistema_operacional': 'Windows Server 2022',
        'discos': [{'drive': 'C:', 'volumeName': 'Sistema', 'totalGB': 120, 'freeGB': 44.5},
                   {'drive': 'D:', 'volumeName': 'Dados', 'totalGB': 500, 'freeGB': 219}],
        'bitdefender': {'installed': True, 'services': [{'name': 'Endpoint Security', 'status': 'Running'}]},
    })


@app.route('/api/regional/<code>/servidor/<identifier>/testar', methods=['POST'])
def probe(code, identifier):
    return jsonify(success=True)


@app.route('/api/notifications')
def notifications():
    return jsonify(success=True, notifications=[], items=[], unread=0)


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5017, debug=False)
