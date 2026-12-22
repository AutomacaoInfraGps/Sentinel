"""Converte as imagens do modelo em uma lista verificável de capturas novas."""

from __future__ import annotations

import csv
import difflib
import json
import re
import sys
import unicodedata
from pathlib import Path

from inspecionar_modelos import inspect


REGIONAL = [
    "Localização do grupo de suporte no ADUC",
    "Membros do grupo de suporte no ADUC",
    "Permissões delegadas e membros (script Allow na tela)",
    "Segurança avançada da OU mostrando a regra Deny do grupo de bloqueio",
    "Membros diretos do grupo de bloqueio (script Deny na tela)",
]
MATRIZ = [
    "Localização dos grupos Corporativo e Domain Admins",
    "Membros do GGS_Suporte_Corporativo",
    "Membros do Domain Admins",
    "Permissões delegadas do GGS_Suporte_Corporativo",
    "Permissões do Domain Admins",
    "Segurança avançada da OU Matriz mostrando a regra Deny do grupo de bloqueio",
    "Membros diretos do grupo de bloqueio da Matriz",
]
PREFIX = {
    7: "Server Manager: Dashboard do Rigel",
    8: "Server Manager: Local Server do Rigel",
    12: "Propriedades do Domain Admins: Membros",
    14: "Propriedades do Administrators: Membros",
    17: "Propriedades do Account Operators: Membros",
    25: "Advanced Security Settings da OU Regionais, parte 1",
    26: "Advanced Security Settings da OU Regionais, parte 2",
    28: "Advanced Security Settings da OU Regionais, parte 3",
    29: "Advanced Security Settings da OU Regionais, parte 4",
    30: "Advanced Security Settings da OU Regionais, parte 5",
    35: "Localização do GGS_Suporte_Corporativo",
    36: "Propriedades do GGS_Suporte_Corporativo: Membros",
    40: "dsacls da OU Regionais para GGS_Suporte_Corporativo",
    42: "Permissões especiais do GGS_Suporte_Corporativo",
    46: "Localização do GGS_Computadores_Dominio",
    48: "Propriedades do GGS_Computadores_Dominio: Membros",
    51: "Usuários dos grupos de apoio, parte 1",
    52: "Usuários dos grupos de apoio, parte 2",
    56: "Permissões delegadas do GGS_Computadores_Dominio",
    58: "Permissões especiais do GGS_Computadores_Dominio",
}
SUPPORT_OVERRIDES = {"OU São_Paulo / OU Praia Grande": ["GGS_Suporte_PraiaGrande"]}
OU_ALIASES = {"parana": "Curitiba"}
DENY_IMAGE_OVERRIDES = {
    "OU São_Paulo / OU Campseg": ["GGS_Bloqueio_OU_Campinas"],
    "OU São_Paulo / OU GR_Santana_de_Parnaiba": ["GGS_Bloqueio_GR_Santana_de_Parnaiba"],
}
CODE_ROOT = Path(__file__).resolve().parents[1]
ROOT = Path(__import__("os").environ["SENTINEL_ACCESS_REVIEW_HOME"])
OMITTED_SLOTS = {"p028_1", "p029_1", "p030_1"}


def canonical(value: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(ch)).replace(" ", "_")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Uso: python src/gerar_inventario_evidencias.py modelo.docx coleta.json")
    from discover_ad_regions import prepare
    collection = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8-sig"))
    inventory = prepare(Path(sys.argv[1]), collection, ROOT)
    print(f"Regionais descobertas: {inventory['regionais_descobertas']}; evidências planejadas: {inventory['total_slots']}")


if __name__ == "__main__":
    main()
