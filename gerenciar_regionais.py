"""
Gerenciador de Regionais e Servidores
Estrutura hierárquica: Regional → Servidores Virtuais
"""

import json
import os
import tempfile
import threading
from copy import deepcopy
from typing import Dict, List, Optional
from datetime import datetime

from core.environment_loader import (
    CREDENTIAL_REFERENCE_KEY,
    EnvironmentConfigError,
    contains_credential_reference,
    is_credential_reference,
    resolve_credential_references,
)
from core.secret_store import JsonSecretStore, SecretStoreError
from services import regional_structure_storage


REGIONAL_CREDENTIAL_STORAGE = "vault-v1"

class GerenciadorRegionais:
    """Gerencia a estrutura hierárquica de regionais e servidores"""
    
    def __init__(self, arquivo_regionais="estrutura_regionais.json", secret_store=None):
        self.arquivo_regionais = arquivo_regionais
        self._secret_store = secret_store
        self._credential_refs = {}
        self._persisted_secrets = {}
        self._sql_enabled = regional_structure_storage.enabled()
        self._sql_state = threading.local()
        if self._sql_enabled:
            regional_structure_storage.require_canonical_source(arquivo_regionais)
        self.regionais = self._carregar_regionais()

    def _sql_mode(self):
        if regional_structure_storage.enabled() != self._sql_enabled:
            raise regional_structure_storage.RegionalStructureError('conflito')
        return self._sql_enabled

    def _sql_session(self):
        if not hasattr(self._sql_state, 'session'):
            self._sql_state.session = regional_structure_storage.RegionalStructureSession(
                store_factory=self._get_secret_store)
        return self._sql_state.session

    @property
    def regionais(self):
        if self._sql_enabled:
            return self._sql_session().current()
        return self._legacy_regionais

    @regionais.setter
    def regionais(self, value):
        if self._sql_enabled:
            self._sql_session().payload = value
        else:
            self._legacy_regionais = value

    def _get_secret_store(self):
        if self._secret_store is None:
            self._secret_store = JsonSecretStore()
        return self._secret_store

    @staticmethod
    def _reference_segment(value: object) -> str:
        import re
        import unicodedata

        normalized = unicodedata.normalize("NFKD", str(value or ""))
        ascii_value = normalized.encode("ascii", "ignore").decode("ascii").lower()
        return re.sub(r"[^a-z0-9._-]+", "-", ascii_value).strip("-._") or "item"

    def _server_key(self, regional: str, servidor: Dict, index: int) -> tuple[str, str]:
        return str(regional), str(servidor.get("id") or f"index-{index}")

    def _server_reference(self, regional: str, servidor: Dict, index: int) -> str:
        return "/".join((
            "regionals",
            self._reference_segment(regional),
            "servers",
            self._reference_segment(servidor.get("id") or f"index-{index}"),
            "senha",
        ))

    def _capture_credential_references(self, payload: Dict) -> None:
        self._credential_refs = {}
        for regional, info in payload.get("regionais", {}).items():
            for index, servidor in enumerate(info.get("servidores", [])):
                value = servidor.get("senha")
                if is_credential_reference(value):
                    key = self._server_key(regional, servidor, index)
                    self._credential_refs[key] = value[CREDENTIAL_REFERENCE_KEY]

    def _payload_para_persistencia(self) -> Dict:
        payload = deepcopy(self.regionais)
        config = payload.setdefault("configuracao", {"versao": "2.0"})
        if config.get("credential_storage") != REGIONAL_CREDENTIAL_STORAGE:
            return payload

        store = self._get_secret_store()
        refs_atualizadas = {}
        segredos_atualizados = {}
        for regional, info in payload.get("regionais", {}).items():
            for index, servidor in enumerate(info.get("servidores", [])):
                secret = servidor.get("senha")
                key = self._server_key(regional, servidor, index)
                reference = self._credential_refs.get(key) or self._server_reference(
                    regional, servidor, index
                )
                if is_credential_reference(secret):
                    reference = secret[CREDENTIAL_REFERENCE_KEY]
                    secret = store.get(reference)
                if not isinstance(secret, str) or not secret:
                    continue
                if self._persisted_secrets.get(reference) != secret:
                    store.put(reference, secret)
                    if store.get(reference) != secret:
                        raise SecretStoreError("Uma credencial regional nao passou na verificacao.")
                servidor["senha"] = {CREDENTIAL_REFERENCE_KEY: reference}
                refs_atualizadas[key] = reference
                segredos_atualizados[reference] = secret

        self._credential_refs = refs_atualizadas
        self._persisted_secrets = segredos_atualizados
        return payload

    def _estrutura_padrao(self) -> Dict:
        return {"regionais": {}, "configuracao": {"versao": "2.0"}}

    def _normalizar_estrutura(self, dados: Optional[Dict]) -> Dict:
        estrutura = dict(dados or {})
        estrutura.setdefault("regionais", {})
        estrutura.setdefault("configuracao", {"versao": "2.0"})
        return estrutura
    
    def _carregar_regionais(self, fallback: Optional[Dict] = None) -> Dict:
        """Carrega a estrutura de regionais do arquivo"""
        if self._sql_mode():
            return self._sql_session().load()
        if os.path.exists(self.arquivo_regionais):
            try:
                with open(self.arquivo_regionais, 'r', encoding='utf-8') as f:
                    conteudo = f.read().strip()

                if not conteudo:
                    raise ValueError('arquivo vazio')

                dados = self._normalizar_estrutura(json.loads(conteudo))
                self._capture_credential_references(dados)
                if contains_credential_reference(dados):
                    store = self._get_secret_store()
                    references = tuple(dict.fromkeys(self._credential_refs.values()))
                    try:
                        get_many = getattr(store, "get_many", None)
                        if callable(get_many):
                            resolved_secrets = get_many(references)
                        else:
                            resolved_secrets = {
                                reference: store.get(reference)
                                for reference in references
                            }
                    except SecretStoreError as exc:
                        raise EnvironmentConfigError(
                            "Uma credencial referenciada pelo ambiente nao esta disponivel."
                        ) from exc
                    resolvidos = resolve_credential_references(
                        dados,
                        secret_store=store,
                        resolved_secrets=resolved_secrets,
                    )
                    self._persisted_secrets = resolved_secrets
                    return self._normalizar_estrutura(resolvidos)
                self._persisted_secrets = {}
                return dados
            except (EnvironmentConfigError, SecretStoreError):
                # A estrutura nao pode operar sem resolver as credenciais do cofre.
                # Falhar aqui evita que um processo grave uma estrutura vazia por engano.
                raise
            except (json.JSONDecodeError, OSError, ValueError) as e:
                if isinstance(fallback, dict) and fallback.get('regionais'):
                    print(f"⚠️ Erro ao carregar regionais do arquivo; usando dados em memória: {e}")
                    return self._normalizar_estrutura(fallback)

                print(f"⚠️ Erro ao carregar regionais: {e}")
                return self._estrutura_padrao()

        return self._estrutura_padrao()

    def recarregar_regionais(self):
        """Recarrega a estrutura do arquivo para evitar dados defasados em memória."""
        if self._sql_mode():
            return self._carregar_regionais()
        self.regionais = self._carregar_regionais(fallback=self.regionais)
        return self.regionais
    
    def salvar_regionais(self):
        """Salva a estrutura de regionais no arquivo"""
        if self._sql_mode():
            self.regionais.setdefault('configuracao', {})['ultima_atualizacao'] = datetime.now().isoformat()
            self._sql_session().save()
            return
        self.regionais.setdefault("regionais", {})
        self.regionais.setdefault("configuracao", {"versao": "2.0"})
        self.regionais["configuracao"]["ultima_atualizacao"] = datetime.now().isoformat()
        payload = self._payload_para_persistencia()
        print("SALVANDO EM:", os.path.abspath(self.arquivo_regionais))
        diretorio = os.path.dirname(os.path.abspath(self.arquivo_regionais)) or '.'
        fd_temp, caminho_temp = tempfile.mkstemp(prefix='regionais_', suffix='.tmp', dir=diretorio, text=True)
        try:
            with os.fdopen(fd_temp, 'w', encoding='utf-8') as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
            os.replace(caminho_temp, self.arquivo_regionais)
        finally:
            if os.path.exists(caminho_temp):
                try:
                    os.remove(caminho_temp)
                except OSError:
                    pass

        try:
            import logging
            from services.operational_server_postgres import enqueue_server_snapshot
            enqueue_server_snapshot(payload, self.arquivo_regionais, logging.getLogger(__name__))
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "PostgreSQL paralelo de servidores indisponivel. Arquivo original preservado."
            )

        try:
            import logging
            from services.operational_link_postgres import publish_link_catalog
            publish_link_catalog(payload, self.arquivo_regionais, logging.getLogger(__name__))
        except Exception:
            import logging
            logging.getLogger(__name__).warning(
                "PostgreSQL paralelo de links indisponivel. Arquivo original preservado."
            )

    def _normalizar_servidor(self, servidor: Dict, existente: Optional[Dict] = None) -> Dict:
        dados = dict(existente or {})
        dados.update(servidor)

        dados["tipo"] = "vm"
        dados["tipo_monitoramento"] = "vm"
        dados["nome"] = str(dados.get("nome") or "").strip()
        dados["ip"] = str(dados.get("ip") or "").strip()
        dados["usuario"] = str(dados.get("usuario") or "").strip()
        dados["senha"] = str(dados.get("senha") or "").strip()
        dados["funcao"] = str(dados.get("funcao") or "Aplicação").strip()
        dados["modelo"] = str(dados.get("modelo") or "Servidor Virtual").strip()
        dados["sistema_operacional"] = str(dados.get("sistema_operacional") or "").strip()
        sistema_operacional = dados["sistema_operacional"].lower()
        usa_ssh = any(
            indicador in sistema_operacional
            for indicador in ("ubuntu", "debian", "linux", "centos", "rocky", "alma", "redhat", "rhel")
        )
        porta_padrao = 22 if usa_ssh else None
        porta = dados.get("porta")
        if porta in (None, ""):
            dados["porta"] = porta_padrao
        else:
            try:
                porta = int(porta)
                dados["porta"] = porta if 1 <= porta <= 65535 else porta_padrao
            except (TypeError, ValueError):
                dados["porta"] = porta_padrao
        dados.setdefault("timeout", 10)
        dados.setdefault("ativo", True)
        return dados
    
    def listar_regionais(self) -> List[str]:
        """Lista todas as regionais"""
        self.recarregar_regionais()
        return list(self.regionais.get("regionais", {}).keys())
    
    def obter_regional(self, codigo_regional: str) -> Optional[Dict]:
        """Obtém informações de uma regional específica"""
        self.recarregar_regionais()
        regional = self.regionais.get("regionais", {}).get(codigo_regional)
        if regional:
            # Garante que as chaves existam para compatibilidade
            regional.setdefault("servidores", [])
            regional.setdefault("links", [])
            regional.setdefault("estado", regional.get("uf", ""))
            regional.setdefault("uf", regional.get("estado", ""))
        return regional
    
    def adicionar_regional(self, codigo: str, nome: str, descricao: str = "", estado: str = ""):
        """Adiciona uma nova regional"""
        if "regionais" not in self.regionais:
            self.regionais["regionais"] = {}
        
        self.regionais["regionais"][codigo] = {
            "nome": nome,
            "descricao": descricao,
            "estado": estado or "",
            "uf": estado or "",
            "servidores": [],
            "links": []
        }
        self.salvar_regionais()

    def editar_regional(self, codigo: str, nome: str, descricao: str = "", estado: str = None):
        """Edita nome e descricao de uma regional, preservando servidores e links"""
        codigo = codigo.upper()
        if codigo not in self.regionais.get("regionais", {}):
            raise ValueError(f"Regional {codigo} não encontrada")
        self.regionais["regionais"][codigo]["nome"] = nome
        self.regionais["regionais"][codigo]["descricao"] = descricao
        if estado is not None:
            self.regionais["regionais"][codigo]["estado"] = estado or ""
            self.regionais["regionais"][codigo]["uf"] = estado or ""
        self.salvar_regionais()

    def atualizar_regional(self, codigo_atual: str, novo_codigo: str, nome: str, descricao: str = "", estado: str = None):
        """Atualiza uma regional preservando servidores e links, com suporte a renomear o código."""
        codigo_atual = codigo_atual.upper()
        novo_codigo = (novo_codigo or codigo_atual).upper()

        regionais = self.regionais.get("regionais", {})
        if codigo_atual not in regionais:
            raise ValueError(f"Regional {codigo_atual} não encontrada")

        if novo_codigo != codigo_atual and novo_codigo in regionais:
            raise ValueError(f"Regional {novo_codigo} já existe")

        regional = regionais.pop(codigo_atual)
        identidade_alterada = (
            novo_codigo != codigo_atual
            or str(regional.get("nome") or "").strip().upper() != str(nome or "").strip().upper()
        )
        if identidade_alterada:
            regional.pop("links_internet_auto", None)
            regional["links"] = [
                link for link in (regional.get("links") or [])
                if not (
                    str(link.get("origem_sync") or "").lower().startswith("fortimanager")
                    or str(link.get("regra_origem") or "").lower() == "links_internet_auto"
                )
            ]
        regional["nome"] = nome
        regional["descricao"] = descricao
        regional.setdefault("servidores", [])
        regional.setdefault("links", [])
        if estado is not None:
            regional["estado"] = estado or ""
            regional["uf"] = estado or ""
        else:
            regional.setdefault("estado", regional.get("uf", ""))
            regional.setdefault("uf", regional.get("estado", ""))
        regionais[novo_codigo] = regional
        self.salvar_regionais()
        return novo_codigo

    def adicionar_link(self, codigo_regional: str, link: Dict):
        """Adiciona um link (URL/Conexão) a uma regional"""
        codigo_regional = codigo_regional.upper()
        if codigo_regional not in self.regionais.get("regionais", {}):
            raise ValueError(f"Regional {codigo_regional} não encontrada")
        
        # Validação básica do link
        campos_obrigatorios = ["id", "nome", "url"]
        for campo in campos_obrigatorios:
            if campo not in link:
                raise ValueError(f"Campo de link '{campo}' obrigatório")
        
        link.setdefault("ativo", True)
        
        # Garante que a chave links existe (para regionais antigas)
        if "links" not in self.regionais["regionais"][codigo_regional]:
            self.regionais["regionais"][codigo_regional]["links"] = []
            
        self.regionais["regionais"][codigo_regional]["links"].append(link)
        self.salvar_regionais()

    def listar_links_regional(self, codigo_regional: str) -> List[Dict]:
        """Retorna os links de uma regional específica"""
        regional = self.obter_regional(codigo_regional.upper())
        if regional:
            return regional.get("links", [])
        return []

    def remover_regional(self, codigo_regional: str):
        """Remove uma regional do sistema e salva no arquivo"""
        codigo_regional = codigo_regional.upper()

        if codigo_regional not in self.regionais.get("regionais", {}):
            return False, "Regional não existe"

        # Remove do dicionário em memória
        del self.regionais["regionais"][codigo_regional]

        # Salva no arquivo estrutura_regionais.json
        self.salvar_regionais()

        return True, "Regional removida com sucesso"
    
    
    
    def adicionar_servidor(self, codigo_regional: str, servidor: Dict):
        """Adiciona um servidor a uma regional"""
        if codigo_regional not in self.regionais.get("regionais", {}):
            raise ValueError(f"Regional {codigo_regional} não encontrada")
        
        # Validação básica do servidor
        campos_obrigatorios = ["id", "nome", "tipo", "ip", "usuario", "senha"]
        for campo in campos_obrigatorios:
            if campo not in servidor:
                raise ValueError(f"Campo obrigatório '{campo}' não encontrado")
        
        servidor_normalizado = self._normalizar_servidor(servidor)
        self.regionais["regionais"][codigo_regional]["servidores"].append(servidor_normalizado)
        self.salvar_regionais()
        
    def remover_servidor(self, codigo_regional: str, id_servidor: str):
        """Remove um servidor de uma regional"""
        codigo_regional = codigo_regional.upper()
        id_servidor = str(id_servidor)
        self.recarregar_regionais()

        regional = self.regionais.get("regionais", {}).get(codigo_regional)
        if not regional:
            return False, "Regional não encontrada"

        servidores = regional.get("servidores", [])

        servidor_encontrado = None
        for s in servidores:
            if str(s.get("id")) == id_servidor:
                servidor_encontrado = s
                break

        if not servidor_encontrado:
            return False, "Servidor não encontrado"

        servidores.remove(servidor_encontrado)
        self.salvar_regionais()

        return True, f"Servidor {servidor_encontrado.get('nome')} removido com sucesso"
    
    def listar_servidores_regional(self, codigo_regional: str) -> List[Dict]:
        """Lista todos os servidores de uma regional"""
        self.recarregar_regionais()
        regional = self.obter_regional(codigo_regional)
        if regional:
            return regional.get("servidores", [])
        return []
    
    def obter_servidor(self, codigo_regional: str, id_servidor: str) -> Optional[Dict]:
        """Obtém um servidor específico de uma regional"""
        servidores = self.listar_servidores_regional(codigo_regional)
        for servidor in servidores:
            if servidor.get("id") == id_servidor:
                return servidor
        return None
    
    def atualizar_servidor(self, codigo_regional: str, id_servidor: str, novos_dados: Dict):
        """Atualiza um servidor existente dentro de uma regional e salva no arquivo"""
        codigo_regional = codigo_regional.upper()

        regional = self.regionais.get("regionais", {}).get(codigo_regional)
        if not regional:
            raise ValueError("Regional não encontrada")

        servidores = regional.get("servidores", [])

        for i, servidor in enumerate(servidores):
            if servidor.get("id") == id_servidor:
                servidores[i] = self._normalizar_servidor(novos_dados, existente=servidor)

                # Salva no JSON
                self.salvar_regionais()
                return True

        raise ValueError("Servidor não encontrado")


    # Métodos para gerenciamento de links
    def adicionar_link(self, codigo_regional: str, link: Dict):
        """Adiciona um link a uma regional"""
        if codigo_regional not in self.regionais.get("regionais", {}):
            raise ValueError(f"Regional {codigo_regional} não encontrada")
        
        # Inicializa lista de links se não existir
        if "links" not in self.regionais["regionais"][codigo_regional]:
            self.regionais["regionais"][codigo_regional]["links"] = []
        
        # Validação básica do link
        campos_obrigatorios = ["id", "nome", "ip", "provedor"]
        for campo in campos_obrigatorios:
            if campo not in link:
                raise ValueError(f"Campo obrigatório '{campo}' não encontrado")
        
        # Adiciona campos padrão se não existirem
        link.setdefault("ativo", True)
        
        self.regionais["regionais"][codigo_regional]["links"].append(link)
        self.salvar_regionais()
        
    def remover_link(self, codigo_regional: str, id_link: str):
        """Remove um link de uma regional"""
        codigo_regional = codigo_regional.upper()
        
        regional = self.regionais.get("regionais", {}).get(codigo_regional)
        if not regional:
            return False, "Regional não encontrada"

        links = regional.get("links", [])

        link_encontrado = None
        for l in links:
            if l.get("id") == id_link:
                link_encontrado = l
                break

        if not link_encontrado:
            return False, "Link não encontrado"

        links.remove(link_encontrado)
        self.salvar_regionais()

        return True, f"Link {link_encontrado.get('nome')} removido com sucesso"
    
    def listar_links_regional(self, codigo_regional: str) -> List[Dict]:
        """Lista todos os links de uma regional"""
        regional = self.obter_regional(codigo_regional)
        if regional:
            return regional.get("links", [])
        return []
    
    def obter_link(self, codigo_regional: str, id_link: str) -> Optional[Dict]:
        """Obtém um link específico de uma regional"""
        links = self.listar_links_regional(codigo_regional)
        for link in links:
            if link.get("id") == id_link:
                return link
        return None
    
    def atualizar_link(self, codigo_regional: str, id_link: str, novos_dados: Dict):
        """Atualiza um link existente dentro de uma regional e salva no arquivo"""
        codigo_regional = codigo_regional.upper()

        regional = self.regionais.get("regionais", {}).get(codigo_regional)
        if not regional:
            raise ValueError("Regional não encontrada")

        links = regional.get("links", [])

        for i, link in enumerate(links):
            if link.get("id") == id_link:
                # Atualiza os campos existentes
                links[i].update(novos_dados)

                # Salva no JSON
                self.salvar_regionais()
                return True

        raise ValueError("Link não encontrado")


    def listar_todos_servidores(self) -> List[Dict]:
        """Lista todos os servidores de todas as regionais"""
        todos_servidores = []
        
        for codigo_regional, regional in self.regionais.get("regionais", {}).items():
            for servidor in regional.get("servidores", []):
                servidor_completo = servidor.copy()
                servidor_completo["regional"] = codigo_regional
                servidor_completo["nome_regional"] = regional.get("nome", codigo_regional)
                todos_servidores.append(servidor_completo)
        
        return todos_servidores
    
    
    def migrar_estrutura_antiga(self, arquivo_antigo="servidores.json"):
        """Migra da estrutura antiga (servidores.json) para a nova estrutura"""
        if not os.path.exists(arquivo_antigo):
            print(f"Arquivo {arquivo_antigo} não encontrado")
            return
        
        with open(arquivo_antigo, 'r', encoding='utf-8') as f:
            dados_antigos = json.load(f)
        
        print("🔄 Migrando estrutura antiga...")
        
        for servidor in dados_antigos.get("servidores", []):
            # Extrai o código da regional do nome
            nome = servidor.get("nome", "")
            
            if nome.startswith("RG_"):
                # Converte nome para código da regional
                codigo_regional = nome.replace(" ", "_").upper()
                
                # Cria a regional se não existir
                if codigo_regional not in self.regionais.get("regionais", {}):
                    self.adicionar_regional(
                        codigo_regional,
                        nome,
                        servidor.get("descricao", "")
                    )
                
                # Cria o servidor para a regional
                servidor_novo = {
                    "id": servidor.get("id", f"srv_{len(self.listar_servidores_regional(codigo_regional)) + 1:02d}"),
                    "nome": f"Servidor {nome.replace('RG_', '')} 01",
                    "tipo": "vm",
                    "tipo_monitoramento": "vm",
                    "ip": servidor.get("ip"),
                    "usuario": servidor.get("usuario"),
                    "senha": servidor.get("senha"),
                    "porta": servidor.get("porta", 443),
                    "timeout": servidor.get("timeout", 10),
                    "ativo": servidor.get("ativo", True),
                    "modelo": servidor.get("modelo") or "Servidor Virtual",
                    "sistema_operacional": servidor.get("sistema_operacional", ""),
                    "funcao": "Aplicação"
                }
                
                self.adicionar_servidor(codigo_regional, servidor_novo)
                print(f"✅ Migrado: {nome} → {codigo_regional}")
        
        print("✅ Migração concluída!")
        

    def gerar_relatorio(self) -> str:
        """Gera um relatório da estrutura atual"""
        relatorio = []
        relatorio.append("📊 RELATÓRIO DE REGIONAIS E SERVIDORES")
        relatorio.append("=" * 50)
        
        total_regionais = len(self.regionais.get("regionais", {}))
        total_servidores = len(self.listar_todos_servidores())
        
        relatorio.append(f"📍 Total de Regionais: {total_regionais}")
        relatorio.append(f"🖥️  Total de Servidores: {total_servidores}")
        relatorio.append("")
        
        for codigo, regional in self.regionais.get("regionais", {}).items():
            relatorio.append(f"🏢 {regional.get('nome', codigo)}")
            relatorio.append(f"   Código: {codigo}")
            relatorio.append(f"   Descrição: {regional.get('descricao', 'N/A')}")
            
            servidores = regional.get("servidores", [])
            relatorio.append(f"   Servidores: {len(servidores)}")
            
            for servidor in servidores:
                status = "🟢" if servidor.get("ativo", True) else "🔴"
                tipo_icon = "🖥️"
                relatorio.append(f"     {status} {tipo_icon} {servidor.get('nome')} ({servidor.get('ip')})")
            
            relatorio.append("")
        
        return "\n".join(relatorio)

def main():
    """Função principal para demonstração"""
    gerenciador = GerenciadorRegionais()
    
    print("🏢 Gerenciador de Regionais e Servidores")
    print("=" * 40)
    
    # Migra estrutura antiga se existir
    if os.path.exists("servidores.json"):
        resposta = input("Deseja migrar a estrutura antiga? (s/n): ")
        if resposta.lower() == 's':
            gerenciador.migrar_estrutura_antiga()
    
    # Gera relatório
    print("\n" + gerenciador.gerar_relatorio())
    
    # Menu interativo
    while True:
        print("\n📋 MENU:")
        print("1. Listar regionais")
        print("2. Adicionar regional")
        print("3. Adicionar servidor")
        print("4. Listar servidores")
        print("5. Gerar relatório")
        print("0. Sair")
        
        opcao = input("\nEscolha uma opção: ")
        
        if opcao == "1":
            regionais = gerenciador.listar_regionais()
            print(f"\n📍 Regionais ({len(regionais)}):")
            for regional in regionais:
                info = gerenciador.obter_regional(regional)
                print(f"  • {info.get('nome', regional)} ({regional})")
        
        elif opcao == "2":
            codigo = input("Código da regional: ").upper()
            nome = input("Nome da regional: ")
            descricao = input("Descrição (opcional): ")
            gerenciador.adicionar_regional(codigo, nome, descricao)
            print("✅ Regional adicionada!")
        
        elif opcao == "3":
            regionais = gerenciador.listar_regionais()
            if not regionais:
                print("❌ Nenhuma regional cadastrada")
                continue
            
            print("Regionais disponíveis:")
            for i, regional in enumerate(regionais, 1):
                info = gerenciador.obter_regional(regional)
                print(f"  {i}. {info.get('nome', regional)}")
            
            try:
                escolha = int(input("Escolha a regional: ")) - 1
                codigo_regional = regionais[escolha]
                
                servidor = {
                    "id": input("ID do servidor: "),
                    "nome": input("Nome do servidor: "),
                    "tipo": "vm",
                    "tipo_monitoramento": "vm",
                    "ip": input("IP: "),
                    "usuario": input("Usuário: "),
                    "senha": input("Senha: "),
                    "modelo": input("Modelo (opcional): "),
                    "sistema_operacional": input("Sistema Operacional (opcional): "),
                    "funcao": input("Função (opcional): ")
                }
                
                gerenciador.adicionar_servidor(codigo_regional, servidor)
                print("✅ Servidor adicionado!")
                
            except (ValueError, IndexError):
                print("❌ Opção inválida")
        
        elif opcao == "4":
            servidores = gerenciador.listar_todos_servidores()
            print(f"\n🖥️  Servidores ({len(servidores)}):")
            for servidor in servidores:
                status = "🟢" if servidor.get("ativo", True) else "🔴"
                tipo_icon = "🖥️"
                print(f"  {status} {tipo_icon} {servidor.get('nome')} ({servidor.get('ip')}) - {servidor.get('nome_regional')}")
        
        elif opcao == "5":
            print("\n" + gerenciador.gerar_relatorio())
        
        elif opcao == "0":
            break
        
        else:
            print("❌ Opção inválida")

    

if __name__ == "__main__":
    main()
