"""Servidor do painel Kindle 4: gera PNG 600x800 e diz ao Kindle quando checar de novo.

GET  /painel.png?t=TOKEN[&preview=1]   imagem 600x800 girada; preview=1: paisagem com relógio
GET  /pacote.tar?t=TOKEN&bateria=87&carregando=0
     tar com HHMM.png (hora UTC) para cada minuto até a próxima checagem + "info":
     "<proxima_em segundos> <MMDDhhmmYYYY.ss UTC>" (o Kindle acerta o relógio com isso)
POST /event  (header X-Token)          JSON: sensor

Notificações e música vêm do próprio Windows (central de notificações + controles de mídia),
lidas a cada 10 s pelo coletor. Abrange Spotify, players e abas do navegador (YouTube etc.).
"""
import asyncio
import base64
import calendar
import functools
import gzip
import hashlib
import hmac
import io
import ipaddress
import json
import math
import os
import random
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time as relogio_sys
import urllib.request
from datetime import datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

try:
    import agentes
    import extras_feed
    import foguete
    import kindle_ssh
    import mapa_mundi
    import monitores
    import web_status
    import windows_extra
except ImportError:
    from . import agentes, extras_feed, foguete, kindle_ssh, mapa_mundi, monitores, web_status, windows_extra

W, H = 800, 600       # layout em paisagem; girado para 600x800 na entrega
PAGINAS = tuple(range(10))  # 0 principal … 6 fotos, 7 IA/agentes, 8 GitHub, 9 Jornal; o painel.sh gira com o mesmo total
ALTURA_MUSICA = 164   # bloco com capa 140x140 + respiros

AQUI = Path(sys.executable if getattr(sys, "frozen", False) else __file__).parent  # .exe: pasta da instalação
CFG = {
    "porta": 8080,
    "lat": -3.7319,
    "lon": -38.5267,
    "tz": "America/Fortaleza",
    "tz_offset": -3,  # fallback se zoneinfo/tzdata não existir no Windows
    "ical_url": "",
    "ical_extras": [],  # mais agendas: URLs ou arquivos .ics na pasta do servidor
    "token": "",
    # intervalos (segundos) — calibrar com o histórico de bateria
    "intervalo_parado": 30 * 60,  # modo noturno (PC ocioso)
    # 26-28/12: contato a cada 5 min + tela a cada minuto = 4,4%/h; 30 min + minuto = 2,6%/h; tela parada = 0,4%/h
    "intervalo_ativo": 5 * 60,   # PC em uso, na bateria: a tela de foco e os avisos chegam em até 5 min (na tomada, 1 min)
    "passo_bateria": 150,        # na bateria a tela (hora e rotativo) muda a cada 2 min 30 s
    "intervalo_madrugada": 60 * 60,
    "janela_notificacao": 30 * 60,
    "aviso_evento": 10 * 60,  # faixa "Em N min" antes de compromisso com hora
    # modo noturno: tela parada, Kindle dorme direto até a próxima checagem (sem acordar a cada minuto)
    "ocioso_min": 20,     # PC sem teclado/mouse há N min e sem música tocando
    # aviso no PC (notificação do Windows)
    "alerta_atraso": 15 * 60,  # Kindle passou disso do horário combinado sem aparecer
    "alerta_bateria": 20,      # % (o medidor do K4 é impreciso; o atraso é o aviso confiável)
    "clima_cache": 30 * 60,
    "agenda_cache": 15 * 60,
    "coletor_intervalo": 10,
    "rotacao": 90,  # 90 ou 270: lado em que ficam os botões do Kindle
    "pagina": 0,    # página padrão (0=principal, 1=semana+tarefas, 2=status+bateria, 3=relógio, 4=tempo, 5=música, 6=fotos, 7=IA, 8=GitHub, 9=Jornal)
    "rotativo": [],      # páginas que se alternam sozinhas, ex.: [0, 4, 6]; vazio = desligado
    "rotativo_seg": 300,  # segundos em cada página do rotativo (10, 15, 20, 30 ou múltiplo de 60)
    "fotos_seg": 600,    # segundos em cada foto da página 6 (pasta "fotos" da instalação); mesmos valores do rotativo
    "playlists": [],          # [{"inicio":"07:00","fim":"09:00","paginas":[4,1],"seg":300}]
    "rss_urls": [],           # URLs RSS/Atom para página 9 (Jornal)
    "cotacoes": [],           # pares AwesomeAPI ex.: ["USD-BRL","BTC-BRL"]
    "malvados_ativo": False,  # tirinhas dos Malvados (André Dahmer) na página 9; com o XKCD ligado, alterna por hora
    "xkcd_ativo": False,      # tirinha XKCD na página 9 (uma do arquivo por hora)
    "relogio_modo": "ilustrado",  # página 3: "mapa", "ilustrado", "simples" ou "extenso"
    "auto_musica": True,      # música tocando promove automaticamente a página 5 (sem chamada/alerta ativo)
    "noturno_inicio": "",     # horário fixo opcional "HH:MM" (ex.: "23:00")
    "noturno_fim": "",        # fim opcional "HH:MM" (ex.: "07:00")
    "noturno_estilo": "padrao",  # "padrao" (tela parada) ou "relogio_escuro" (fundo preto)
    "contagens": [],          # lista de {"titulo": "...", "data": "YYYY-MM-DD"} para o Today strip
    "agentes_ativos": True,   # coleta cotas/uso dos 6 agentes de IA
    "sites_monitor": [],      # URLs/serviços para checar disponibilidade
    "github_repos": [],       # lista "dono/repo" para checar CI
    "regras_pagina": [],      # [{"apps": ["code"], "pagina": 7}] troca automática por app em foco
    "auto_regras": True,      # habilita troca automática por app em foco
    "tarefas_arquivo": "tarefas.md",
    "apps_ignorados": [],  # nomes como aparecem no Windows, ex.: ["UniGetUI"]
    "apps_chamada_ignorados": [],
    "ota": True,
    "bandeja": True,
    "kindle_ip": "",
}


def resolver_tz(cfg=CFG):
    nome = str(cfg.get("tz") or "America/Fortaleza")
    try:
        return ZoneInfo(nome)
    except (ZoneInfoNotFoundError, ValueError):
        return timezone(timedelta(hours=float(cfg.get("tz_offset", -3))))


TZ = resolver_tz(CFG)


def atualizar_tz():
    global TZ
    TZ = resolver_tz(CFG)

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
DIAS_AGENDA = 14  # janela da agenda; a tela mostra quantos couberem
DIAS_CURTO = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

lock = threading.Lock()
estado = {
    "notificacoes": [],               # até 5, mais nova primeiro: {app, titulo, texto, ts}
    "musica": None,                   # {titulo, artista, app, tocando, ts}
    "musicas_recentes": [],           # até 6 faixas distintas, mais nova primeiro: {titulo, artista, app, ts}
    "sensores": {},                   # nome -> {temp, umid?, ts}
    "bateria": None,                  # % informado pelo Kindle
    "clima": None, "clima_ts": None,
    "avisos_inmet": [],               # avisos oficiais que cobrem lat/lon (ver avisos_de_json)
    "agenda": [], "agenda_ts": None,
    "agenda_conflitos": set(),         # {(inicio, titulo)} que se sobrepõem a outro compromisso
    "kindle": None,                   # {visto, esperado, alertou_contato, alertou_bateria}
    "recado": None,                   # {texto, tipo, inicio, ate}
    "focos": [],                      # fim de cada Pomodoro de hoje (futuro = em andamento)
    "chamada": {"mic": [], "cam": [], "ativo": False},
    "noturno_pausado": False,
    "carregando": False,              # Kindle na tomada (última visita)
    "kindle_log": None,               # última linha do log.txt do Kindle já gravada em kindle.log
    "limpar_pagina": False,           # manda o Kindle apagar /tmp/painel.pagina no próximo pacote
    "pc": None,                       # saúde do PC: cpu, ram, gpu, vpn, bluetooth
    "pc_hist": [],                    # [(ts, cpu %, ram %)] da última hora, para a página 2
    "coletor_ts": None,               # última volta completa do coletor (None = não iniciado)
    "agentes": None,                  # resumo de uso/quotas dos agentes de IA
    "alertas_agentes": {},            # agente -> alerta de espera/permissão ativo
    "valores": {},                    # chave -> {"texto", "ate", "ts"} (webhook genérico)
    "sites": None,                    # resultado de monitores.coletar_sites
    "github": None,                   # resultado de monitores.coletar_github
    "contribuicoes": None,            # {"login", "dias": [(AAAA-MM-DD, n)]} de monitores.coletar_contribuicoes
    "janela_ativa": None,             # {"exe", "titulo"} do Windows em foco
    "rss": [],                        # manchetes RSS/Atom para página 9
    "cotacoes": [],                   # cotações AwesomeAPI para página 9
    "neste_dia": [],                  # [{"ano", "texto"}] fatos históricos de hoje (Wikipédia), página 9
    "tirinha": None,                  # {"num", "rotulo", "img_bytes"}
    "foto_fixa": None,                # {"nome": str, "ate": datetime} fixada pela web
}


def _validar_ip_lan(ip):
    """Normaliza IP string ou retorna None se vazio, inválido, indefinido ou multicast."""
    if not ip:
        return None
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return None
    if addr.is_unspecified or addr.is_multicast:
        return None
    return str(addr)


def _ip_kindle():
    """Retorna IP conhecido do Kindle (último contato LAN ou fallback kindle_ip na config)."""
    with lock:
        k_ip = (estado.get("kindle") or {}).get("ip")
    return _validar_ip_lan(k_ip) or _validar_ip_lan(CFG.get("kindle_ip"))


def acordar_kindle(ip=None, limpar_pagina=False):
    """Acorda o Kindle via SSH (funciona na tomada) para atualizar o painel imediatamente."""
    alvo = _validar_ip_lan(ip) if ip is not None else _ip_kindle()
    if not alvo:
        return False, "IP do Kindle ainda desconhecido (aguarde um contato ou defina kindle_ip)."
    ssh_bin = shutil.which("ssh")
    if not ssh_bin:
        return False, "Cliente ssh não encontrado no sistema."
    chave = Path(CFG["kindle_ssh_chave"]) if CFG.get("kindle_ssh_chave") else (Path.home() / ".ssh" / "kindle")
    if not chave.is_file():
        return False, f"Chave SSH não encontrada em {chave}."
    cmd = (("rm -f /tmp/painel.pagina; " if limpar_pagina else "")
           + ': > /tmp/painel.agora; p=$(cat /tmp/painel.sleep 2>/dev/null); [ -n "$p" ] && kill "$p" 2>/dev/null; true')
    known = AQUI / "known_hosts"
    argv = [
        ssh_bin, "-i", str(chave),
        "-o", "IdentitiesOnly=yes",
        "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o", "HostKeyAlgorithms=+ssh-rsa",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f'UserKnownHostsFile="{known}"',
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=4",
        f"root@{alvo}", cmd,
    ]
    try:
        res = subprocess.run(
            argv,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, OSError):
        return False, "Kindle não respondeu via SSH (na bateria em suspensão só acorda no próximo horário ou apertando um botão físico)."
    if res.returncode == 0:
        return True, "Kindle acordado e atualizando."
    return False, "Kindle não respondeu via SSH (na bateria em suspensão só acorda no próximo horário ou apertando um botão físico)."


def gravar_log_kindle(agora, txt):
    """Última linha do log do Kindle (vem no GET do pacote) -> kindle.log, sem repetir."""
    txt = "".join(c for c in txt if c.isprintable())[:300]
    if not txt or txt == estado["kindle_log"]:
        return
    estado["kindle_log"] = txt
    with open(AQUI / "kindle.log", "a", encoding="utf-8") as f:
        f.write(f"{agora:%Y-%m-%d %H:%M:%S} {txt}\n")


# ---------- regras de intervalo ----------

def em_horario_noturno(agora, inicio_s, fim_s):
    """Segundos restantes até `fim_s` se `agora` cair na faixa `[inicio, fim)` (aceita virada de meia-noite); senão None."""
    ini = str(inicio_s or "").strip()
    fim = str(fim_s or "").strip()
    if not ini or not fim or ini == fim:
        return None
    try:
        hi, mi = (int(x) for x in ini.split(":", 1))
        hf, mf = (int(x) for x in fim.split(":", 1))
    except ValueError:
        return None
    if not (0 <= hi <= 23 and 0 <= mi <= 59 and 0 <= hf <= 23 and 0 <= mf <= 59):
        return None
    cur_m = agora.hour * 60 + agora.minute
    ini_m = hi * 60 + mi
    fim_m = hf * 60 + mf
    dentro = (ini_m <= cur_m < fim_m) if ini_m < fim_m else (cur_m >= ini_m or cur_m < fim_m)
    if not dentro:
        return None
    delta_m = (fim_m - cur_m) if cur_m < fim_m else (1440 - cur_m + fim_m)
    return max(60, delta_m * 60 - agora.second)


PAUSA_FOCO = timedelta(minutes=5)


def recado_ate(recado):
    """Até quando o recado manda na tela: o Pomodoro inclui a pausa. None sem recado."""
    if not recado or not recado.get("ate"):
        return None
    return recado["ate"] + (PAUSA_FOCO if recado.get("tipo") == "pomodoro" else timedelta(0))


def fase_foco(t):
    """'foco' ou 'pausa' no instante t (quadros futuros do pacote inclusive), None fora do Pomodoro."""
    rec = estado.get("recado")
    if not rec or rec.get("tipo") != "pomodoro" or t <= rec["inicio"] - timedelta(minutes=1):  # quadro do minuto em que começou
        return None
    return "foco" if t < rec["ate"] else "pausa" if t < recado_ate(rec) else None


def proxima_em(agora, musica, notificacoes, eventos, cfg=CFG, recado=None, chamada=None, alerta_agente=None):
    """Segundos até a próxima checagem do Kindle (ver PLANO.md §5.1)."""
    candidatos = []
    ativo = False
    if musica and musica["tocando"]:
        ativo = True
    if any(agora - n["ts"] < timedelta(seconds=cfg["janela_notificacao"]) for n in notificacoes):
        ativo = True
    if chamada and chamada.get("ativo"):
        ativo = True
    if alerta_agente:
        ativo = True
    if recado_ate(recado) and recado_ate(recado) > agora:
        ativo = True
        candidatos.append(((recado["ate"] if recado["ate"] > agora else recado_ate(recado)) - agora).total_seconds())
    if ativo:
        candidatos.append(cfg["intervalo_ativo"])
    elif agora.hour < 6:
        candidatos.append(cfg["intervalo_madrugada"])
    else:
        candidatos.append(cfg["intervalo_ativo"])
    for inicio, _titulo, dia_todo in eventos:
        if not dia_todo and inicio > agora:
            falta = (inicio - agora).total_seconds()
            # acorda no início do aviso (pacote novo cobre a contagem) ou, já dentro dele, no evento
            candidatos.append(falta - cfg["aviso_evento"] if falta > cfg["aviso_evento"] else falta)
            break  # eventos ordenados: só o próximo importa
    return max(60, int(min(candidatos)))


def noturno(agora, ocioso, musica, eventos, cfg=CFG, recado=None, pausado=False, chamada=None, alerta_agente=None):
    """Modo noturno: PC ocioso OU dentro do horário agendado (sem chamada, recado, alerta IA ou música).
    None fora dele (ou perto de compromisso com hora); senão (segundos, legenda)."""
    if pausado or (chamada and chamada.get("ativo")) or alerta_agente or (recado_ate(recado) and recado_ate(recado) > agora):
        return None
    if musica and musica["tocando"]:
        return None
    rest_hor = em_horario_noturno(agora, cfg.get("noturno_inicio", ""), cfg.get("noturno_fim", ""))
    if rest_hor is not None:
        seg = min(cfg["intervalo_parado"], rest_hor)
        legenda = f"Horário noturno ({cfg.get('noturno_inicio')}–{cfg.get('noturno_fim')})"
    elif ocioso >= cfg["ocioso_min"] * 60:
        seg = cfg["intervalo_parado"]
        desde = agora - timedelta(seconds=ocioso)
        legenda = f"PC ocioso desde {desde:%H:%M}"
    else:
        return None
    for inicio, _titulo, dia_todo in eventos:
        if not dia_todo and inicio >= agora:
            falta = (inicio - agora).total_seconds()
            if falta <= cfg["aviso_evento"]:
                return None  # contagem "Em N min" precisa dos quadros por minuto
            seg = min(seg, falta - cfg["aviso_evento"])  # acorda a tempo do aviso
            break
    return max(60, int(seg)), legenda


def ocioso_seg():
    """Segundos desde o último teclado/mouse no Windows (0 se não der para saber)."""
    import ctypes

    class Ultimo(ctypes.Structure):
        _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]
    u = Ultimo(ctypes.sizeof(Ultimo))
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(u)):
        return 0
    return ((ctypes.windll.kernel32.GetTickCount() - u.dwTime) & 0xFFFFFFFF) / 1000  # contador dá a volta em 49 dias


def vigiar(agora, bateria=None, carregando=False, cfg=CFG):
    """Mensagens de aviso para o PC (cada uma uma vez só): Kindle sumido ou bateria baixa.
    Com `bateria`, é uma visita do Kindle; sem, é a checagem periódica do coletor."""
    k = estado["kindle"]
    if not k:
        return []
    msgs = []
    if bateria is not None:
        if carregando or bateria >= cfg["alerta_bateria"] + 5:
            k["alertou_bateria"] = False
        elif bateria < cfg["alerta_bateria"] and not k["alertou_bateria"]:
            k["alertou_bateria"] = True
            msgs.append(f"Kindle com {bateria}% de bateria: ligue na tomada")
    elif not k["alertou_contato"] and agora > k["esperado"] + timedelta(seconds=cfg["alerta_atraso"]):
        k["alertou_contato"] = True
        k["ultimo_atraso"] = k["visto"]  # para a página de status
        msgs.append(f"Kindle sem contato desde {k['visto']:%H:%M} (bateria acabou ou Wi-Fi travou?)")
    return msgs


def avisar(texto):
    """Notificação do Windows (com o AUMID do PowerShell: app sem pacote não tem o seu)."""
    print("aviso:", texto)
    try:
        from xml.sax.saxutils import escape
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import ToastNotification, ToastNotificationManager
        x = XmlDocument()
        x.load_xml('<toast><visual><binding template="ToastGeneric"><text>Kindle Painel</text>'
                   f"<text>{escape(texto)}</text></binding></visual></toast>")
        ToastNotificationManager.create_toast_notifier(
            r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
        ).show(ToastNotification(x))
    except Exception as e:
        print("aviso falhou:", e)


# ---------- fontes de dados ----------

def baixar(url, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "kindle-painel/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


CLIMA_TXT = {0: "Céu limpo", 1: "Poucas nuvens", 2: "Parcialmente nublado", 3: "Nublado",
             45: "Neblina", 48: "Neblina", 51: "Garoa", 53: "Garoa", 55: "Garoa",
             61: "Chuva fraca", 63: "Chuva", 65: "Chuva forte",
             80: "Pancadas de chuva", 81: "Pancadas de chuva", 82: "Pancadas fortes",
             95: "Trovoada", 96: "Trovoada", 99: "Trovoada"}


def atualizar_clima(agora):
    with lock:
        if estado["clima_ts"] and agora - estado["clima_ts"] < timedelta(seconds=CFG["clima_cache"]):
            return
        lat, lon = CFG["lat"], CFG["lon"]
        tz_nome = quote(str(CFG.get("tz") or "America/Fortaleza"))
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={lat}&longitude={lon}"
           "&current=temperature_2m,apparent_temperature,weather_code,wind_speed_10m,uv_index"
           ",relative_humidity_2m,pressure_msl,visibility,wind_direction_10m,is_day"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,weather_code,uv_index_max"
           ",sunset,sunrise"
           "&hourly=temperature_2m,precipitation_probability"
           f"&timezone={tz_nome}&forecast_days=7")
    novo = None
    try:
        novo = clima_de_json(json.loads(baixar(url)))
    except Exception as e:  # sem rede: mantém último clima
        print("clima falhou:", e)
    if novo is not None:  # qualidade do ar (página Tempo); opcional
        try:
            aq = json.loads(baixar("https://air-quality-api.open-meteo.com/v1/air-quality"
                                   f"?latitude={lat}&longitude={lon}&current=us_aqi"))
            novo["aqi"] = aq["current"]["us_aqi"]
        except Exception as e:
            print("qualidade do ar falhou:", e)
        try:  # ondas e maré (página Tempo); longe do mar a API responde tudo vazio
            novo["mar"] = mar_de_json(json.loads(baixar(
                f"https://marine-api.open-meteo.com/v1/marine?latitude={lat}&longitude={lon}"
                "&current=wave_height,sea_surface_temperature&hourly=sea_level_height_msl"
                f"&timezone={tz_nome}&forecast_days=3")))
        except Exception as e:
            print("mar falhou:", e)
    avisos = None
    if -34 <= lat <= 6 and -74 <= lon <= -34:  # INMET só cobre o Brasil
        try:
            avisos = avisos_de_json(json.loads(baixar("https://apiprevmet3.inmet.gov.br/avisos/ativos", 30)), lat, lon)
        except Exception as e:  # mantém os últimos: cada um some sozinho quando vence
            print("avisos do INMET falharam:", e)
    with lock:
        if novo is not None:
            estado["clima"] = novo
        if avisos is not None:
            estado["avisos_inmet"] = avisos
        estado["clima_ts"] = agora


def _no_poligono(lat, lon, anel):
    dentro = False
    for (x1, y1), (x2, y2) in zip(anel, anel[1:] + anel[:1]):
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            dentro = not dentro
    return dentro


def avisos_de_json(d, lat, lon):
    """Avisos do INMET que cobrem o ponto: [(início, fim, nome, severidade, nível 6-8)], o mais grave primeiro."""
    brasilia = resolver_tz({"tz": "America/Sao_Paulo"})
    hora = lambda s: datetime.strptime(s[:16], "%Y-%m-%d %H:%M").replace(tzinfo=brasilia).astimezone(TZ)
    saida = set()  # o mesmo aviso vem em "hoje" e em "futuro"
    for a in (d.get("hoje") or []) + (d.get("futuro") or []):
        try:
            g = json.loads(a["poligono"])
            poligonos = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
            if str(a.get("encerrado")) != "True" and any(_no_poligono(lat, lon, p[0]) for p in poligonos):
                saida.add((hora(a["inicio"]), hora(a["fim"]), str(a["descricao"]), str(a["severidade"]), int(a["id_severidade"])))
        except (KeyError, ValueError, TypeError, IndexError) as e:  # um aviso malformado não derruba os outros
            print("aviso do INMET ignorado:", repr(e))
    return sorted(saida, key=lambda a: (-a[4], a[0]))


def aviso_inmet(agora):
    """(nome, severidade, "até 21h" | "amanhã 10h") do aviso mais grave em vigor; sem nenhum, o das próximas 24 h; ou None."""
    def rotulo(t):
        dia = "" if t.date() == agora.date() else quando(t, True, agora).lower() + " "
        return dia + (f"{t:%Hh%M}" if t.minute else f"{t:%H}h")
    for ini, fim, nome, sev, _ in estado["avisos_inmet"]:
        if ini <= agora < fim:
            return nome, sev, "até " + rotulo(fim)
    for ini, _, nome, sev, _ in estado["avisos_inmet"]:
        if agora < ini <= agora + timedelta(hours=24):
            return nome, sev, rotulo(ini)
    return None


def mar_de_json(d):
    """{"ondas" m, "agua" °C, "nivel": [(datetime, m)], "mares": [(datetime, m, alta?)]}; None longe do mar."""
    h = d["hourly"]
    nivel = [(datetime.fromisoformat(t).replace(tzinfo=TZ), v)
             for t, v in zip(h["time"], h["sea_level_height_msl"]) if v is not None]
    cur = d.get("current") or {}
    if len(nivel) < 3 or cur.get("wave_height") is None:
        return None
    mares = []
    for (_, a), (t, b), (_, c) in zip(nivel, nivel[1:], nivel[2:]):
        if (b >= a and b > c) or (b <= a and b < c):  # vértice da parábola pelos 3 pontos: hora e nível do extremo
            desvio = (a - c) / (2 * (a - 2 * b + c))
            mares.append((t + timedelta(hours=desvio), b - (a - c) * desvio / 4, b > c))
    return {"ondas": cur["wave_height"], "agua": cur.get("sea_surface_temperature"), "nivel": nivel, "mares": mares}


def clima_de_json(d):
    cur = d["current"]
    day = d["daily"]
    h = d["hourly"]
    dias = []
    datas = day.get("time", [])
    cods = day.get("weather_code", [])
    uvs = day.get("uv_index_max", [])
    sols = day.get("sunset", [])
    for i, (mx, mn, ch) in enumerate(zip(day["temperature_2m_max"], day["temperature_2m_min"],
                                          day["precipitation_probability_max"])):
        cod = cods[i] if i < len(cods) else None
        sol = sols[i] if i < len(sols) else ""
        dias.append({
            "data": datas[i] if i < len(datas) else "",
            "codigo": cod,
            "desc": CLIMA_TXT.get(cod, "") if cod is not None else "",
            "max": mx,
            "min": mn,
            "chuva": ch,
            "uv_max": uvs[i] if i < len(uvs) else None,
            "por_do_sol": sol[11:16] if len(sol) >= 16 else "",
        })
    sol_hoje = sols[0][11:16] if sols and len(sols[0]) >= 16 else ""
    nasc = (day.get("sunrise") or [""])[0]
    return {
        "umidade": cur.get("relative_humidity_2m"),
        "pressao": cur.get("pressure_msl"),
        "visibilidade": cur.get("visibility"),
        "vento_dir": cur.get("wind_direction_10m"),
        "dia": cur.get("is_day", 1) != 0,
        "nascer_do_sol": nasc[11:16] if len(nasc) >= 16 else "",
        "temp": cur["temperature_2m"],
        "sensacao": cur.get("apparent_temperature"),
        "codigo": cur.get("weather_code"),
        "desc": CLIMA_TXT.get(cur.get("weather_code"), ""),
        "vento": cur.get("wind_speed_10m"),
        "uv": cur.get("uv_index"),
        "uv_max": uvs[0] if uvs else None,
        "por_do_sol": sol_hoje,
        "max": day["temperature_2m_max"][0],
        "min": day["temperature_2m_min"][0],
        "chuva": day["precipitation_probability_max"][0],
        "dias": dias,
        "horas": [(datetime.fromisoformat(t).replace(tzinfo=TZ), temp, prob)
                  for t, temp, prob in zip(h["time"], h["temperature_2m"], h["precipitation_probability"])],
    }


def proximas_horas(horas, agora, n=6):
    """n horas cheias a partir da próxima: [(datetime, temp, %chuva)]."""
    return [x for x in horas if x[0] > agora][:n]


def eventos_do_ical(dados, agora, fins=None):
    """[(inicio datetime, titulo, dia_todo)] dos próximos DIAS_AGENDA dias, ainda não terminados, ordenados.
    fins: dict opcional preenchido com (inicio, titulo) -> fim (para achar conflitos)."""
    import icalendar
    import recurring_ical_events
    cal = icalendar.Calendar.from_ical(dados)
    hoje = datetime.combine(agora.date(), time(), TZ)
    saida = []
    for ev in recurring_ical_events.of(cal).between(hoje, hoje + timedelta(days=DIAS_AGENDA)):
        ini, fim = ev["DTSTART"].dt, ev.get("DTEND", ev["DTSTART"]).dt
        dia_todo = not isinstance(ini, datetime)
        if dia_todo:
            ini = datetime.combine(ini, time(), TZ)
            fim = datetime.combine(fim, time(), TZ)
        else:
            ini, fim = ini.astimezone(TZ), fim.astimezone(TZ)
        if fim > agora:
            saida.append((ini, str(ev.get("SUMMARY", "(sem título)")), dia_todo))
            if fins is not None:
                fins[(ini, saida[-1][1])] = fim
    return sorted(saida)


def conflitos(eventos, fins):
    """{(inicio, titulo)} dos compromissos com hora que se sobrepõem a outro (dia todo não conta).
    Ideia do PhoneBox (CalendarOverlap)."""
    com_hora = sorted((ini, fins.get((ini, t), ini), t) for ini, t, dia_todo in eventos if not dia_todo)
    saida, fim_max, chave_max = set(), None, None
    for ini, fim, t in com_hora:
        if fim_max is not None and ini < fim_max:  # começa antes de o anterior acabar
            saida |= {(ini, t), chave_max}
        if fim_max is None or fim > fim_max:
            fim_max, chave_max = fim, (ini, t)
    return saida


def atualizar_agenda(agora):
    """Junta a agenda principal (ical_url) e as extras (ical_extras: URLs ou arquivos .ics locais,
    ex.: aniversários exportados do Google). Fonte que falhar é pulada."""
    with lock:
        fontes = [f for f in [CFG["ical_url"], *CFG["ical_extras"]] if f]
        if not fontes:
            return
        if estado["agenda_ts"] and agora - estado["agenda_ts"] < timedelta(seconds=CFG["agenda_cache"]):
            return
        base_dir = AQUI
    eventos, ok, fins = [], False, {}
    for f in fontes:
        try:
            dados = baixar(f) if f.startswith("http") else (base_dir / f).read_bytes()
            eventos += eventos_do_ical(dados, agora, fins)
            ok = True
        except Exception as e:
            print("agenda falhou:", f[:40], e)
    with lock:
        if ok:
            estado["agenda"] = sorted(eventos)
            estado["agenda_conflitos"] = conflitos(eventos, fins)
        estado["agenda_ts"] = agora


def aplicar_evento(ev, agora):
    """Valida e grava evento externo (sensor, recado ou pomodoro). Levanta ValueError se inválido."""
    if not isinstance(ev, dict):
        raise ValueError("evento inválido")
    tipo = ev.get("tipo")
    if tipo == "sensor":
        nome = str(ev.get("nome", ""))[:20].strip() or "Sensor"
        dado = {"temp": float(ev["temp"]), "ts": agora}
        if ev.get("umid") is not None:
            umid = float(ev["umid"])
            if not (0 <= umid <= 100):
                raise ValueError("umidade fora de 0..100")
            dado["umid"] = umid
        estado["sensores"][nome] = dado
    elif tipo in ("recado", "pomodoro"):
        if ev.get("duracao") is not None:
            dur = float(ev["duracao"])
        elif ev.get("minutos") is not None:
            dur = float(ev["minutos"]) * 60
        else:
            dur = 25 * 60 if tipo == "pomodoro" else 1800
        if not (0 <= dur <= 43200):
            raise ValueError("duração fora de 0..43200s")
        texto = str(ev.get("texto", "")).strip()[:120]
        # foco interrompido (cancelado ou trocado) não conta; os de ontem saem da lista
        estado["focos"] = [f for f in estado["focos"] if f <= agora and f.date() == agora.date()]
        if dur <= 0 or (tipo == "recado" and not texto):
            estado["recado"] = None
        else:
            if tipo == "pomodoro" and not texto:
                texto = "Foco"
            estado["recado"] = {"texto": texto, "tipo": tipo, "inicio": agora, "ate": agora + timedelta(seconds=dur)}
            if tipo == "pomodoro":
                estado["focos"].append(estado["recado"]["ate"])
    elif tipo == "agente":
        agentes.registrar_alerta(estado["alertas_agentes"], ev, agora)
        if isinstance(estado.get("agentes"), dict):
            al = agentes.alerta_prioritario(estado["alertas_agentes"], agora)
            estado["agentes"]["alerta_ativo"] = dict(al) if al else None
    elif tipo == "valor":
        chave = str(ev.get("chave") or "").strip()[:24]
        if not chave:
            raise ValueError("chave obrigatória")
        texto = " ".join(str(ev.get("texto") if "texto" in ev else ev.get("valor", "")).split())[:80]
        ttl = 3600.0 if ev.get("ttl") is None else float(ev["ttl"])
        if not (0 <= ttl <= 86400):
            raise ValueError("ttl fora de 0..86400")
        valores = estado["valores"]
        if not texto or ttl <= 0:
            valores.pop(chave, None)
        else:
            for k_ex in [k for k, v in valores.items() if v.get("ate") and v["ate"] <= agora]:
                valores.pop(k_ex, None)
            if chave not in valores and len(valores) >= 12:
                raise ValueError("limite de 12 chaves de valores atingido")
            valores[chave] = {"texto": texto, "ate": agora + timedelta(seconds=ttl), "ts": agora}
    else:
        raise ValueError("tipo desconhecido")


def caminho_tarefas(cfg=CFG):
    nome = web_status._validar_tarefas_arquivo(str(cfg.get("tarefas_arquivo") or "tarefas.md").strip())
    arq = (AQUI / nome).resolve()
    if arq.parent != AQUI.resolve():
        raise ValueError("caminho de tarefas fora da pasta do servidor")
    return arq


def ler_tarefas(caminho=None):
    """Lê tarefas pendentes (- [ ] ...) do arquivo Markdown local; retorna [] se ausente."""
    try:
        arq = Path(caminho) if caminho is not None else caminho_tarefas()
        if not arq.is_file():
            return []
        linhas = arq.read_text(encoding="utf-8-sig").splitlines()
    except (OSError, ValueError):
        return []
    saida = []
    for ln in linhas:
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        low = s.lower()
        if low.startswith(("- [x]", "* [x]")):
            continue
        if s.startswith(("- [ ]", "* [ ]")):
            txt = s[5:].strip()
        elif s.startswith(("- ", "* ")):
            txt = s[2:].strip()
        else:
            txt = s
        if txt:
            saida.append(txt[:120])
    return saida


def salvar_tarefas(linhas, caminho=None):
    arq = Path(caminho) if caminho is not None else caminho_tarefas()
    limpas = []
    for ln in linhas:
        if not isinstance(ln, str):
            raise ValueError("tarefa deve ser texto")
        txt = ln.strip()
        if txt.startswith(("- [ ]", "* [ ]", "- [x]", "* [x]", "- [X]", "* [X]")):
            txt = txt[5:].strip()
        elif txt.startswith(("- ", "* ")):
            txt = txt[2:].strip()
        if txt:
            limpas.append(txt[:120])
    if len(limpas) > 200:
        raise ValueError("limite de 200 tarefas")
    conteudo = "\n".join(f"- [ ] {t}" for t in limpas) + ("\n" if limpas else "")
    arq.write_text(conteudo, encoding="utf-8")
    return limpas


# ---------- coletor do Windows ----------

def escolher_notificacoes(itens, ignorados, n=10):
    """itens: [{app, titulo, texto, ts}] da central do Windows -> 1 grupo por app (a mais nova
    + qtd), apps com notificação mais recente primeiro, sem apps ignorados."""
    grupos = {}
    for i in sorted(itens, key=lambda i: i["ts"], reverse=True):
        if i["app"] in ignorados:
            continue
        if i["app"] in grupos:
            grupos[i["app"]]["qtd"] += 1
        else:
            grupos[i["app"]] = {**i, "qtd": 1}
    return list(grupos.values())[:n]


def escolher_musica(sessoes, anterior, agora):
    """sessoes: [{titulo, artista, app, tocando, thumb}]. Prefere a que está tocando.
    ts = quando a faixa começou a aparecer (mantém o anterior se é a mesma faixa).
    capa: reaproveita a da mesma faixa; None = coletor precisa buscar."""
    sessoes = [s for s in sessoes if s["titulo"]]
    if not sessoes:
        return None
    s = next((s for s in sessoes if s["tocando"]), sessoes[0])
    faixa = lambda x: (x["titulo"], x["artista"], x["app"])
    mesma_faixa = anterior and faixa(anterior) == faixa(s)
    mesmo_estado = mesma_faixa and anterior["tocando"] == s["tocando"]
    return {**s, "ts": anterior["ts"] if mesmo_estado else agora,
            "capa": anterior.get("capa") if mesma_faixa else None,
            "capa_g": anterior.get("capa_g") if mesma_faixa else None}


PALETA_16 = Image.new("P", (1, 1))
PALETA_16.putpalette([v for i in range(16) for v in (i * 17,) * 3] * 16)


def preparar_capa(dados, lado=140):
    """bytes de imagem -> quadrado com os 16 cinzas do Kindle 4, Floyd-Steinberg no tamanho final.
    Ideia de rolandinhobr/tela-eink-tocando-agora: clarear sombras antes do dithering."""
    img = ImageOps.fit(Image.open(io.BytesIO(dados)).convert("L"), (lado, lado), Image.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1).point(lambda v: round(255 * (v / 255) ** 0.85))
    return img.convert("RGB").quantize(palette=PALETA_16, dither=Image.Dither.FLOYDSTEINBERG).convert("L")


async def ler_bytes(ref):
    from winrt.windows.storage.streams import DataReader
    stream = await ref.open_read_async()
    leitor = DataReader(stream)
    n = await leitor.load_async(stream.size)
    return bytes(leitor.read_buffer(n))


def nome_app_midia(aumid):
    a = aumid.lower()
    for chave, nome in (("spotify", "Spotify"), ("chrome", "Chrome"), ("edge", "Edge"),
                        ("firefox", "Firefox"), ("zunemusic", "Media Player"), ("vlc", "VLC")):
        if chave in a:
            return nome
    return aumid.split("!")[0].removesuffix(".exe")


async def ler_windows():
    from winrt.windows.media.control import (
        GlobalSystemMediaTransportControlsSessionManager as Midia,
        GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status)
    from winrt.windows.ui.notifications import KnownNotificationBindings, NotificationKinds
    from winrt.windows.ui.notifications.management import UserNotificationListener

    sessoes = []
    for s in (await Midia.request_async()).get_sessions():
        p = await s.try_get_media_properties_async()
        tl = s.get_timeline_properties()  # posição/duração (página de música); nem todo app informa
        sessoes.append({"titulo": (p.title or "")[:100], "artista": (p.artist or "")[:100],
                        "album": (p.album_title or "")[:100],
                        "app": nome_app_midia(s.source_app_user_model_id),
                        "tocando": s.get_playback_info().playback_status == Status.PLAYING,
                        "pos": tl.position.total_seconds(), "dur": tl.end_time.total_seconds(),
                        "pos_ts": tl.last_updated_time.astimezone(TZ),
                        "thumb": p.thumbnail})

    itens = []
    for n in await UserNotificationListener.current.get_notifications_async(NotificationKinds.TOAST):
        b = n.notification.visual.get_binding(KnownNotificationBindings.toast_generic)
        textos = [t.text for t in b.get_text_elements()] if b else []
        itens.append({"app": n.app_info.display_info.display_name.removeprefix("Microsoft ")[:40],
                      "titulo": (textos[0] if textos else "")[:80],
                      "texto": " ".join(textos[1:])[:200],
                      "ts": n.creation_time.astimezone(TZ)})
    return sessoes, itens


COLETOR_LIMITE = timedelta(minutes=5)  # uma volta normal leva ~10 s; com a rede fora, pouco mais de 1 min


def coletor_parado(cfg_estado=None):
    """Hora da última volta completa do coletor se já passou do limite; None se está em dia."""
    ts = (cfg_estado or estado).get("coletor_ts")
    return ts if ts and datetime.now(TZ) - ts > COLETOR_LIMITE else None  # relógio real: o quadro pode ser futuro


def coletor():
    from winrt.windows.ui.notifications.management import UserNotificationListener
    async def pedir_acesso():  # asyncio.run do Python <= 3.14 só aceita corrotina, não IAsyncOperation
        return await UserNotificationListener.current.request_access_async()
    estado["coletor_ts"] = datetime.now(TZ)
    try:
        status = asyncio.run(pedir_acesso())
    except Exception as e:  # fora do laço, um erro aqui encerrava o coletor calado
        print("acesso às notificações falhou:", e)
        status = 0
    if status != 1:  # 1 = Allowed
        print("Sem acesso às notificações: Configurações > Privacidade > Notificações > permitir apps")
    tick = 0
    antes_tocando = False
    antes_caidos = set()
    ultimo_acorde_mus = 0.0
    while True:
        try:
            try:
                sessoes, itens = asyncio.run(asyncio.wait_for(ler_windows(), 20))
            except Exception as e:  # o resto da volta segue; coletor_ts fica velho e o painel avisa
                print("leitura do Windows falhou:", repr(e))
                sessoes = itens = None
            with lock:
                ign = list(CFG["apps_ignorados"])
                ign_ch = list(CFG.get("apps_chamada_ignorados", []))
                anterior = estado["musica"]
                pc_ant = estado.get("pc")
                ag_ativos = bool(CFG.get("agentes_ativos", True))
                auto_mus = bool(CFG.get("auto_musica", True))
                alertas_snap = dict(estado["alertas_agentes"])
                sites_cfg = list(CFG.get("sites_monitor") or [])
                gh_repos = list(CFG.get("github_repos") or [])
                rss_urls = list(CFG.get("rss_urls") or [])
                cot_pares = list(CFG.get("cotacoes") or [])
                xkcd_on = bool(CFG.get("xkcd_ativo", False))
                malvados_on = bool(CFG.get("malvados_ativo", False))
            chamada = windows_extra.em_chamada(ign_ch)
            if sessoes is not None and not any(s["titulo"] for s in sessoes):  # VLC 3/Winamp/foobar não usam o controle de mídia do Windows
                sessoes = windows_extra.players_por_titulo()
            if sessoes is None:  # falha passageira mantém a música; passou do limite, some
                m = None if coletor_parado() else anterior
            else:
                m = escolher_musica(sessoes, anterior, datetime.now(TZ))
            if m and m["capa"] is None and m["thumb"]:  # faixa nova: busca a capa uma vez
                try:
                    dados = asyncio.run(asyncio.wait_for(ler_bytes(m["thumb"]), 20))
                    m["capa"], m["capa_g"] = preparar_capa(dados), preparar_capa(dados, 300)
                except Exception as e:
                    print("capa falhou:", e)
            pc = windows_extra.ler_saude_pc(pc_ant, ler_lento=(tick % 6 == 0))
            janela = windows_extra.janela_ativa()
            ag = agentes.coletar_agentes(datetime.now(TZ), alertas_snap) if (ag_ativos and tick % 6 == 0) else None
            sites = monitores.coletar_sites(sites_cfg) if (sites_cfg and tick % 12 == 0) else (
                {"itens": [], "caidos": []} if not sites_cfg else None
            )
            # sem freio por tick: cada um tem cache e espera próprios. Assim o que muda em /status (ou falhou
            # no boot, antes da rede) é buscado na volta seguinte, não 15-30 min depois
            gh = monitores.coletar_github(gh_repos)
            contrib = monitores.coletar_contribuicoes()
            rss_novo = extras_feed.coletar_rss(rss_urls)
            cot_novo = extras_feed.coletar_cotacoes(cot_pares)
            tirinha = extras_feed.coletar_tirinha(xkcd_on, malvados_on)
            hoje = datetime.now(TZ)
            neste_dia = extras_feed.coletar_neste_dia(hoje.month, hoje.day)
            curr_tocando = bool(m and m.get("tocando") and m.get("titulo"))
            wake_ip = None
            with lock:
                agora = datetime.now(TZ)
                hist = estado["musicas_recentes"]  # página de música: últimas faixas distintas
                if m and (not hist or (hist[0]["titulo"], hist[0]["artista"]) != (m["titulo"], m["artista"])):
                    hist.insert(0, {"titulo": m["titulo"], "artista": m["artista"], "app": m["app"], "ts": m["ts"]})
                    del hist[6:]
                if itens is not None:
                    estado["notificacoes"] = escolher_notificacoes(itens, ign)
                elif coletor_parado():
                    estado["notificacoes"] = []
                estado["musica"] = m
                estado["chamada"] = chamada
                estado["pc"] = pc
                estado["pc_hist"] = [p for p in estado["pc_hist"] if agora - p[0] < timedelta(hours=1)] + [
                    (agora, pc.get("cpu"), pc.get("ram_pct"))]
                estado["janela_ativa"] = janela
                if sites is not None:
                    estado["sites"] = sites
                    novos_caidos = {s["url"] for s in (sites.get("caidos") or [])}
                    caiu_agora = bool(novos_caidos - antes_caidos)
                    antes_caidos = novos_caidos
                else:
                    caiu_agora = False
                estado["github"] = gh
                if contrib is not None:
                    estado["contribuicoes"] = contrib
                estado["rss"] = rss_novo
                estado["cotacoes"] = cot_novo
                estado["tirinha"] = tirinha
                estado["neste_dia"] = neste_dia
                if ag is not None:
                    al_live = agentes.alerta_prioritario(estado["alertas_agentes"], agora)
                    for ch_a, item_a in ag["itens"].items():
                        al_k = estado["alertas_agentes"].get(ch_a)
                        item_a["alerta"] = dict(al_k) if (isinstance(al_k, dict) and al_k.get("ate") and al_k["ate"] > agora) else None
                    ag["alerta_ativo"] = dict(al_live) if al_live else None
                    estado["agentes"] = ag
                precisa_acordar = caiu_agora or (
                    (curr_tocando != antes_tocando) and auto_mus and relogio_sys.monotonic() - ultimo_acorde_mus >= 30
                )
                if precisa_acordar and estado.get("carregando"):
                    k_ip = (estado.get("kindle") or {}).get("ip")
                    cand = _validar_ip_lan(k_ip) or _validar_ip_lan(CFG.get("kindle_ip"))
                    if cand and not ipaddress.ip_address(cand).is_loopback:
                        wake_ip = cand
                        if curr_tocando != antes_tocando:
                            ultimo_acorde_mus = relogio_sys.monotonic()
                msgs = vigiar(agora)
                if itens is not None:
                    estado["coletor_ts"] = agora
            antes_tocando = curr_tocando
            if wake_ip:
                threading.Thread(target=acordar_kindle, args=(wake_ip, False), daemon=True).start()
            for msg in msgs:
                avisar(msg)
        except Exception as e:
            print("coletor falhou:", e)
        tick += 1
        relogio_sys.sleep(CFG["coletor_intervalo"])


# ---------- render ----------

@functools.lru_cache(maxsize=None)
def fonte(tamanho, negrito=False):
    nome = "segoeuib.ttf" if negrito else "segoeui.ttf"
    try:
        return ImageFont.truetype(f"C:/Windows/Fonts/{nome}", tamanho)
    except OSError:
        return ImageFont.load_default(tamanho)


EMOJI = re.compile("[⌀-⏿☀-➿⬀-⯿️‍\U0001f000-\U0001faff]")


def cortar(d, texto, f, largura):
    # emoji: a Segoe UI não tem (vira "□"); "\n" derrubava o render (textlength não mede multilinha)
    texto = " ".join(EMOJI.sub("", texto).split())
    if d.textlength(texto, font=f) <= largura:
        return texto
    while texto and d.textlength(texto + "…", font=f) > largura:
        texto = texto[:-1]
    return texto + "…"


def quebrar(d, texto, f, largura):
    """Quebra por palavras em linhas que cabem na largura."""
    linhas, atual = [], ""
    for p in EMOJI.sub("", texto).split():
        teste = f"{atual} {p}".strip()
        if d.textlength(teste, font=f) <= largura or not atual:
            atual = teste
        else:
            linhas.append(atual)
            atual = p
    return linhas + [atual] if atual else linhas


def caber(d, texto, largura, max_linhas, tamanhos, negrito=True):
    """Maior fonte em que o texto cabe em max_linhas; senão a menor, cortando a última linha.
    Ideia de rolandinhobr/tela-eink-tocando-agora."""
    for t in tamanhos:
        f = fonte(t, negrito)
        linhas = quebrar(d, texto, f, largura)
        if len(linhas) <= max_linhas:
            return f, linhas
    linhas = linhas[:max_linhas]
    linhas[-1] = cortar(d, linhas[-1] + " …", f, largura)
    return f, linhas


def quando(ini, dia_todo, agora):
    """'Hoje', 'Amanhã' ou 'seg 14/12', com a hora se não for o dia todo."""
    dias = (ini.date() - agora.date()).days
    q = "Hoje" if dias <= 0 else "Amanhã" if dias == 1 else f"{DIAS_CURTO[ini.weekday()]} {ini:%d/%m}"
    return q + ("" if dia_todo else ini.strftime(" %H:%M"))


def _render_cabecalho_compacto(d, agora, titulo):
    M = 24
    d.text((M, 12), titulo, font=fonte(32, True), fill=0)
    c = estado["clima"]
    dir_txt = f"{agora:%H:%M}" + (f" · {round(c['temp'])}°" if c else "")
    d.text((W - M, 14), dir_txt, font=fonte(28, True), fill=0, anchor="ra")
    d.line((M, 58, W - M, 58), fill=0, width=2)


def progresso_ano(dia):
    """(semana atual 0-52, total de semanas, % do ano já passado contando hoje, dias que faltam)."""
    total = 366 if calendar.isleap(dia.year) else 365
    n = dia.timetuple().tm_yday
    return (n - 1) // 7, (total + 6) // 7, n * 100 // total, total - n


def _render_progresso_ano(d, agora, x, y, largura):
    """Um ponto por semana do ano: cheio = passou, anel com miolo = atual. Ideia do tesserae."""
    atual, semanas, pct, faltam = progresso_ano(agora)
    resto = "último dia" if faltam == 0 else "falta 1 dia" if faltam == 1 else f"faltam {faltam} dias"
    d.text((x, y), f"{agora.year}: {pct}%", font=fonte(20, True), fill=0)
    d.text((x + largura, y + 2), resto, font=fonte(18), fill=0, anchor="ra")
    col = largura / 14
    for i in range(semanas):
        cx, cy = round(x + col * (i % 14) + 8), y + 44 + 26 * (i // 14)
        d.ellipse((cx - 8, cy - 8, cx + 8, cy + 8), fill=0 if i < atual else 255, outline=0 if i <= atual else 150, width=2)
        if i == atual:
            d.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=0)


def _render_pagina_semana(img, d, agora):
    M, MEIO = 24, W // 2
    _render_cabecalho_compacto(d, agora, f"{DIAS_CURTO[agora.weekday()].capitalize()}, {agora:%d/%m}")
    c = estado["clima"]
    dias = c.get("dias", [])[:7] if c else []
    d.text((M, 68), "Previsão 7 dias", font=fonte(20, True), fill=0)
    if dias:
        col = (W - 2 * M) / len(dias)
        for i, dia in enumerate(dias):
            cx = M + col * i + col / 2
            rot = "Hoje" if i == 0 else "Amanhã" if i == 1 else ""
            if not rot and dia.get("data"):
                try:
                    dt_d = datetime.fromisoformat(dia["data"])
                    rot = f"{DIAS_CURTO[dt_d.weekday()]} {dt_d:%d}"
                except ValueError:
                    rot = dia["data"][5:]
            d.text((cx, 96), rot or f"D+{i}", font=fonte(18, True), fill=0, anchor="ma")
            d.text((cx, 120), f"{round(dia['max'])}°/{round(dia['min'])}°", font=fonte(20, True), fill=0, anchor="ma")
            d.text((cx, 148), cortar(d, dia.get("desc", ""), fonte(16), col - 8), font=fonte(16), fill=0, anchor="ma")
            extra_d = f"{dia['chuva']}%" + (f" UV{round(dia['uv_max'])}" if dia.get("uv_max") is not None else "")
            d.text((cx, 170), extra_d, font=fonte(16), fill=0, anchor="ma")
            if i < len(dias) - 1:
                x_sep = round(M + col * (i + 1))
                d.line((x_sep, 98, x_sep, 192), fill=170, width=1)
    else:
        d.text((M, 114), "Previsão indisponível", font=fonte(22), fill=0)

    tarefas = ler_tarefas()
    fim_ag = MEIO - 14 if tarefas else W - M  # sem tarefas, a agenda usa a largura toda
    y = 202
    d.line((M, y, W - M, y), fill=0, width=2)
    if tarefas:
        d.line((MEIO, y + 10, MEIO, H - 18), fill=0, width=1)
    y += 12
    d.text((M, y), f"Agenda ({DIAS_AGENDA} dias)", font=fonte(22, True), fill=0)
    if tarefas:
        d.text((MEIO + 16, y), "Tarefas", font=fonte(22, True), fill=0)
    ty = y + 34
    fb, fr = fonte(21, True), fonte(21)
    for ini, titulo, dia_todo in estado["agenda"][:10]:
        if ty + 30 > H - 14:
            break
        q = quando(ini, dia_todo, agora)
        d.text((M, ty), q, font=fb, fill=0)  # data em negrito, como na página principal
        x = M + d.textlength(q + "  ", font=fb)
        if (ini, titulo) in estado.get("agenda_conflitos", ()):
            titulo = "Conflito: " + titulo
        d.text((x, ty), cortar(d, titulo, fr, fim_ag - x), font=fr, fill=0)
        ty += 32
    if not estado["agenda"]:
        d.text((M, ty), "Sem compromissos", font=fonte(21), fill=0)
    if ty <= 440:  # agenda cheia tem prioridade sobre os pontos do ano
        _render_progresso_ano(d, agora, M, 442, MEIO - 14 - M)

    ty = y + 34
    for t in tarefas[:6]:
        if ty + 30 > 430:
            break
        d.text((MEIO + 16, ty), cortar(d, f"□ {t}", fonte(20), W - M - (MEIO + 16)), font=fonte(20), fill=0)
        ty += 29

    # Mini calendário mensal (canto inferior direito, marca dias com evento na agenda e inverte hoje)
    cal_x0, cal_y0 = MEIO + 16, 434
    larg_c = (W - M - cal_x0) // 7
    alt_c = 22
    dias_com_ev = {
        ini.day for ini, _tit, _dt in (estado.get("agenda") or [])
        if hasattr(ini, "year") and ini.year == agora.year and ini.month == agora.month
    }
    d.line((cal_x0, cal_y0 - 4, W - M, cal_y0 - 4), fill=170, width=1)
    mes_lbl = f"{MESES[agora.month - 1].capitalize()} {agora.year}"
    d.text((cal_x0, cal_y0), mes_lbl, font=fonte(15, True), fill=0)
    cal_y0 += 20
    for idx_s, sig in enumerate(("S", "T", "Q", "Q", "S", "S", "D")):
        d.text((cal_x0 + idx_s * larg_c + larg_c // 2, cal_y0), sig, font=fonte(13, True), fill=0, anchor="ma")
    cal_y0 += 16
    semanas = calendar.Calendar(firstweekday=0).monthdayscalendar(agora.year, agora.month)
    alt_c = 18 if len(semanas) > 5 else 22
    rh = 16 if len(semanas) > 5 else 18
    for s_idx, sem in enumerate(semanas):
        ry = cal_y0 + s_idx * alt_c
        for d_idx, dia_n in enumerate(sem):
            if not dia_n:
                continue
            cx = cal_x0 + d_idx * larg_c + larg_c // 2
            if dia_n == agora.day:
                d.rounded_rectangle((cx - 12, ry, cx + 12, ry + rh), radius=4, fill=0)
                d.text((cx, ry + rh // 2), str(dia_n), font=fonte(13, True), fill=255, anchor="mm")
            else:
                d.text((cx, ry + rh // 2), str(dia_n), font=fonte(13, dia_n in dias_com_ev), fill=0, anchor="mm")
                if dia_n in dias_com_ev:
                    d.ellipse((cx - 2, ry + rh - 2, cx + 2, ry + rh + 2), fill=0)


def _render_graficos_pc(d, pc, hist, x0, x1):
    """Barras de CPU/RAM/GPU e a última hora de CPU (linha grossa) e RAM (fina)."""
    gpu = pc.get("gpu") if isinstance(pc.get("gpu"), dict) else {}
    y = 164
    for nome, val in (("CPU", pc.get("cpu")), ("RAM", pc.get("ram_pct")), ("GPU", gpu.get("uso"))):
        d.text((x0, y + 8), nome, font=fonte(18, True), fill=0, anchor="lm")
        d.rectangle((x0 + 50, y, x1 - 56, y + 16), outline=0, width=2)
        if val is not None:
            d.rectangle((x0 + 50, y, x0 + 50 + round((x1 - x0 - 106) * min(100, max(0, val)) / 100), y + 16), fill=0)
        d.text((x1, y + 8), f"{round(val)}%" if val is not None else "—", font=fonte(18, True), fill=0, anchor="rm")
        y += 24
    gy0, gy1 = 242, 334
    d.rectangle((x0, gy0, x1, gy1), outline=0, width=2)
    if len(hist) >= 2:
        fim = hist[-1][0]
        for col, esp in ((2, 1), (1, 3)):
            minutos = {}  # média por minuto: a leitura de 10 em 10 s treme demais
            for p in hist:
                if p[col] is not None:
                    minutos.setdefault(int((fim - p[0]).total_seconds() // 60), []).append(p[col])
            pts = [(x1 - 2 - mi / 60 * (x1 - x0 - 4), gy1 - 2 - sum(vs) / len(vs) / 100 * (gy1 - gy0 - 4))
                   for mi, vs in sorted(minutos.items())]
            if len(pts) >= 2:
                d.line(pts, fill=0, width=esp)
    d.text((x0, gy1 + 4), "há 1 h", font=fonte(15), fill=0)
    d.text(((x0 + x1) // 2, gy1 + 4), "grossa: CPU · fina: RAM", font=fonte(15), fill=0, anchor="ma")
    d.text((x1, gy1 + 4), "agora", font=fonte(15), fill=0, anchor="ra")


def _render_pagina_status(img, d, agora):
    M, MEIO = 24, W // 2
    _render_cabecalho_compacto(d, agora, "Status & Bateria")
    bat_info = web_status.analisar_bateria(AQUI / "bateria.log", agora)
    k = estado["kindle"]
    y = 70
    bat_txt = f"{estado['bateria']}%" if estado["bateria"] is not None else "--%"
    aut_txt = f"~{bat_info['autonomia_horas']}h" if bat_info.get("autonomia_horas") else "--"
    taxa_txt = f"-{bat_info['taxa_pct_hora']}%/h" if bat_info.get("taxa_pct_hora") else "--"
    if not k:
        st_txt = "Aguardando Kindle"
    elif agora > k["esperado"] + timedelta(seconds=CFG["alerta_atraso"]):
        st_txt = f"Atrasado (visto {k['visto']:%H:%M})"
    else:
        st_txt = f"Online (visto {k['visto']:%H:%M} · próx {k['esperado']:%H:%M})"
    d.text((M, y), f"Kindle: {st_txt}", font=fonte(22, True), fill=0)
    d.text((M, y + 30), f"Bateria: {bat_txt} · Taxa: {taxa_txt} · Autonomia: {aut_txt}", font=fonte(22), fill=0)
    flags = f"Noturno: {'pausado' if estado.get('noturno_pausado') else 'ativo'} · OTA: {'sim' if CFG.get('ota', True) else 'não'} · TZ: {CFG.get('tz')}"
    parado = coletor_parado()
    if parado:
        aviso = f"Dados do PC parados desde {parado:%d/%m %H:%M}: reinicie o Kindle Painel"
        d.rectangle((M, y + 59, W - M, y + 87), fill=0)
        d.text((W // 2, y + 73), cortar(d, aviso, fonte(20, True), W - 2 * M - 16), font=fonte(20, True), fill=255, anchor="mm")
    else:
        d.text((M, y + 60), cortar(d, flags, fonte(20), W - 2 * M), font=fonte(20), fill=0)

    # Gráfico de bateria
    pc = estado.get("pc") or {}
    graficos = bool(pc and estado.get("carregando") and not parado)  # na bateria os números chegariam até 30 min velhos
    gx0, gy0, gx1, gy1 = M + 42, 166, MEIO - 14 if graficos else W - M, 334
    if graficos:
        _render_graficos_pc(d, pc, estado["pc_hist"], MEIO + 14, W - M)
    d.rectangle((gx0, gy0, gx1, gy1), outline=0, width=2)
    for pct in (0, 25, 50, 75, 100):
        py = gy1 - round((pct / 100) * (gy1 - gy0))
        d.line((gx0, py, gx1, py), fill=200 if pct in (25, 50, 75) else 0, width=1)
        d.text((gx0 - 6, py), f"{pct}%", font=fonte(16), fill=0, anchor="rm")
    pontos = bat_info.get("pontos", [])
    if len(pontos) >= 2:
        coords = []
        for idx, pt in enumerate(pontos):
            px = gx0 + round((idx / (len(pontos) - 1)) * (gx1 - gx0))
            py = gy1 - round((max(0, min(100, pt["pct"])) / 100) * (gy1 - gy0))
            coords.append((px, py))
        d.line(coords, fill=0, width=3)
        for px, py in coords[-30:]:
            d.ellipse((px - 3, py - 3, px + 3, py + 3), fill=0)
        d.text((gx0, gy1 + 4), pontos[0]["label"], font=fonte(15), fill=0)
        d.text((gx1, gy1 + 4), pontos[-1]["label"], font=fonte(15), fill=0, anchor="ra")
    elif len(pontos) == 1:
        py = gy1 - round((max(0, min(100, pontos[0]["pct"])) / 100) * (gy1 - gy0))
        d.ellipse(((gx0 + gx1) // 2 - 4, py - 4, (gx0 + gx1) // 2 + 4, py + 4), fill=0)
        d.text((gx0, gy1 + 4), pontos[0]["label"], font=fonte(15), fill=0)
    else:
        d.text(((gx0 + gx1) // 2, (gy0 + gy1) // 2), "Sem histórico em bateria.log", font=fonte(22), fill=0, anchor="mm")

    # Saúde do PC, VPN e bateria Bluetooth
    d.line((M, 356, W - M, 356), fill=0, width=2)
    pc_partes = []
    if pc.get("cpu") is not None and not graficos:
        pc_partes.append(f"CPU {round(pc['cpu'])}%")
    if pc.get("ram_usada_gb") is not None and pc.get("ram_total_gb") is not None and not graficos:
        pc_partes.append(f"RAM {pc['ram_usada_gb']:.1f}/{pc['ram_total_gb']:.0f}G")
    gpu = pc.get("gpu")
    if isinstance(gpu, dict):
        pc_partes.append(f"GPU {gpu['temp']}°C" if graficos else f"GPU {gpu['uso']}% {gpu['temp']}°C")
    disco = pc.get("disco")
    if isinstance(disco, dict):
        pc_partes.append(f"{disco['drive']} {disco['usado_pct']}% ({disco['livre_gb']:.0f}G)")
    ping = pc.get("ping")
    if isinstance(ping, dict):
        pc_partes.append(f"Ping {ping['ms']}ms" if ping.get("ok") and ping.get("ms") is not None else "Ping: off")
    vpns = pc.get("vpn") or []
    pc_partes.append(f"VPN: {', '.join(vpns[:2])}" if vpns else "VPN: off")
    pc_txt = "PC: " + (" · ".join(pc_partes) if pc_partes else "--")
    d.text((M, 362), cortar(d, pc_txt, fonte(18, True), W - 2 * M), font=fonte(18, True), fill=0)

    bt = pc.get("bluetooth") or []
    if bt:
        bt_txt = "Baterias: " + " · ".join(f"{b['nome']} {b['pct']}%" for b in bt[:4])
        if len(bt) > 4:
            bt_txt += f" · +{len(bt) - 4}"
    else:
        bt_txt = "Baterias: sem leitura (abra o BatteryHub)"
    d.text((M, 388), cortar(d, bt_txt, fonte(18), W - 2 * M), font=fonte(18), fill=0)
    by = 418

    vals_ativos = [(k, v["texto"]) for k, v in (estado.get("valores") or {}).items()
                   if isinstance(v, dict) and (not v.get("ate") or v["ate"] > agora)]
    d.line((M, by, W - M, by), fill=0, width=2)
    by += 8
    tit_esq = "Sensores" if estado["sensores"] else ("Valores" if vals_ativos else "Últimos eventos do Kindle")
    d.text((M, by), tit_esq, font=fonte(20, True), fill=0)
    d.text((MEIO + 16, by), "Estado atual", font=fonte(20, True), fill=0)
    sy = by + 26
    for nome, s in list(estado["sensores"].items())[:3]:
        u = f" · {round(s['umid'])}%" if s.get("umid") is not None else ""
        d.text((M, sy), cortar(d, f"{nome}: {s['temp']:.1f}°C{u} ({s['ts']:%H:%M})", fonte(19), MEIO - M - 16), font=fonte(19), fill=0)
        sy += 24
    if not estado["sensores"] and vals_ativos:
        for ch_v, txt_v in vals_ativos[:3]:
            d.text((M, sy), cortar(d, f"{ch_v}: {txt_v}", fonte(19), MEIO - M - 16), font=fonte(19), fill=0)
            sy += 24
    elif not estado["sensores"]:  # falhas, reassociações, reinícios (kindle.log); "ok" é rotina
        eventos = eventos_kindle(AQUI / "kindle.log")
        for ev in eventos:
            d.text((M, sy), cortar(d, ev, fonte(18), MEIO - M - 16), font=fonte(18), fill=0)
            sy += 23
        if not eventos:
            d.text((M, sy), "Nenhuma falha registrada", font=fonte(19), fill=0)
    ch = estado.get("chamada") or {}
    rec = estado.get("recado")
    atraso = (k or {}).get("ultimo_atraso")
    info_r = [
        f"Chamada: {'ativa' if ch.get('ativo') else 'não'}",
        f"Recado: {rec['texto'][:30]}" if rec and rec.get("ate") and rec["ate"] > agora else "Recado: nenhum",
        f"Tarefas pendentes: {len(ler_tarefas())}",
        f"Último atraso: sem contato desde {atraso:%d/%m %H:%M}" if atraso else "Último atraso: nenhum",
    ]
    for idx, ln in enumerate(info_r):
        d.text((MEIO + 16, by + 26 + idx * 24), cortar(d, ln, fonte(19), W - M - (MEIO + 16)), font=fonte(19), fill=0)
    if graficos and pc.get("pesados"):
        txt = "Mais memória no PC: " + " · ".join(f"{p['nome']} {p['gb']:.1f} GB" for p in pc["pesados"])
        d.text((M, 558), cortar(d, txt, fonte(18), W - 2 * M), font=fonte(18), fill=0)


def eventos_kindle(arq, n=3):
    """Últimas n linhas que não são "ok" do kindle.log, como 'dd/mm HH:MM texto' (hora do PC)."""
    try:
        linhas = arq.read_text(encoding="utf-8", errors="replace").splitlines()[-300:]
    except OSError:
        return []
    evs = []
    for ln in linhas:
        p = ln.split(" ", 4)  # data hora(PC)  dia hora(Kindle, UTC)  texto
        if len(p) == 5 and not p[4].startswith("ok "):
            txt = p[4]
            m = re.match(r"falha \d+ \(.*?cm=(\w+)(?:, roteador=(\d))?\)", txt)
            if m:  # "falha 2 (rede_em=21s, cm=CONNECTED, roteador=0) ..." -> causa legível
                cm, rot = m.groups()
                txt = (f"falha: Wi-Fi {cm}" if cm != "CONNECTED" else
                       "falha: sem rede (roteador mudo)" if rot == "0" else "falha: PC sem resposta")
            evs.append(f"{p[0][8:10]}/{p[0][5:7]} {p[1][:5]} {txt}")
    return evs[-n:]


def icone_clima(d, codigo, cx, cy, r, dia=True):
    """Ícone desenhado (a fonte não tem emoji): sol/lua, nuvem, chuva, trovoada, neblina. r = raio do sol."""
    cod = codigo if codigo is not None else 3

    def sol(x, y, rr):
        if dia:
            for k in range(8):  # raios
                a = k * math.pi / 4
                d.line((x + math.cos(a) * rr * 1.25, y + math.sin(a) * rr * 1.25,
                        x + math.cos(a) * rr * 1.6, y + math.sin(a) * rr * 1.6), fill=0, width=max(2, int(rr // 8)))
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=200, outline=0, width=max(2, int(rr // 10)))
        else:  # lua crescente
            d.ellipse((x - rr, y - rr, x + rr, y + rr), fill=200, outline=0, width=max(2, int(rr // 10)))
            d.ellipse((x - rr * 0.35, y - rr * 1.15, x + rr * 1.45, y + rr * 0.65), fill=255)

    def nuvem(x, y, rr, tom=235):  # silhueta: partes pretas maiores, depois cinza por cima = contorno
        partes = [(x - rr * 1.1, y - rr * 0.1, rr * 0.6), (x - rr * 0.3, y - rr * 0.45, rr * 0.75),
                  (x + rr * 0.6, y - rr * 0.15, rr * 0.6)]
        b = max(2, int(rr // 12))
        for cor, e in ((0, b), (tom, 0)):
            for px, py, pr in partes:
                d.ellipse((px - pr - e, py - pr - e, px + pr + e, py + pr + e), fill=cor)
            d.rounded_rectangle((x - rr * 1.7 - e, y - rr * 0.1 - e, x + rr * 1.2 + e, y + rr * 0.55 + e),
                                radius=rr * 0.32, fill=cor)

    if cod == 0:
        sol(cx, cy, r)
    elif cod in (1, 2):
        sol(cx - r * 0.35, cy - r * 0.35, r * 0.75)
        nuvem(cx + r * 0.25, cy + r * 0.35, r * 0.75 if cod == 2 else r * 0.55)
    else:
        nuvem(cx + r * 0.2, cy - r * 0.1, r * 0.9, 200 if cod >= 61 else 235)
        if 51 <= cod <= 82:  # garoa/chuva: tracinhos inclinados
            n = 2 if cod in (51, 53, 61, 80) else 3
            for k in range(n):
                x = cx - r * 0.6 + k * r * 0.6
                d.line((x, cy + r * 0.65, x - r * 0.2, cy + r * 1.1), fill=0, width=max(2, int(r // 10)))
        elif cod >= 95:  # raio
            d.polygon([(cx + r * 0.1, cy + r * 0.5), (cx - r * 0.25, cy + r * 0.95), (cx, cy + r * 0.95),
                       (cx - r * 0.2, cy + r * 1.4), (cx + r * 0.35, cy + r * 0.8), (cx + r * 0.1, cy + r * 0.8)], fill=0)
        elif cod in (45, 48):  # neblina
            for k in range(2):
                yy = cy + r * 0.7 + k * r * 0.3
                d.line((cx - r, yy, cx + r * 1.1, yy), fill=0, width=max(2, int(r // 10)))


def _rotulo_ar(aqi):
    return ("Boa" if aqi <= 50 else "Moderada" if aqi <= 100 else "Ruim p/ sensíveis" if aqi <= 150
            else "Ruim" if aqi <= 200 else "Muito ruim")


def _render_mar(d, mar, agora):
    """Faixa do mar: ondas, água, próximas marés e a curva das próximas 24 h. Ideia do davozola/Inkwell."""
    M, y0, y1 = 24, 522, 562
    txt = f"Mar: ondas {mar['ondas']:.1f} m".replace(".", ",")
    if mar.get("agua") is not None:
        txt += f" · água {round(mar['agua'])}°"
    d.text((M, 512), txt, font=fonte(18, True), fill=0)
    fim = agora + timedelta(hours=24)
    mares = [m for m in mar["mares"] if agora < m[0] <= fim]
    for i, (t, _, alta) in enumerate(mares[:2]):
        t = t + timedelta(minutes=5)  # arredonda a 10 min: é estimativa de modelo, não tábua de maré
        d.text((M, 535 + 22 * i), f"Maré {'alta' if alta else 'baixa'} ~{t:%H}:{t.minute // 10}0", font=fonte(18), fill=0)
    pts = sorted([p for p in mar["nivel"] if agora <= p[0] <= fim] + [m[:2] for m in mares])
    if len(pts) < 3:
        return
    x0, x1 = 320, W - M - 10
    vmin, vmax = min(v for _, v in pts), max(v for _, v in pts)
    xy = lambda t, v: (x0 + (t - agora).total_seconds() / 86400 * (x1 - x0), y1 - (v - vmin) / ((vmax - vmin) or 1) * (y1 - y0))
    curva = [xy(t, v) for t, v in pts]
    d.polygon(curva + [(curva[-1][0], y1 + 4), (curva[0][0], y1 + 4)], fill=225)
    d.line(curva, fill=0, width=3, joint="curve")
    for t, v, _ in mares:
        x, y = xy(t, v)
        d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=0)
    for t, _ in mar["nivel"]:
        if agora <= t <= fim and t.hour % 3 == 0:
            d.text((xy(t, vmin)[0], y1 + 5), f"{t:%H}h", font=fonte(14), fill=0, anchor="ma")


def _render_pagina_tempo(img, d, agora):
    """Painel de tempo: agora (ícone + temperatura), 8 detalhes, gráfico de 24 h e 7 dias."""
    M = 24
    c = estado["clima"]
    cidade = CFG.get("cidade", "")
    sub = f"{DIAS[agora.weekday()].capitalize()}, {agora.day} de {MESES[agora.month - 1]} · {agora:%H:%M}"
    av = aviso_inmet(agora)
    titulo = (cidade or "Tempo") + (f" · {agora:%H:%M}" if av else "")
    d.text((W // 2, 2 if av else 6), titulo, font=fonte(30, True), fill=0, anchor="ma")
    if av:  # aviso oficial toma o lugar da data; a hora sobe para o título
        d.rounded_rectangle((M, 43, W - M, 71), radius=8, fill=0)
        d.text((W // 2, 57), cortar(d, f"INMET · {av[0]} · {av[1]} · {av[2]}", fonte(20, True), W - 2 * M - 20),
               font=fonte(20, True), fill=255, anchor="mm")
    else:
        d.text((W // 2, 42), sub, font=fonte(20), fill=0, anchor="ma")
    if not c:
        d.text((W // 2, H // 2), "Clima indisponível", font=fonte(30), fill=0, anchor="mm")
        return

    # --- agora: ícone + temperatura + sensação
    icone_clima(d, c.get("codigo"), M + 70, 150, 50, c.get("dia", True))
    d.text((M + 150, 82), f"{round(c['temp'])}°", font=fonte(96, True), fill=0)
    d.text((M + 155, 196), cortar(d, c["desc"], fonte(22, True), 220), font=fonte(22, True), fill=0)
    if c.get("sensacao") is not None:
        d.text((M + 155, 224), f"Sensação {round(c['sensacao'])}°", font=fonte(20), fill=0)

    # --- 8 detalhes em 2 colunas
    dirs = ["N", "NE", "L", "SE", "S", "SO", "O", "NO"]
    vento = (f"{round(c['vento'])} km/h" + (f" {dirs[round(c['vento_dir'] / 45) % 8]}"
             if c.get("vento_dir") is not None else "")) if c.get("vento") is not None else "--"
    vis = c.get("visibilidade")
    aqi = c.get("aqi")
    itens = [("Nascer do sol", c.get("nascer_do_sol") or "--"), ("Pôr do sol", c.get("por_do_sol") or "--"),
             ("Vento", vento), ("Umidade", f"{round(c['umidade'])}%" if c.get("umidade") is not None else "--"),
             ("Pressão", f"{round(c['pressao'])} hPa" if c.get("pressao") is not None else "--"),
             ("Índice UV", f"{round(c['uv'])}" + (f" (máx {round(c['uv_max'])})" if c.get("uv_max") is not None else "")
              if c.get("uv") is not None else "--"),
             ("Visibilidade", (">10 km" if vis >= 10000 else f"{vis / 1000:.1f} km") if vis is not None else "--"),
             ("Qualidade do ar", f"{round(aqi)} · {_rotulo_ar(aqi)}" if aqi is not None else "--")]
    x0, col = 410, 186
    for i, (rot, val) in enumerate(itens):
        x, y = x0 + (i % 2) * col, 74 + (i // 2) * 44
        d.text((x, y), rot, font=fonte(15), fill=0)
        d.text((x, y + 16), cortar(d, val, fonte(21, True), col - 8), font=fonte(21, True), fill=0)
    d.line((M, 256, W - M, 256), fill=0, width=1)

    # --- gráfico das próximas 24 h: temperatura (linha + área) e chuva (barras claras)
    horas = proximas_horas(c["horas"], agora, 24)
    gx0, gx1, gy0, gy1 = M + 34, W - M, 272, 382
    if len(horas) >= 2:
        temps = [t for _, t, _ in horas]
        tmin, tmax = min(temps) - 1, max(temps) + 1
        passo = (gx1 - gx0) / (len(horas) - 1)
        pts = [(gx0 + i * passo, gy1 - (t - tmin) / (tmax - tmin) * (gy1 - gy0)) for i, t in enumerate(temps)]
        for i, (_, _, prob) in enumerate(horas):  # chuva: barra de baixo para cima, proporcional ao %
            if prob:
                x = gx0 + i * passo
                d.rectangle((x - passo * 0.35, gy1 - prob / 100 * (gy1 - gy0) * 0.5, x + passo * 0.35, gy1), fill=225)
        d.polygon(pts + [(gx1, gy1), (gx0, gy1)], fill=240)
        d.line(pts, fill=0, width=3)
        d.line((gx0, gy1, gx1, gy1), fill=0, width=1)
        d.text((gx0 - 6, gy0), f"{round(max(temps))}°", font=fonte(15), fill=0, anchor="ra")
        d.text((gx0 - 6, gy1), f"{round(min(temps))}°", font=fonte(15), fill=0, anchor="rb")
        for i, (hh, t, _) in enumerate(horas):
            if i % 3 == 0:
                x = gx0 + i * passo
                d.text((x, gy1 + 4), f"{hh:%H}h", font=fonte(15), fill=0, anchor="ma")
                d.text((x, pts[i][1] - 6), f"{round(t)}°", font=fonte(15, True), fill=0, anchor="mb")
    d.text((W - M, gy0 - 14), "barras: chance de chuva", font=fonte(13), fill=0, anchor="ra")

    # --- 7 dias: caixas com dia, ícone e máx/mín
    dias = c.get("dias", [])[:7]
    mar = c.get("mar")
    if mar:
        _render_mar(d, mar, agora)
    base, y_temp, y_chuva = (504, 452, 476) if mar else (578, 526, 550)
    if dias:
        larg = (W - 2 * M - 6 * 8) / len(dias)
        for i, dia in enumerate(dias):
            x = M + i * (larg + 8)
            d.rounded_rectangle((x, 410, x + larg, base), radius=10, outline=0, width=2)
            cx = x + larg / 2
            try:
                dt_d = datetime.fromisoformat(dia["data"])
                nome = "Hoje" if i == 0 else DIAS_CURTO[dt_d.weekday()].capitalize()
            except (ValueError, KeyError):
                nome = f"D+{i}"
            if mar:  # caixa baixa: ícone ao lado do nome
                d.text((x + 10, 418), nome, font=fonte(19, True), fill=0)
                icone_clima(d, dia.get("codigo"), x + larg - 25, 432, 12)
            else:
                d.text((cx, 418), nome, font=fonte(19, True), fill=0, anchor="ma")
                icone_clima(d, dia.get("codigo"), cx, 482, 20)
            d.text((cx, y_temp), f"{round(dia['max'])}° / {round(dia['min'])}°", font=fonte(17, True), fill=0, anchor="ma")
            d.text((cx, y_chuva), f"chuva {dia['chuva']}%", font=fonte(14), fill=0, anchor="ma")


def _mmss(s):
    s = max(0, int(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _render_pagina_musica(img, d, agora):
    """Música: capa grande, título/artista/álbum, progresso da faixa e tocadas recentemente."""
    M = 24
    _render_cabecalho_compacto(d, agora, "Música")
    m = estado["musica"]
    y = 76
    if m and m["titulo"]:
        x = M
        if m.get("capa_g"):
            img.paste(m["capa_g"], (M, y))
            d.rectangle((M - 1, y - 1, M + 300, y + 300), outline=0)
            x = M + 300 + 24
        larg = W - M - x
        rot = "Tocando" if m["tocando"] else "Pausado"
        d.text((x, y), cortar(d, f"{rot} · {m['app']} · desde {m['ts']:%H:%M}", fonte(20), larg), font=fonte(20), fill=0)
        f, linhas = caber(d, m["titulo"], larg, 3, (44, 40, 36, 32, 28))
        ty = y + 34
        for ln in linhas:
            d.text((x, ty), ln, font=f, fill=0)
            ty += round(f.size * 1.15)
        for txt, tam, neg in ((m["artista"], 28, True), (m.get("album", ""), 24, False)):
            if txt and txt != m["titulo"]:
                d.text((x, ty + 6), cortar(d, txt, fonte(tam, neg), larg), font=fonte(tam, neg), fill=0)
                ty += tam + 10
        dur = m.get("dur") or 0
        if dur > 0:  # posição estimada no minuto do quadro (o pacote desenha minutos à frente)
            pos = m.get("pos") or 0
            if m["tocando"] and m.get("pos_ts"):
                pos += (agora - m["pos_ts"]).total_seconds()
            pos = min(max(pos, 0), dur)
            by = y + 262
            d.rounded_rectangle((x, by, W - M, by + 12), radius=6, outline=0, width=2)
            if pos > 0:
                d.rounded_rectangle((x, by, x + max(12, (W - M - x) * pos / dur), by + 12), radius=6, fill=0)
            d.text((x, by + 18), _mmss(pos), font=fonte(18), fill=0)
            d.text((W - M, by + 18), _mmss(dur), font=fonte(18), fill=0, anchor="ra")
        y += 300 + 22
    else:
        d.text((W // 2, 170), "Nada tocando no PC", font=fonte(40, True), fill=0, anchor="ma")
        d.text((W // 2, 226), "Spotify, navegador, Media Player e outros apps que aparecem no controle de mídia do Windows",
               font=fonte(17), fill=0, anchor="ma")
        y = 290
    rec = [r for r in estado["musicas_recentes"] if not (m and (r["titulo"], r["artista"]) == (m["titulo"], m["artista"]))]
    if rec:
        d.line((M, y - 8, W - M, y - 8), fill=0, width=1)
        d.text((M, y), "Tocadas recentemente", font=fonte(20, True), fill=0)
        y += 30
        for r in rec:
            if y + 26 > H - 16:
                break
            hora = f"{r['ts']:%H:%M}"
            d.text((M, y), hora, font=fonte(20, True), fill=0)
            xx = M + d.textlength(hora + "  ", font=fonte(20, True))
            txt = r["titulo"] + (f" — {r['artista']}" if r["artista"] else "")
            d.text((xx, y), cortar(d, txt, fonte(20), W - M - xx), font=fonte(20), fill=0)
            y += 28


def _pagina_por_regra(cfg=CFG):
    """Retorna página da primeira regra em `regras_pagina` cujo app case com `janela_ativa['exe']`, ou None."""
    if not cfg.get("auto_regras", True):
        return None
    j = estado.get("janela_ativa")
    exe = str(j.get("exe") or "").lower().strip() if isinstance(j, dict) else ""
    if not exe:
        return None
    for regra in (cfg.get("regras_pagina") or []):
        if not isinstance(regra, dict):
            continue
        pag = regra.get("pagina")
        if not isinstance(pag, int) or pag not in PAGINAS:
            continue
        for app in (regra.get("apps") or []):
            a = str(app).lower().strip()
            if a and (exe == a or a in exe):
                return pag
    return None


def playlist_ativa(agora, cfg=CFG):
    """Retorna `(paginas, seg)` da primeira playlist que cobre o horário de `agora`, ou None."""
    for pl in (cfg.get("playlists") or []):
        if not isinstance(pl, dict):
            continue
        if em_horario_noturno(agora, pl.get("inicio", ""), pl.get("fim", "")) is None:
            continue
        pags = [p for p in (pl.get("paginas") or []) if isinstance(p, int) and p in PAGINAS]
        if not pags:
            continue
        seg = int(pl["seg"]) if pl.get("seg") else int(cfg.get("rotativo_seg", 300))
        return pags, max(10, seg)
    return None


def pagina_auto(t, carregando=True):
    """Prioridade: site caído / alerta IA -> pág 0 > auto-foco música -> pág 5 > regra por janela -> playlist -> rotativo > padrão."""
    sites_caidos = bool((estado.get("sites") or {}).get("caidos"))
    al = agentes.alerta_prioritario(estado.get("alertas_agentes"), t)
    if sites_caidos or al:
        return 0
    ch = estado.get("chamada") or {}
    if CFG.get("auto_musica", True) and not ch.get("ativo"):
        m = estado.get("musica")
        if m and m.get("tocando") and m.get("titulo"):
            return 5
    pag_regra = _pagina_por_regra()
    if pag_regra is not None:
        return pag_regra
    pl = playlist_ativa(t)
    if pl:
        pags, seg = pl
        if not carregando:
            seg = max(CFG["passo_bateria"], seg)
        return pags[int(t.timestamp()) // seg % len(pags)]
    rot = [p for p in (CFG.get("rotativo") or []) if p in PAGINAS]
    if rot:
        seg = max(10, int(CFG.get("rotativo_seg", 300)))
        if not carregando:
            seg = max(CFG["passo_bateria"], seg)
        return rot[int(t.timestamp()) // seg % len(rot)]
    return CFG.get("pagina", 0)


def passo_quadros(pagina=None, carregando=True):
    """Segundos entre quadros do pacote: 60 (um por minuto), ou menos no rotativo/fotos rápidos.
    pagina: escolhida no Kindle (None = automática). Na bateria, sempre passo_bateria."""
    if fase_foco(datetime.now(TZ)):  # contagem de minuto em minuto
        return 60
    if not carregando:
        return CFG["passo_bateria"]
    ch = estado.get("chamada") or {}
    agora_q = datetime.now(TZ)
    if pagina is None:
        sites_caidos = bool((estado.get("sites") or {}).get("caidos"))
        al = agentes.alerta_prioritario(estado.get("alertas_agentes"), agora_q)
        if sites_caidos or al:
            return 60
        if CFG.get("auto_musica", True) and not ch.get("ativo"):
            m = estado.get("musica")
            if m and m.get("tocando") and m.get("titulo"):
                return 60
        if _pagina_por_regra() is not None:
            return 60
    pl = playlist_ativa(agora_q) if pagina is None else None
    rot = (pl[0] if pl else [p for p in (CFG.get("rotativo") or []) if p in PAGINAS]) if pagina is None else []
    seg_rot = pl[1] if pl else int(CFG.get("rotativo_seg", 300))
    paginas = [pagina] if pagina is not None else (rot or [CFG.get("pagina", 0)])
    cand = [seg_rot] if rot else []
    if 6 in paginas:
        cand.append(int(CFG.get("fotos_seg", 600)))
    # ponytail: com dois tempos < 60 diferentes (ex.: 15 e 20) vale o menor; as trocas do outro caem no quadro seguinte
    return min([c for c in cand if c < 60] or [60])


FOTOS_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
_fotos_cache = {}  # (caminho, mtime) -> imagem pronta (16 cinzas); o pacote desenha a mesma foto ~30 vezes


def pasta_fotos():
    return AQUI / "fotos"


def listar_fotos():
    try:
        pasta_fotos().mkdir(exist_ok=True)  # aparece na instalação para o usuário achar onde pôr as fotos
        return sorted(p for p in pasta_fotos().iterdir() if p.suffix.lower() in FOTOS_EXT and p.is_file())
    except OSError:
        return []


def foto_pronta(caminho):
    chave = (str(caminho), caminho.stat().st_mtime)
    if chave not in _fotos_cache:
        with Image.open(caminho) as f:
            im = ImageOps.contain(ImageOps.exif_transpose(f).convert("L"), (W, H), Image.LANCZOS)
        im = ImageOps.autocontrast(im, cutoff=1).point(lambda v: round(255 * (v / 255) ** 0.85))
        if len(_fotos_cache) > 8:  # ponytail: cache só limpa inteiro; pasta enorme = recalcula, mas não cresce
            _fotos_cache.clear()
        _fotos_cache[chave] = im.convert("RGB").quantize(palette=PALETA_16, dither=Image.Dither.FLOYDSTEINBERG).convert("L")
    return _fotos_cache[chave]


def _render_pagina_fotos(img, d, agora, carregando=True):
    """Fotos da pasta "fotos" da instalação, uma a cada fotos_seg segundos, ocupando a tela; hora no canto."""
    fotos = listar_fotos()
    if not fotos:
        _render_cabecalho_compacto(d, agora, "Fotos")
        d.text((W // 2, 230), "Nenhuma foto", font=fonte(40, True), fill=0, anchor="ma")
        d.text((W // 2, 290), "Coloque imagens (JPG, PNG, WEBP...) na pasta:", font=fonte(20), fill=0, anchor="ma")
        d.text((W // 2, 320), cortar(d, str(pasta_fotos()), fonte(18), W - 48), font=fonte(18), fill=0, anchor="ma")
        return
    seg = max(10, int(CFG.get("fotos_seg", 600)))
    if not carregando:
        seg = max(CFG["passo_bateria"], seg)
    ff = estado.get("foto_fixa")
    escolhida = None
    if isinstance(ff, dict) and ff.get("nome") and isinstance(ff.get("ate"), datetime) and ff["ate"] > agora:
        for p in fotos:
            if p.name == ff["nome"]:
                escolhida = p
                break
    alvo = escolhida if escolhida is not None else fotos[int(agora.timestamp()) // seg % len(fotos)]
    try:
        foto = foto_pronta(alvo)
    except Exception as e:  # arquivo corrompido ou ainda sendo copiado
        print("foto falhou:", alvo.name, e)
        d.text((W // 2, H // 2), cortar(d, f"Não abriu: {alvo.name}", fonte(24), W - 48), font=fonte(24), fill=0, anchor="mm")
        return
    img.paste(foto, ((W - foto.width) // 2, (H - foto.height) // 2))
    hora = f"{agora:%H:%M}"
    tw = d.textlength(hora, font=fonte(22, True))
    d.rectangle((6, H - 38, 6 + tw + 16, H - 8), fill=255)
    d.text((14, H - 35), hora, font=fonte(22, True), fill=0)
    d.rectangle((W // 2 - 76, H - 13, W // 2 + 76, H - 1), fill=255)  # fundo dos pontinhos de página


def fase_lua(dt):
    """Nome da fase da lua pela lunação sinódica (29,53 d a partir de 06/01/2000 18:14 UTC)."""
    utc = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    ref = datetime(2000, 1, 6, 18, 14, tzinfo=timezone.utc)
    ciclo = 29.53058867
    idade = ((utc - ref).total_seconds() / 86400.0) % ciclo
    if idade < 1.85 or idade >= 27.68:
        return "Lua nova"
    if idade < 5.54:
        return "Crescente"
    if idade < 9.23:
        return "Quarto cresc."
    if idade < 12.92:
        return "Gibosa cresc."
    if idade < 16.61:
        return "Lua cheia"
    if idade < 20.30:
        return "Gibosa ming."
    if idade < 23.99:
        return "Quarto ming."
    return "Minguante"


def today_strip(agora, clima=None, cfg=CFG):
    """Destaques curtos só quando relevantes: aviso do INMET, chuva iminente, UV alto, ar ruim, contagens, lua cheia/nova."""
    c = estado["clima"] if clima is None else clima
    itens = []
    av = aviso_inmet(agora)
    if av:
        itens.append(f"INMET: {av[0]} {av[2]}")
    if isinstance(c, dict):
        for hh, _t, prob in proximas_horas(c.get("horas") or [], agora, 3):
            if prob is not None and prob >= 50:
                itens.append(f"Chuva {round(prob)}% às {hh:%H}h")
                break
        if c.get("uv") is not None and c["uv"] >= 7:
            itens.append(f"UV alto ({round(c['uv'])})")
        if c.get("aqi") is not None and c["aqi"] > 100:
            itens.append(f"Ar {round(c['aqi'])} ({_rotulo_ar(c['aqi'])})")
    hoje = agora.date()
    for cont in (cfg.get("contagens") or []):
        if not isinstance(cont, dict):
            continue
        tit = str(cont.get("titulo") or "").strip()[:24]
        try:
            d_alvo = datetime.strptime(str(cont.get("data") or ""), "%Y-%m-%d").date()
        except ValueError:
            continue
        diff = (d_alvo - hoje).days
        if tit and 0 <= diff <= 30:
            pref = "Hoje" if diff == 0 else ("Amanhã" if diff == 1 else f"Em {diff}d")
            itens.append(f"{pref}: {tit}")
    lua = fase_lua(agora)
    if lua in ("Lua cheia", "Lua nova"):
        itens.append(lua)
    gh = estado.get("github") or {}
    if gh.get("ci_falhas"):
        itens.append(f"CI falhou: {gh['ci_falhas'][0]['repo'].split('/')[-1]}")
    elif gh.get("reviews"):
        n_pr = len(gh["reviews"])
        itens.append(f"GitHub: {n_pr} PR p/ review")
    for ch_v, v in (estado.get("valores") or {}).items():
        if isinstance(v, dict) and (not v.get("ate") or v["ate"] > agora):
            itens.append(f"{ch_v}: {v['texto']}")
            break
    return itens


def _render_pagina_github(img, d, agora):
    """GitHub: mapa de contribuições do último ano (53 semanas x 7 dias, 4 cinzas), sequência,
    semana x anterior, PRs para revisar e CI falhando. Ideia do deskhub."""
    M = 24
    _render_cabecalho_compacto(d, agora, "GitHub")
    ct = estado.get("contribuicoes")
    if not ct or not ct.get("dias"):
        d.text((W // 2, 200), "Sem dados do GitHub", font=fonte(34, True), fill=0, anchor="ma")
        d.text((W // 2, 250), "Precisa do gh CLI instalado e logado (gh auth login)", font=fonte(20), fill=0, anchor="ma")
        return
    dias = ct["dias"][-371:]  # 53 semanas
    r = monitores.resumir_contribuicoes(dias, f"{agora:%Y-%m-%d}")
    d.text((M, 70), f"@{ct.get('login', '')}", font=fonte(22, True), fill=0)
    d.text((W - M, 72), f"{r['total']} contribuições no último ano", font=fonte(20), fill=0, anchor="ra")

    # grade: colunas = semanas (domingo em cima, como no GitHub), tons por quartil dos dias com algo
    nz = sorted(n for _, n in dias if n > 0)
    cortes = [nz[int(len(nz) * q)] for q in (0.25, 0.5, 0.75)] if nz else [1, 2, 3]
    tons = (235, 170, 100, 0)
    cel, gap = 12, 2
    x0 = (W - 53 * (cel + gap)) // 2
    y0 = 128
    primeiro = datetime.fromisoformat(dias[0][0]).date()
    col0 = (primeiro.weekday() + 1) % 7  # domingo = 0
    mes_ant = None
    for i, (data, n) in enumerate(dias):
        pos = col0 + i
        sx, dy = pos // 7, pos % 7
        x, y = x0 + sx * (cel + gap), y0 + dy * (cel + gap)
        if data > f"{agora:%Y-%m-%d}":
            continue
        tom = 255 if n == 0 else tons[sum(n > c for c in cortes)]
        d.rectangle((x, y, x + cel - 1, y + cel - 1), fill=tom, outline=200 if n == 0 else 0)
        if dy == 0 and data[5:7] != mes_ant:  # rótulo do mês em cima da primeira semana dele
            mes_ant = data[5:7]
            if sx < 51:
                d.text((x, y0 - 20), MESES[int(mes_ant) - 1][:3], font=fonte(14), fill=0)
    for dy, rot in ((1, "seg"), (3, "qua"), (5, "sex")):
        d.text((x0 - 6, y0 + dy * (cel + gap) - 2), rot, font=fonte(12), fill=0, anchor="ra")
    yl = y0 + 7 * (cel + gap) + 6  # legenda
    lx = W - M - d.textlength(" mais", font=fonte(13)) - 5 * (cel + 4)
    d.text((lx - 4, yl), "menos", font=fonte(13), fill=0, anchor="ra")
    for k, tom in enumerate((255,) + tons):
        xx = lx + k * (cel + 4)
        d.rectangle((xx, yl + 2, xx + cel - 1, yl + cel + 1), fill=tom, outline=200 if tom == 255 else 0)
    d.text((W - M, yl), "mais", font=fonte(13), fill=0, anchor="ra")

    # números grandes
    y = 270
    d.line((M, y, W - M, y), fill=0, width=2)
    blocos = [(f"{r['sequencia']}", "dias seguidos"), (f"{r['recorde']}", "recorde"),
              (f"{r['semana']}", "nesta semana"), (f"{r['semana_ant']}", "semana anterior")]
    col = (W - 2 * M) / len(blocos)
    for i, (num, rot) in enumerate(blocos):
        cx = M + col * i + col / 2
        d.text((cx, y + 12), num, font=fonte(46, True), fill=0, anchor="ma")
        d.text((cx, y + 66), rot, font=fonte(18), fill=0, anchor="ma")
    dif = r["semana"] - r["semana_ant"]
    if r["semana_ant"]:
        seta = f"{'+' if dif >= 0 else ''}{round(dif * 100 / r['semana_ant'])}% x semana anterior"
        d.text((W // 2, y + 96), seta, font=fonte(17), fill=0, anchor="ma")

    # CI falhando, PRs para revisar e a última execução dos demais repositórios (github_repos)
    y = 400
    d.line((M, y, W - M, y), fill=0, width=1)
    gh = estado.get("github") or {}
    linhas = [("CI falhou", f"{f.get('repo', '').split('/')[-1]} · {f.get('nome') or f.get('name') or ''}".strip(" ·"))
              for f in (gh.get("ci_falhas") or [])]
    linhas += [("Review", f"{p['repo'].split('/')[-1]}#{p['num']} {p['titulo']}") for p in (gh.get("reviews") or [])]
    linhas += [(rot, f"{p['repo'].split('/')[-1]} · {p['nome']}".strip(" ·")) for p in (gh.get("repos") or [])
               if (rot := {"ok": "CI ok", "rodando": "CI rodando", "sem_ci": "Sem CI", "erro": "Sem leitura"}.get(p["estado"]))]
    y += 10
    if not linhas:
        d.text((M, y), "Nenhum PR esperando sua revisão e nenhum CI falhando", font=fonte(20), fill=0)
    for rot, txt in linhas[:6]:
        d.text((M, y), rot, font=fonte(20, True), fill=0)
        x = M + d.textlength(rot + "  ", font=fonte(20, True))
        d.text((x, y), cortar(d, txt, fonte(20), W - M - x), font=fonte(20), fill=0)
        y += 28


def periodo_do_dia(agora, c):
    """'manha' (3 h após nascer), 'dia', 'tarde' (1h30 antes do pôr) ou 'noite', pelo sol do local."""
    def minutos(txt, padrao):
        try:
            hh, mm = str(txt).split(":")
            return int(hh) * 60 + int(mm)
        except ValueError:
            return padrao
    nasce, poe = minutos(c.get("nascer_do_sol"), 360), minutos(c.get("por_do_sol"), 1080)
    m = agora.hour * 60 + agora.minute
    if m < nasce or m >= poe:
        return "noite"
    return "tarde" if m >= poe - 90 else "manha" if m < nasce + 180 else "dia"


def cena_do_codigo(cod):
    """Código WMO do Open-Meteo -> cena ilustrada."""
    if cod is None or cod == 3:
        return "nublado"
    if cod <= 2:
        return "sol" if cod == 0 else "parcial"
    if cod in (45, 48):
        return "neblina"
    return "trovoada" if cod >= 95 else "chuva"


@functools.lru_cache(maxsize=4)
def _cena_clima(cena, periodo):
    """Paisagem estática em 16 cinzas: céu, sol/lua, nuvens, chuva e morros.
    O alto (y < 170) fica só com o céu: é onde vão a hora e a temperatura."""
    img = Image.new("L", (W, H))
    d = ImageDraw.Draw(img)
    noite = periodo == "noite"
    alto, baixo = {"manha": (205, 250), "dia": (225, 255), "tarde": (165, 235), "noite": (20, 100)}[periodo]
    for y in range(H):
        d.line((0, y, W, y), fill=round(alto + (baixo - alto) * max(0, y - 170) / 330))
    rnd = random.Random(7)  # fixo: a cena não muda de um minuto para o outro
    ax, ay = {"manha": (150, 300), "dia": (400, 255), "tarde": (650, 310), "noite": (600, 250)}[periodo]

    def nuvem(cx, cy, esc, tom):
        m = Image.new("L", (W, H), 0)
        dm = ImageDraw.Draw(m)
        for dx, dy, raio in ((-60, 10, 38), (-20, -18, 50), (35, -5, 44), (75, 14, 32), (0, 22, 40)):
            x, y, raio = cx + dx * esc, cy + dy * esc, raio * esc
            dm.ellipse((x - raio, y - raio, x + raio, y + raio), fill=255)
        m = m.filter(ImageFilter.GaussianBlur(1))
        img.paste(max(tom - 60, 0), (4, 6), m)  # sombra
        img.paste(tom, (0, 0), m)

    if cena in ("sol", "parcial"):
        if noite:
            for _ in range(45):
                x, y = rnd.randrange(W), rnd.randrange(175, 380)
                d.rectangle((x, y, x + 1, y + 1), fill=220)
            lua = Image.new("L", (W, H), 0)
            dl = ImageDraw.Draw(lua)
            dl.ellipse((ax - 45, ay - 45, ax + 45, ay + 45), fill=255)
            dl.ellipse((ax - 22, ay - 57, ax + 68, ay + 33), fill=0)  # crescente
            img.paste(235, (0, 0), lua)
        else:
            d.ellipse((ax - 55, ay - 55, ax + 55, ay + 55), fill=255, outline=100, width=3)
    tom = 120 if noite else 235
    if cena == "parcial":
        nuvem(ax - 70, ay + 30, 0.9, tom)
        nuvem(ax - 330 if ax > 400 else ax + 300, 250, 0.8, tom)
    elif cena != "sol":
        if cena in ("chuva", "trovoada"):
            tom = 90 if noite else 150
            for _ in range(130):
                x, y = rnd.randrange(W), rnd.randrange(290, 480)
                d.line((x, y, x - 8, y + 20), fill=160 if noite else 80, width=2)
        for cx, cy, e in ((130, 262, 1.1), (400, 258, 1.15), (670, 262, 1.1)):
            nuvem(cx, cy, e, tom)
    if cena == "trovoada":
        d.polygon([(420, 305), (385, 365), (410, 365), (392, 415), (445, 348), (418, 348), (440, 305)],
                  fill=255, outline=0)
    for base, amp, fase, tom_m in ((400, 35, 0.0, 200), (435, 40, 1.7, 150), (475, 25, 3.1, 95)):
        pts = [(x, base + amp * math.sin(x / 140 + fase) + 15 * math.sin(x / 47 + fase * 2))
               for x in range(0, W + 10, 10)]
        d.polygon(pts + [(W, H), (0, H)], fill=tom_m // 4 if noite else tom_m)
    if cena == "neblina":
        for i, y in enumerate(range(350, 480, 32)):
            d.rounded_rectangle((60 + 70 * (i % 2), y, W - 130 + 70 * (i % 2), y + 12), 6, fill=110 if noite else 245)
    return img.point(lambda v: round(v / 17) * 17)  # 16 cinzas do e-ink; sem pontilhado o PNG fica pequeno


def _render_relogio_ilustrado(img, d, agora, c):
    M = 24
    periodo = periodo_do_dia(agora, c)
    img.paste(_cena_clima(cena_do_codigo(c.get("codigo")), periodo), (0, 0))
    fg, bg = (255, 0) if periodo == "noite" else (0, 255)
    d.rectangle((0, 500, W, H), fill=bg)  # faixa lisa: texto pequeno nítido
    d.line((0, 500, W, 500), fill=fg, width=2)
    d.text((M, 160), agora.strftime("%H:%M"), font=fonte(160, True), fill=fg, anchor="ls")
    d.text((W - M, 92), f"{round(c['temp'])}°", font=fonte(88, True), fill=fg, anchor="rs")
    d.text((W - M, 118), c["desc"], font=fonte(26, True), fill=fg, anchor="ra")
    mm = f"máx {round(c['max'])}° · mín {round(c['min'])}°"
    d.text((W - M, 510), mm, font=fonte(22), fill=fg, anchor="ra")
    data = f"{DIAS[agora.weekday()].capitalize()}, {agora.day} de {MESES[agora.month - 1]} de {agora.year}"
    d.text((M, 506), cortar(d, data, fonte(28, True), W - 3 * M - d.textlength(mm, font=fonte(22))),
           font=fonte(28, True), fill=fg)
    partes = today_strip(agora)[:2] or ["Tudo certo"]
    if estado["agenda"]:
        ini, titulo, dia_todo = estado["agenda"][0]
        partes.append(f"Próximo: {quando(ini, dia_todo, agora)} {titulo}")
    d.text((M, 548), cortar(d, "  ·  ".join(partes), fonte(24), W - 2 * M), font=fonte(24), fill=fg)


def _render_relogio_mapa(img, d, agora):
    """Hora + mapa-múndi com a noite sombreada, Sol, Lua e a cidade. Ideia do big-screen-monitor-display."""
    M, Y = 24, 112
    d.text((M, 100), f"{agora:%H:%M}", font=fonte(96, True), fill=0, anchor="ls")
    data = f"{DIAS[agora.weekday()].capitalize()}, {agora.day} de {MESES[agora.month - 1]}"
    d.text((W - M, 54), data, font=fonte(30, True), fill=0, anchor="rs")
    c = estado["clima"]
    if c:
        d.text((W - M, 94), cortar(d, f"{round(c['temp'])}° · {c['desc']}", fonte(26), 420), font=fonte(26), fill=0, anchor="rs")
    img.paste(mapa_mundi.mapa(agora), (0, Y))
    d.rectangle((0, Y, W, Y + mapa_mundi.ALT), outline=0, width=2)
    utc = agora.astimezone(timezone.utc)

    def disco(lat, lon, raio, cor):
        x, y = mapa_mundi.xy(lat, lon)
        y += Y
        for dx in (-W, 0, W):  # perto da borda, aparece dos dois lados
            d.ellipse((x + dx - raio - 2, y - raio - 2, x + dx + raio + 2, y + raio + 2), fill=255)
            d.ellipse((x + dx - raio, y - raio, x + dx + raio, y + raio), fill=cor, outline=0, width=2)
        return x, y

    x, y = disco(*mapa_mundi.sol(utc), 11, 255)
    d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=0)
    x, y = disco(*mapa_mundi.lua(utc), 9, 255)
    d.pieslice((x - 9, y - 9, x + 9, y + 9), 90, 270, fill=0)
    x, y = disco(CFG["lat"], CFG["lon"], 5, 0)
    partes = ["sol", fase_lua(agora).lower() if fase_lua(agora).startswith("Lua") else f"lua: {fase_lua(agora).lower()}"]
    ly = Y + mapa_mundi.ALT + 28
    d.ellipse((M, ly - 9, M + 18, ly + 9), outline=0, width=2)
    d.ellipse((M + 5, ly - 4, M + 13, ly + 4), fill=0)
    d.text((M + 26, ly), partes[0], font=fonte(22), fill=0, anchor="lm")
    d.ellipse((M + 80, ly - 9, M + 98, ly + 9), outline=0, width=2)
    d.pieslice((M + 80, ly - 9, M + 98, ly + 9), 90, 270, fill=0)
    d.text((M + 106, ly), partes[1], font=fonte(22), fill=0, anchor="lm")
    if c and c.get("nascer_do_sol") and c.get("por_do_sol"):
        d.text((W - M, ly), f"Sol aqui: {c['nascer_do_sol']} às {c['por_do_sol']}", font=fonte(22), fill=0, anchor="rm")


def _render_foco(img, d, agora, fase):
    """Pomodoro em tela cheia: o foguete vai da Terra à Lua; na pausa, a chegada. Ideia do k3030-kobo."""
    rec = estado["recado"]
    M, total = 28, (rec["ate"] - rec["inicio"]).total_seconds()
    texto = "" if rec["texto"].lower().startswith(("foco", "pomodoro")) else rec["texto"]
    if fase == "foco":
        p = min(1.0, max(0.0, (agora - rec["inicio"]).total_seconds() / total))
        falta = min(math.ceil(total / 60), math.ceil((rec["ate"] - agora).total_seconds() / 60))
        img.paste(foguete.viagem(round(p, 3), agora.minute % 2), (0, 0))
        frase = ("Decolagem!" if p < 0.1 else "Rumo à Lua!" if p < 0.45 else "Metade do caminho!" if p < 0.6
                 else "A Lua está perto!" if p < 0.9 else "Preparar pouso!")
        d.text((M, 16), frase, font=fonte(42, True), fill=255)
        if texto:
            d.text((M, 70), cortar(d, texto, fonte(24), 440), font=fonte(24), fill=221)
        d.text((W - M, 490), str(falta), font=fonte(150, True), fill=255, anchor="rs")
        d.text((W - M, 502), "minuto para a Lua" if falta == 1 else "minutos para a Lua", font=fonte(26, True), fill=255, anchor="ra")
        for i in range(10):
            img.paste(255, (W - M - 370 + i * 38, 548), foguete.estrela(i < int(p * 10 + 1e-6)))
    else:
        falta = math.ceil((recado_ate(rec) - agora).total_seconds() / 60)
        img.paste(foguete.chegada(), (0, 0))
        d.text((M, 16), "Chegamos à Lua!", font=fonte(42, True), fill=255)
        d.text((M, 72), cortar(d, f"{round(total / 60)} min de foco" + (f": {texto}" if texto else ""), fonte(24), 420), font=fonte(24), fill=221)
        d.text((M, 122), "Hora da pausa", font=fonte(26, True), fill=255)
        d.text((M, 262), str(falta), font=fonte(120, True), fill=255, anchor="ls")
        d.text((M + d.textlength(str(falta), font=fonte(120, True)) + 12, 262), "min", font=fonte(40, True), fill=255, anchor="ls")
        n = sum(1 for f in estado["focos"] if f <= agora and f.date() == agora.date())
        d.text((M, 290), f"{n} {'foco' if n == 1 else 'focos'} hoje", font=fonte(24), fill=221)
        for i in range(max(4, min(n, 8))):
            img.paste(foguete.lua_mini(i < n), (M + i * 42, 330))
    al = agentes.alerta_prioritario(estado.get("alertas_agentes"), agora)  # o foco não some, mas avisa
    caidos = (estado.get("sites") or {}).get("caidos") or []
    aviso = f"{al['nome']} aguardando você" if al else f"Fora do ar: {caidos[0]['nome']}" if caidos else ""
    if aviso:
        f_av = fonte(20, True)
        aviso = cortar(d, aviso, f_av, 330)
        d.rounded_rectangle((M - 8, 552, M + d.textlength(aviso, font=f_av) + 8, 586), 6, fill=255, outline=0, width=2)
        d.text((M, 569), aviso, font=f_av, fill=0, anchor="lm")


def modo_relogio_antigo(local):
    """Configuração de antes do seletor (duas caixinhas) -> relogio_modo."""
    return "mapa" if local.get("relogio_mapa") else "extenso" if local.get("relogio_extenso") else "ilustrado"


def _render_pagina_relogio(img, d, agora, escuro=False, legenda=None):
    modo = CFG["relogio_modo"]
    if not escuro and modo == "mapa":
        return _render_relogio_mapa(img, d, agora)
    if not escuro and modo == "extenso":
        ext = extras_feed.hora_por_extenso(agora)
        d.text((W // 2, 74), f"{agora:%H:%M}", font=fonte(40, True), fill=0, anchor="ma")
        f_ext, linhas = caber(d, ext, W - 96, 3, (68, 60, 52, 44))
        ly = 160
        for ln in linhas:
            d.text((W // 2, ly), ln, font=f_ext, fill=0, anchor="ma")
            ly += round(f_ext.size * 1.18)
        d.line((220, 412, W - 220, 412), fill=0, width=3)
        data = f"{DIAS[agora.weekday()].capitalize()}, {agora.day} de {MESES[agora.month - 1]} de {agora.year}"
        d.text((W // 2, 444), cortar(d, data, fonte(32, True), W - 64), font=fonte(32, True), fill=0, anchor="ma")
        c = estado["clima"]
        partes = [f"{round(c['temp'])}° · {c['desc']}"] if c else []
        partes.extend(today_strip(agora)[:2])
        if partes:
            d.text((W // 2, 512), cortar(d, "  ·  ".join(partes), fonte(22), W - 64), font=fonte(22), fill=0, anchor="ma")
        return
    if not escuro and modo == "ilustrado" and estado["clima"]:
        return _render_relogio_ilustrado(img, d, agora, estado["clima"])
    fg, bg = (255, 0) if escuro else (0, 255)  # simples, sem clima ou noturno escuro
    if escuro:
        d.rectangle((0, 0, W, H), fill=bg)
    hora = agora.strftime("%H:%M")
    fh = next(fonte(t, True) for t in (260, 240, 220)
              if d.textlength(hora, font=fonte(t, True)) <= W - 64 or t == 220)
    d.text((W // 2, 230), hora, font=fh, fill=fg, anchor="mm")
    d.line((240, 392, W - 240, 392), fill=fg, width=3)
    data = f"{DIAS[agora.weekday()].capitalize()}, {agora.day} de {MESES[agora.month - 1]} de {agora.year}"
    fd = next(fonte(t, True) for t in (42, 38, 34, 30)
              if d.textlength(data, font=fonte(t, True)) <= W - 64 or t == 30)
    d.text((W // 2, 434), data, font=fd, fill=fg, anchor="ma")
    c = estado["clima"]  # linha discreta: clima + próximo compromisso + today_strip
    partes = [f"{round(c['temp'])}° · {c['desc']}"] if c else []
    if estado["agenda"]:
        ini, titulo, dia_todo = estado["agenda"][0]
        partes.append(f"Próximo: {quando(ini, dia_todo, agora)} {titulo}")
    if legenda:
        partes.append(legenda)
    else:
        partes.extend(today_strip(agora)[:2])
    if partes:
        d.text((W // 2, 510), cortar(d, "  ·  ".join(partes), fonte(24), W - 64), font=fonte(24), fill=fg, anchor="ma")


def _render_pagina_agentes(img, d, agora):
    """Página 7: cotas e uso recente dos 6 agentes de IA + alertas de espera."""
    M = 24
    _render_cabecalho_compacto(d, agora, "IA & Agentes")
    ag = estado.get("agentes") or {
        "itens": {k: {"nome": agentes.AGENTES_NOMES[k], "janelas": [], "tokens_hoje": 0, "tokens_5h": 0, "status": "Aguardando coleta"}
                  for k in agentes.AGENTES_ORDEM},
    }
    alerta = agentes.alerta_prioritario(estado.get("alertas_agentes"), agora) or ag.get("alerta_ativo")
    y0 = 68
    if alerta:
        lbl = "PERMISSÃO" if alerta["estado"] == "permissao" else "AGUARDANDO"
        faixa = f"{lbl} · {alerta['nome']}" + (f" · {alerta['projeto']}" if alerta.get("projeto") else "") + (
            f" — {alerta['mensagem']}" if alerta.get("mensagem") else "")
        d.rectangle((M, y0, W - M, y0 + 28), fill=0)
        d.text((M + 8, y0 + 14), cortar(d, faixa, fonte(17, True), W - 2 * M - 16), font=fonte(17, True), fill=255, anchor="lm")
        y0 += 36

    gh = estado.get("github") or {}
    gh_partes = []
    if gh.get("reviews"):
        gh_partes.append(f"PRs p/ review: {len(gh['reviews'])} ({gh['reviews'][0]['repo'].split('/')[-1]} #{gh['reviews'][0]['num']})")
    if gh.get("ci_falhas"):
        gh_partes.append("CI falhou: " + ", ".join(f"{c['repo'].split('/')[-1]} ({c['nome']})" for c in gh["ci_falhas"][:2]))
    gh_linha = "  ·  ".join(gh_partes)

    itens = ag.get("itens") or {}
    cols, rows = 2, 3
    gap_x, gap_y = 14, 10
    limite_inf = 556 if gh_linha else 580
    card_w = (W - 2 * M - gap_x) // cols
    card_h = (limite_inf - y0 - (rows - 1) * gap_y) // rows
    for idx, chave in enumerate(agentes.AGENTES_ORDEM):
        col, row = idx % cols, idx // cols
        x0 = M + col * (card_w + gap_x)
        yc = y0 + row * (card_h + gap_y)
        x1, y1 = x0 + card_w, yc + card_h
        info = itens.get(chave) or {"nome": agentes.AGENTES_NOMES[chave], "janelas": [], "tokens_hoje": 0, "tokens_5h": 0, "status": "Sem dados"}
        tem_al = bool(info.get("alerta") and info["alerta"].get("estado") in ("esperando", "permissao"))
        d.rounded_rectangle((x0, yc, x1, y1), radius=10, outline=0, width=3 if tem_al else 2)

        nome_ag = info.get("nome") or agentes.AGENTES_NOMES[chave]
        d.text((x0 + 12, yc + 10), nome_ag, font=fonte(22, True), fill=0)
        if tem_al:
            tag = "PERMISSÃO" if info["alerta"]["estado"] == "permissao" else "ESPERANDO"
            tw = d.textlength(tag, font=fonte(14, True))
            d.rounded_rectangle((x1 - 16 - tw - 10, yc + 10, x1 - 10, yc + 32), radius=5, fill=0)
            d.text((x1 - 15, yc + 21), tag, font=fonte(14, True), fill=255, anchor="rm")
        else:
            tag = str(info.get("plano") or info.get("status") or "")
            d.text((x1 - 12, yc + 14), cortar(d, tag, fonte(15), card_w // 2), font=fonte(15), fill=0, anchor="ra")

        janelas = (info.get("janelas") or [])[:2]
        by = yc + 44
        if janelas:
            for j in janelas:
                pct = max(0.0, min(100.0, float(j.get("usado_pct") or 0)))
                rot = str(j.get("rotulo") or "")
                res = f" · {j['reset']}" if j.get("reset") else ""
                ritmo = j.get("ritmo") if isinstance(j.get("ritmo"), dict) else None
                acaba = f" · acaba {ritmo['acaba_txt']}" if (ritmo and ritmo.get("status") == "acelerado" and ritmo.get("acaba_txt")) else ""
                lbl_j = f"{rot}: {round(pct)}%{res}{acaba}"
                d.text((x0 + 12, by), cortar(d, lbl_j, fonte(15, True), card_w - 24), font=fonte(15, True), fill=0)
                bx0, bx1, by0, by1 = x0 + 12, x1 - 12, by + 20, by + 32
                d.rounded_rectangle((bx0, by0, bx1, by1), radius=4, outline=0, width=2)
                fill_x = bx0
                if pct > 0:
                    fill_x = max(bx0 + 6, bx0 + round((bx1 - bx0) * pct / 100.0))
                    d.rounded_rectangle((bx0, by0, fill_x, by1), radius=4, fill=0)
                if ritmo and ritmo.get("tempo_pct") is not None:
                    tp = max(0.0, min(100.0, float(ritmo["tempo_pct"])))
                    mx = bx0 + round((bx1 - bx0) * tp / 100.0)
                    cor_m = 255 if pct > 0 and mx <= fill_x - 2 else 0
                    d.line((mx, by0 - 1, mx, by1 + 1), fill=cor_m, width=2)
                by += 39
            if len(janelas) == 1 and (info.get("tokens_hoje") or info.get("sessoes_hoje")):
                extra = f"Hoje: {agentes.fmt_tokens(info['tokens_hoje'])} tok" if info.get("tokens_hoje") else f"{info['sessoes_hoje']} sessões hoje"
                d.text((x0 + 12, y1 - 24), cortar(d, extra, fonte(14), card_w - 24), font=fonte(14), fill=0)
        else:
            tok_h = int(info.get("tokens_hoje") or 0)
            tok_5 = int(info.get("tokens_5h") or 0)
            if tok_h > 0:
                d.text((x0 + 12, by + 6), f"Hoje: {agentes.fmt_tokens(tok_h)} tok", font=fonte(21, True), fill=0)
                sub = f"5h: {agentes.fmt_tokens(tok_5)} tok" + (f" · {info['modelo']}" if info.get("modelo") else "")
                d.text((x0 + 12, by + 36), cortar(d, sub, fonte(16), card_w - 24), font=fonte(16), fill=0)
            else:
                st_txt = str(info.get("status") or "Sem dados")
                d.text((x0 + 12, by + 18), cortar(d, st_txt, fonte(19), card_w - 24), font=fonte(19), fill=0)
    if gh_linha:
        d.line((M, 560, W - M, 560), fill=0, width=1)
        d.text((M, 564), cortar(d, f"GitHub: {gh_linha}", fonte(16, True), W - 2 * M), font=fonte(16, True), fill=0)


def _render_pagina_jornal(img, d, agora):
    """Página 9: jornal editorial com cotações, tirinha opcional, Neste dia (Wikipédia) e manchetes RSS."""
    M = 24
    _render_cabecalho_compacto(d, agora, "Jornal do Dia")
    y = 66
    cots = estado.get("cotacoes") or []
    if cots:
        partes_c = []
        for c in cots[:5]:
            sinal = "+" if c["var_pct"] >= 0 else ""
            val_s = f"{c['valor']:.2f}".replace(".", ",") if c["valor"] < 1000 else f"{c['valor']:,.0f}".replace(",", ".")
            partes_c.append(f"{c['codigo']} {val_s} ({sinal}{c['var_pct']:.1f}%)")
        d.rectangle((M, y, W - M, y + 26), fill=0)
        d.text((W // 2, y + 13), cortar(d, "  ·  ".join(partes_c), fonte(15, True), W - 2 * M - 16),
               font=fonte(15, True), fill=255, anchor="mm")
        y += 34

    tirinha = estado.get("tirinha")
    rss = estado.get("rss") or []
    fatos = estado.get("neste_dia") or []
    if tirinha and fatos:  # com a tirinha só cabe um: troca a cada hora
        fatos = [fatos[agora.hour % len(fatos)]]
    if isinstance(tirinha, dict) and tirinha.get("img_bytes"):
        d.text((M, y), cortar(d, str(tirinha.get("rotulo") or ""), fonte(19, True), W - 2 * M),
               font=fonte(19, True), fill=0)
        y += 26
        max_h = (330 if rss else 460) - 58 * len(fatos)
        try:
            with Image.open(io.BytesIO(tirinha["img_bytes"])) as raw_im:
                tir = ImageOps.contain(raw_im.convert("L"), (W - 2 * M, max_h), Image.LANCZOS)
            tir = tir.convert("RGB").quantize(palette=PALETA_16, dither=Image.Dither.FLOYDSTEINBERG).convert("L")
            img.paste(tir, ((W - tir.width) // 2, y))
            y += tir.height + 8
        except Exception:
            d.text((M, y), "Falha ao renderizar tirinha", font=fonte(18), fill=0)
            y += 28
        if rss or fatos:
            d.line((M, y, W - M, y), fill=0, width=1)
            y += 6

    for fato in fatos[:3]:  # rótulo à esquerda, texto em até 2 linhas
        d.text((M, y), "Neste dia,", font=fonte(20, True), fill=0)
        d.text((M, y + 25), f"em {fato['ano']}", font=fonte(20, True), fill=0)
        x = M + 116
        linhas = quebrar(d, fato["texto"], fonte(20), W - M - x)
        for k, linha in enumerate(linhas[:1] + ([" ".join(linhas[1:])] if linhas[1:] else [])):
            d.text((x, y + 25 * k), cortar(d, linha, fonte(20), W - M - x), font=fonte(20), fill=0)
        y += 58
    if fatos and rss:
        d.line((M, y, W - M, y), fill=0, width=1)
        y += 6

    if rss:
        for item in rss[:8]:
            if y + 26 > H - 20:
                break
            fonte_s = f"[{item['fonte']}] " if item.get("fonte") else "• "
            d.text((M, y), cortar(d, fonte_s + item["titulo"], fonte(20), W - 2 * M), font=fonte(20), fill=0)
            y += 34 if not tirinha else 26
    elif not tirinha and not cots and not fatos:
        d.text((W // 2, 260), "Sem manchetes ou cotações", font=fonte(28, True), fill=0, anchor="ma")
        d.text((W // 2, 306), "Configure rss_urls, cotacoes ou uma tirinha em /status", font=fonte(19), fill=0, anchor="ma")


def _aviso_bateria(d):
    """Bateria baixa (< alerta_bateria, fora da tomada): pilha pequena + % no canto inferior direito.
    Se a bateria acabar, a tela e-ink congela com este aviso."""
    b = estado["bateria"]
    if b is None or estado["carregando"] or b >= CFG["alerta_bateria"]:
        return
    # cabe na margem de baixo (y 586–598), sem cobrir a última linha de texto das páginas
    txt, f = f"{b}%", fonte(13, True)
    tw = d.textlength(txt, font=f)
    x1, y0, y1 = W - 4, H - 14, H - 2
    x0 = x1 - tw - 4 - 22
    d.rectangle((x0 - 2, y0, x1, y1), fill=255)
    d.rectangle((x0, y0 + 1, x0 + 18, y1 - 1), outline=0, width=1)       # corpo da pilha
    d.rectangle((x0 + 19, y0 + 4, x0 + 20, y1 - 4), fill=0)              # polo
    d.rectangle((x0 + 2, y0 + 3, x0 + 2 + max(1, round(14 * b / 100)), y1 - 3), fill=0)  # carga
    d.text((x1, (y0 + y1) // 2), txt, font=f, fill=0, anchor="rm")


def render(agora, preview=False, topo=None, pagina=None, carregando=True):
    """Paisagem 800x600 com a hora de `agora`. Sem preview: girada para os 600x800 nativos do Kindle.
    topo: (título, legenda) no lugar do relógio, para telas paradas ("Sem conexão", "Em repouso")."""
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    alerta_ag = agentes.alerta_prioritario(estado.get("alertas_agentes"), agora)
    fase = fase_foco(agora) if topo is None and pagina is None else None
    em_hor_noturno = (
        topo is None
        and not fase
        and pagina is None
        and not estado.get("noturno_pausado")
        and not (estado.get("chamada") or {}).get("ativo")
        and not alerta_ag
        and not (estado.get("musica") or {}).get("tocando")
        and em_horario_noturno(agora, CFG.get("noturno_inicio", ""), CFG.get("noturno_fim", "")) is not None
    )
    escuro_noturno = CFG.get("noturno_estilo") == "relogio_escuro" and (
        (topo is not None and "noturno" in topo[0].lower()) or em_hor_noturno
    )
    if fase:
        _render_foco(img, d, agora, fase)
    elif escuro_noturno:
        _render_pagina_relogio(img, d, agora, escuro=True, legenda=topo[1] if topo else None)
    else:
        pag = pagina_auto(agora, carregando) if pagina is None else pagina
        if not isinstance(pag, int) or pag not in PAGINAS:
            pag = 0
        if topo is None and pag == 1:
            _render_pagina_semana(img, d, agora)
        elif topo is None and pag == 2:
            _render_pagina_status(img, d, agora)
        elif topo is None and pag == 4:
            _render_pagina_tempo(img, d, agora)
        elif topo is None and pag == 5:
            _render_pagina_musica(img, d, agora)
        elif topo is None and pag == 6:
            _render_pagina_fotos(img, d, agora, carregando)
        elif topo is None and pag == 8:
            _render_pagina_github(img, d, agora)
        elif topo is None and pag == 9:
            _render_pagina_jornal(img, d, agora)
        elif topo is None and pag == 7:
            _render_pagina_agentes(img, d, agora)
        elif topo is None and pag == 3:
            _render_pagina_relogio(img, d, agora)
        else:
            _render_pagina_principal(img, d, agora, topo)
        if topo is None:  # qual das páginas (botões trocam): pontinhos no rodapé
            fg, bg = (255, 0) if pag == 3 and img.getpixel((2, H - 6)) < 128 else (0, 255)  # cena noturna
            for i in PAGINAS:
                cx = W // 2 + (i - (len(PAGINAS) - 1) / 2) * 14
                d.ellipse((cx - 3, H - 10, cx + 3, H - 4), fill=fg if i == pag else bg, outline=fg)
    if not escuro_noturno:
        _aviso_bateria(d)

    if not preview:
        img = img.rotate(CFG["rotacao"], expand=True)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _render_pagina_principal(img, d, agora, topo=None):
    M, MEIO = 24, W // 2
    LH = 34  # altura de linha das listas
    m = estado["musica"]
    tem_musica = bool(m and m["titulo"])

    def mista(x0, x1, y, negrito, normal, direita=""):
        """Uma linha entre x0 e x1: negrito + normal (cortado) + texto pequeno à direita."""
        fn, fr, fp = fonte(24, True), fonte(24), fonte(20)
        fim = x1 - (d.textlength(direita, font=fp) + 10 if direita else 0)
        negrito = cortar(d, negrito, fn, fim - x0)
        d.text((x0, y), negrito, font=fn, fill=0)
        x = x0 + d.textlength(negrito + "  ", font=fn)
        if normal and x < fim:
            d.text((x, y), cortar(d, normal, fr, fim - x), font=fr, fill=0)
        if direita:
            d.text((x1, y + 4), direita, font=fp, fill=0, anchor="ra")

    # --- faixa de cima, esquerda: relógio + data + sensores/bateria
    if topo:
        d.text((M, 14), topo[0], font=fonte(52, True), fill=0)
        d.text((M, 80), cortar(d, topo[1], fonte(26), MEIO - 2 * M), font=fonte(26), fill=0)
    else:
        d.text((M, 2), agora.strftime("%H:%M"), font=fonte(104, True), fill=0)
    data = f"{DIAS[agora.weekday()]}, {agora.day} de {MESES[agora.month - 1]}"
    fd = next(fonte(t, True) for t in (26, 24, 22, 20)  # "segunda-feira, 30 de novembro" é longa
              if d.textlength(data, font=fonte(t, True)) <= MEIO - M - 12 or t == 20)
    d.text((M, 124), data, font=fd, fill=0)
    extras = [
        f"{n} {s['temp']:.1f}°C" + (f" {round(s['umid'])}%" if s.get("umid") is not None else "")
        for n, s in estado["sensores"].items()
    ]
    extras.extend(today_strip(agora))
    if extras:  # bateria baixa do Kindle: _aviso_bateria, em todas as páginas
        d.text((M, 158), cortar(d, " · ".join(extras), fonte(22), MEIO - M - 12), font=fonte(22), fill=0)

    # --- faixa de cima, direita: clima + próximas horas
    c = estado["clima"]
    x0 = MEIO + M
    if c:
        d.text((x0, 2), f"{round(c['temp'])}°", font=fonte(76, True), fill=0)
        d.text((x0 + 130, 10), cortar(d, c["desc"], fonte(26), W - M - x0 - 130), font=fonte(26), fill=0)
        max_min = f"máx {round(c['max'])}°  mín {round(c['min'])}°"
        if c.get("sensacao") is not None and abs(c["sensacao"] - c["temp"]) >= 1.5:
            max_min += f"  sens {round(c['sensacao'])}°"
        d.text((x0 + 130, 44), cortar(d, max_min, fonte(19), W - M - x0 - 130), font=fonte(19), fill=0)
        det = [f"chuva hoje {c['chuva']}%"]  # máx do dia, não agora (evita "Céu limpo" x 73%)
        if c.get("uv") is not None:
            det.append(f"UV {round(c['uv'])}")
        if c.get("vento") is not None:
            det.append(f"{round(c['vento'])} km/h")
        elif c.get("por_do_sol"):
            det.append(f"sol {c['por_do_sol']}")
        while len(det) > 1 and d.textlength(" · ".join(det), font=fonte(18)) > W - M - x0 - 130:
            det.pop()  # tira o item do fim inteiro em vez de cortar no meio ("1…")
        d.text((x0 + 130, 68), cortar(d, " · ".join(det), fonte(18), W - M - x0 - 130), font=fonte(18), fill=0)
        horas = proximas_horas(c["horas"], agora)
        col = (W - M - x0) / max(len(horas), 1)
        for i, (hora, temp, prob) in enumerate(horas):
            x = x0 + col * i + col / 2
            d.text((x, 104), f"{hora:%H}h", font=fonte(18), fill=0, anchor="ma")
            d.text((x, 124), f"{round(temp)}°", font=fonte(26, True), fill=0, anchor="ma")
            d.text((x, 158), f"{prob}%", font=fonte(18), fill=0, anchor="ma")
    else:
        d.text((x0, 40), "Clima indisponível", font=fonte(28), fill=0)
    d.line((MEIO, 12, MEIO, 180), fill=0, width=2)
    y = 192
    d.line((M, y, W - M, y), fill=0, width=2)

    # --- música: faixa inteira, capa + título que se ajusta + artista/álbum
    if tem_musica:
        y += 12
        x = M
        if m.get("capa"):
            img.paste(m["capa"], (M, y))
            x = M + m["capa"].width + 20
        larg = W - M - x
        rotulo = "Tocando" if m["tocando"] else "Pausado"
        d.text((x, y), f"{rotulo} · {m['app']} · {m['ts']:%H:%M}", font=fonte(20), fill=0)
        f, linhas = caber(d, m["titulo"], larg, 2, (40, 36, 32, 28))
        ty = y + 28
        for ln in linhas:
            d.text((x, ty), ln, font=f, fill=0)
            ty += round(f.size * 1.15)
        sub = " — ".join(v for v in (m["artista"], m.get("album", "")) if v and v != m["titulo"])
        if sub:
            d.text((x, ty + 4), cortar(d, sub, fonte(26), larg), font=fonte(26), fill=0)
        y += ALTURA_MUSICA
        d.line((M, y, W - M, y), fill=0, width=2)

    # --- agenda, tarefas e notificações empilhadas, largura toda (ocupam o que sobrar)
    # sem notificações, a seção some e a agenda/tarefas ocupam a tela toda
    tem_notif = bool(estado["notificacoes"])
    tarefas = ler_tarefas()
    y += 8
    total_base = (H - 12 - y - 32 - (38 if tem_notif else 0)) // LH
    n_tar = 0
    if tarefas:
        disp_tar = (H - 12 - y - 32 - 38 - (38 if tem_notif else 0)) // LH
        min_ag_no = 1 + (1 if tem_notif else 0)
        max_tar = disp_tar - min_ag_no
        if max_tar >= 1:
            n_tar = min(len(tarefas), 3 if tem_notif else max(2, disp_tar // 2), max_tar)
            total_base = disp_tar - n_tar
    if not estado["agenda"]:
        n_ag = 0
        n_no = min(len(estado["notificacoes"]), max(0, total_base - 1))
    else:
        n_ag, n_no = dividir(total_base, len(estado["agenda"]), len(estado["notificacoes"]))

    # faixa invertida no lugar do título "Agenda": chamada ativa > site caído > alerta de agente IA > recado/pomodoro > compromisso próximo
    ch = estado.get("chamada") or {}
    caidos = (estado.get("sites") or {}).get("caidos") or []
    al_ag = agentes.alerta_prioritario(estado.get("alertas_agentes"), agora)
    rec = estado.get("recado")
    rec_ativo = rec if (rec and rec.get("ate") and rec["ate"] > agora) else None
    aviso = next((e for e in estado["agenda"] if not e[2]
                  and 0 <= (e[0] - agora).total_seconds() <= CFG["aviso_evento"]), None)
    if ch.get("ativo"):
        apps_ch = ", ".join((ch.get("mic", []) + [c for c in ch.get("cam", []) if c not in ch.get("mic", [])])[:2])
        txt_faixa = f"NO AR · {apps_ch}" if apps_ch else "NO AR · Microfone/Câmera ativos"
    elif caidos:
        nomes_c = ", ".join(c["nome"] for c in caidos[:2])
        txt_faixa = f"FORA DO AR · {nomes_c}" + (f" (+{len(caidos) - 2})" if len(caidos) > 2 else "")
    elif al_ag:
        lbl = "PERMISSÃO" if al_ag["estado"] == "permissao" else "AGUARDANDO"
        txt_faixa = f"{lbl} · {al_ag['nome']}" + (f" · {al_ag['projeto']}" if al_ag.get("projeto") else "") + (
            f" — {al_ag['mensagem']}" if al_ag.get("mensagem") else "")
    elif rec_ativo:
        falta_r = max(1, math.ceil((rec_ativo["ate"] - agora).total_seconds() / 60))
        prefix = "Foco" if rec_ativo.get("tipo") == "pomodoro" else "Recado"
        txt_faixa = f"{prefix} · {falta_r} min · {rec_ativo['texto']}"
    elif aviso:
        falta = int((aviso[0] - agora).total_seconds() // 60)
        txt_faixa = f"{'Agora' if falta == 0 else f'Em {falta} min'} · {aviso[0]:%H:%M} {aviso[1]}"
    else:
        txt_faixa = None

    if txt_faixa:
        d.rectangle((M - 8, y - 2, W - M + 8, y + 29), fill=0)
        d.text((M, y), cortar(d, txt_faixa, fonte(22, True), W - 2 * M), font=fonte(22, True), fill=255)
    else:
        d.text((M, y), "Agenda", font=fonte(22, True), fill=0)
    y += 32
    if not estado["agenda"]:
        d.text((M, y), f"Nada nos próximos {DIAS_AGENDA} dias", font=fonte(24), fill=0)
    for ini, titulo, dia_todo in estado["agenda"][:n_ag]:
        conf = (ini, titulo) in estado.get("agenda_conflitos", ())
        mista(M, W - M, y, quando(ini, dia_todo, agora), ("Conflito: " if conf else "") + titulo)
        y += LH
    if not estado["agenda"]:
        y += LH

    if n_tar > 0:
        d.line((M, y + 2, W - M, y + 2), fill=0, width=1)
        y += 6
        d.text((M, y), "Tarefas", font=fonte(22, True), fill=0)
        y += 32
        for t in tarefas[:n_tar]:
            mista(M, W - M, y, "□", t)
            y += LH

    if n_no > 0:
        d.line((M, y + 2, W - M, y + 2), fill=0, width=1)
        y += 6
        d.text((M, y), "Notificações", font=fonte(22, True), fill=0)
        y += 32
    for g in estado["notificacoes"][:n_no]:
        app = f"{g['app']} ({g['qtd']})" if g["qtd"] > 1 else g["app"]
        titulo = "" if g["titulo"] == g["app"] else g["titulo"]  # "Antigravity · Antigravity"
        resumo = ": ".join(x for x in (titulo, g["texto"]) if x)
        mista(M, W - M, y, app, resumo, g["ts"].strftime("%H:%M"))
        y += LH


def dividir(total, n_agenda, n_notif):
    """Reparte `total` linhas: cada lista leva o que precisa; se faltar espaço, metade para cada,
    e a sobra de uma vai para a outra."""
    ag = min(n_agenda, max(total // 2, total - n_notif))
    return ag, min(n_notif, total - ag)


def painel_sh_bytes():
    """Lê kindle/painel.sh normalizado em LF para OTA; retorna None se ausente."""
    cands = [AQUI / "kindle" / "painel.sh", AQUI.parent / "kindle" / "painel.sh"]
    if not getattr(sys, "frozen", False):
        cands.append(Path(__file__).resolve().parent.parent / "kindle" / "painel.sh")
    for cand in cands:
        if cand.is_file():
            return cand.read_bytes().replace(b"\r\n", b"\n")
    return None


def _foto_segura(nome):
    """Valida nome de foto contra path traversal, nomes reservados do Windows e extensão permitida."""
    base = str(nome or "").strip()
    if not base or any(s in base for s in ("/", "\\", "..", ":", "\x00")):
        return None
    p = (pasta_fotos() / base).resolve()
    if p.parent != pasta_fotos().resolve() or p.suffix.lower() not in FOTOS_EXT:
        return None
    if p.stem.lower() in web_status._NOMES_RESERVADOS_WIN:
        return None
    return p


def pacote(agora, segundos, legenda_noturno=None, pagina=None, carregando=True, limpar_pagina=False, estado_md5=""):
    """tar: uma imagem por minuto (nome HHMM em UTC) cobrindo até a próxima checagem + 2 min de
    folga (Wi-Fi lenta), e o arquivo "info" com o intervalo e a hora UTC para o Kindle.
    Rotativo rápido (< 60 s por página): uma imagem a cada "passo" segundos (nome HHMMSS).
    Modo noturno: só "noturno.png" (ou mini-tar `info`+`manter` se `estado_md5` coincidir)."""
    passo = 60 if legenda_noturno else passo_quadros(pagina, carregando)
    ts = int(agora.timestamp())
    inicio = datetime.fromtimestamp(ts - ts % passo, agora.tzinfo)
    n_quadros = (segundos + 120) // passo
    if passo > 60:  # o Kindle só confere o prazo ao trocar de quadro: até 1 passo de atraso + o arredondado do início
        n_quadros += 3
    n_quadros = min(n_quadros, 63)  # 63: limite de arquivos que o Kindle aguenta bem
    if not legenda_noturno:  # passo curto: os quadros acabam antes, então baixa antes
        segundos = min(segundos, n_quadros * passo - 120)
    utc = agora.astimezone(timezone.utc)
    sh = painel_sh_bytes() if CFG.get("ota", True) else None
    ota_hash = hashlib.md5(sh).hexdigest() if sh else ""
    est_hash = ""
    if legenda_noturno and CFG.get("noturno_estilo") != "relogio_escuro":
        bat_baixa = estado["bateria"] is not None and not estado["carregando"] and estado["bateria"] < CFG["alerta_bateria"]
        est_hash = hashlib.md5(
            f"noturno|{legenda_noturno}|{ota_hash}|{agora.date().isoformat()}|{bat_baixa}".encode()
        ).hexdigest()
        if estado_md5 and not limpar_pagina and hmac.compare_digest(estado_md5.strip(), est_hash):
            buf_m = io.BytesIO()
            with tarfile.open(fileobj=buf_m, mode="w") as tar:
                for nome, dados in (("info", f"{segundos} {utc:%m%d%H%M%Y.%S}\n".encode()), ("manter", b"1\n")):
                    ti = tarfile.TarInfo(nome)
                    ti.size = len(dados)
                    tar.addfile(ti, io.BytesIO(dados))
            return buf_m.getvalue()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        def add(nome, dados):
            ti = tarfile.TarInfo(nome)
            ti.size = len(dados)
            tar.addfile(ti, io.BytesIO(dados))
        add("info", f"{segundos} {utc:%m%d%H%M%Y.%S}\n".encode())
        add("offline.png", render(inicio, topo=("Sem conexão", f"com o PC desde {inicio:%H:%M}")))
        if passo != 60:  # sem o arquivo, o Kindle usa 60 (um quadro por minuto)
            add("passo", f"{passo}\n".encode())
        if limpar_pagina:
            add("limpar_pagina", b"1\n")
        if ota_hash:
            add("ota.md5", f"{ota_hash}\n".encode())
        if legenda_noturno:
            if est_hash:
                add("estado.md5", f"{est_hash}\n".encode())
            add("noturno.png", render(inicio, topo=("Modo noturno", legenda_noturno)))
        else:
            pag = pagina_auto(inicio, carregando) if pagina is None else pagina
            if not isinstance(pag, int) or pag not in PAGINAS:
                pag = 0
            add("pagina", f"{pag}\n".encode())
            # Pomodoro cobre até a página travada no Kindle; os botões ainda espiam as outras por 25 s
            quadro_em = lambda t: render(t, pagina=None if fase_foco(t) else pagina, carregando=carregando)
            foco = fase_foco(inicio)
            png0 = quadro_em(inicio) if foco else render(inicio, pagina=pag, carregando=carregando)
            if passo == 60 and segundos >= 300:
                est_hash = hashlib.md5(f"{pag}|{ota_hash}|{hashlib.md5(png0).hexdigest()}".encode()).hexdigest()
                add("estado.md5", f"{est_hash}\n".encode())
            for p in PAGINAS:
                add(f"p{p}.png", png0 if p == pag and not foco else render(inicio, pagina=p, carregando=carregando))
            # minuto anterior: se o Kindle mostra exatamente esse quadro (md5 igual), o 1º quadro
            # deste pacote também vai só como recorte (sem redesenhar a tela a cada download)
            ant = quadro_em(inicio - timedelta(seconds=passo))  # no rotativo: a página daquele instante
            add("ant.md5", f"{hashlib.md5(ant).hexdigest()}\n".encode())
        antes = None if legenda_noturno else Image.open(io.BytesIO(ant))
        for k in range(0 if legenda_noturno else n_quadros):
            t = inicio + timedelta(seconds=k * passo)
            nome = f"{t.astimezone(timezone.utc):%H%M}" + ("" if passo == 60 else f"{t.astimezone(timezone.utc):%S}")
            png = png0 if k == 0 else quadro_em(t)
            add(f"{nome}.png", png)
            quadro = Image.open(io.BytesIO(png))
            if antes is not None:
                r = recorte(antes, quadro)
                if r:
                    add(f"{nome}.reg", r[0])
                    add(f"{nome}.raw.gz", r[1])
            antes = quadro
    return buf.getvalue()


def recorte(antes, depois):
    """O que mudou entre dois quadros (600x800 nativos), para o Kindle redesenhar só aquilo:
    ("topo esquerda largura altura", faixa de linhas inteiras em bytes do framebuffer, gzip).
    Framebuffer do K4: 8 bpp, 600 por linha, 0 = branco (invertido), 16 tons."""
    caixa = ImageChops.difference(antes, depois).getbbox()
    if not caixa:
        return None
    x0, y0, x1, y1 = caixa
    faixa = depois.crop((0, y0, depois.width, y1)).point(lambda v: 255 - round(v / 17) * 17)
    return (f"{y0} {x0} {x1 - x0} {y1 - y0}\n".encode(),
            gzip.compress(faixa.tobytes(), compresslevel=6, mtime=0))


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    def log_request(self, code="-", size="-"):  # log sem query string (não grava o token)
        self.log_message('"%s %s" %s', self.command, urlparse(self.path).path, code)

    def _token_ok(self, recebido):
        return bool(CFG["token"]) and hmac.compare_digest(recebido.encode(), CFG["token"].encode())

    def _pag(self, q):
        raw = q.get("pagina", "")
        return int(raw) if raw.isdigit() and int(raw) in PAGINAS else None

    def _resp(self, codigo, corpo, tipo="application/json"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        if tipo.startswith("text/html"):  # página web de status: sem cache, senão a tela antiga fica após atualizar
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        url = urlparse(self.path)
        if url.path == "/favicon.ico":
            ico = AQUI / "icone.ico"
            if ico.is_file():
                return self._resp(200, ico.read_bytes(), "image/x-icon")
            return self._resp(204, b"", "image/x-icon")
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        tok = q.get("t", "") or self.headers.get("X-Token", "")
        if not self._token_ok(tok):
            return self._resp(403, b'{"erro":"token"}')
        if url.path == "/status":
            return self._resp(200, web_status.render_status_html(CFG["token"]), "text/html; charset=utf-8")
        if url.path == "/painel.sh":
            sh = painel_sh_bytes()
            if sh is None:
                return self._resp(404, b'{"erro":"painel.sh ausente"}')
            return self._resp(200, sh, "text/x-shellscript; charset=utf-8")
        agora = datetime.now(TZ)
        if url.path == "/api/status":
            with lock:
                bat_info = web_status.analisar_bateria(AQUI / "bateria.log", agora)
                dados = web_status.json_status(estado, CFG, agora, bat_info, ler_tarefas(), coletor_parado())
            corpo = json.dumps(dados, ensure_ascii=False).encode("utf-8")
            return self._resp(200, corpo)
        if url.path == "/api/fotos":
            fotos = [{"nome": p.name, "tamanho": p.stat().st_size} for p in listar_fotos()]
            return self._resp(200, json.dumps({"fotos": fotos}, ensure_ascii=False).encode("utf-8"))
        if url.path.startswith("/fotos/"):
            arq_f = _foto_segura(unquote(url.path[len("/fotos/"):]))
            if not arq_f or not arq_f.is_file():
                return self._resp(404, b'{"erro":"foto"}')
            mime = {".png": "image/png", ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}.get(
                arq_f.suffix.lower(), "image/jpeg")
            return self._resp(200, arq_f.read_bytes(), mime)
        if url.path in ("/painel.png", "/pacote.tar"):
            atualizar_clima(agora)
            atualizar_agenda(agora)
            if url.path == "/painel.png":
                with lock:
                    corpo = render(agora, q.get("preview") == "1", pagina=self._pag(q))
                return self._resp(200, corpo, "image/png")
            car = q.get("carregando") == "1"
            ocioso = 0 if car else ocioso_seg()
            pag_req = self._pag(q)
            ip_cli = _validar_ip_lan(self.client_address[0]) if self.client_address else None
            ip_lan = ip_cli if (ip_cli and not ipaddress.ip_address(ip_cli).is_loopback) else None
            with lock:
                limpar_pag = bool(estado.get("limpar_pagina"))
                pag_efetiva = None if limpar_pag else pag_req
                estado["limpar_pagina"] = False
                al_ag = agentes.alerta_prioritario(estado.get("alertas_agentes"), agora)
                # na tomada nunca entra no noturno (SSH acessível, energia sobrando)
                noite = None if car else noturno(
                    agora, ocioso, estado["musica"], estado["agenda"],
                    recado=estado["recado"], pausado=estado["noturno_pausado"],
                    chamada=estado["chamada"], alerta_agente=al_ag)
                seg = 60 if car else noite[0] if noite else proxima_em(
                    agora, estado["musica"], estado["notificacoes"], estado["agenda"],
                    recado=estado["recado"], chamada=estado["chamada"], alerta_agente=al_ag)
                prev_k = estado["kindle"] or {"alertou_bateria": False}
                estado["kindle"] = {**prev_k, "visto": agora,
                                    "esperado": agora + timedelta(seconds=seg), "alertou_contato": False,
                                    "pagina_manual": pag_efetiva, "ip": ip_lan or prev_k.get("ip")}
                if q.get("bateria", "").isdigit():
                    estado["bateria"] = int(q["bateria"])
                    estado["carregando"] = car
                    for m in vigiar(agora, estado["bateria"], car):
                        threading.Thread(target=avisar, args=(m,), daemon=True).start()
                    with open(AQUI / "bateria.log", "a", encoding="utf-8") as f:  # histórico para calibrar intervalos
                        f.write(f"{agora:%Y-%m-%d %H:%M} {estado['bateria']}"
                                f" {'carregando' if car else 'noturno' if noite else ''}"
                                f" proxima_em={seg}s\n")
                if "log" in q:
                    gravar_log_kindle(agora, q["log"])
                corpo = pacote(agora, seg, noite and noite[1], pagina=pag_efetiva, carregando=car,
                               limpar_pagina=limpar_pag, estado_md5=q.get("estado_md5", ""))
            return self._resp(200, corpo, "application/x-tar")
        self._resp(404, b'{"erro":"rota"}')

    def do_POST(self):
        url = urlparse(self.path)
        push_chave = url.path[len("/api/push/"):].strip("/") if url.path.startswith("/api/push/") else ""
        rotas_post = ("/event", "/api/config", "/api/noturno", "/api/tarefas", "/api/acordar",
                      "/api/fotos", "/api/fotos/apagar", "/api/fotos/mostrar",
                      "/api/kindle/diag", "/api/kindle/acao")
        if url.path not in rotas_post and not push_chave:
            return self._resp(404, b'{"erro":"rota"}')
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        tok = self.headers.get("X-Token", "") or q.get("t", "")
        if not self._token_ok(tok):
            return self._resp(403, b'{"erro":"token"}')
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._resp(400, b'{"erro":"Content-Length"}')
        limite_body = 9_000_000 if url.path == "/api/fotos" else 16384
        if n < 0 or n > limite_body:
            return self._resp(413, b'{"erro":"grande"}')
        try:
            ev = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(ev, dict):
                raise ValueError("json deve ser objeto")
            if url.path in ("/api/kindle/diag", "/api/kindle/acao"):
                ip_alvo = _ip_kindle()
                if not ip_alvo:
                    return self._resp(503, json.dumps({"ok": False, "erro": "IP do Kindle desconhecido."}).encode("utf-8"))
                chave = Path(CFG["kindle_ssh_chave"]) if CFG.get("kindle_ssh_chave") else (Path.home() / ".ssh" / "kindle")
                known = AQUI / "known_hosts"
                if url.path == "/api/kindle/diag":
                    sh_b = painel_sh_bytes()
                    md5_loc = hashlib.md5(sh_b).hexdigest() if sh_b else ""
                    res_d = kindle_ssh.diagnostico_kindle(ip_alvo, chave, known, local_md5=md5_loc)
                    return self._resp(200 if res_d.get("ok") else 503, json.dumps(res_d, ensure_ascii=False).encode("utf-8"))
                ok_a, msg_a = kindle_ssh.acao_kindle(ip_alvo, chave, known, str(ev.get("acao") or ""))
                return self._resp(200 if ok_a else 400 if "inválida" in msg_a else 503,
                                  json.dumps({"ok": ok_a, "msg": msg_a}, ensure_ascii=False).encode("utf-8"))
            if url.path == "/api/fotos":
                nome_f = Path(str(ev.get("nome") or "")).name
                arq_f = _foto_segura(nome_f)
                if not arq_f:
                    raise ValueError("nome de foto inválido")
                raw = base64.b64decode(str(ev.get("dados_b64") or ""), validate=True)
                if not raw or len(raw) > 6 * 1024 * 1024:
                    raise ValueError("imagem vazia ou maior que 6 MB")
                try:
                    with Image.open(io.BytesIO(raw)) as test_im:
                        test_im.verify()
                except (OSError, ValueError) as exc:
                    raise ValueError("imagem inválida") from exc
                pasta_fotos().mkdir(exist_ok=True)
                tmp_f = arq_f.with_suffix(arq_f.suffix + ".tmp")
                tmp_f.write_bytes(raw)
                tmp_f.replace(arq_f)
                with lock:
                    _fotos_cache.clear()
                return self._resp(200, json.dumps({"ok": True, "nome": arq_f.name}, ensure_ascii=False).encode("utf-8"))
            if url.path == "/api/fotos/apagar":
                arq_f = _foto_segura(ev.get("nome"))
                if not arq_f or not arq_f.is_file():
                    return self._resp(404, b'{"erro":"foto"}')
                arq_f.unlink()
                with lock:
                    _fotos_cache.clear()
                    if isinstance(estado.get("foto_fixa"), dict) and estado["foto_fixa"].get("nome") == arq_f.name:
                        estado["foto_fixa"] = None
                return self._resp(200, b'{"ok":true}')
            if url.path == "/api/fotos/mostrar":
                arq_f = _foto_segura(ev.get("nome"))
                if not arq_f or not arq_f.is_file():
                    return self._resp(404, b'{"erro":"foto"}')
                with lock:
                    estado["foto_fixa"] = {"nome": arq_f.name, "ate": datetime.now(TZ) + timedelta(minutes=30)}
                    car_agora = bool(estado.get("carregando"))
                    k_ip = (estado.get("kindle") or {}).get("ip")
                cand_ip = (_validar_ip_lan(k_ip) or _validar_ip_lan(CFG.get("kindle_ip"))) if car_agora else None
                if cand_ip and not ipaddress.ip_address(cand_ip).is_loopback:
                    threading.Thread(target=acordar_kindle, args=(cand_ip, False), daemon=True).start()
                return self._resp(200, json.dumps({"ok": True, "nome": arq_f.name}, ensure_ascii=False).encode("utf-8"))
            if url.path == "/api/acordar":
                limpar_pag = False
                if "limpar_pagina" in ev:
                    if not isinstance(ev["limpar_pagina"], bool):
                        raise ValueError("limpar_pagina deve ser booleano")
                    limpar_pag = ev["limpar_pagina"]
                with lock:
                    if limpar_pag:
                        estado["limpar_pagina"] = True
                    k_ip = (estado.get("kindle") or {}).get("ip")
                ip_alvo = _validar_ip_lan(k_ip) or _validar_ip_lan(CFG.get("kindle_ip"))
                ok, msg = acordar_kindle(ip_alvo, limpar_pagina=limpar_pag)
                if ok:
                    if limpar_pag:
                        with lock:
                            if isinstance(estado.get("kindle"), dict):
                                estado["kindle"]["pagina_manual"] = None
                    corpo = json.dumps({
                        "ok": True,
                        "acordou": True,
                        "limpar_pagina": limpar_pag,
                        "msg": "Kindle voltou ao automático e está atualizando." if limpar_pag else msg,
                    }, ensure_ascii=False).encode("utf-8")
                    return self._resp(200, corpo)
                if limpar_pag:
                    corpo = json.dumps({
                        "ok": True,
                        "acordou": False,
                        "limpar_pagina": True,
                        "msg": "Volta ao automático agendada para o próximo contato (Kindle em suspensão ou SSH indisponível).",
                    }, ensure_ascii=False).encode("utf-8")
                    return self._resp(200, corpo)
                return self._resp(503, json.dumps({"ok": False, "acordou": False, "erro": msg}, ensure_ascii=False).encode("utf-8"))
            wake_ip = None
            wake_limpar = False
            with lock:
                if push_chave:
                    ev_push = {"tipo": "valor", "chave": push_chave,
                               "texto": ev.get("texto") if "texto" in ev else ev.get("valor", ""),
                               "ttl": ev.get("ttl")}
                    aplicar_evento(ev_push, datetime.now(TZ))
                    corpo = b'{"ok":true}'
                elif url.path == "/event":
                    aplicar_evento(ev, datetime.now(TZ))
                    if ev.get("tipo") in ("pomodoro", "recado") or (
                            ev.get("tipo") == "agente" and str(ev.get("estado") or "").lower() in ("esperando", "permissao")):
                        if estado.get("carregando"):
                            k_ip = (estado.get("kindle") or {}).get("ip")
                            cand_ip = _validar_ip_lan(k_ip) or _validar_ip_lan(CFG.get("kindle_ip"))
                            if cand_ip and not ipaddress.ip_address(cand_ip).is_loopback:
                                wake_ip = cand_ip
                    corpo = b'{"ok":true}'
                elif url.path == "/api/noturno":
                    if "pausado" in ev:
                        if not isinstance(ev["pausado"], bool):
                            raise ValueError("pausado deve ser booleano")
                        estado["noturno_pausado"] = ev["pausado"]
                    else:
                        estado["noturno_pausado"] = not estado["noturno_pausado"]
                    corpo = json.dumps({"ok": True, "noturno_pausado": estado["noturno_pausado"]}).encode()
                elif url.path == "/api/config":
                    mudou = web_status.aplicar_config_parcial(ev, CFG, AQUI / "config.local.json")
                    if "tz" in mudou or "tz_offset" in mudou:
                        atualizar_tz()
                        estado["clima_ts"] = None
                    if "pagina" in mudou or "rotativo" in mudou:
                        estado["limpar_pagina"] = True
                        wake_limpar = True
                    if estado.get("carregando"):
                        k_ip = (estado.get("kindle") or {}).get("ip")
                        cand_ip = _validar_ip_lan(k_ip) or _validar_ip_lan(CFG.get("kindle_ip"))
                        if cand_ip and not ipaddress.ip_address(cand_ip).is_loopback:
                            wake_ip = cand_ip
                    corpo = json.dumps({"ok": True, "atualizado": mudou}).encode("utf-8")
                elif url.path == "/api/tarefas":
                    bruto = ev.get("tarefas") if "tarefas" in ev else ev.get("linhas")
                    if not isinstance(bruto, list):
                        raise ValueError("tarefas deve ser uma lista")
                    limpas = salvar_tarefas(bruto)
                    corpo = json.dumps({"ok": True, "qtd": len(limpas)}).encode("utf-8")
            if wake_ip:
                threading.Thread(target=acordar_kindle, args=(wake_ip, wake_limpar), daemon=True).start()
            return self._resp(200, corpo)
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return self._resp(400, json.dumps({"erro": str(e)}, ensure_ascii=False).encode("utf-8"))


def carregar_config():
    arq = AQUI / "config.local.json"
    local = json.loads(arq.read_text(encoding="utf-8-sig")) if arq.exists() else {}  # Inno grava com BOM
    if not local.get("token"):  # primeira execução (instalador): gera o segredo que o Kindle vai usar
        import secrets
        local["token"] = secrets.token_urlsafe(24)
        arq.write_text(json.dumps(local, ensure_ascii=False, indent=2), encoding="utf-8")
    CFG.update(local)
    if "relogio_modo" not in local:
        CFG["relogio_modo"] = modo_relogio_antigo(local)
    atualizar_tz()
    if local.get("cidade") and "lat" not in local:  # instalador grava só o nome da cidade
        try:
            r = json.loads(baixar("https://geocoding-api.open-meteo.com/v1/search?count=1&language=pt"
                                  f"&name={quote(local['cidade'])}"))["results"][0]
            local.update(lat=r["latitude"], lon=r["longitude"])
            CFG.update(local)
            arq.write_text(json.dumps(local, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"cidade {local['cidade']}: {r['name']}, {r.get('admin1', '')} ({r['latitude']}, {r['longitude']})")
        except Exception as e:  # sem rede no logon: tenta de novo no próximo início
            print("cidade não encontrada, usando lat/lon padrão:", e)
    if len(CFG["token"]) < 16:
        raise SystemExit("Defina 'token' (16+ caracteres) em config.local.json — ver config.example.json")


def _iniciar_bandeja(srv):
    import webbrowser
    url_status = f"http://127.0.0.1:{CFG['porta']}/status?t={quote(CFG['token'])}"

    def resumo():
        with lock:
            k = estado["kindle"]
            bat = estado["bateria"]
            pausado = estado["noturno_pausado"]
            rec = estado["recado"]
            rec_on = bool(rec and rec.get("ate") and rec["ate"] > datetime.now(TZ))
            st = "Aguardando" if not k else ("Atrasado" if datetime.now(TZ) > k["esperado"] + timedelta(seconds=CFG["alerta_atraso"]) else "Online")
        bat_s = f"{bat}%" if bat is not None else "--%"
        return {"tooltip": f"Kindle Painel · {st} · {bat_s}", "noturno_pausado": pausado, "recado_ativo": rec_on}

    def alternar_noturno():
        with lock:
            estado["noturno_pausado"] = not estado["noturno_pausado"]

    def pomodoro_25():
        with lock:
            aplicar_evento({"tipo": "pomodoro", "minutos": 25, "texto": "Foco"}, datetime.now(TZ))
            na_tomada = estado["carregando"]
        if na_tomada:
            threading.Thread(target=acordar_kindle, daemon=True).start()

    def limpar_recado():
        with lock:
            aplicar_evento({"tipo": "recado", "duracao": 0}, datetime.now(TZ))
            na_tomada = estado["carregando"]
        if na_tomada:
            threading.Thread(target=acordar_kindle, daemon=True).start()

    def sair():
        threading.Thread(target=srv.shutdown, daemon=True).start()

    try:
        ico = windows_extra.criar_icone_ico(AQUI / "icone.ico")
        windows_extra.iniciar_bandeja(
            resumo,
            {
                "abrir_status": lambda: webbrowser.open(url_status),
                "alternar_noturno": alternar_noturno,
                "pomodoro_25": pomodoro_25,
                "limpar_recado": limpar_recado,
                "abrir_pasta": lambda: os.startfile(str(AQUI)) if hasattr(os, "startfile") else None,
                "sair": sair,
            },
            ico,
        )
    except Exception as e:
        print("bandeja falhou:", e)


if __name__ == "__main__":
    if sys.stdout is None:  # pythonw (Agendador de Tarefas): sem console, loga em arquivo
        sys.stdout = sys.stderr = open(AQUI / "servidor.log", "a", buffering=1, encoding="utf-8")
    carregar_config()
    threading.Thread(target=coletor, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", CFG["porta"]), Handler)
    if CFG.get("bandeja", True):
        _iniciar_bandeja(srv)
    print(f"Painel em http://localhost:{CFG['porta']}/status?t=...")
    srv.serve_forever()
