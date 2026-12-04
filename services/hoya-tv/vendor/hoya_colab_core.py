import datetime as dt
import getpass
import http.cookiejar
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo


class FalhaAPI(Exception):
    def __init__(self, categoria, http=None):
        self.categoria = categoria
        self.http = http
        super().__init__(categoria + (f" (HTTP {http})" if http else ""))


class SemRedirecionamento(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ClienteHOYA:
    """Login e consultas de relatório; mantém cookies somente na memória."""

    def __init__(self, perfil="manual", origem="https://ccsomni.oc-jrc.com.br"):
        if perfil not in ("manual", "exemplo_python"):
            raise ValueError("Perfil inválido.")
        p = urllib.parse.urlsplit(origem)
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.query or p.fragment or p.path not in ("", "/"):
            raise ValueError("A origem deve ser HTTPS, sem credenciais, parâmetros ou caminho.")
        self.origem = origem.rstrip("/")
        self.perfil = perfil
        self.prefixo = "/softdial" if perfil == "manual" else "/softdial/one"
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies),
            SemRedirecionamento(),
        )
        self.login_info = None
        self.autenticado = False

    def requisitar(self, caminho, metodo="GET", parametros=None, corpo=None):
        if not caminho.startswith(self.prefixo + "/") or "?" in caminho or "#" in caminho:
            raise ValueError("Caminho fora do perfil selecionado.")
        url = self.origem + caminho
        if parametros:
            url += "?" + urllib.parse.urlencode(parametros)
        cabecalhos = {"Accept": "application/json"}
        dados = None
        if corpo is not None:
            dados = json.dumps(corpo, ensure_ascii=False).encode("utf-8")
            cabecalhos["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=dados, headers=cabecalhos, method=metodo)
        try:
            with self.opener.open(req, timeout=20) as resposta:
                bruto = resposta.read(4_000_001)
                if len(bruto) > 4_000_000:
                    raise FalhaAPI("Resposta maior que o limite desta validação", resposta.status)
                info = {"http": resposta.status, "content_type": resposta.headers.get("Content-Type", "").split(";")[0]}
        except urllib.error.HTTPError as erro:
            codigo = erro.code
            # O corpo nunca é exibido: pode conter credenciais ou dados pessoais.
            mensagem = erro.read(4096).decode("utf-8", "replace").lower()
            erro.close()
            if codigo in (301, 302, 303, 307, 308):
                categoria = "Redirecionamento recebido; conferir perfil/endereço"
            elif codigo == 401 or "session has expired" in mensagem or "please login" in mensagem:
                self.autenticado = False
                categoria = "Autenticação recusada ou sessão expirada"
            elif codigo == 403:
                categoria = "Acesso negado; conferir permissões ou restrição de origem"
            elif codigo == 429:
                categoria = "Limite de requisições; interromper e tentar mais tarde"
            elif codigo in (404, 405):
                categoria = "Rota ou método não disponível neste perfil"
            elif codigo == 400:
                categoria = "Consulta recusada; conferir tipo, campos e parâmetros"
            else:
                categoria = "Falha HTTP na consulta"
            raise FalhaAPI(categoria, codigo) from None
        except urllib.error.URLError as erro:
            if isinstance(erro.reason, ssl.SSLError):
                categoria = "Falha de certificado ou negociação HTTPS"
            elif isinstance(erro.reason, (TimeoutError, socket.timeout)):
                categoria = "Tempo de conexão/resposta excedido"
            else:
                categoria = "Conexão indisponível; verificar rede e endereço"
            raise FalhaAPI(categoria) from None
        except (TimeoutError, socket.timeout):
            raise FalhaAPI("Tempo de conexão/resposta excedido") from None
        except ssl.SSLError:
            raise FalhaAPI("Falha de certificado ou negociação HTTPS") from None

        if not bruto.strip():
            return info, None
        try:
            documento = json.loads(bruto.decode("utf-8-sig"))
        except (UnicodeError, json.JSONDecodeError):
            raise FalhaAPI("Resposta não JSON; pode ser página de acesso", info["http"]) from None
        return info, documento

    def login(self, usuario, senha):
        self.cookies.clear()
        self.autenticado = False
        if self.perfil == "manual":
            caminho = self.prefixo + "/repository/hoya/api/auth/Login"
            parametros = {"includeUser": "true"}
            corpo = {"User": usuario, "Password": senha}
        else:
            caminho = self.prefixo + "/repository/hoya/api/auth/LogIn"
            parametros = None
            corpo = {"user": usuario, "password": senha}
        try:
            info, documento = self.requisitar(caminho, "POST", parametros, corpo)
        finally:
            corpo.clear()
        token_presente = isinstance(documento, dict) and any(
            bool(documento.get(k)) for k in ("access_token", "accessToken", "token")
        )
        self.login_info = {"http": info["http"], "cookies_recebidos": len(self.cookies), "token_no_corpo": token_presente}
        if isinstance(documento, dict) and (documento.get("success") is False or documento.get("error")):
            raise FalhaAPI("Login respondeu com erro de aplicação", info["http"])
        if not len(self.cookies):
            raise FalhaAPI("Login sem cookie; este fluxo ainda exige confirmar a autenticação", info["http"])
        self.autenticado = True
        return dict(self.login_info)

    def consultar(self, subconjunto, tipo, campos, inicio=None, fim=None, limite=5, filtros=None):
        if not self.autenticado:
            raise FalhaAPI("Faça login antes da consulta")
        if subconjunto not in ("live", "history"):
            raise ValueError("Subconjunto inválido.")
        if not isinstance(limite, int) or not 1 <= limite <= 20:
            raise ValueError("Nesta validação, use um limite entre 1 e 20.")
        if not isinstance(campos, list) or not campos or not all(isinstance(c, str) and c for c in campos):
            raise ValueError("Informe uma lista de campos.")
        parametros = {"type": tipo, "fields": json.dumps(campos, ensure_ascii=False), "page": 1, "offset": 0, "limit": limite}
        if subconjunto == "history":
            if not inicio or not fim:
                raise ValueError("Informe início e fim do histórico.")
            ini = dt.datetime.strptime(inicio, "%Y-%m-%d %H:%M:%S")
            final = dt.datetime.strptime(fim, "%Y-%m-%d %H:%M:%S")
            if final <= ini:
                raise ValueError("O fim deve ser posterior ao início.")
            if final - ini > dt.timedelta(days=7):
                raise ValueError("Para esta validação, escolha um intervalo de até sete dias.")
            parametros.update(start=inicio, end=fim)
        if filtros:
            permitidos = {"eq", "gte", "lte", "ne", "lt", "gt", "like"}
            if not isinstance(filtros, list) or any(
                not isinstance(f, dict) or set(f) != {"property", "filterOperator", "value"} or f["filterOperator"] not in permitidos
                for f in filtros
            ):
                raise ValueError("Formato de filtro inválido.")
            parametros["filter"] = json.dumps(filtros, ensure_ascii=False)
        return self.requisitar(self.prefixo + "/repserver/hoya/" + subconjunto, parametros=parametros)

    def encerrar(self):
        # Só o caminho manual foi comprovado no material e na validação realizada.
        try:
            if self.perfil == "manual" and self.autenticado:
                info, _ = self.requisitar(self.prefixo + "/repository/hoya/api/auth/logout", "POST")
                return {"logout_http": info["http"]}
            return {"logout_http": None, "observacao": "Cookies locais descartados"}
        finally:
            self.cookies.clear()
            self.autenticado = False


def registros_de_resumo(valor):
    if isinstance(valor, list):
        return [x for x in valor if isinstance(x, dict)]
    if isinstance(valor, dict) and valor:
        return [valor]
    return []


def caminhos_campos(valor, prefixo="", profundidade=0):
    saida = set()
    if not isinstance(valor, dict) or profundidade > 3:
        return saida
    for chave, filho in valor.items():
        caminho = (prefixo + "." if prefixo else "") + str(chave)
        saida.add(caminho)
        if isinstance(filho, dict):
            saida.update(caminhos_campos(filho, caminho, profundidade + 1))
    return saida


def analisar_retorno(documento, campos):
    if not isinstance(documento, dict):
        raise FalhaAPI("Formato inesperado: o relatório não é um objeto JSON")
    if documento.get("success") is False or documento.get("error") or documento.get("errors"):
        raise FalhaAPI("A API retornou um erro de aplicação")
    estado = documento.get("status")
    if isinstance(estado, str) and estado.casefold() not in ("ok", "success", "successful"):
        raise FalhaAPI("A API retornou status de aplicação diferente de OK")
    if "items" not in documento and "totalSummary" not in documento:
        raise FalhaAPI("Resposta sem items ou totalSummary; conferir rota e sessão")
    itens = documento.get("items", [])
    if not isinstance(itens, list) or any(not isinstance(x, dict) for x in itens):
        raise FalhaAPI("Formato de items diferente da lista de objetos documentada")
    resumo_original = documento.get("totalSummary")
    if resumo_original is not None and not isinstance(resumo_original, (list, dict)):
        raise FalhaAPI("Formato de totalSummary inesperado")
    if isinstance(resumo_original, list) and any(not isinstance(x, dict) for x in resumo_original):
        raise FalhaAPI("totalSummary contém elementos que não são objetos")
    resumos = registros_de_resumo(resumo_original)
    total = documento.get("total")
    total = total if isinstance(total, (int, float)) and not isinstance(total, bool) else None
    if itens:
        situacao = "Registros recebidos"
    elif resumos:
        situacao = "Resumo presente; items vazio"
    elif total is not None and total > 0:
        situacao = "Total informado; nenhum registro/resumo retornado"
    else:
        situacao = "Resposta válida, sem registros/resumos nesta consulta"
    campos_itens = sorted({k for item in itens for k in item})
    campos_resumos = sorted({k for item in resumos for k in item})
    verificacao = []
    for campo in campos:
        verificacao.append({
            "campo": campo,
            "presente_em_items": sum(campo in x for x in itens),
            "nao_nulo_em_items": sum(x.get(campo) is not None for x in itens),
            "presente_em_resumos": sum(campo in x for x in resumos),
            "nao_nulo_em_resumos": sum(x.get(campo) is not None for x in resumos),
        })
    return {
        "situacao": situacao,
        "chaves_envelope": sorted(documento),
        "total_informado_pela_api": total,
        "itens_recebidos": len(itens),
        "resumos_recebidos": len(resumos),
        "formato_totalSummary": type(resumo_original).__name__,
        "campos_items": campos_itens,
        "campos_totalSummary": campos_resumos,
        "caminhos_items": sorted({c for x in itens for c in caminhos_campos(x)}),
        "caminhos_totalSummary": sorted({c for x in resumos for c in caminhos_campos(x)}),
        "campos_solicitados": verificacao,
    }


def mostrar_tabela(linhas):
    if not linhas:
        print("Nenhuma linha para mostrar.")
        return
    try:
        import pandas as pd
        from IPython.display import display
        display(pd.DataFrame(linhas))
    except ImportError:
        print(json.dumps(linhas, ensure_ascii=False, indent=2))


def rodar_consultas(cliente, consultas, inicio, fim, limite=5):
    resultados = []
    respostas_em_memoria = {}
    for consulta in consultas:
        registro = {"consulta": consulta["nome"], "subconjunto": consulta["subconjunto"], "tipo": consulta["tipo"], "limite_solicitado": limite}
        print("Consultando:", consulta["nome"])
        try:
            info, documento = cliente.consultar(
                consulta["subconjunto"], consulta["tipo"], consulta["campos"],
                inicio, fim, limite,
            )
            registro.update(info)
            registro.update(analisar_retorno(documento, consulta["campos"]))
            respostas_em_memoria[consulta["nome"]] = documento
        except FalhaAPI as erro:
            registro.update(situacao=erro.categoria, http=erro.http if erro.http is not None else registro.get("http"), itens_recebidos=0, resumos_recebidos=0)
            resultados.append(registro)
            if not cliente.autenticado or erro.http in (401, 403, 429):
                print("Consultas interrompidas:", erro.categoria)
                break
            continue
        resultados.append(registro)
    return resultados, respostas_em_memoria
