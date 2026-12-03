"""Synthetic local preview. No AD collector, database or real application imports."""
from datetime import datetime, timezone

from flask import render_template, request
from tests.server_inventory_preview import app
from services.replication_view import build_replication_view


@app.route('/replicacao', methods=['GET', 'POST'])
def replication_preview():
    data = {"timestamp": datetime.now(timezone.utc).isoformat(), "servidores": [
        dict(nome="DC-CENTRAL.example.test", tipo="Origem", falhas=0, parceiros=12, delta="00:04:32"),
        dict(nome="DC-CENTRAL.example.test", tipo="Destino", falhas=2, parceiros=12, delta="02:15:09", detalhes="1722 - Servidor RPC indisponível"),
        dict(nome="DC-FILIAL.example.test", tipo="Destino", falhas=0, parceiros=4, delta="00:02:10"),
        dict(nome="DC-SEM-RESULTADO.example.test", tipo="Destino")],
        "erros_operacionais": ["58 - DC-REMOTO.example.test"]}
    if request.args.get('empty'):
        data = {}
    if request.args.get('naive'):
        data['timestamp'] = '2026-12-03T09:13:47.792281'
    if request.args.get('invalid_date'):
        data['timestamp'] = '2026-02-30T09:13:47'
    if request.args.get('xss'):
        data['servidores'][0]['detalhes'] = '<img src=x onerror=alert(1)>'
    return render_template('replicacao_simples.html', replication=build_replication_view(data))


if __name__ == '__main__':
    app.run(host='127.0.0.1', port=5018, debug=False)
