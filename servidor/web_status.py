"""Módulo de status web e configuração parcial do Kindle Painel.

Contém análise do histórico de bateria, serialização segura do estado para JSON,
validação estrita de alterações parciais de configuração e geração da página HTML
de status/controle (100% stdlib, sem dependências externas).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
import ipaddress
import json
import math
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import zlib

_LINHA_BATERIA_RE = re.compile(r"^\s*(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})\s+(-?\d+)(.*)$")
_IANA_TZ_RE = re.compile(r"^[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)*$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_COTACAO_RE = re.compile(r"^[A-Z0-9]{2,6}-[A-Z]{3}$")

SAFE_CONFIG_KEYS = (
    "porta",
    "lat",
    "lon",
    "cidade",
    "apps_ignorados",
    "apps_chamada_ignorados",
    "ocioso_min",
    "rotacao",
    "tz",
    "tz_offset",
    "pagina",
    "rotativo",
    "rotativo_seg",
    "fotos_seg",
    "tarefas_arquivo",
    "alerta_atraso",
    "alerta_bateria",
    "ota",
    "bandeja",
    "kindle_ip",
    "auto_musica",
    "noturno_inicio",
    "noturno_fim",
    "noturno_estilo",
    "contagens",
    "agentes_ativos",
    "sites_monitor",
    "github_repos",
    "regras_pagina",
    "auto_regras",
    "playlists",
    "rss_urls",
    "cotacoes",
    "xkcd_ativo",
    "malvados_ativo",
    "relogio_modo",
)

_CLIMA_CAMPOS_SEGUROS = (
    "temp",
    "desc",
    "max",
    "min",
    "chuva",
    "sensacao",
    "umidade",
    "vento",
    "codigo",
)

_NOMES_RESERVADOS_WIN = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def _iso(valor: Any) -> str | None:
    if isinstance(valor, datetime):
        return valor.isoformat()
    if isinstance(valor, date):
        return valor.isoformat()
    return None


def _json_safe(valor: Any) -> Any:
    if isinstance(valor, (datetime, date)):
        return valor.isoformat()
    if isinstance(valor, dict):
        return {str(k): _json_safe(v) for k, v in valor.items()}
    if isinstance(valor, (list, tuple)):
        return [_json_safe(v) for v in valor]
    return valor


def analisar_bateria(log_path: Path, agora: datetime) -> dict[str, Any]:
    """Lê o log de bateria e estima taxa de descarga (%/h) e autonomia restante."""
    caminho = Path(log_path)
    if not caminho.exists() or not caminho.is_file():
        return {
            "pontos": [],
            "taxa_pct_hora": None,
            "autonomia_horas": None,
            "ultimo": None,
        }

    try:
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {
            "pontos": [],
            "taxa_pct_hora": None,
            "autonomia_horas": None,
            "ultimo": None,
        }

    tz = agora.tzinfo
    parseados: list[tuple[datetime, dict[str, Any]]] = []

    for linha in linhas:
        m = _LINHA_BATERIA_RE.match(linha)
        if not m:
            continue
        data_s, hora_s, pct_s, resto = m.groups()
        try:
            dt = datetime.strptime(f"{data_s} {hora_s}", "%Y-%m-%d %H:%M")
            pct = int(pct_s)
        except ValueError:
            continue
        if not 0 <= pct <= 100:
            continue
        if tz is not None:
            dt = dt.replace(tzinfo=tz)

        tokens = resto.split()
        carregando = "carregando" in tokens
        noturno = "noturno" in tokens
        proxima_em: int | None = None
        for tok in tokens:
            if tok.startswith("proxima_em=") and tok.endswith("s"):
                bruto = tok[len("proxima_em="):-1]
                if bruto.isdigit():
                    proxima_em = int(bruto)

        ponto = {
            "ts": dt.isoformat(),
            "label": dt.strftime("%d/%m %H:%M"),
            "pct": pct,
            "carregando": carregando,
            "noturno": noturno,
            "proxima_em": proxima_em,
        }
        parseados.append((dt, ponto))

    taxa_pct_hora: float | None = None
    autonomia_horas: float | None = None

    if parseados and not parseados[-1][1]["carregando"]:
        trecho: list[tuple[datetime, dict[str, Any]]] = [parseados[-1]]
        for idx in range(len(parseados) - 2, -1, -1):
            prev_dt, prev_pt = parseados[idx]
            _curr_dt, curr_pt = trecho[-1]
            if prev_pt["carregando"]:
                break
            if curr_pt["pct"] - prev_pt["pct"] >= 5:
                break
            trecho.append((prev_dt, prev_pt))
        trecho.reverse()

        if len(trecho) >= 2:
            first_dt, first_pt = trecho[0]
            last_dt, last_pt = trecho[-1]
            segundos = (last_dt - first_dt).total_seconds()
            drop = first_pt["pct"] - last_pt["pct"]
            if segundos >= 1800 and drop > 0:
                horas = segundos / 3600.0
                taxa = round(drop / horas, 2)
                if taxa > 0:
                    taxa_pct_hora = taxa
                    autonomia_horas = round(last_pt["pct"] / taxa, 1)

    pontos = [pt for _, pt in parseados]
    return {
        "pontos": pontos[-200:],
        "taxa_pct_hora": taxa_pct_hora,
        "autonomia_horas": autonomia_horas,
        "ultimo": pontos[-1] if pontos else None,
    }


def json_status(
    estado: dict[str, Any],
    cfg: dict[str, Any],
    agora: datetime,
    bateria_info: dict[str, Any],
    tarefas: list[str],
    coletor_parado: datetime | None = None,
) -> dict[str, Any]:
    """Serializa estado operacional sem expor segredos ou objetos não-JSON."""
    musica_raw = estado.get("musica")
    if isinstance(musica_raw, dict):
        musica = {
            str(k): _json_safe(v)
            for k, v in musica_raw.items()
            if k not in ("capa", "capa_g", "thumb")
        }
    else:
        musica = None

    notificacoes = [
        {str(k): _json_safe(v) for k, v in item.items()}
        for item in (estado.get("notificacoes") or [])
        if isinstance(item, dict)
    ]

    sensores = {
        str(nome): {str(k): _json_safe(v) for k, v in dados.items()}
        for nome, dados in (estado.get("sensores") or {}).items()
        if isinstance(dados, dict)
    }

    agenda: list[dict[str, Any]] = []
    for item in (estado.get("agenda") or [])[:15]:
        if isinstance(item, (tuple, list)) and len(item) >= 3:
            ini, titulo, dia_todo = item[0], item[1], item[2]
            agenda.append({
                "inicio": _iso(ini) if isinstance(ini, (datetime, date)) else str(ini),
                "titulo": str(titulo),
                "dia_todo": bool(dia_todo),
            })
        elif isinstance(item, dict):
            agenda.append(_json_safe(item))

    k = estado.get("kindle")
    esperado = k.get("esperado") if isinstance(k, dict) else None
    alerta_atraso = cfg.get("alerta_atraso", 900)
    atrasado = bool(
        isinstance(k, dict)
        and isinstance(esperado, datetime)
        and agora > esperado + timedelta(seconds=alerta_atraso)
    )
    kindle = {
        "visto": _iso(k.get("visto")) if isinstance(k, dict) else None,
        "esperado": _iso(esperado),
        "atrasado": atrasado,
        "bateria": estado.get("bateria"),
        "carregando": bool(estado.get("carregando", False)),
        "pagina_manual": k.get("pagina_manual") if isinstance(k, dict) else None,
        "limpar_pagina_pendente": bool(estado.get("limpar_pagina", False)),
        "ip": k.get("ip") if isinstance(k, dict) else None,
        "alertou_contato": bool(k.get("alertou_contato", False)) if isinstance(k, dict) else False,
        "alertou_bateria": bool(k.get("alertou_bateria", False)) if isinstance(k, dict) else False,
    }

    rec = estado.get("recado")
    if (
        isinstance(rec, dict)
        and isinstance(rec.get("ate"), datetime)
        and rec["ate"] > agora
    ):
        recado: dict[str, Any] | None = {
            "texto": str(rec.get("texto", "")),
            "tipo": str(rec.get("tipo", "recado")),
            "ate": rec["ate"].isoformat(),
            "resta_seg": int((rec["ate"] - agora).total_seconds()),
        }
    else:
        recado = None

    ch = estado.get("chamada")
    if isinstance(ch, dict):
        chamada = {
            "mic": [str(x) for x in (ch.get("mic") or [])],
            "cam": [str(x) for x in (ch.get("cam") or [])],
            "ativo": bool(ch.get("ativo", False)),
        }
    else:
        chamada = {"mic": [], "cam": [], "ativo": False}

    clima_raw = estado.get("clima")
    if isinstance(clima_raw, dict):
        clima: dict[str, Any] | None = {
            campo: _json_safe(clima_raw[campo])
            for campo in _CLIMA_CAMPOS_SEGUROS
            if campo in clima_raw
        }
        if isinstance(clima_raw.get("horas"), (list, tuple)):
            horas_out = []
            for h in clima_raw["horas"][:12]:
                if isinstance(h, (tuple, list)) and len(h) >= 3:
                    horas_out.append({
                        "hora": _iso(h[0]),
                        "temp": _json_safe(h[1]),
                        "chuva": _json_safe(h[2]),
                    })
                else:
                    horas_out.append(_json_safe(h))
            clima["horas"] = horas_out
        clima["dias"] = _json_safe(clima_raw.get("dias", []))
    else:
        clima = None

    config_segura = {
        chave: _json_safe(cfg[chave])
        for chave in SAFE_CONFIG_KEYS
        if chave in cfg
    }

    ag_bruto = estado.get("agentes")
    ag_alerta = (ag_bruto.get("alerta_ativo") if isinstance(ag_bruto, dict) else None)
    if not ag_alerta and isinstance(estado.get("alertas_agentes"), dict):
        validos = [
            v for v in estado["alertas_agentes"].values()
            if isinstance(v, dict) and isinstance(v.get("ate"), datetime) and v["ate"] > agora
            and v.get("estado") in ("permissao", "esperando")
        ]
        if validos:
            validos.sort(key=lambda v: (1 if v["estado"] == "permissao" else 0, v["ts"].timestamp()), reverse=True)
            ag_alerta = validos[0]

    valores_raw = estado.get("valores")
    valores: dict[str, dict[str, Any]] = {}
    if isinstance(valores_raw, dict):
        for chave_v, item_v in valores_raw.items():
            if not isinstance(item_v, dict):
                continue
            ate_v = item_v.get("ate")
            if ate_v is not None:
                if not isinstance(ate_v, datetime) or ate_v <= agora:
                    continue
            valores[str(chave_v)] = {
                "texto": str(item_v.get("texto", "")),
                "ate": _iso(ate_v),
                "ts": _json_safe(item_v.get("ts")),
            }

    ff = estado.get("foto_fixa")
    foto_fixa = (
        ff.get("nome")
        if isinstance(ff, dict) and isinstance(ff.get("ate"), datetime) and ff["ate"] > agora
        else None
    )

    return {
        "agora": _iso(agora),
        "pagina_versao": PAGINA_VERSAO,
        "musica": musica,
        "notificacoes": notificacoes,
        "sensores": sensores,
        "agenda": agenda,
        "kindle": kindle,
        "recado": recado,
        "chamada": chamada,
        "noturno_pausado": bool(estado.get("noturno_pausado", False)),
        "clima": clima,
        "pc": _json_safe(estado.get("pc")),
        "coletor_parado": _iso(coletor_parado) if coletor_parado else None,
        "agentes": _json_safe(ag_bruto),
        "alerta_agente": _json_safe(ag_alerta),
        "valores": valores,
        "sites": _json_safe(estado.get("sites")),
        "github": _json_safe(estado.get("github")),
        "rss": _json_safe((estado.get("rss") or [])[:6]),
        "cotacoes": _json_safe(estado.get("cotacoes") or []),
        "foto_fixa": foto_fixa,
        "janela_ativa": _json_safe(estado.get("janela_ativa")),
        "bateria_info": _json_safe(bateria_info),
        "tarefas": [str(t) for t in (tarefas or [])],
        "config": config_segura,
    }


def _validar_lista_apps(campo: str, valor: Any) -> list[str]:
    if not isinstance(valor, list):
        raise ValueError(f"{campo} deve ser uma lista de textos")
    if len(valor) > 50:
        raise ValueError(f"{campo} excede o limite de 50 itens")
    limpos: list[str] = []
    for item in valor:
        if not isinstance(item, str):
            raise ValueError(f"{campo} deve conter apenas textos")
        texto = item.strip()
        if not texto or len(texto) > 80:
            raise ValueError(f"item inválido em {campo}")
        if any(ord(c) < 32 or ord(c) == 127 for c in texto):
            raise ValueError(f"caractere inválido em {campo}")
        limpos.append(texto)
    return limpos


def _validar_int_faixa(campo: str, valor: Any, minimo: int, maximo: int) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int):
        raise ValueError(f"{campo} deve ser inteiro")
    if not (minimo <= valor <= maximo):
        raise ValueError(f"{campo} fora da faixa [{minimo}, {maximo}]")
    return valor


def _validar_tz(valor: Any) -> str:
    if not isinstance(valor, str) or not valor or len(valor) > 64:
        raise ValueError("tz deve ser texto entre 1 e 64 caracteres")
    if any(ord(c) <= 32 or ord(c) >= 127 for c in valor) or ".." in valor:
        raise ValueError("tz contém caracteres inválidos")
    try:
        ZoneInfo(valor)
        return valor
    except ZoneInfoNotFoundError:
        if _IANA_TZ_RE.fullmatch(valor):
            return valor
        raise ValueError("tz inválido") from None
    except ValueError as exc:
        raise ValueError("tz inválido") from exc


def _validar_tarefas_arquivo(valor: Any) -> str:
    if not isinstance(valor, str):
        raise ValueError("tarefas_arquivo deve ser texto")
    if not valor or len(valor) > 64:
        raise ValueError("tarefas_arquivo deve ter entre 1 e 64 caracteres")
    if valor != valor.strip() or any(ord(c) < 32 or ord(c) == 127 for c in valor):
        raise ValueError("tarefas_arquivo contém caracteres inválidos")
    if any(sep in valor for sep in ("/", "\\", "..", ":")):
        raise ValueError("tarefas_arquivo deve ser apenas um nome de arquivo")
    p = Path(valor)
    if p.name != valor or valor.startswith("."):
        raise ValueError("tarefas_arquivo inválido")
    if p.suffix.lower() not in (".md", ".txt"):
        raise ValueError("tarefas_arquivo deve terminar em .md ou .txt")
    if p.stem.lower() in _NOMES_RESERVADOS_WIN:
        raise ValueError("tarefas_arquivo usa nome reservado do sistema")
    return valor


def _validar_intervalo_seg(campo: str, valor: Any) -> int:
    # o Kindle desenha a cada 10/15/20/30 s ou em minutos inteiros
    v = _validar_int_faixa(campo, valor, 10, 86400)
    if v < 60 and 60 % v or v > 60 and v % 60:
        raise ValueError(f"{campo} deve ser 10, 15, 20, 30 ou múltiplo de 60")
    return v


def _validar_hhmm(campo: str, valor: Any, permitir_vazio: bool = False) -> str:
    if not isinstance(valor, str):
        raise ValueError(f"{campo} deve ser texto")
    v = valor.strip()
    if not v and permitir_vazio:
        return ""
    if not re.fullmatch(r"\d{2}:\d{2}", v):
        raise ValueError(f"{campo} deve usar formato HH:MM")
    hh, mm = int(v[:2]), int(v[3:])
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        raise ValueError(f"{campo} com hora inválida")
    return v


def _validar_url_http(campo: str, valor: Any) -> str:
    if not isinstance(valor, str):
        raise ValueError(f"url inválida em {campo}")
    url_str = valor.strip()
    if not url_str or len(url_str) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in url_str):
        raise ValueError(f"url inválida em {campo}")
    parsed = urlparse(url_str)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"url em {campo} deve usar http(s)://")
    return url_str


def _validar_campo_config(chave: str, valor: Any) -> Any:
    if chave in ("apps_ignorados", "apps_chamada_ignorados"):
        return _validar_lista_apps(chave, valor)
    if chave == "ocioso_min":
        return _validar_int_faixa(chave, valor, 1, 1440)
    if chave == "rotacao":
        if isinstance(valor, bool) or not isinstance(valor, int) or valor not in (90, 270):
            raise ValueError("rotacao deve ser 90 ou 270")
        return valor
    if chave == "tz":
        return _validar_tz(valor)
    if chave == "tz_offset":
        if isinstance(valor, bool) or not isinstance(valor, (int, float)):
            raise ValueError("tz_offset deve ser numérico")
        num = float(valor)
        if not math.isfinite(num) or not (-12.0 <= num <= 14.0):
            raise ValueError("tz_offset fora da faixa [-12, 14]")
        return valor
    if chave == "pagina":
        return _validar_int_faixa(chave, valor, 0, 9)
    if chave == "rotativo":
        if not isinstance(valor, list) or len(valor) > 10:
            raise ValueError("rotativo deve ser lista de até 10 páginas")
        return [_validar_int_faixa(chave, p, 0, 9) for p in valor]
    if chave in ("rotativo_seg", "fotos_seg"):
        return _validar_intervalo_seg(chave, valor)
    if chave == "tarefas_arquivo":
        return _validar_tarefas_arquivo(valor)
    if chave == "alerta_atraso":
        return _validar_int_faixa(chave, valor, 60, 86400)
    if chave == "alerta_bateria":
        return _validar_int_faixa(chave, valor, 0, 100)
    if chave in ("ota", "auto_musica", "agentes_ativos", "auto_regras", "xkcd_ativo", "malvados_ativo"):
        if not isinstance(valor, bool):
            raise ValueError(f"{chave} deve ser booleano")
        return valor
    if chave in ("noturno_inicio", "noturno_fim"):
        return _validar_hhmm(chave, valor, permitir_vazio=True)
    if chave == "noturno_estilo":
        if valor not in ("padrao", "relogio_escuro"):
            raise ValueError("noturno_estilo deve ser 'padrao' ou 'relogio_escuro'")
        return valor
    if chave == "relogio_modo":
        if valor not in ("mapa", "ilustrado", "simples", "extenso"):
            raise ValueError("relogio_modo deve ser 'mapa', 'ilustrado', 'simples' ou 'extenso'")
        return valor
    if chave == "contagens":
        if not isinstance(valor, list) or len(valor) > 10:
            raise ValueError("contagens deve ser lista de até 10 itens")
        saida = []
        for item in valor:
            if not isinstance(item, dict):
                raise ValueError("item inválido em contagens")
            tit = str(item.get("titulo") or "").strip()
            dat = str(item.get("data") or "").strip()
            if not tit or len(tit) > 40:
                raise ValueError("título inválido em contagens")
            try:
                datetime.strptime(dat, "%Y-%m-%d")
            except ValueError:
                raise ValueError("data em contagens deve usar YYYY-MM-DD") from None
            saida.append({"titulo": tit, "data": dat})
        return saida
    if chave == "kindle_ip":
        if not isinstance(valor, str):
            raise ValueError("kindle_ip deve ser texto")
        v = valor.strip()
        if not v:
            return ""
        try:
            return str(ipaddress.ip_address(v))
        except ValueError:
            raise ValueError("kindle_ip deve ser um IP válido") from None
    if chave == "sites_monitor":
        if not isinstance(valor, list) or len(valor) > 8:
            raise ValueError("sites_monitor deve ser lista de até 8 itens")
        saida_sites: list[dict[str, str]] = []
        for item in valor:
            if isinstance(item, str):
                url_str = _validar_url_http("sites_monitor", item)
                raw_nome = None
            elif isinstance(item, dict):
                url_str = _validar_url_http("sites_monitor", item.get("url"))
                raw_nome = item.get("nome")
            else:
                raise ValueError("item inválido em sites_monitor")
            parsed = urlparse(url_str)
            if raw_nome is None:
                nome = parsed.netloc[:30]
            else:
                if not isinstance(raw_nome, str):
                    raise ValueError("nome inválido em sites_monitor")
                nome = raw_nome.strip()
                if not nome or len(nome) > 30 or any(ord(c) < 32 or ord(c) == 127 for c in nome):
                    raise ValueError("nome inválido em sites_monitor")
            saida_sites.append({"nome": nome, "url": url_str})
        return saida_sites
    if chave == "github_repos":
        if not isinstance(valor, list) or len(valor) > 5:
            raise ValueError("github_repos deve ser lista de até 5 itens")
        saida_repos: list[str] = []
        for item in valor:
            if not isinstance(item, str):
                raise ValueError("github_repos deve conter apenas textos")
            repo = item.strip()
            if not _REPO_RE.fullmatch(repo):
                raise ValueError("repositório inválido em github_repos")
            saida_repos.append(repo)
        return saida_repos
    if chave == "regras_pagina":
        if not isinstance(valor, list) or len(valor) > 10:
            raise ValueError("regras_pagina deve ser lista de até 10 itens")
        saida_regras: list[dict[str, Any]] = []
        for item in valor:
            if not isinstance(item, dict):
                raise ValueError("item inválido em regras_pagina")
            apps_raw = item.get("apps")
            if not isinstance(apps_raw, list) or not (1 <= len(apps_raw) <= 10):
                raise ValueError("apps em regras_pagina deve ter entre 1 e 10 itens")
            apps_limpos: list[str] = []
            for app in apps_raw:
                if not isinstance(app, str):
                    raise ValueError("app inválido em regras_pagina")
                app_s = app.strip()
                if not app_s or len(app_s) > 40 or any(ord(c) < 32 or ord(c) == 127 for c in app_s):
                    raise ValueError("app inválido em regras_pagina")
                apps_limpos.append(app_s)
            pagina = _validar_int_faixa("regras_pagina.pagina", item.get("pagina"), 0, 9)
            saida_regras.append({"apps": apps_limpos, "pagina": pagina})
        return saida_regras
    if chave == "rss_urls":
        if not isinstance(valor, list) or len(valor) > 6:
            raise ValueError("rss_urls deve ser lista de até 6 itens")
        return [_validar_url_http("rss_urls", item) for item in valor]
    if chave == "cotacoes":
        if not isinstance(valor, list) or len(valor) > 5:
            raise ValueError("cotacoes deve ser lista de até 5 itens")
        saida_cotacoes: list[str] = []
        for item in valor:
            if not isinstance(item, str):
                raise ValueError("cotacoes deve conter apenas textos")
            par = item.strip()
            if not _COTACAO_RE.fullmatch(par):
                raise ValueError("par inválido em cotacoes")
            saida_cotacoes.append(par)
        return saida_cotacoes
    if chave == "playlists":
        if not isinstance(valor, list) or len(valor) > 8:
            raise ValueError("playlists deve ser lista de até 8 itens")
        saida_playlists: list[dict[str, Any]] = []
        for item in valor:
            if not isinstance(item, dict):
                raise ValueError("item inválido em playlists")
            inicio = _validar_hhmm("playlists.inicio", item.get("inicio"))
            fim = _validar_hhmm("playlists.fim", item.get("fim"))
            pags_raw = item.get("paginas")
            if not isinstance(pags_raw, list) or not (1 <= len(pags_raw) <= 10):
                raise ValueError("paginas em playlists deve ter entre 1 e 10 itens")
            paginas = [_validar_int_faixa("playlists.paginas", p, 0, 9) for p in pags_raw]
            entrada: dict[str, Any] = {"inicio": inicio, "fim": fim, "paginas": paginas}
            if "seg" in item and item["seg"] is not None:
                entrada["seg"] = _validar_intervalo_seg("playlists.seg", item["seg"])
            saida_playlists.append(entrada)
        return saida_playlists
    raise ValueError(f"campo não permitido: {chave}")


def aplicar_config_parcial(dados: dict[str, Any], cfg: dict[str, Any], arq_config: Path) -> dict[str, Any]:
    """Valida subconjunto permitido de configurações, atualiza `cfg` e persiste em `arq_config`."""
    if not isinstance(dados, dict):
        raise ValueError("dados deve ser um objeto JSON")

    atualizados: dict[str, Any] = {}
    for chave, valor in dados.items():
        if not isinstance(chave, str):
            raise ValueError(f"campo não permitido: {chave}")
        atualizados[chave] = _validar_campo_config(chave, valor)

    caminho = Path(arq_config)
    existente: dict[str, Any] = {}
    if caminho.exists():
        conteudo = caminho.read_text(encoding="utf-8-sig").strip()
        if conteudo:
            carregado = json.loads(conteudo)
            if not isinstance(carregado, dict):
                raise ValueError("arquivo de configuração inválido")
            existente = carregado

    existente.update(atualizados)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    caminho.write_text(json.dumps(existente, ensure_ascii=False, indent=2), encoding="utf-8")
    cfg.update(atualizados)
    return atualizados


_HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Kindle Painel — Status</title>
  <style>
    :root {
      --bg: #0f1115;
      --card: #171b22;
      --card-alt: #1e242e;
      --border: #2c3442;
      --text: #f3f5f8;
      --muted: #9aa5b5;
      --accent: #38bdf8;
      --ok: #22c55e;
      --warn: #f59e0b;
      --err: #ef4444;
      --btn: #2563eb;
      --btn-hover: #1d4ed8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }
    .wrap {
      max-width: 1220px;
      margin: 0 auto;
      padding: 16px;
      display: grid;
      gap: 16px;
    }
    header {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
    }
    .hdr-main { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }
    h1 { margin: 0; font-size: 1.25rem; font-weight: 700; }
    .badge {
      display: inline-flex;
      align-items: center;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.82rem;
      font-weight: 700;
      background: var(--card-alt);
      border: 1px solid var(--border);
    }
    .badge.ok { background: rgba(34,197,94,.16); color: #86efac; border-color: rgba(34,197,94,.45); }
    .badge.warn { background: rgba(245,158,11,.18); color: #fcd34d; border-color: rgba(245,158,11,.45); }
    .badge.err { background: rgba(239,68,68,.18); color: #fca5a5; border-color: rgba(239,68,68,.45); }
    .badge.wait { background: rgba(56,189,248,.16); color: #7dd3fc; border-color: rgba(56,189,248,.45); }
    .hdr-meta {
      display: flex;
      flex-wrap: wrap;
      gap: 14px;
      color: var(--muted);
      font-size: 0.9rem;
    }
    .hdr-meta strong { color: var(--text); }
    .hdr-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .grid {
      display: grid;
      grid-template-columns: repeat(12, 1fr);
      gap: 16px;
    }
    .col-5 { grid-column: span 5; }
    .col-7 { grid-column: span 7; }
    .col-6 { grid-column: span 6; }
    .col-12 { grid-column: span 12; }
    @media (max-width: 920px) {
      .col-5, .col-7, .col-6 { grid-column: span 12; }
    }
    .card {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      display: flex;
      flex-direction: column;
      gap: 12px;
    }
    .card h2 {
      margin: 0;
      font-size: 1rem;
      font-weight: 700;
      color: var(--text);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
    }
    .banner {
      border-radius: 10px;
      padding: 12px 14px;
      border: 1px solid var(--warn);
      background: rgba(245,158,11,.13);
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }
    .banner.chamada {
      border-color: var(--err);
      background: rgba(239,68,68,.14);
    }
    .hidden { display: none !important; }
    .btn {
      appearance: none;
      border: 1px solid var(--border);
      background: var(--card-alt);
      color: var(--text);
      padding: 7px 12px;
      border-radius: 8px;
      font-size: 0.88rem;
      font-weight: 600;
      cursor: pointer;
    }
    .btn:hover { border-color: var(--accent); }
    .btn.primary { background: var(--btn); border-color: var(--btn); }
    .btn.primary:hover { background: var(--btn-hover); }
    .btn.danger { background: rgba(239,68,68,.2); border-color: rgba(239,68,68,.5); color: #fecaca; }
    .btn.active { background: var(--accent); color: #08121a; border-color: var(--accent); }
    .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    .preview-box {
      background: #0a0c0f;
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px;
      display: flex;
      justify-content: center;
      align-items: center;
      min-height: 260px;
    }
    .preview-box img {
      max-width: 100%;
      max-height: 520px;
      border-radius: 4px;
      background: #fff;
      display: block;
    }
    .preview-box:fullscreen {
      background: #000;
      padding: 16px;
    }
    .preview-box:fullscreen img {
      max-width: 96vw;
      max-height: 96vh;
    }
    #foto-input {
      max-width: 100%;
      font-size: 0.85rem;
      color: var(--muted);
    }
    label {
      display: flex;
      flex-direction: column;
      gap: 4px;
      font-size: 0.84rem;
      color: var(--muted);
    }
    label.inline {
      flex-direction: row;
      align-items: center;
      gap: 8px;
      color: var(--text);
      padding-top: 6px;
    }
    input[type="text"], input[type="number"], select, textarea {
      width: 100%;
      background: #0d1016;
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font: inherit;
      font-size: 0.92rem;
    }
    textarea { min-height: 150px; resize: vertical; font-family: ui-monospace, Consolas, monospace; }
    .form-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(155px, 1fr));
      gap: 10px;
    }
    .list {
      margin: 0;
      padding: 0;
      list-style: none;
      display: grid;
      gap: 8px;
    }
    .list li {
      background: var(--card-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 0.9rem;
    }
    .muted { color: var(--muted); font-size: 0.85rem; }
    .toast {
      position: fixed;
      right: 16px;
      bottom: 16px;
      background: var(--card-alt);
      border: 1px solid var(--accent);
      color: var(--text);
      padding: 10px 14px;
      border-radius: 10px;
      font-size: 0.9rem;
      box-shadow: 0 8px 24px rgba(0,0,0,.45);
      z-index: 50;
    }
    .toast.err { border-color: var(--err); color: #fecaca; }
    svg.chart { width: 100%; height: 200px; display: block; }
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <div class="hdr-main">
          <h1>Kindle Painel</h1>
          <span id="badge-status" class="badge wait">Carregando...</span>
          <span id="badge-bat" class="badge">--%</span>
          <span id="badge-aut" class="badge">Autonomia: --</span>
        </div>
        <div class="hdr-meta">
          <span>Último contato: <strong id="meta-visto">--</strong></span>
          <span>Próximo: <strong id="meta-esperado">--</strong></span>
          <span>Atualizado: <strong id="meta-sync">--</strong></span>
        </div>
      </div>
      <div class="hdr-actions">
        <button id="btn-noturno" type="button" class="btn">Modo noturno: --</button>
        <button id="btn-acordar" type="button" class="btn">Acordar Kindle</button>
        <button id="btn-refresh" type="button" class="btn primary">Atualizar agora</button>
      </div>
    </header>

    <div id="banner-versao" class="banner hidden" style="position: sticky; top: 8px; z-index: 10; background: var(--card-alt); border-color: var(--accent);">
      <div>O painel foi atualizado e esta página ficou desatualizada. Recarregue antes de salvar; o que não foi salvo se perde.</div>
      <button id="btn-recarregar" type="button" class="btn primary">Recarregar</button>
    </div>

    <div id="banner-chamada" class="banner chamada hidden">
      <div id="banner-chamada-txt"></div>
    </div>

    <div id="banner-recado" class="banner hidden">
      <div id="banner-recado-txt"></div>
      <button id="btn-cancel-recado" type="button" class="btn danger">Cancelar</button>
    </div>

    <div id="banner-pagina" class="banner hidden">
      <div id="banner-pagina-txt"></div>
      <button id="btn-voltar-auto" type="button" class="btn primary">Voltar ao automático</button>
    </div>

    <div class="grid">
      <section class="card col-5">
        <h2>
          <span>Pré-visualização ao vivo</span>
          <span class="row">
            <span class="muted" id="preview-page-lbl">Página 0</span>
            <button id="btn-fullscreen" type="button" class="btn">Tela cheia</button>
          </span>
        </h2>
        <div class="row" id="page-buttons">
          <button type="button" class="btn" data-pagina="0">0 Principal</button>
          <button type="button" class="btn" data-pagina="1">1 Semana &amp; Tarefas</button>
          <button type="button" class="btn" data-pagina="2">2 Status &amp; Bateria</button>
          <button type="button" class="btn" data-pagina="3">3 Relógio</button>
          <button type="button" class="btn" data-pagina="4">4 Tempo</button>
          <button type="button" class="btn" data-pagina="5">5 Música</button>
          <button type="button" class="btn" data-pagina="6">6 Fotos</button>
          <button type="button" class="btn" data-pagina="7">7 IA &amp; Agentes</button>
          <button type="button" class="btn" data-pagina="8">8 GitHub</button>
          <button type="button" class="btn" data-pagina="9">9 Jornal</button>
        </div>
        <div class="preview-box">
          <img id="preview-img" alt="Pré-visualização do painel">
        </div>
      </section>

      <section class="card col-7">
        <h2>
          <span>Histórico de bateria</span>
          <span class="muted" id="bat-taxa">Taxa: --</span>
        </h2>
        <div id="bat-chart-wrap"></div>
        <h2>
          <span>Baterias sem fio</span>
          <span class="muted" id="bt-battery-updated"></span>
        </h2>
        <ul id="bt-battery-list" class="list"></ul>

        <h2>Recado / Pomodoro</h2>
        <form id="form-recado">
          <div class="form-grid">
            <label style="grid-column: span 2;">
              Texto
              <input id="recado-texto" type="text" maxlength="160" placeholder="Ex.: Foco na tarefa / Volto já">
            </label>
            <label>
              Minutos
              <input id="recado-min" type="number" min="1" max="480" value="15">
            </label>
          </div>
          <div class="row" style="margin-top: 10px;">
            <button type="submit" class="btn primary">Enviar recado</button>
            <button type="button" id="btn-pomo-25" class="btn">Pomodoro 25m</button>
            <button type="button" id="btn-pomo-50" class="btn">Pomodoro 50m</button>
            <button type="button" id="btn-limpar-recado" class="btn danger">Limpar</button>
          </div>
        </form>
      </section>

      <section class="card col-6">
        <h2>
          <span>Tarefas</span>
          <span class="muted" id="tarefas-nome">tarefas.md</span>
        </h2>
        <form id="form-tarefas">
          <label>
            Uma tarefa por linha (use "- [ ] ..." ou texto simples)
            <textarea id="tarefas-texto" spellcheck="false"></textarea>
          </label>
          <div class="row" style="margin-top: 10px;">
            <button type="submit" class="btn primary">Salvar tarefas</button>
          </div>
        </form>
      </section>

      <section class="card col-6">
        <h2>Configuração rápida</h2>
        <form id="form-config">
          <div class="form-grid">
            <label>
              Página padrão
              <select id="cfg-pagina">
                <option value="0">0 Principal</option>
                <option value="1">1 Semana &amp; Tarefas</option>
                <option value="2">2 Status &amp; Bateria</option>
                <option value="3">3 Relógio</option>
                <option value="4">4 Tempo</option>
                <option value="5">5 Música</option>
                <option value="6">6 Fotos</option>
                <option value="7">7 IA &amp; Agentes</option>
                <option value="8">8 GitHub</option>
                <option value="9">9 Jornal</option>
              </select>
            </label>
            <label>
              Rotativo: páginas (Principal preenche com todas; vazio = desligado)
              <input id="cfg-rotativo" type="text" placeholder="0,4,5,6">
            </label>
            <label>
              Segundos em cada página (10, 15, 20, 30, 60, 120...)
              <input id="cfg-rotativo-seg" type="number" min="10" max="86400" list="seg-sugestoes">
              <datalist id="seg-sugestoes"><option value="10"><option value="15"><option value="20">
                <option value="30"><option value="60"><option value="120"><option value="300"></datalist>
            </label>
            <label>
              Segundos em cada foto (10, 15, 20, 30, 60, 120...)
              <input id="cfg-fotos-seg" type="number" min="10" max="86400" list="seg-sugestoes">
            </label>
            <label>
              Ocioso (min)
              <input id="cfg-ocioso" type="number" min="1" max="1440">
            </label>
            <label>
              Rotação
              <select id="cfg-rotacao">
                <option value="90">90°</option>
                <option value="270">270°</option>
              </select>
            </label>
            <label>
              Fuso horário (tz)
              <input id="cfg-tz" type="text" maxlength="64" placeholder="America/Fortaleza">
            </label>
            <label>
              Offset UTC (horas)
              <input id="cfg-tz-offset" type="number" step="0.5" min="-12" max="14">
            </label>
            <label>
              Arquivo de tarefas
              <input id="cfg-tarefas-arq" type="text" maxlength="64" placeholder="tarefas.md">
            </label>
            <label>
              Noturno início (HH:MM)
              <input id="cfg-noturno-ini" type="text" maxlength="5" placeholder="23:00">
            </label>
            <label>
              Noturno fim (HH:MM)
              <input id="cfg-noturno-fim" type="text" maxlength="5" placeholder="07:00">
            </label>
            <label>
              Estilo noturno
              <select id="cfg-noturno-estilo">
                <option value="padrao">Padrão (tela parada)</option>
                <option value="relogio_escuro">Relógio escuro</option>
              </select>
            </label>
            <label>
              Modelo do relógio (página 3)
              <select id="cfg-relogio-modo">
                <option value="mapa">Mapa de dia e noite</option>
                <option value="ilustrado">Clima ilustrado</option>
                <option value="simples">Números grandes</option>
                <option value="extenso">Hora por extenso</option>
              </select>
            </label>
          </div>
          <label style="margin-top: 10px;">
            Apps ignorados (separados por vírgula)
            <input id="cfg-apps-ign" type="text" placeholder="UniGetUI, Steam">
          </label>
          <label style="margin-top: 10px;">
            Sites monitorados (URLs separadas por vírgula)
            <input id="cfg-sites" type="text" placeholder="https://exemplo.com, ...">
          </label>
          <label style="margin-top: 10px;">
            Repositórios GitHub (separados por vírgula)
            <input id="cfg-gh-repos" type="text" placeholder="dono/repo1, dono/repo2">
          </label>
          <label style="margin-top: 10px;">
            Feeds RSS (URLs separadas por vírgula)
            <input id="cfg-rss" type="text" placeholder="https://hnrss.org/frontpage, ...">
          </label>
          <label style="margin-top: 10px;">
            Cotações (pares separados por vírgula)
            <input id="cfg-cotacoes" type="text" placeholder="USD-BRL, EUR-BRL, BTC-BRL">
          </label>
          <div class="row" style="justify-content: space-between; margin-top: 10px;">
            <div class="row">
              <label class="inline">
                <input id="cfg-ota" type="checkbox">
                Atualização OTA habilitada
              </label>
              <label class="inline">
                <input id="cfg-auto-mus" type="checkbox">
                Auto-foco na música
              </label>
              <label class="inline">
                <input id="cfg-auto-regras" type="checkbox">
                Troca automática por app
              </label>
              <label class="inline">
                <input id="cfg-xkcd" type="checkbox">
                Tirinha XKCD
              </label>
              <label class="inline">
                <input id="cfg-malvados" type="checkbox">
                Tirinha Malvados (humor adulto)
              </label>
            </div>
            <button type="submit" class="btn primary">Salvar config</button>
          </div>
        </form>
      </section>

      <section class="card col-6">
        <h2>Clima &amp; Sensores</h2>
        <div id="clima-box" class="muted">Sem dados de clima.</div>
        <ul id="sensores-list" class="list"></ul>
      </section>

      <section class="card col-6">
        <h2>Agenda</h2>
        <ul id="agenda-list" class="list"></ul>
      </section>

      <section class="card col-6">
        <h2>Notificações</h2>
        <ul id="notif-list" class="list"></ul>
      </section>

      <section class="card col-6">
        <h2>Música</h2>
        <div id="musica-box" class="muted">Nenhuma mídia ativa.</div>
      </section>

      <section class="card col-6">
        <h2>Fotos do painel</h2>
        <div class="row">
          <input id="foto-input" type="file" accept="image/*">
          <button id="btn-foto-upload" type="button" class="btn primary">Enviar foto</button>
        </div>
        <ul id="fotos-list" class="list"></ul>
      </section>

      <section class="card col-6">
        <h2>Kindle (SSH)</h2>
        <div class="row">
          <button id="btn-k-diag" type="button" class="btn">Diagnóstico</button>
          <button id="btn-k-ota" type="button" class="btn">Forçar OTA</button>
          <button id="btn-k-rst-painel" type="button" class="btn">Reiniciar painel</button>
          <button id="btn-k-reboot" type="button" class="btn danger">Reiniciar Kindle</button>
        </div>
        <pre id="kindle-diag-out" class="muted" style="white-space:pre-wrap;margin:0;font-size:0.8rem;"></pre>
      </section>

      <section class="card col-12">
        <h2>PC &amp; Agentes de IA</h2>
        <div id="pc-box" class="muted">Sem métricas do PC ainda.</div>
        <ul id="agentes-list" class="list"></ul>
        <ul id="extras-monitor" class="list"></ul>
      </section>
    </div>
  </div>
  <div id="toast" class="toast hidden"></div>

  <script>
    const TOKEN = __TOKEN_JSON__;
    const SVG_NS = "http://www.w3.org/2000/svg";
    const PAGINAS_NOMES = ["Principal", "Semana & Tarefas", "Status & Bateria", "Relógio", "Tempo", "Música", "Fotos", "IA & Agentes", "GitHub", "Jornal"];

    let paginaAtual = 0;
    let paginaInicializada = false;
    let noturnoPausado = false;
    let toastTimer = null;

    function el(tag, className, text) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined && text !== null) node.textContent = String(text);
      return node;
    }

    function svgEl(tag, attrs, text) {
      const node = document.createElementNS(SVG_NS, tag);
      if (attrs) {
        for (const [k, v] of Object.entries(attrs)) {
          node.setAttribute(k, String(v));
        }
      }
      if (text !== undefined && text !== null) node.textContent = String(text);
      return node;
    }

    function clearNode(node) {
      while (node.firstChild) node.removeChild(node.firstChild);
    }

    function showToast(msg, isErr) {
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.className = isErr ? "toast err" : "toast";
      if (toastTimer) clearTimeout(toastTimer);
      toastTimer = setTimeout(() => { t.className = "toast hidden"; }, 3200);
    }

    function fmtHora(iso) {
      if (!iso) return "--";
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return iso;
      return d.toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
    }

    function fmtResta(seg) {
      const s = Math.max(0, Number(seg) || 0);
      const m = Math.floor(s / 60);
      const r = s % 60;
      return m > 0 ? m + "m " + String(r).padStart(2, "0") + "s" : r + "s";
    }

    async function apiFetch(url, options) {
      const opts = options || {};
      const headers = Object.assign({}, opts.headers || {}, { "X-Token": TOKEN });
      if (opts.body && !headers["Content-Type"]) {
        headers["Content-Type"] = "application/json";
      }
      const resp = await fetch(url, Object.assign({}, opts, { headers }));
      let payload = null;
      const ctype = resp.headers.get("Content-Type") || "";
      if (ctype.includes("application/json")) {
        payload = await resp.json();
      } else {
        payload = await resp.text();
      }
      if (!resp.ok) {
        const errMsg = (payload && payload.erro) ? payload.erro : ("Erro HTTP " + resp.status);
        throw new Error(errMsg);
      }
      return payload;
    }

    function atualizarPreview() {
      const img = document.getElementById("preview-img");
      img.src = "/painel.png?t=" + encodeURIComponent(TOKEN) + "&preview=1&pagina=" + paginaAtual + "&_=" + Date.now();
      document.getElementById("preview-page-lbl").textContent = "Página " + paginaAtual;
      document.querySelectorAll("#page-buttons button").forEach((b) => {
        b.classList.toggle("active", Number(b.dataset.pagina) === paginaAtual);
      });
    }

    function renderGraficoBateria(info) {
      const wrap = document.getElementById("bat-chart-wrap");
      clearNode(wrap);
      const pontos = (info && Array.isArray(info.pontos)) ? info.pontos : [];
      const taxaEl = document.getElementById("bat-taxa");
      if (info && info.taxa_pct_hora !== null && info.taxa_pct_hora !== undefined) {
        taxaEl.textContent = "Taxa: -" + info.taxa_pct_hora + "%/h";
      } else {
        taxaEl.textContent = "Taxa: --";
      }

      if (!pontos.length) {
        wrap.appendChild(el("div", "muted", "Sem histórico de bateria registrado."));
        return;
      }

      const W = 640, H = 200, padL = 38, padR = 14, padT = 14, padB = 26;
      const plotW = W - padL - padR;
      const plotH = H - padT - padB;
      const svg = svgEl("svg", { viewBox: "0 0 " + W + " " + H, class: "chart" });

      [0, 25, 50, 75, 100].forEach((pct) => {
        const y = padT + plotH - (pct / 100) * plotH;
        svg.appendChild(svgEl("line", {
          x1: padL, y1: y.toFixed(1), x2: W - padR, y2: y.toFixed(1),
          stroke: "#2a3240", "stroke-width": 1
        }));
        svg.appendChild(svgEl("text", {
          x: padL - 6, y: (y + 4).toFixed(1),
          fill: "#9aa5b5", "font-size": 10, "text-anchor": "end"
        }, pct + "%"));
      });

      const coords = pontos.map((p, idx) => {
        const x = pontos.length === 1 ? padL + plotW / 2 : padL + (idx / (pontos.length - 1)) * plotW;
        const y = padT + plotH - (Math.max(0, Math.min(100, Number(p.pct) || 0)) / 100) * plotH;
        return { x, y, p };
      });

      if (coords.length >= 2) {
        const dLine = coords.map((c, i) => (i === 0 ? "M" : "L") + c.x.toFixed(1) + "," + c.y.toFixed(1)).join(" ");
        svg.appendChild(svgEl("path", {
          d: dLine, fill: "none", stroke: "#38bdf8", "stroke-width": 2, "stroke-linejoin": "round"
        }));
      }

      coords.forEach((c) => {
        const cor = c.p.carregando ? "#22c55e" : (c.p.noturno ? "#a78bfa" : "#38bdf8");
        const raio = c.p.carregando ? 3.5 : 2.2;
        const circ = svgEl("circle", { cx: c.x.toFixed(1), cy: c.y.toFixed(1), r: raio, fill: cor });
        const desc = (c.p.label || "") + " — " + c.p.pct + "%" +
          (c.p.carregando ? " (carregando)" : "") +
          (c.p.noturno ? " (noturno)" : "");
        circ.appendChild(svgEl("title", null, desc));
        svg.appendChild(circ);
      });

      const idxs = pontos.length === 1 ? [0] : (pontos.length === 2 ? [0, 1] : [0, Math.floor((pontos.length - 1) / 2), pontos.length - 1]);
      idxs.forEach((i, pos) => {
        const c = coords[i];
        const anchor = pos === 0 ? "start" : (pos === idxs.length - 1 ? "end" : "middle");
        svg.appendChild(svgEl("text", {
          x: c.x.toFixed(1), y: H - 6,
          fill: "#9aa5b5", "font-size": 10, "text-anchor": anchor
        }, c.p.label || ""));
      });

      wrap.appendChild(svg);
    }

    function renderBateriasBluetooth(pc) {
      const lista = document.getElementById("bt-battery-list");
      const atualizado = document.getElementById("bt-battery-updated");
      clearNode(lista);
      const dispositivos = pc && Array.isArray(pc.bluetooth) ? pc.bluetooth : [];
      const instante = pc && typeof pc.bluetooth_at === "string" ? Date.parse(pc.bluetooth_at) : NaN;
      atualizado.textContent = Number.isFinite(instante)
        ? "Consulta " + new Intl.DateTimeFormat("pt-BR", { hour: "2-digit", minute: "2-digit" }).format(instante)
        : "";

      if (!dispositivos.length) {
        lista.appendChild(el("li", "muted", "Sem leitura: abra o BatteryHub ou pareie um aparelho Bluetooth."));
        return;
      }

      dispositivos.forEach((dispositivo) => {
        if (!dispositivo || typeof dispositivo.nome !== "string") return;
        const pct = dispositivo.pct;
        if (typeof pct !== "number" || !Number.isInteger(pct) || pct < 0 || pct > 100) return;
        const item = el("li", "row");
        item.appendChild(el("span", null, dispositivo.nome));
        item.appendChild(el("span", "badge" + (pct <= 20 ? " err" : ""), pct + "%"));
        lista.appendChild(item);
      });
      if (!lista.children.length) {
        lista.appendChild(el("li", "muted", "Sem leitura: abra o BatteryHub ou pareie um aparelho Bluetooth."));
      }
    }

    function renderHeader(data) {
      const k = data.kindle || {};
      const badge = document.getElementById("badge-status");
      if (!k.visto) {
        badge.textContent = "Aguardando";
        badge.className = "badge wait";
      } else if (k.atrasado) {
        const agoraMs = data.agora ? Date.parse(data.agora) : Date.now();
        const espMs = k.esperado ? Date.parse(k.esperado) : agoraMs;
        const alertaSeg = (data.config && data.config.alerta_atraso) || 900;
        const offline = !Number.isNaN(agoraMs) && !Number.isNaN(espMs) && (agoraMs - espMs) > (alertaSeg * 2000);
        badge.textContent = offline ? "Offline" : "Atrasado";
        badge.className = offline ? "badge err" : "badge warn";
      } else {
        badge.textContent = "Online";
        badge.className = "badge ok";
      }

      const bat = k.bateria !== null && k.bateria !== undefined ? k.bateria : (data.bateria_info && data.bateria_info.ultimo ? data.bateria_info.ultimo.pct : null);
      const carregando = Boolean(data.bateria_info && data.bateria_info.ultimo && data.bateria_info.ultimo.carregando);
      document.getElementById("badge-bat").textContent = bat !== null ? (bat + "%" + (carregando ? " ⚡" : "")) : "--%";

      const aut = data.bateria_info ? data.bateria_info.autonomia_horas : null;
      document.getElementById("badge-aut").textContent = "Autonomia: " + (aut !== null && aut !== undefined ? ("~" + aut + "h") : "--");

      document.getElementById("meta-visto").textContent = fmtHora(k.visto);
      document.getElementById("meta-esperado").textContent = fmtHora(k.esperado);
      document.getElementById("meta-sync").textContent = fmtHora(data.agora);

      noturnoPausado = Boolean(data.noturno_pausado);
      const btnNoturno = document.getElementById("btn-noturno");
      btnNoturno.textContent = noturnoPausado ? "Modo noturno: Pausado" : "Modo noturno: Ativo";
      btnNoturno.className = noturnoPausado ? "btn warn" : "btn";
    }

    function renderBanners(data) {
      document.getElementById("banner-versao").classList.toggle("hidden", data.pagina_versao === __PAGINA_VERSAO__);
      const chBox = document.getElementById("banner-chamada");
      const chTxt = document.getElementById("banner-chamada-txt");
      const ch = data.chamada;
      if (ch && ch.ativo) {
        const partes = [];
        if (Array.isArray(ch.mic) && ch.mic.length) partes.push("Mic: " + ch.mic.join(", "));
        if (Array.isArray(ch.cam) && ch.cam.length) partes.push("Câm: " + ch.cam.join(", "));
        chTxt.textContent = "Chamada ativa" + (partes.length ? " — " + partes.join(" | ") : "");
        chBox.classList.remove("hidden");
      } else {
        chBox.classList.add("hidden");
      }

      const recBox = document.getElementById("banner-recado");
      const recTxt = document.getElementById("banner-recado-txt");
      const rec = data.recado;
      if (rec && (rec.texto || rec.resta_seg > 0)) {
        const prefixo = rec.tipo === "pomodoro" ? "Pomodoro" : "Recado";
        recTxt.textContent = prefixo + ": " + (rec.texto || "(sem texto)") + " (" + fmtResta(rec.resta_seg) + " restantes)";
        recBox.classList.remove("hidden");
      } else {
        recBox.classList.add("hidden");
      }

      const pagBox = document.getElementById("banner-pagina");
      const pagTxt = document.getElementById("banner-pagina-txt");
      const k = data.kindle || {};
      if (k.pagina_manual !== null && k.pagina_manual !== undefined) {
        const p = Number(k.pagina_manual);
        const nome = PAGINAS_NOMES[p] || "";
        pagTxt.textContent = "Página " + p + (nome ? " (" + nome + ")" : "") + " travada manualmente no Kindle" +
          (k.limpar_pagina_pendente ? " — volta ao automático agendada para o próximo contato." : " (rotativo pausado).");
        pagBox.classList.remove("hidden");
      } else {
        pagBox.classList.add("hidden");
      }
    }

    let cfgEditada = false;  // há edição não salva: a atualização de 30 s não mexe no formulário

    function renderConfig(cfg, tarefas) {
      if (!cfg) return;
      if (!paginaInicializada && typeof cfg.pagina === "number") {
        paginaAtual = cfg.pagina;
        paginaInicializada = true;
        atualizarPreview();
      }
      document.getElementById("tarefas-nome").textContent = cfg.tarefas_arquivo || "tarefas.md";

      const setIfIdle = (id, val) => {
        const node = document.getElementById(id);
        if (!cfgEditada && document.activeElement !== node) node.value = val;
      };
      if (cfg.pagina !== undefined) setIfIdle("cfg-pagina", String(cfg.pagina));
      if (cfg.ocioso_min !== undefined) setIfIdle("cfg-ocioso", String(cfg.ocioso_min));
      if (Array.isArray(cfg.rotativo)) setIfIdle("cfg-rotativo", cfg.rotativo.join(","));
      if (cfg.rotativo_seg !== undefined) setIfIdle("cfg-rotativo-seg", String(cfg.rotativo_seg));
      if (cfg.fotos_seg !== undefined) setIfIdle("cfg-fotos-seg", String(cfg.fotos_seg));
      if (cfg.rotacao !== undefined) setIfIdle("cfg-rotacao", String(cfg.rotacao));
      if (cfg.tz !== undefined) setIfIdle("cfg-tz", String(cfg.tz));
      if (cfg.tz_offset !== undefined) setIfIdle("cfg-tz-offset", String(cfg.tz_offset));
      if (cfg.tarefas_arquivo !== undefined) setIfIdle("cfg-tarefas-arq", String(cfg.tarefas_arquivo));
      if (cfg.noturno_inicio !== undefined) setIfIdle("cfg-noturno-ini", String(cfg.noturno_inicio || ""));
      if (cfg.noturno_fim !== undefined) setIfIdle("cfg-noturno-fim", String(cfg.noturno_fim || ""));
      if (cfg.noturno_estilo !== undefined) setIfIdle("cfg-noturno-estilo", String(cfg.noturno_estilo || "padrao"));
      if (Array.isArray(cfg.apps_ignorados)) setIfIdle("cfg-apps-ign", cfg.apps_ignorados.join(", "));
      if (Array.isArray(cfg.sites_monitor)) {
        const urls = cfg.sites_monitor
          .map((s) => (typeof s === "string" ? s : (s && s.url ? s.url : "")))
          .filter(Boolean);
        setIfIdle("cfg-sites", urls.join(", "));
      }
      if (Array.isArray(cfg.github_repos)) setIfIdle("cfg-gh-repos", cfg.github_repos.join(", "));
      if (Array.isArray(cfg.rss_urls)) setIfIdle("cfg-rss", cfg.rss_urls.join(", "));
      if (Array.isArray(cfg.cotacoes)) setIfIdle("cfg-cotacoes", cfg.cotacoes.join(", "));
      const otaEl = document.getElementById("cfg-ota");
      if (!cfgEditada && document.activeElement !== otaEl) otaEl.checked = Boolean(cfg.ota);
      const musEl = document.getElementById("cfg-auto-mus");
      if (!cfgEditada && document.activeElement !== musEl) musEl.checked = cfg.auto_musica !== false;
      const regrasEl = document.getElementById("cfg-auto-regras");
      if (!cfgEditada && document.activeElement !== regrasEl) regrasEl.checked = cfg.auto_regras !== false;
      const xkcdEl = document.getElementById("cfg-xkcd");
      if (!cfgEditada && document.activeElement !== xkcdEl) xkcdEl.checked = Boolean(cfg.xkcd_ativo);
      const malvEl = document.getElementById("cfg-malvados");
      if (!cfgEditada && document.activeElement !== malvEl) malvEl.checked = Boolean(cfg.malvados_ativo);
      if (cfg.relogio_modo) setIfIdle("cfg-relogio-modo", cfg.relogio_modo);

      const tarEl = document.getElementById("tarefas-texto");
      if (document.activeElement !== tarEl && Array.isArray(tarefas)) {
        tarEl.value = tarefas.join("\n");
      }
    }

    function renderListas(data) {
      const climaBox = document.getElementById("clima-box");
      clearNode(climaBox);
      if (data.clima) {
        const c = data.clima;
        const resumo = (c.temp !== undefined ? c.temp + "°C" : "--") +
          (c.desc ? " — " + c.desc : "") +
          (c.min !== undefined && c.max !== undefined ? " (mín " + c.min + "° / máx " + c.max + "°)" : "") +
          (c.chuva !== undefined ? " | chuva " + c.chuva + "%" : "");
        climaBox.appendChild(el("div", null, resumo));
        if (Array.isArray(c.dias) && c.dias.length) {
          const diasWrap = el("div", "muted", "");
          const partes = c.dias.slice(0, 5).map((d) => {
            if (Array.isArray(d)) return d.join(" ");
            if (d && typeof d === "object") {
              const dt = d.data || d.dia || "";
              const mn = d.min !== undefined ? d.min + "°" : "";
              const mx = d.max !== undefined ? d.max + "°" : "";
              return [dt, d.desc || "", mn && mx ? mn + "/" + mx : ""].filter(Boolean).join(" ");
            }
            return String(d);
          });
          diasWrap.textContent = "Próximos dias: " + partes.join(" • ");
          climaBox.appendChild(diasWrap);
        }
      } else {
        climaBox.textContent = "Sem dados de clima.";
      }

      const sensList = document.getElementById("sensores-list");
      clearNode(sensList);
      const sensores = data.sensores || {};
      const nomes = Object.keys(sensores);
      if (!nomes.length) {
        sensList.appendChild(el("li", "muted", "Nenhum sensor registrado."));
      } else {
        nomes.forEach((nome) => {
          const s = sensores[nome];
          let txt = nome + ": " + s.temp + "°C";
          if (s.umid !== undefined && s.umid !== null) txt += " | " + s.umid + "%";
          if (s.ts) txt += " (" + fmtHora(s.ts) + ")";
          sensList.appendChild(el("li", null, txt));
        });
      }

      const agList = document.getElementById("agenda-list");
      clearNode(agList);
      const agenda = Array.isArray(data.agenda) ? data.agenda : [];
      if (!agenda.length) {
        agList.appendChild(el("li", "muted", "Sem compromissos próximos."));
      } else {
        agenda.forEach((ev) => {
          const quando = ev.dia_todo ? (String(ev.inicio || "").slice(0, 10) + " (dia todo)") : fmtHora(ev.inicio);
          agList.appendChild(el("li", null, quando + " — " + (ev.titulo || "(sem título)")));
        });
      }

      const noList = document.getElementById("notif-list");
      clearNode(noList);
      const notifs = Array.isArray(data.notificacoes) ? data.notificacoes : [];
      if (!notifs.length) {
        noList.appendChild(el("li", "muted", "Nenhuma notificação recente."));
      } else {
        notifs.forEach((n) => {
          const qtd = n.qtd && n.qtd > 1 ? " (x" + n.qtd + ")" : "";
          const linha = "[" + (n.app || "App") + qtd + "] " + (n.titulo || "") + (n.texto ? ": " + n.texto : "");
          noList.appendChild(el("li", null, linha));
        });
      }

      const musBox = document.getElementById("musica-box");
      clearNode(musBox);
      if (data.musica && data.musica.titulo) {
        const m = data.musica;
        const estado = m.tocando ? "Tocando" : "Pausado";
        musBox.appendChild(el("div", null, m.titulo + (m.artista ? " — " + m.artista : "")));
        musBox.appendChild(el("div", "muted", estado + (m.app ? " em " + m.app : "")));
      } else {
        musBox.textContent = "Nenhuma mídia ativa.";
      }

      const pcBox = document.getElementById("pc-box");
      clearNode(pcBox);
      if (data.pc) {
        const p = data.pc;
        const partes = [];
        if (p.cpu !== null && p.cpu !== undefined) partes.push("CPU " + Math.round(p.cpu) + "%");
        if (p.ram_usada_gb !== null && p.ram_total_gb !== null) partes.push("RAM " + p.ram_usada_gb + "/" + p.ram_total_gb + " GB");
        if (p.gpu && p.gpu.uso !== undefined) partes.push("GPU " + p.gpu.uso + "% (" + p.gpu.temp + "°C)");
        if (p.disco && p.disco.drive !== undefined) {
          partes.push(p.disco.drive + " " + p.disco.usado_pct + "% (" + p.disco.livre_gb + " GB livres)");
        }
        if (p.ping && typeof p.ping === "object") {
          partes.push(p.ping.ok ? ("Ping " + p.ping.ms + "ms") : "Sem internet");
        }
        const vpns = Array.isArray(p.vpn) && p.vpn.length ? p.vpn.join(", ") : "desligada";
        partes.push("VPN: " + vpns);
        if (Array.isArray(p.pesados) && p.pesados.length) {
          partes.push("Mais memória: " + p.pesados.map(x => x.nome + " " + x.gb + " GB").join(", "));
        }
        pcBox.textContent = partes.join(" • ");
        pcBox.className = "";
      } else {
        pcBox.textContent = "Sem métricas do PC ainda.";
        pcBox.className = "muted";
      }

      if (data.coletor_parado) {
        const desde = new Date(data.coletor_parado).toLocaleString("pt-BR");
        pcBox.textContent = "⚠ Dados do PC parados desde " + desde + ". Feche o Kindle Painel na bandeja e abra de novo.";
        pcBox.className = "";
      }

      const iaList = document.getElementById("agentes-list");
      clearNode(iaList);
      const itens = (data.agentes && data.agentes.itens) ? data.agentes.itens : null;
      const ordem = ["antigravity", "claude", "codex", "copilot", "muse", "duet"];
      if (!itens) {
        iaList.appendChild(el("li", "muted", "Coletando dados dos agentes..."));
      } else {
        ordem.forEach((chave) => {
          const item = itens[chave];
          if (!item) return;
          const partes = [];
          if (item.plano) partes.push(item.plano);
          if (Array.isArray(item.janelas) && item.janelas.length) {
            partes.push(item.janelas.map((j) => {
              let txt = j.rotulo + " " + Math.round(j.usado_pct) + "%";
              if (j.ritmo && j.ritmo.acaba_txt) txt += " · " + j.ritmo.acaba_txt;
              if (j.reset) txt += " (" + j.reset + ")";
              return txt;
            }).join(" | "));
          } else if (item.tokens_hoje > 0) {
            partes.push("Hoje: " + item.tokens_hoje + " tok");
          } else if (item.status) {
            partes.push(item.status);
          }
          if (item.alerta) {
            partes.push("[" + String(item.alerta.estado || "").toUpperCase() + (item.alerta.projeto ? " · " + item.alerta.projeto : "") + "]");
          }
          iaList.appendChild(el("li", null, (item.nome || chave) + ": " + (partes.join(" — ") || "--")));
        });
      }

      const extrasList = document.getElementById("extras-monitor");
      clearNode(extrasList);
      if (data.github && typeof data.github === "object") {
        const gh = data.github;
        const prs = Array.isArray(gh.prs) ? gh.prs : [];
        prs.forEach((pr) => {
          if (!pr) return;
          const num = pr.numero !== undefined && pr.numero !== null ? pr.numero : (pr.number !== undefined ? pr.number : "?");
          const repo = pr.repo ? " " + pr.repo : "";
          const tit = pr.titulo || pr.title || "";
          extrasList.appendChild(el("li", null, "PR #" + num + repo + ": " + tit));
        });
        const falhas = Array.isArray(gh.ci_falhas)
          ? gh.ci_falhas
          : (Array.isArray(gh.falhas) ? gh.falhas : (Array.isArray(gh.ci) ? gh.ci.filter((c) => c && c.ok === false) : []));
        falhas.forEach((f) => {
          if (!f) return;
          const info = [f.repo, f.nome || f.name || f.workflow].filter(Boolean).join(" · ");
          extrasList.appendChild(el("li", null, "CI falhou: " + (info || "--")));
        });
        const rotulosCi = { ok: "CI ok", rodando: "CI rodando", sem_ci: "Sem CI", erro: "Sem leitura" };
        (Array.isArray(gh.repos) ? gh.repos : []).forEach((r) => {
          if (r && rotulosCi[r.estado]) extrasList.appendChild(el("li", null, rotulosCi[r.estado] + ": " + [r.repo, r.nome].filter(Boolean).join(" · ")));
        });
      }
      const sitesArr = Array.isArray(data.sites)
        ? data.sites
        : (data.sites && typeof data.sites === "object"
          ? Object.entries(data.sites).map(([k, v]) => Object.assign({ nome: k }, v || {}))
          : []);
      sitesArr.forEach((s) => {
        if (!s) return;
        const nome = s.nome || s.url || "Site";
        const status = s.ok ? ("OK" + (s.ms !== undefined && s.ms !== null ? " " + Math.round(s.ms) + "ms" : "")) : "FORA DO AR";
        extrasList.appendChild(el("li", null, "Site " + nome + ": " + status));
      });
      if (data.valores && typeof data.valores === "object") {
        Object.keys(data.valores).forEach((chave) => {
          const v = data.valores[chave];
          const txt = v && typeof v === "object" ? (v.texto || "") : String(v || "");
          extrasList.appendChild(el("li", null, chave + ": " + txt));
        });
      }
      if (data.janela_ativa) {
        const ja = data.janela_ativa;
        const exe = typeof ja === "string" ? ja : (ja.exe || ja.app || ja.processo || ja.titulo || "");
        if (exe) {
          extrasList.appendChild(el("li", null, "Janela: " + exe));
        }
      }
    }

    async function carregarStatus() {
      try {
        const data = await apiFetch("/api/status", { method: "GET" });
        renderHeader(data);
        renderBanners(data);
        renderGraficoBateria(data.bateria_info);
        renderBateriasBluetooth(data.pc);
        renderConfig(data.config, data.tarefas);
        renderListas(data);
      } catch (err) {
        showToast("Falha ao atualizar status: " + err.message, true);
      }
    }

    async function enviarRecado(tipo, texto, duracaoSeg) {
      try {
        await apiFetch("/event", {
          method: "POST",
          body: JSON.stringify({ tipo, texto, duracao: duracaoSeg })
        });
        showToast(duracaoSeg > 0 ? "Enviado para o Kindle." : "Recado limpo.");
        await carregarStatus();
        atualizarPreview();
      } catch (err) {
        showToast("Erro ao enviar recado: " + err.message, true);
      }
    }

    async function acordarKindle(limparPagina, btn) {
      const orig = btn ? btn.textContent : "";
      if (btn) {
        btn.disabled = true;
        btn.textContent = "Acordando...";
      }
      try {
        const res = await apiFetch("/api/acordar", {
          method: "POST",
          body: JSON.stringify({ limpar_pagina: Boolean(limparPagina) })
        });
        showToast(res.msg || "Comando enviado.");
        await carregarStatus();
        if (res.acordou) {
          setTimeout(() => {
            carregarStatus();
            atualizarPreview();
          }, 2500);
        }
      } catch (err) {
        showToast(err.message, true);
      } finally {
        if (btn) {
          btn.disabled = false;
          btn.textContent = orig;
        }
      }
    }

    document.querySelectorAll("#page-buttons button").forEach((btn) => {
      btn.addEventListener("click", () => {
        paginaAtual = Number(btn.dataset.pagina);
        paginaInicializada = true;
        atualizarPreview();
      });
    });

    document.getElementById("btn-refresh").addEventListener("click", () => {
      carregarStatus();
      carregarFotos();
      atualizarPreview();
    });

    const previewBox = document.querySelector(".preview-box");
    const btnFullscreen = document.getElementById("btn-fullscreen");
    function syncFullscreenBtn() {
      btnFullscreen.textContent = document.fullscreenElement === previewBox ? "Sair da tela cheia" : "Tela cheia";
    }
    btnFullscreen.addEventListener("click", async () => {
      try {
        if (document.fullscreenElement) {
          if (typeof document.exitFullscreen === "function") {
            await document.exitFullscreen();
          }
        } else if (previewBox && typeof previewBox.requestFullscreen === "function") {
          await previewBox.requestFullscreen();
        } else {
          showToast("Tela cheia não suportada neste navegador.", true);
        }
      } catch (err) {
        showToast("Falha na tela cheia: " + (err && err.message ? err.message : String(err)), true);
      }
      syncFullscreenBtn();
    });
    document.addEventListener("fullscreenchange", syncFullscreenBtn);

    const btnAcordar = document.getElementById("btn-acordar");
    btnAcordar.addEventListener("click", () => acordarKindle(false, btnAcordar));
    const btnVoltarAuto = document.getElementById("btn-voltar-auto");
    btnVoltarAuto.addEventListener("click", () => acordarKindle(true, btnVoltarAuto));

    document.getElementById("btn-noturno").addEventListener("click", async () => {
      try {
        await apiFetch("/api/noturno", {
          method: "POST",
          body: JSON.stringify({ pausado: !noturnoPausado })
        });
        showToast("Modo noturno atualizado.");
        await carregarStatus();
      } catch (err) {
        showToast("Erro ao alternar modo noturno: " + err.message, true);
      }
    });

    document.getElementById("form-recado").addEventListener("submit", (e) => {
      e.preventDefault();
      const texto = document.getElementById("recado-texto").value.trim();
      const mins = Math.max(1, Number(document.getElementById("recado-min").value) || 15);
      enviarRecado("recado", texto, Math.round(mins * 60));
    });

    document.getElementById("btn-pomo-25").addEventListener("click", () => {
      const texto = document.getElementById("recado-texto").value.trim() || "Pomodoro 25 min";
      enviarRecado("pomodoro", texto, 25 * 60);
    });

    document.getElementById("btn-pomo-50").addEventListener("click", () => {
      const texto = document.getElementById("recado-texto").value.trim() || "Pomodoro 50 min";
      enviarRecado("pomodoro", texto, 50 * 60);
    });

    const cancelarRecado = () => enviarRecado("recado", "", 0);
    document.getElementById("btn-limpar-recado").addEventListener("click", cancelarRecado);
    document.getElementById("btn-cancel-recado").addEventListener("click", cancelarRecado);

    document.getElementById("form-tarefas").addEventListener("submit", async (e) => {
      e.preventDefault();
      const bruto = document.getElementById("tarefas-texto").value;
      const linhas = bruto.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
      try {
        await apiFetch("/api/tarefas", {
          method: "POST",
          body: JSON.stringify({ tarefas: linhas })
        });
        showToast("Tarefas salvas.");
        await carregarStatus();
        atualizarPreview();
      } catch (err) {
        showToast("Erro ao salvar tarefas: " + err.message, true);
      }
    });

    document.getElementById("btn-recarregar").addEventListener("click", () => location.reload());
    document.getElementById("form-config").addEventListener("input", () => { cfgEditada = true; });
    // Principal = roda por todas as telas; outra página padrão = fixa nela
    document.getElementById("cfg-pagina").addEventListener("change", (e) => {
      document.getElementById("cfg-rotativo").value = e.target.value === "0"
        ? Array.from(e.target.options, (o) => o.value).join(",") : "";
    });
    document.getElementById("form-config").addEventListener("submit", async (e) => {
      e.preventDefault();
      const apps = document.getElementById("cfg-apps-ign").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const sitesMonitor = document.getElementById("cfg-sites").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const githubRepos = document.getElementById("cfg-gh-repos").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const rssUrls = document.getElementById("cfg-rss").value
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean);
      const cotacoes = document.getElementById("cfg-cotacoes").value
        .split(",")
        .map((s) => s.trim().toUpperCase())
        .filter(Boolean);
      const body = {
        pagina: parseInt(document.getElementById("cfg-pagina").value, 10),
        ocioso_min: parseInt(document.getElementById("cfg-ocioso").value, 10),
        rotativo: document.getElementById("cfg-rotativo").value.split(",").map((s) => s.trim())
          .filter(Boolean).map((s) => parseInt(s, 10)),
        rotativo_seg: parseInt(document.getElementById("cfg-rotativo-seg").value, 10),
        fotos_seg: parseInt(document.getElementById("cfg-fotos-seg").value, 10),
        rotacao: parseInt(document.getElementById("cfg-rotacao").value, 10),
        tz_offset: parseFloat(document.getElementById("cfg-tz-offset").value),
        noturno_inicio: document.getElementById("cfg-noturno-ini").value.trim(),
        noturno_fim: document.getElementById("cfg-noturno-fim").value.trim(),
        noturno_estilo: document.getElementById("cfg-noturno-estilo").value,
        apps_ignorados: apps,
        sites_monitor: sitesMonitor,
        github_repos: githubRepos,
        rss_urls: rssUrls,
        cotacoes: cotacoes,
        ota: Boolean(document.getElementById("cfg-ota").checked),
        auto_musica: Boolean(document.getElementById("cfg-auto-mus").checked),
        auto_regras: Boolean(document.getElementById("cfg-auto-regras").checked),
        xkcd_ativo: Boolean(document.getElementById("cfg-xkcd").checked),
        malvados_ativo: Boolean(document.getElementById("cfg-malvados").checked),
        relogio_modo: document.getElementById("cfg-relogio-modo").value
      };
      const tzVal = document.getElementById("cfg-tz").value.trim();
      if (tzVal) body.tz = tzVal;
      const tarArq = document.getElementById("cfg-tarefas-arq").value.trim();
      if (tarArq) body.tarefas_arquivo = tarArq;

      try {
        await apiFetch("/api/config", {
          method: "POST",
          body: JSON.stringify(body)
        });
        cfgEditada = false;
        showToast("Configuração salva.");
        await carregarStatus();
        atualizarPreview();
      } catch (err) {
        showToast("Erro ao salvar config: " + err.message, true);
        carregarStatus();  // se foi por página desatualizada, o aviso aparece já
      }
    });

    async function carregarFotos() {
      const listaEl = document.getElementById("fotos-list");
      try {
        const res = await apiFetch("/api/fotos", { method: "GET" });
        const itens = Array.isArray(res) ? res : (res && Array.isArray(res.fotos) ? res.fotos : []);
        clearNode(listaEl);
        if (!itens.length) {
          listaEl.appendChild(el("li", "muted", "Nenhuma foto enviada."));
          return;
        }
        itens.forEach((item) => {
          const nome = typeof item === "string" ? item : (item && item.nome ? String(item.nome) : "");
          if (!nome) return;
          const li = el("li", "row");
          li.style.justifyContent = "space-between";
          const info = el("div", "row");
          const thumb = el("img");
          thumb.src = "/fotos/" + encodeURIComponent(nome) + "?t=" + encodeURIComponent(TOKEN);
          thumb.alt = nome;
          thumb.style.height = "48px";
          thumb.style.borderRadius = "4px";
          info.appendChild(thumb);
          info.appendChild(el("span", null, nome));
          li.appendChild(info);

          const acoes = el("div", "row");
          const btnMostrar = el("button", "btn", "Mostrar agora");
          btnMostrar.type = "button";
          btnMostrar.addEventListener("click", async () => {
            btnMostrar.disabled = true;
            try {
              await apiFetch("/api/fotos/mostrar", {
                method: "POST",
                body: JSON.stringify({ nome })
              });
              showToast("Foto exibida no painel.");
              await carregarStatus();
              atualizarPreview();
            } catch (err) {
              showToast("Erro ao mostrar foto: " + err.message, true);
            } finally {
              btnMostrar.disabled = false;
            }
          });
          const btnApagar = el("button", "btn danger", "Apagar");
          btnApagar.type = "button";
          btnApagar.addEventListener("click", async () => {
            if (!confirm("Apagar a foto \"" + nome + "\"?")) return;
            btnApagar.disabled = true;
            try {
              await apiFetch("/api/fotos/apagar", {
                method: "POST",
                body: JSON.stringify({ nome })
              });
              showToast("Foto apagada.");
              await carregarFotos();
              await carregarStatus();
              atualizarPreview();
            } catch (err) {
              showToast("Erro ao apagar foto: " + err.message, true);
            } finally {
              btnApagar.disabled = false;
            }
          });
          acoes.appendChild(btnMostrar);
          acoes.appendChild(btnApagar);
          li.appendChild(acoes);
          listaEl.appendChild(li);
        });
      } catch (err) {
        clearNode(listaEl);
        listaEl.appendChild(el("li", "muted", "Erro ao listar fotos: " + err.message));
      }
    }

    const btnFotoUpload = document.getElementById("btn-foto-upload");
    btnFotoUpload.addEventListener("click", () => {
      const input = document.getElementById("foto-input");
      const file = input.files && input.files[0];
      if (!file) {
        showToast("Selecione uma imagem primeiro.", true);
        return;
      }
      if (file.size > 6 * 1024 * 1024) {
        showToast("Imagem excede o limite de 6 MB.", true);
        return;
      }
      const origTxt = btnFotoUpload.textContent;
      btnFotoUpload.disabled = true;
      btnFotoUpload.textContent = "Enviando...";
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const bruto = String(reader.result || "");
          const idx = bruto.indexOf(",");
          const dados_b64 = idx >= 0 ? bruto.slice(idx + 1) : bruto;
          await apiFetch("/api/fotos", {
            method: "POST",
            body: JSON.stringify({ nome: file.name, dados_b64 })
          });
          input.value = "";
          showToast("Foto enviada.");
          await carregarFotos();
          await carregarStatus();
          atualizarPreview();
        } catch (err) {
          showToast("Erro ao enviar foto: " + err.message, true);
        } finally {
          btnFotoUpload.disabled = false;
          btnFotoUpload.textContent = origTxt;
        }
      };
      reader.onerror = () => {
        btnFotoUpload.disabled = false;
        btnFotoUpload.textContent = origTxt;
        showToast("Falha ao ler o arquivo de imagem.", true);
      };
      reader.readAsDataURL(file);
    });

    function formatarSaidaKindle(res) {
      if (typeof res === "string") return res;
      if (!res || typeof res !== "object") return String(res || "");
      if (typeof res.saida === "string" && res.saida) return res.saida;
      if (typeof res.output === "string" && res.output) return res.output;
      if (typeof res.diag === "string" && res.diag) return res.diag;
      return JSON.stringify(res, null, 2);
    }

    const btnKDiag = document.getElementById("btn-k-diag");
    btnKDiag.addEventListener("click", async () => {
      const out = document.getElementById("kindle-diag-out");
      const orig = btnKDiag.textContent;
      btnKDiag.disabled = true;
      btnKDiag.textContent = "Consultando...";
      out.textContent = "Executando diagnóstico...";
      try {
        const res = await apiFetch("/api/kindle/diag", { method: "POST", body: JSON.stringify({}) });
        out.textContent = formatarSaidaKindle(res) || "(sem saída)";
        showToast("Diagnóstico concluído.");
      } catch (err) {
        out.textContent = "Erro: " + err.message;
        showToast("Erro no diagnóstico: " + err.message, true);
      } finally {
        btnKDiag.disabled = false;
        btnKDiag.textContent = orig;
      }
    });

    async function executarAcaoKindle(acao, btn, precisaConfirmacao) {
      if (precisaConfirmacao && !confirm("Tem certeza que deseja reiniciar o Kindle?")) return;
      const orig = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Executando...";
      const out = document.getElementById("kindle-diag-out");
      try {
        const res = await apiFetch("/api/kindle/acao", {
          method: "POST",
          body: JSON.stringify({ acao })
        });
        const txt = formatarSaidaKindle(res);
        if (txt) out.textContent = txt;
        showToast((res && res.msg) || ("Ação " + acao + " enviada."));
        await carregarStatus();
      } catch (err) {
        showToast("Erro na ação " + acao + ": " + err.message, true);
      } finally {
        btn.disabled = false;
        btn.textContent = orig;
      }
    }

    const btnKOta = document.getElementById("btn-k-ota");
    btnKOta.addEventListener("click", () => executarAcaoKindle("ota", btnKOta, false));
    const btnKRstPainel = document.getElementById("btn-k-rst-painel");
    btnKRstPainel.addEventListener("click", () => executarAcaoKindle("reiniciar_painel", btnKRstPainel, false));
    const btnKReboot = document.getElementById("btn-k-reboot");
    btnKReboot.addEventListener("click", () => executarAcaoKindle("reiniciar_kindle", btnKReboot, true));

    carregarStatus();
    carregarFotos();
    atualizarPreview();
    setInterval(() => {
      carregarStatus();
      carregarFotos();
      atualizarPreview();
    }, 30000);
  </script>
</body>
</html>
"""


PAGINA_VERSAO = zlib.crc32(_HTML_TEMPLATE.encode("utf-8"))  # muda sozinha a cada alteração da página


def render_status_html(token: str) -> bytes:
    """Gera o HTML5 completo da página de status/controle com o token embutido com segurança."""
    token_json = json.dumps(str(token)).replace("</", "<\\/").replace("<!--", "<\\!--")
    return _HTML_TEMPLATE.replace("__TOKEN_JSON__", token_json).replace("__PAGINA_VERSAO__", str(PAGINA_VERSAO)).encode("utf-8")
