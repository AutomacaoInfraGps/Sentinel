"""Collect once on Rigel and display the private result on loopback."""

import argparse
import os
from pathlib import Path
import socket
from threading import Timer
import webbrowser

from flask import Flask, render_template

from scripts.replicacao.collect_ad_health import collect, parse_args
from services import replication_details
from services.replication_view import build_replication_view


ROOT = Path(__file__).resolve().parents[2]


def create_app(root=ROOT):
    root = Path(root)
    app = Flask(__name__, template_folder=str(root/'templates'), static_folder=str(root/'static'))
    app.secret_key = os.urandom(32)
    app.jinja_env.globals['csrf_token'] = lambda: ''

    @app.route('/replicacao', methods=['GET', 'POST'])
    def executar_replicacao_direto():
        # In the validation package, the button only reloads an existing report.
        # No HTTP request can start AD collection or publish SQL.
        with app.app_context():
            report = replication_details.load_replication_details()
            return render_template('replicacao_simples.html',
                replication=build_replication_view({}, report), replication_details=report)

    return app


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=5018)
    parser.add_argument('--open', action='store_true')
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error('Porta invalida.')
    if os.name != 'nt' or socket.gethostname().partition('.')[0].lower() != 'rigel':
        parser.error('Execute a coleta de validacao no Rigel.')
    collect(parse_args(['--domain', 'galaxia.local', '--include-diagnostics']))
    app = create_app()
    if args.open:
        opener = Timer(1, lambda: webbrowser.open(f'http://127.0.0.1:{args.port}/replicacao'))
        opener.daemon = True
        opener.start()
    app.run(host='127.0.0.1', port=args.port, debug=False, use_reloader=False)


if __name__ == '__main__':
    main()
