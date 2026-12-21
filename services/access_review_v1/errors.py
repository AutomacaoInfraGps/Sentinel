"""Códigos estáveis para a interface; contexto técnico permanece nos logs."""
MESSAGES = {
    'REVIEW_MONTHLY_PRIORITY': 'Novas revisões manuais estão bloqueadas pela janela da revisão mensal (dia 1, a partir das 04h30, Brasília).',
    'MONTHLY_PRIORITY_STOP': 'A revisão manual foi interrompida para liberar o executor antes da revisão mensal.',
    'REVIEW_MAINTENANCE_BUSY': 'A manutenção dos arquivos está em andamento. Tente solicitar a revisão novamente em instantes.',
    'RETENTION_CLEANUP_FAILED': 'Não foi possível remover todos os arquivos vencidos. Os registros pendentes serão preservados para nova tentativa.',
    'RETENTION_MIGRATION_FAILED': 'Não foi possível reorganizar um documento antigo com segurança. O conteúdo original foi preservado.',
    'SESSION_TEST_TARGET': 'Informe exatamente qual participante pode ser desconectado neste teste. Nenhuma sessão foi autorizada como alvo.',
    'SESSION_NOTICE_TIMEOUT': 'O Windows não devolveu o resultado do aviso no prazo. A pergunta foi cancelada pelo executor; nenhuma autorização foi presumida.',
    'SESSION_TEST_PARTICIPANTS': 'O roteiro exige duas contas distintas correspondentes às duas conexões RDP ativas. A ContaServiço não pode participar. Nenhum aviso foi enviado.',
    'AUTOMATE_URL_UNAVAILABLE': 'A URL assinada não está disponível no cofre da conta Windows que executa o backend.',
    'AUTOMATE_TEST_FAILED': 'Não foi possível confirmar TESTE_HTTP_OK. Confira o cofre, a conectividade e o histórico do fluxo de teste.',
    'DATABASE_READONLY': 'A conta executora consegue ler o banco, mas não tem permissão para gravar. Confira o arquivo e a pasta de dados.',
    'DATABASE_BUSY': 'O banco está ocupado por outra operação. Confira os processos em execução.',
    'DATABASE_UNAVAILABLE': 'Não foi possível abrir o banco de execução. Confira o caminho e o acesso à pasta de dados.',
    'REVIEW_CANCELLED': 'A revisão foi cancelada pelo operador. As evidências já coletadas foram preservadas.',
    'AUTOMATE_EXECUTOR_STOPPED': 'O executor foi interrompido antes de confirmar a conclusão. As evidências disponíveis foram preservadas.',
    'REVIEW_TIMEOUT': 'A revisão atingiu o limite de tempo e foi interrompida. As evidências disponíveis foram preservadas.',
    'WATCHDOG_INTERVENTION_REQUIRED': 'O encerramento automático não pôde ser confirmado. A revisão permanece bloqueada; confira as permissões e os logs do supervisor.',
    'WATCHDOG_UNAVAILABLE': 'O supervisor de tempo não iniciou. A coleta não será iniciada sem essa proteção.',
    'SESSION_QUERY_FAILED': 'Não foi possível consultar as sessões do Rigel. Confira as permissões do executor.',
    'SESSION_NOTICE_FAILED': 'Não foi possível apresentar o aviso de liberação de conexão.',
    'SESSION_DISCONNECT_FAILED': 'Não foi possível desconectar a sessão que autorizou a liberação.',
    'SESSION_REUSE_CONFLICT': 'A sessão da conta técnica precisa ser conferida antes da reutilização.',
    'SERVICE_SESSION_ACTIVE': 'A conta técnica está com uma sessão ativa. Aguardando sua liberação.',
    'SESSION_WAITING': 'Aguardando liberação de uma conexão no Rigel.',
    'SESSION_DISCONNECT_PENDING': 'Liberação autorizada. Aguardando o prazo de três minutos.',
    'SESSION_READY': 'Conexão disponível no Rigel.',
    'DESKTOP_BUSY': 'Outra automação está utilizando o desktop. Aguardando sua conclusão.',
    'AUTOMATE_CONFIG': 'A integração com o Power Automate não está configurada corretamente.',
    'AUTOMATE_DISPATCH_FAILED': 'Não foi possível confirmar o acionamento do Power Automate. Confira o registro antes de repetir.',
    'AUTOMATE_TIMEOUT': 'O resultado do Power Automate ainda não foi confirmado. A execução permanece reservada.',
    'VAULT_ACCESS_DENIED': 'A conta Windows executora não tem permissão para acessar ou bloquear o cofre. Confira as permissões da pasta de credenciais.',
    'REVIEW_BUSY': 'Já existe uma revisão em andamento. Aguarde sua conclusão.',
    'VAULT_UNAVAILABLE': 'A conta técnica não está disponível no cofre do executor.',
    'SERVICE_LOGON': 'Não foi possível iniciar a coleta na conta técnica. Confira o acesso local e as credenciais cadastradas.',
    'COLLECTION_TIMEOUT': 'O sistema não respondeu dentro do tempo previsto para esta etapa.',
    'CAPTURE_PATH_TOO_LONG': 'O caminho da imagem excede o limite conservador do capturador. Reduza a pasta de coleta.',
    'CAPTURE_FILE_WRITE_FAILED': 'Não foi possível salvar a imagem. Confira o caminho, o acesso à pasta e o espaço disponível.',
    'CAPTURE_SCREEN_READ_FAILED': 'Não foi possível ler a tela para a captura. Confira a disponibilidade da sessão gráfica.',
    'SERVER_SELECTION_CHANGED': 'Um servidor selecionado não está elegível no inventário AD atual. Os demais alvos continuam sendo consultados.',
    'INPUT_FILE_MISSING': 'Um arquivo necessário ao coletor está ausente. Confira a integridade e o conteúdo do pacote.',
    'COLLECTOR_START_FAILED': 'O coletor não conseguiu iniciar. Consulte o registro técnico de inicialização.',
    'COLLECTOR_DEPENDENCY_MISSING': 'Uma dependência do coletor não está disponível no Python do executor. Confira o ambiente indicado no diagnóstico técnico.',
    'COLLECTOR_CONFIG_INVALID': 'Um arquivo de configuração do coletor não pôde ser interpretado. Confira o diagnóstico técnico.',
    'COLLECTOR_BROWSER_UNAVAILABLE': 'O navegador configurado não está disponível para a conta executora. Confira a instalação e o diagnóstico técnico.',
    'COLLECTOR_CERTIFICATE_INVALID': 'O certificado HTTPS do sistema foi rejeitado. Confira a validade, o nome e a cadeia de confiança do certificado.',
    'ACCESS_DENIED': 'A conta executora não tem acesso ao recurso consultado.',
    'DESKTOP_UNAVAILABLE': 'A sessão gráfica não está disponível para capturar as evidências.',
    'DESKTOP_LAYOUT': 'Não foi possível posicionar ou confirmar as janelas para a captura.',
    'REMOTE_CONNECTION': 'Não foi possível conectar ao servidor. Verifique sua disponibilidade e o acesso remoto.',
    'PRINCIPAL_UNRESOLVED': 'Um membro do grupo não pôde ser identificado. O SID foi preservado para conferência.',
    'GPO_SCOPE': 'O servidor foi encontrado no inventário, mas está fora dos vínculos da política consultada.',
    'COLLECTION_FAILED': 'A coleta apresentou falhas. As evidências disponíveis foram preservadas.',
    'REVIEW_INTERNAL': 'Não foi possível concluir a revisão. Consulte os logs pelo código da execução.',
}


def exception_code(exc):
    from services.access_review_history_repository import AccessReviewHistoryError
    if isinstance(exc, AccessReviewHistoryError):
        return 'DATABASE_BUSY' if exc.code == 'conflito' else 'DATABASE_UNAVAILABLE'
    native = getattr(exc, 'sqlite_errorname', '')
    if native.startswith('SQLITE_READONLY'):
        return 'DATABASE_READONLY'
    if native.startswith(('SQLITE_BUSY', 'SQLITE_LOCKED')):
        return 'DATABASE_BUSY'
    if native.startswith('SQLITE_CANTOPEN'):
        return 'DATABASE_UNAVAILABLE'
    if isinstance(exc, PermissionError):
        return 'ACCESS_DENIED'
    return getattr(exc, 'code', 'REVIEW_INTERNAL')


class ReviewBusyError(RuntimeError):
    code = 'REVIEW_BUSY'

    def __init__(self):
        super().__init__(MESSAGES[self.code])


class MonthlyPriorityError(ReviewBusyError):
    code = 'REVIEW_MONTHLY_PRIORITY'


class MaintenanceBusyError(ReviewBusyError):
    code = 'REVIEW_MAINTENANCE_BUSY'


def failure_code(value):
    value = str(value).upper()
    if 'SERVIDOR_FORA_DO_INVENTARIO_ATUAL' in value:
        return 'SERVER_SELECTION_CHANGED'
    for code in ('CAPTURE_PATH_TOO_LONG', 'CAPTURE_FILE_WRITE_FAILED', 'CAPTURE_SCREEN_READ_FAILED'):
        if code in value:
            return code
    if 'TIMEOUT' in value:
        return 'COLLECTION_TIMEOUT'
    if 'ADMINISTRADOR_NAO_IDENTIFICADO' in value or 'PRINCIPALNOTFOUND' in value:
        return 'PRINCIPAL_UNRESOLVED'
    if 'FORA_DOS_VINCULOS' in value:
        return 'GPO_SCOPE'
    if 'PSREMOTINGTRANSPORT' in value:
        return 'REMOTE_CONNECTION'
    if any(part in value for part in ('FOCO_', 'POSICIONAD', 'MAXIMIZAD', 'GEOMETRIA_', 'ATALHO_')):
        return 'DESKTOP_LAYOUT'
    if any(part in value for part in ('DESKTOP', 'SESSAO', 'SESSION')):
        return 'DESKTOP_UNAVAILABLE'
    if any(part in value for part in ('PERMISSION', 'ACCESSDENIED', 'ACESSO_NEGADO', 'UNAUTHORIZED')):
        return 'ACCESS_DENIED'
    return 'COLLECTION_FAILED'
