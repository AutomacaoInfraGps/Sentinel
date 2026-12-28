from __future__ import annotations

import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent
SOURCE_ROOT = PROJECT_ROOT / "src"
SENTINEL_ROOT = PROJECT_ROOT.parents[1]
sys.path.insert(0, str(SOURCE_ROOT))
sys.path.insert(1, str(SENTINEL_ROOT))

# `python -m unittest discover -s tests` importa módulos de teste como módulos de
# topo. Nesse modo, este lançador pode ser encontrado antes do pacote `src/alertad`.
# Torná-lo um package shim quando importado evita o sombreamento; quando executado
# como script, o fluxo normal abaixo permanece inalterado.
if __name__ == "alertad":
    __path__ = [str(SOURCE_ROOT / "alertad")]

from alertad.cli import main  # noqa: E402


if __name__ == "__main__":
    # The embedded launcher must never reopen the legacy database once either
    # SQL marker exists, including a partial/corrupt selection. Standalone copies
    # without Sentinel markers retain their original CLI.
    import os
    if any(os.path.lexists(SENTINEL_ROOT / 'instance' / name) for name in
           ('alertad-v1-storage.json', 'alertad-v1-sql-only.json')):
        from scripts.run_alertad_v1_sql import main as sql_main
        raise SystemExit(sql_main())
    raise SystemExit(main())

