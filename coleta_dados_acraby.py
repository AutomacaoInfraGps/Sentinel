#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Coleta certificados do servidor Acrab e salva em JSON.

Regras:
- Lê a credencial dedicada exclusivamente no cofre do Sentinel.
- Usa WinRM (Invoke-Command) via PowerShell local para executar comando remoto.
- Salva resultado tratado em `certificate_disk_report_acrab.json`.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from datetime import datetime

from core.secret_store import JsonSecretStore


WORKDIR = Path(__file__).resolve().parents[0]
OUTPUT_FILE = WORKDIR / "certificate_disk_report_acrab.json"
LOG_DIR = WORKDIR / "logs"
LOG_FILE = LOG_DIR / "error.log"
TARGET_HOST = "acrab.galaxia.local"
USERNAME_REFERENCE = "sentinel/certificados/acrab/username"
PASSWORD_REFERENCE = "sentinel/certificados/acrab/password"


def log_error(msg: str):
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().isoformat()
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{ts} - {msg}\n")
    except Exception:
        pass


def load_credentials():
    secrets = JsonSecretStore().get_many((USERNAME_REFERENCE, PASSWORD_REFERENCE))
    username = secrets[USERNAME_REFERENCE].strip()
    password = secrets[PASSWORD_REFERENCE]
    if not username or not password.strip():
        raise ValueError("Credencial de certificados incompleta no cofre.")
    return {"username": username, "password": password}


def run_remote_powershell(host: str, username: str, password: str, script_block: str):
    # A credencial segue pela entrada padrao e nao aparece na linha de comando.
    ps = textwrap.dedent(f"""
        $payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
        $pw = ConvertTo-SecureString $payload.password -AsPlainText -Force
        $cred = New-Object System.Management.Automation.PSCredential($payload.username, $pw)
        try {{
            $entries = @(Invoke-Command -ComputerName $payload.host -Credential $cred -Authentication Negotiate -ScriptBlock {{ {script_block} }} -ErrorAction Stop)
            ConvertTo-Json -InputObject $entries -Depth 4
        }} finally {{
            $payload = $null
            $pw = $null
            $cred = $null
        }}
    """)
    credential_input = json.dumps({
        "host": str(host),
        "username": str(username),
        "password": str(password),
    })

    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            input=credential_input,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except Exception as exc:
        raise RuntimeError(f"Falha ao executar PowerShell local: {exc}")

    if proc.returncode != 0:
        # include stderr/stdout for diagnostics
        raise RuntimeError(f"PowerShell error: {proc.stderr.strip() or proc.stdout.strip()}")

    out = proc.stdout.strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        # sometimes PS returns a single object without array; attempt to parse loosely
        try:
            return json.loads(out.replace("\n", ""))
        except Exception as exc:
            raise RuntimeError(f"Falha ao interpretar JSON retornado pelo remoto: {exc}\nRAW:\n{out}")


def normalize_cert_entry(entry: dict) -> dict:
    # Keys may be TitleCase; normalize to required keys
    thumb = entry.get("Thumbprint") or entry.get("thumbprint") or entry.get("Thumbprint ")
    subject = entry.get("Subject") or entry.get("subject")
    issuer = entry.get("Issuer") or entry.get("issuer")
    notafter = entry.get("NotAfter") or entry.get("NotAfter ") or entry.get("NotAfterUtc") or entry.get("notAfter")

    # Convert date-like objects to ISO date string if possible
    if isinstance(notafter, dict) and "DateTime" in notafter:
        notafter = notafter.get("DateTime")

    if hasattr(notafter, "isoformat"):
        notafter = notafter.isoformat()

    # Handle JSON.NET /Date(milliseconds)/ format from PowerShell
    notafter_str = str(notafter).strip() if notafter else None
    if notafter_str and notafter_str.startswith("/Date(") and notafter_str.endswith(")/"):
        try:
            ms_str = notafter_str[6:-2]  # Extract milliseconds from "/Date(1752191999000)/"
            ms = int(ms_str)
            from datetime import datetime
            dt = datetime.utcfromtimestamp(ms / 1000.0)
            notafter_str = dt.isoformat() + "Z"
        except Exception:
            pass  # Fall back to original string if conversion fails

    result = {
        "thumbprint": str(thumb).strip() if thumb else None,
        "subject": str(subject).strip() if subject else None,
        "issuer": str(issuer).strip() if issuer else None,
        "notAfter": notafter_str,
    }
    return result


def main():
    try:
        creds = load_credentials()
    except Exception:
        message = "Credencial de certificados ausente ou inacessível no cofre do Sentinel."
        log_error(message)
        print(message)
        sys.exit(1)

    username = creds["username"]
    password = creds["password"]
    ps_script_block = r"""
        Get-ChildItem Cert:\LocalMachine\My -ErrorAction Stop |
            Where-Object { $_.Subject -like '*galaxia*' } |
            Select-Object Thumbprint, Subject, Issuer, @{
                Name = 'NotAfter'
                Expression = { $_.NotAfter.ToUniversalTime().ToString('o', [Globalization.CultureInfo]::InvariantCulture) }
            }
    """

    try:
        remote_json = run_remote_powershell(TARGET_HOST, username, password, ps_script_block)
    except Exception as exc:
        detail = str(exc).replace(password, "[oculto]")
        detail = re.sub(re.escape(username), "[oculto]", detail, flags=re.IGNORECASE)
        log_error(f"Erro ao executar remoto: {detail}")
        print(f"Erro ao executar remoto: {detail}")
        sys.exit(2)

    if remote_json is None:
        log_error("Comando remoto retornou sem dados")
        print("Nenhum certificado encontrado ou saída vazia")
        sys.exit(3)

    # Normalize into list
    if isinstance(remote_json, dict):
        certs = [remote_json]
    elif isinstance(remote_json, list) and all(isinstance(item, dict) for item in remote_json):
        certs = remote_json
    else:
        log_error(f"Formato inesperado do retorno remoto: {type(remote_json)}")
        print("Formato inesperado do retorno remoto")
        sys.exit(4)

    processed = [normalize_cert_entry(item) for item in certs]

    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=OUTPUT_FILE.parent,
            prefix=f".{OUTPUT_FILE.name}.",
            suffix=".tmp",
            delete=False,
        ) as report:
            temporary_path = Path(report.name)
            json.dump(processed, report, indent=2, ensure_ascii=False)
        os.replace(temporary_path, OUTPUT_FILE)
    except Exception as exc:
        log_error(f"Erro ao gravar arquivo JSON: {exc}")
        sys.exit(5)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    print(f"Relatório salvo em: {OUTPUT_FILE}")


if __name__ == '__main__':
    main()
