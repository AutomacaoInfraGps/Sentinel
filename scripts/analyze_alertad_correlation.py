"""Avalia pares conservadores em capturas anonimizadas locais, sem AD/SQLite/Graph.

Executar: python scripts/analyze_alertad_correlation.py --capture arquivo.zip --output pasta-nova
"""
import argparse
from collections import defaultdict
import csv
import hashlib
import io
import json
from pathlib import Path
import sys
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from services.alertad_v1.src.alertad.correlation import correlate_failures


def read_capture(path):
    with ZipFile(path) as archive:
        metadata_info = archive.getinfo('metadata.json')
        if metadata_info.file_size>1024*1024:
            raise ValueError('Metadados excedem 1 MiB')
        metadata = json.loads(archive.read(metadata_info))
        if metadata.get('format')!='alertad-correlation-capture-v1':
            raise ValueError('Formato de captura incompativel')
        info = archive.getinfo('events.jsonl')
        if info.file_size>512*1024*1024:
            raise ValueError('Captura excede 512 MiB descompactados')
        with archive.open(info) as stream:
            return [json.loads(line) for line in io.TextIOWrapper(stream,encoding='utf-8') if line.strip()]


def analyze(records, windows=(5,10,50,100,500,1000)):
    results = [correlate_failures(records,window_ms=window) for window in windows]
    by_account = defaultdict(list)
    for record in records:
        by_account[record.get('account_sid') or record.get('account')].append(record)
    accounts = []
    for account, selected in sorted(by_account.items()):
        result = correlate_failures(selected,window_ms=10)
        accounts.append(dict(account=account,**{key:value for key,value in result.items() if key!='groups'}))
    return dict(results=results,accounts_at_10ms=accounts)


def save_report(report, destination):
    destination = Path(destination)
    destination.mkdir(parents=True,exist_ok=False)
    (destination/'correlation.json').write_text(json.dumps(report,ensure_ascii=True,indent=2)+'\n',encoding='utf-8')
    columns = ['window_ms','input_failure_records','distinct_failure_events','exact_duplicates',
               'paired_groups','estimated_failure_attempts','unpaired_events','ambiguous_events','dense_events']
    with (destination/'comparacao.csv').open('x',encoding='utf-8-sig',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=columns,delimiter=';',extrasaction='ignore')
        writer.writeheader()
        writer.writerows(report['results'])
    text = ['# AlertAD - Correlacao experimental de falhas','',
            'Estimativa por pares de eventos, nao comprova logins unicos. Eventos originais preservados.',
            'Nao altera worker, alertas, filtros, contagens da tela ou entregas.',
            'Somente 4625 de rede (tipo 3) com pacote explicito NTLM/Kerberos e validacao compativel.',
            '4771 e 4776 nunca sao unidos diretamente. Sucessos e negociacao nao sao correlacionados.',
            'Origem compartilhada e sem conflitos, motivo equivalente e parceria unica dos dois lados.',
            'Sem DNS, mapa inferido de estacoes ou uso do DC como origem.',
            'Captura parcial, campos ausentes e alta densidade limitam a interpretacao.','',
            '| Janela (ms) | Eventos distintos | Pares estimados | Tentativas estimadas | Eventos ambiguos |',
            '| --- | --- | --- | --- | --- |']
    for result in report['results']:
        text.append('| {window_ms} | {distinct_failure_events} | {paired_groups} | {estimated_failure_attempts} | {ambiguous_events} |'.format(**result))
    (destination/'LEIA-ME.md').write_text('\n'.join(text)+'\n',encoding='utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--capture',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    report=analyze(read_capture(args.capture))
    report['source'] = dict(filename=args.capture.name,
                            sha256=hashlib.sha256(args.capture.read_bytes()).hexdigest())
    save_report(report,args.output)
    for result in report['results']:
        print(json.dumps({key:value for key,value in result.items() if key!='groups'},ensure_ascii=True))
