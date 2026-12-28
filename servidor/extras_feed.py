"""Fontes extras de conteúdo: relógio por extenso, RSS, cotações, tirinhas (XKCD e Malvados) e Neste dia."""

from __future__ import annotations

import html
import io
import ipaddress
import json
import random
import math
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from PIL import Image
from datetime import datetime

_CACHE: dict = {}
_BACKOFF: dict = {}
_PAR_RE = re.compile(r"^[A-Z0-9]{2,6}-[A-Z]{3}$")
_TAG_RE = re.compile(r"<[^>]+>")

_USER_AGENT = "kindle-painel/1.0"
_RSS_TTL = 900.0
_COTACOES_TTL = 600.0
_TIRINHA_TROCA = 3600  # segundos com a mesma tirinha
_MALVADOS_TOTAL = 1712  # arquivo parado nesse número (index1712.html é a capa); a 1 tem outro nome
_FEED_BACKOFF = 300.0
_XKCD_BACKOFF = 300.0
_MAX_FEED_BYTES = 512 * 1024
_MAX_XKCD_IMG_BYTES = 2 * 1024 * 1024

_UNIDADES_MASC = (
    "",
    "um",
    "dois",
    "três",
    "quatro",
    "cinco",
    "seis",
    "sete",
    "oito",
    "nove",
    "dez",
    "onze",
    "doze",
    "treze",
    "catorze",
    "quinze",
    "dezesseis",
    "dezessete",
    "dezoito",
    "dezenove",
)

_DEZENAS = {
    20: "vinte",
    30: "trinta",
    40: "quarenta",
    50: "cinquenta",
}

_HORAS_BASE = {
    0: "Meia-noite",
    1: "Uma hora",
    2: "Duas horas",
    3: "Três horas",
    4: "Quatro horas",
    5: "Cinco horas",
    6: "Seis horas",
    7: "Sete horas",
    8: "Oito horas",
    9: "Nove horas",
    10: "Dez horas",
    11: "Onze horas",
    12: "Meio-dia",
    13: "Treze horas",
    14: "Catorze horas",
    15: "Quinze horas",
    16: "Dezesseis horas",
    17: "Dezessete horas",
    18: "Dezoito horas",
    19: "Dezenove horas",
    20: "Vinte horas",
    21: "Vinte e uma horas",
    22: "Vinte e duas horas",
    23: "Vinte e três horas",
}


def _numero_minuto(n: int) -> str:
    """Converte minuto `1..59` para numeral cardinal em PT-BR."""
    if n == 30:
        return "meia"
    if n < 20:
        return _UNIDADES_MASC[n]
    dez = (n // 10) * 10
    uni = n % 10
    if uni == 0:
        return _DEZENAS[dez]
    return f"{_DEZENAS[dez]} e {_UNIDADES_MASC[uni]}"


def hora_por_extenso(agora: datetime) -> str:
    """Converte `datetime` para relógio por extenso em português brasileiro."""
    base = _HORAS_BASE[agora.hour]
    if agora.minute == 0:
        return base
    return f"{base} e {_numero_minuto(agora.minute)}"


def _tag_local(tag: str) -> str:
    """Remove prefixo de namespace XML de uma tag."""
    if "}" in tag:
        return tag.rsplit("}", 1)[-1].lower()
    return tag.lower()


def _limpar_texto_html(texto: str) -> str:
    """Decodifica entidades HTML, remove tags e normaliza espaços."""
    decodificado = html.unescape(texto)
    sem_tags = _TAG_RE.sub(" ", decodificado)
    return " ".join(sem_tags.split())


def parsear_rss(xml_bytes: bytes, fonte: str = "") -> list[dict]:
    """Extrai até 6 manchetes únicas de feeds RSS 2.0 ou Atom."""
    if not xml_bytes:
        return []
    try:
        raiz = ET.fromstring(xml_bytes)
    except (ET.ParseError, ValueError, TypeError):
        return []

    fonte_limpa = str(fonte or "").strip()[:24]
    itens: list[dict] = []
    vistos: set[str] = set()

    for elem in raiz.iter():
        if _tag_local(elem.tag) not in ("item", "entry"):
            continue
        titulo_bruto = ""
        for filho in elem:
            if _tag_local(filho.tag) == "title":
                titulo_bruto = "".join(filho.itertext())
                break
        titulo = _limpar_texto_html(titulo_bruto)[:90].strip()
        if not titulo:
            continue
        chave = titulo.casefold()
        if chave in vistos:
            continue
        vistos.add(chave)
        itens.append({"titulo": titulo, "fonte": fonte_limpa})
        if len(itens) >= 6:
            break

    return itens


def _host_publico_ok(url: str) -> bool:
    """Rejeita hosts que resolvem para IP privado, loopback, link-local, reservado ou multicast."""
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname
        if parsed.scheme not in ("http", "https") or not host:
            return False
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except (ValueError, OSError):
        return False
    if not infos:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except (ValueError, IndexError):
            return False
        if addr.is_loopback or addr.is_private or addr.is_link_local or addr.is_reserved or addr.is_multicast or addr.is_unspecified:
            return False
    return True


class _NoPrivateRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _host_publico_ok(newurl):
            raise urllib.error.URLError("redirect bloqueado")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _baixar_bytes(url: str, timeout: float, limite_bytes: int) -> bytes | None:
    """Baixa conteúdo HTTP/HTTPS público com User-Agent fixo e limite de leitura."""
    if not _host_publico_ok(url):
        return None
    req = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    opener = urllib.request.build_opener(_NoPrivateRedirect)
    try:
        with opener.open(req, timeout=timeout) as resp:
            dados = resp.read(limite_bytes + 1)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    if len(dados) > limite_bytes:
        return None
    return dados


def _url_valida_http(url: str) -> tuple[str, str] | None:
    """Valida URL HTTP/HTTPS com host não vazio e retorna `(url, fonte)`."""
    u = str(url or "").strip()
    if not u:
        return None
    try:
        parsed = urllib.parse.urlparse(u)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    host = parsed.netloc.split("@")[-1].split(":")[0]
    if host.startswith("www."):
        host = host[4:]
    return u, host[:24]


def coletar_rss(urls: list[str], forcar: bool = False) -> list[dict]:
    """Coleta e mescla até 8 manchetes únicas de até 4 feeds RSS/Atom (cache 900s)."""
    feeds: list[tuple[str, str]] = []
    vistos_urls: set[str] = set()
    for raw in urls or ():
        info = _url_valida_http(raw)
        if info is None or info[0] in vistos_urls:
            continue
        vistos_urls.add(info[0])
        feeds.append(info)
        if len(feeds) >= 4:
            break

    if not feeds:
        return []

    chave = tuple(u for u, _ in feeds)
    agora = time.monotonic()
    cache_atual = _CACHE.get("rss")
    cache_valido = (
        isinstance(cache_atual, dict)
        and cache_atual.get("chave") == chave
        and isinstance(cache_atual.get("dados"), list)
    )

    if not forcar:
        if cache_valido and (agora - cache_atual.get("ts", 0.0)) < _RSS_TTL:
            return list(cache_atual["dados"])
        bo = _BACKOFF.get("rss")
        if isinstance(bo, dict) and bo.get("chave") == chave and agora < bo.get("ate", 0.0):
            return list(cache_atual["dados"]) if cache_valido else []

    manchetes: list[dict] = []
    vistos_titulos: set[str] = set()
    ok_algum = False

    for url, fonte in feeds:
        bruto = _baixar_bytes(url, timeout=6, limite_bytes=_MAX_FEED_BYTES)
        if bruto is None:
            continue
        itens = parsear_rss(bruto, fonte=fonte)
        if not itens:
            continue
        ok_algum = True
        for item in itens:
            t_key = item["titulo"].casefold()
            if t_key in vistos_titulos:
                continue
            vistos_titulos.add(t_key)
            manchetes.append(item)
            if len(manchetes) >= 8:
                break
        if len(manchetes) >= 8:
            break

    if ok_algum:
        _BACKOFF.pop("rss", None)
        _CACHE["rss"] = {"ts": agora, "chave": chave, "dados": manchetes}
        return list(manchetes)

    _BACKOFF["rss"] = {"chave": chave, "ate": agora + _FEED_BACKOFF}
    return list(cache_atual["dados"]) if cache_valido else []


def parsear_cotacoes_awesome(dados: dict) -> list[dict]:
    """Extrai até 5 cotações da resposta JSON da AwesomeAPI."""
    if not isinstance(dados, dict):
        return []
    resultado: list[dict] = []
    for chave, item in dados.items():
        if not isinstance(item, dict):
            continue
        codigo = str(item.get("code") or str(chave)[:3] or "").strip().upper()[:10]
        if not codigo:
            continue
        try:
            valor = float(item.get("bid"))
            var_pct = float(item.get("pctChange", 0.0))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(valor) and math.isfinite(var_pct)):
            continue
        resultado.append(
            {
                "codigo": codigo,
                "valor": round(valor, 4),
                "var_pct": round(var_pct, 2),
            }
        )
        if len(resultado) >= 5:
            break
    return resultado


def coletar_cotacoes(pares: list[str], forcar: bool = False) -> list[dict]:
    """Coleta cotações da AwesomeAPI para até 5 pares válidos (cache 600s)."""
    pares_validos: list[str] = []
    for raw in pares or ():
        par = str(raw or "").strip()
        if _PAR_RE.match(par) and par not in pares_validos:
            pares_validos.append(par)
            if len(pares_validos) >= 5:
                break

    if not pares_validos:
        return []

    chave = tuple(pares_validos)
    agora = time.monotonic()
    cache_atual = _CACHE.get("cotacoes")
    cache_valido = (
        isinstance(cache_atual, dict)
        and cache_atual.get("chave") == chave
        and isinstance(cache_atual.get("dados"), list)
    )

    if not forcar:
        if cache_valido and (agora - cache_atual.get("ts", 0.0)) < _COTACOES_TTL:
            return list(cache_atual["dados"])
        bo = _BACKOFF.get("cotacoes")
        if isinstance(bo, dict) and bo.get("chave") == chave and agora < bo.get("ate", 0.0):
            return list(cache_atual["dados"]) if cache_valido else []

    url = f"https://economia.awesomeapi.com.br/json/last/{','.join(pares_validos)}"
    bruto = _baixar_bytes(url, timeout=6, limite_bytes=_MAX_FEED_BYTES)
    if bruto is not None:
        try:
            json_dados = json.loads(bruto.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError):
            json_dados = None
        if isinstance(json_dados, dict):
            cotacoes = parsear_cotacoes_awesome(json_dados)
            if cotacoes:
                _BACKOFF.pop("cotacoes", None)
                _CACHE["cotacoes"] = {"ts": agora, "chave": chave, "dados": cotacoes}
                return list(cotacoes)

    _BACKOFF["cotacoes"] = {"chave": chave, "ate": agora + _FEED_BACKOFF}
    return list(cache_atual["dados"]) if cache_valido else []


def parsear_xkcd(dados: dict) -> dict | None:
    """Valida e normaliza metadados JSON do XKCD, exigindo `imgs.xkcd.com`."""
    if not isinstance(dados, dict) or "num" not in dados:
        return None
    try:
        num = int(dados["num"])
    except (TypeError, ValueError):
        return None

    img_url = str(dados.get("img") or dados.get("img_url") or "").strip()
    if not img_url.startswith("https://imgs.xkcd.com/") or any(c.isspace() for c in img_url):
        return None

    titulo_bruto = dados.get("safe_title") or dados.get("title") or dados.get("titulo") or ""
    titulo = str(titulo_bruto).strip()[:60]
    alt = str(dados.get("alt") or "").strip()[:120]

    return {
        "num": num,
        "rotulo": f"XKCD #{num} — {titulo}",
        "titulo": titulo,
        "alt": alt,
        "img_url": img_url,
    }


def _baixar_xkcd(num: int | None = None) -> dict | None:
    """Metadados de uma tirinha (None = a mais recente), sem a imagem."""
    bruto = _baixar_bytes(f"https://xkcd.com/{num}/info.0.json" if num else "https://xkcd.com/info.0.json",
                          timeout=6, limite_bytes=_MAX_FEED_BYTES)
    try:
        return parsear_xkcd(json.loads(bruto.decode("utf-8", errors="replace"))) if bruto else None
    except ValueError:
        return None


def _escala_xkcd(img_bytes: bytes) -> float:
    """Quanto a tirinha encolhe para caber no Jornal (752x272); 0 = imagem inválida."""
    try:
        with Image.open(io.BytesIO(img_bytes)) as im:
            return min(752 / im.width, 272 / im.height)
    except Exception:
        return 0.0


def coletar_xkcd() -> dict | None:
    """Uma tirinha sorteada do arquivo do XKCD por hora, com a imagem em bytes. O site só publica 3 por
    semana: mostrar a mais recente deixava a mesma por dias. Pula as altas demais, ilegíveis encolhidas."""
    vez = int(time.time() // _TIRINHA_TROCA)
    cache = _CACHE.get("xkcd") or {}
    if cache.get("vez") == vez:
        return dict(cache["dados"])
    agora = time.monotonic()
    if agora < (_BACKOFF.get("xkcd") or {}).get("ate", 0.0):
        return dict(cache["dados"]) if cache else None

    melhor, escala = None, 0.0
    ultima = _baixar_xkcd()
    if ultima:
        sorteio = random.Random(vez)
        for _ in range(8):  # ~metade do arquivo cabe bem; sem nenhuma boa, fica a que menos encolhe
            meta = _baixar_xkcd(sorteio.randint(1, ultima["num"]))
            img_bytes = _baixar_bytes(meta["img_url"], timeout=8, limite_bytes=_MAX_XKCD_IMG_BYTES) if meta else None
            nova = _escala_xkcd(img_bytes) if img_bytes else 0.0
            if nova > escala:
                melhor, escala = {**meta, "img_bytes": img_bytes}, nova
            if escala >= 0.75:
                break
    if melhor:
        _BACKOFF.pop("xkcd", None)
        _CACHE["xkcd"] = {"vez": vez, "dados": melhor}
        return dict(melhor)
    _BACKOFF["xkcd"] = {"ate": agora + _XKCD_BACKOFF}
    return dict(cache["dados"]) if cache else None


def coletar_malvados() -> dict | None:
    """Uma tirinha sorteada dos Malvados, de André Dahmer, por hora. O autor libera o uso sem fins
    lucrativos com crédito e link (malvados.com.br/parapublicar.html): o rótulo leva os dois."""
    vez = int(time.time() // _TIRINHA_TROCA)
    cache = _CACHE.get("malvados") or {}
    if cache.get("vez") == vez:
        return dict(cache["dados"])
    agora = time.monotonic()
    if agora >= (_BACKOFF.get("malvados") or {}).get("ate", 0.0):
        num = random.Random(vez).randint(2, _MALVADOS_TOTAL)
        for ext in ("gif", "jpg"):  # as últimas são .jpg
            img_bytes = _baixar_bytes(f"https://www.malvados.com.br/tirinha{num}.{ext}",
                                      timeout=8, limite_bytes=_MAX_XKCD_IMG_BYTES)
            if img_bytes and _escala_xkcd(img_bytes):
                dados = {"num": num, "rotulo": f"Malvados nº {num} — André Dahmer · malvados.com.br", "img_bytes": img_bytes}
                _BACKOFF.pop("malvados", None)
                _CACHE["malvados"] = {"vez": vez, "dados": dados}
                return dict(dados)
        _BACKOFF["malvados"] = {"ate": agora + _XKCD_BACKOFF}
    return dict(cache["dados"]) if cache else None


def coletar_tirinha(xkcd: bool, malvados: bool) -> dict | None:
    """Tirinha da hora: com as duas fontes ligadas, alterna; se a da vez falhar, usa a outra."""
    fontes = [f for f, ligada in ((coletar_xkcd, xkcd), (coletar_malvados, malvados)) if ligada]
    if len(fontes) == 2 and int(time.time() // _TIRINHA_TROCA) % 2:
        fontes.reverse()
    for f in fontes:
        if tirinha := f():
            return tirinha
    return None


def parsear_neste_dia(dados: dict) -> list[dict]:
    """Fatos `selected` da Wikipédia -> [{"ano", "texto"}] (máx. 5), sem as marcas "(imagem)"."""
    fatos: list[dict] = []
    itens = dados.get("selected") if isinstance(dados, dict) else None
    for item in itens if isinstance(itens, list) else ():
        if not isinstance(item, dict) or not isinstance(item.get("year"), int):
            continue
        texto = _limpar_texto_html(re.sub(r"\s*\((?:na )?imagem\)", "", str(item.get("text") or "")))[:200]
        if texto:
            fatos.append({"ano": item["year"], "texto": texto})
    return fatos[:5]


def coletar_neste_dia(mes: int, dia: int) -> list[dict]:
    """Fatos históricos da data na Wikipédia em português: 1 consulta por dia (falhou: tenta em 5 min)."""
    chave = (mes, dia)
    cache = _CACHE.get("neste_dia")
    if isinstance(cache, dict) and cache["chave"] == chave:
        return list(cache["dados"])
    agora = time.monotonic()
    bo = _BACKOFF.get("neste_dia")
    if isinstance(bo, dict) and bo["chave"] == chave and agora < bo["ate"]:
        return []
    bruto = _baixar_bytes(f"https://api.wikimedia.org/feed/v1/wikipedia/pt/onthisday/selected/{mes:02d}/{dia:02d}",
                          timeout=6, limite_bytes=_MAX_FEED_BYTES)
    try:
        fatos = parsear_neste_dia(json.loads(bruto.decode("utf-8", errors="replace"))) if bruto else []
    except ValueError:
        fatos = []
    if fatos:
        _CACHE["neste_dia"] = {"chave": chave, "dados": fatos}
    else:
        _BACKOFF["neste_dia"] = {"chave": chave, "ate": agora + _FEED_BACKOFF}
    return list(fatos)
