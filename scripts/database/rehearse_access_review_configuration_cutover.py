"""Capture a complete source and rehearse atomic SQL initialization/selection only in isolation."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import re
import sys
import tempfile
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))

from scripts.database import access_review_configuration_cutover as cutover
from scripts.database import edit_access_review_configuration as editor
from scripts.database import rehearse_access_review_configuration_consumers as consumers
from services import access_review_configuration_repository as repository
from services import access_review_configuration_storage as storage
from services.access_review_v1 import settings

require=cutover.require


def assert_private(path):
    path=Path(path)
    require(path.is_absolute() and path.name=='configuracoes-corte.json' and
            path.parent.parent==Path(r'E:\Sentinel\PostgreSQL\backups') and re.fullmatch(
                r'access-review-config-final-rehearsal-[0-9]{8}_[0-9]{6}_[0-9]{3}',path.parent.name))
    storage._guard_path(path)
    require(path.parent.is_dir())
    cutover.historical.migration.private_source.assert_private_acl(path.parent,path)


def capture(path):
    repo=repository.AccessReviewConfigurationRepository()
    with repo.cursor() as cursor:
        cursor.execute("SELECT to_regclass('operacional.access_review_configuration_runtime') IS NOT NULL,"
                       "to_regclass('operacional.access_review_execution_configuration') IS NOT NULL")
        require(cursor.fetchone()==(False,False))
    bundle=cutover.live_bundle(repo)
    cutover.freeze(path,bundle)
    require(cutover.live_bundle(repo)==bundle)
    return {**cutover.summary(bundle),'modo':'copia_restrita_completa_configuracoes_revisao_acessos',
            'arquivos_origem_modificados':False,'snapshot_atomico_entre_sql_e_arquivos':False}


def other_tables(repo):
    return [item for item in consumers.migration.fingerprint(repo) if not(
        item['schema']=='operacional' and item['table'] in
        ('access_review_configuration_runtime','access_review_execution_configuration'))]


def exercise(repo,bundle,root,verify_source):
    root=Path(root)
    before=other_tables(repo)
    cutover.apply(repo,bundle,verify_source=verify_source)
    with patch.object(storage,'DATA_ROOT',root),patch.object(storage,'CONFIG_PATH',root/'selection.json'), \
            patch.object(storage,'REQUIRED_PATH',root/'required.json'), \
            patch.object(storage,'AccessReviewConfigurationRepository',return_value=repo):
        cutover.select(repo,bundle,verify_source=verify_source)
        require(storage.enabled())
        require(settings.load_settings(root)['tentativas']==bundle['master']['auditorias'].get('tentativas',2))
        for row in bundle['history']['records']:
            if row['origin']=='legacy_copy':
                original=repo.execution(row['execution_id'],pin=True)
                require(original.payload==row['payload'] and original.revision is None and original.origin=='legacy_copy')
            else:
                try:repo.execution(row['execution_id'],pin=True)
                except repository.ConfigurationStoreError as error:require(error.code=='configuracao_historica_ausente')
                else:require(False)
        path=root/'edit.json'
        editor.export(repo,path)
        source=editor.read_edit(path)
        changed=deepcopy(source)
        original=changed['payload']['auditorias'].get('tentativas',2)
        changed['payload']['auditorias']['tentativas']=1 if original!=1 else 2
        path.write_text(json.dumps(changed),encoding='utf-8')
        _,review=editor.review(repo,path,1)
        require(review['fontes_alteradas']==['auditorias'])
        edited=editor.apply(repo,path,1)
        require(edited['revisao']==2 and settings.load_settings(root)['tentativas']==changed['payload']['auditorias']['tentativas'])
        try:editor.apply(repo,path,1)
        except repository.ConfigurationStoreError as error:require(error.code=='conflito')
        else:require(False)
        # Restore source values through a new CAS revision, never reset counters.
        source['revision']=2
        path.write_text(json.dumps(source),encoding='utf-8')
        require(editor.apply(repo,path,2)['revisao']==3)
        require(repo.read().payload==bundle['master'])
        with repo.cursor() as cursor:
            cursor.execute(cutover.historical.READ_SQL)
            expected=sorted((row['execution_id'],1,row['origin'],None,row['payload']) for row in bundle['history']['records'])
            require(cursor.fetchall()==expected)
        require(not (root/'config').exists())
    require(verify_source() is True)
    require(other_tables(repo)==before)
    return {**cutover.summary(bundle),'carga_atual_e_historica_atomica_conferida':True,
            'selecao_sql_ensaiada_somente_em_arquivos_temporarios':True,
            'leitura_sql_sem_json_local_conferida':True,'marcadores_historicos_conferidos':True,
            'edicao_por_revisao_e_conflito_concorrente_conferidos':True,
            'snapshots_anteriores_preservados':True,'valores_do_cadastro_restaurados_por_cas':True,
            'revisao_sql_final':3,'outras_tabelas_preservadas':True,'tabelas_conferidas':len(before)}


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    modes=parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--capture',type=Path)
    modes.add_argument('--database')
    parser.add_argument('--source',type=Path)
    args=parser.parse_args(argv)
    stage='validacao_contexto'
    try:
        from scripts.database.postgresql_backup import runtime_guard
        runtime_guard()
        if args.capture:
            require(args.source is None)
            assert_private(args.capture)
            stage='copia_completa'
            report=capture(args.capture)
        else:
            require(args.source is not None)
            assert_private(args.source)
            bundle=cutover.read_bundle(args.source)
            repo=consumers.committed_repository(args.database)
            live=repository.AccessReviewConfigurationRepository()
            def verify():return cutover.read_bundle(args.source)==bundle and cutover.live_bundle(live)==bundle
            require(verify())
            stage='corte_completo_somente_isolado'
            with tempfile.TemporaryDirectory(prefix='.configuration-cutover-',dir=ROOT/'instance') as folder:
                require(Path(folder).resolve().is_relative_to((ROOT/'instance').resolve()))
                report=exercise(repo,bundle,Path(folder).resolve(),verify)
            report.update(modo='ensaio_corte_completo_configuracoes_sql_isolado',banco_isolado=args.database,
                          dados_confirmados_somente_no_isolado=True,banco_isolado_mantido=True)
        report.update(backend_producao_alterado=False,web_e_pad_reiniciados=False,jobs_executados=False,
                      automate_acionado=False,documentos_e_cofre_das_ferramentas_acessados=False)
    except Exception as error:
        print(json.dumps({'modo':'ensaio_corte_configuracoes_nao_confirmado','etapa':stage,
            'codigo':error.code if isinstance(error,repository.ConfigurationStoreError) else 'indisponivel',
            'backend_producao_alterado':False,'orientacao':'Preserve copia e banco isolado. Nao repetir automaticamente.'}))
        return 1
    print(json.dumps(report,indent=2,ensure_ascii=True))
    return 0


if __name__=='__main__':raise SystemExit(main())
