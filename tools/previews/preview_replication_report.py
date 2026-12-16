"""Serve the replication screen locally using a Rigel JSON export."""
import argparse
from pathlib import Path
import shutil
import tempfile
from threading import Timer
import webbrowser

from flask import render_template

from services import replication_details
from services.replication_view import build_replication_view
from tests.server_inventory_preview import app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--port", type=int, default=5018)
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    app.config["TEMPLATES_AUTO_RELOAD"] = True
    if replication_details.read_report(args.report) is None:
        parser.error("O arquivo não contém um relatório de replicação válido.")

    with tempfile.TemporaryDirectory(prefix="sentinel-replication-preview-") as temporary:
        folder = Path(temporary)
        shutil.copyfile(args.report, folder / "report.json")
        replication_details.STATE_DIR = folder

        @app.route("/replicacao", methods=["GET", "POST"])
        def replication_report():
            report = replication_details.load_replication_details()
            summary = build_replication_view({}, report)
            return render_template("replicacao_simples.html", replication=summary, replication_details=report)

        if args.open:
            Timer(1, lambda: webbrowser.open(f"http://127.0.0.1:{args.port}/replicacao")).start()
        app.run(host="127.0.0.1", port=args.port, debug=False, use_reloader=False)


if __name__ == "__main__":
    main()
