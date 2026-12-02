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
import functools
import gzip
import hmac
import io
import tarfile
import json
import sys
import threading
import time as relogio_sys
import urllib.request
from datetime import datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

# ponytail: Fortaleza é UTC-3 fixo (sem horário de verão); zoneinfo no Windows exigiria pacote tzdata.
TZ = timezone(timedelta(hours=-3))
W, H = 800, 600       # layout em paisagem; girado para 600x800 na entrega
ALTURA_MUSICA = 164   # bloco com capa 140x140 + respiros

AQUI = Path(sys.executable if getattr(sys, "frozen", False) else __file__).parent  # .exe: pasta da instalação
CFG = {
    "porta": 8080,
    "lat": -3.7319,
    "lon": -38.5267,
    "ical_url": "",
    "ical_extras": [],  # mais agendas: URLs ou arquivos .ics na pasta do servidor
    "token": "",
    # intervalos (segundos) — calibrar com o histórico de bateria
    "intervalo_parado": 30 * 60,
    "intervalo_ativo": 5 * 60,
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
    "apps_ignorados": [],  # nomes como aparecem no Windows, ex.: ["UniGetUI"]
}

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
DIAS_AGENDA = 14  # janela da agenda; a tela mostra quantos couberem
DIAS_CURTO = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho",
         "agosto", "setembro", "outubro", "novembro", "dezembro"]

lock = threading.Lock()
estado = {
    "notificacoes": [],               # até 5, mais nova primeiro: {app, titulo, texto, ts}
    "musica": None,                   # {titulo, artista, app, tocando, ts}
    "sensores": {},                   # nome -> {temp, ts}
    "bateria": None,                  # % informado pelo Kindle
    "clima": None, "clima_ts": None,
    "agenda": [], "agenda_ts": None,
    "kindle": None,                   # {visto, esperado, alertou_contato, alertou_bateria}
}


# ---------- regras de intervalo ----------

def proxima_em(agora, musica, notificacoes, eventos, cfg=CFG):
    """Segundos até a próxima checagem do Kindle (ver PLANO.md §5.1)."""
    candidatos = []
    ativo = False
    if musica and musica["tocando"]:
        ativo = True
    if any(agora - n["ts"] < timedelta(seconds=cfg["janela_notificacao"]) for n in notificacoes):
        ativo = True
    if ativo:
        candidatos.append(cfg["intervalo_ativo"])
    elif agora.hour < 6:
        candidatos.append(cfg["intervalo_madrugada"])
    else:
        candidatos.append(cfg["intervalo_parado"])
    for inicio, _titulo, dia_todo in eventos:
        if not dia_todo and inicio > agora:
            falta = (inicio - agora).total_seconds()
            # acorda no início do aviso (pacote novo cobre a contagem) ou, já dentro dele, no evento
            candidatos.append(falta - cfg["aviso_evento"] if falta > cfg["aviso_evento"] else falta)
            break  # eventos ordenados: só o próximo importa
    return max(60, int(min(candidatos)))


def noturno(agora, ocioso, musica, eventos, cfg=CFG):
    """Modo noturno: PC sem teclado/mouse há `ocioso_min` e sem música tocando. Tela parada e
    Kindle dorme direto até a próxima checagem (intervalo_parado), quando vê se o PC voltou.
    None fora dele (ou perto de compromisso com hora); senão (segundos, legenda)."""
    if ocioso < cfg["ocioso_min"] * 60 or (musica and musica["tocando"]):
        return None
    seg = cfg["intervalo_parado"]
    for inicio, _titulo, dia_todo in eventos:
        if not dia_todo and inicio >= agora:
            falta = (inicio - agora).total_seconds()
            if falta <= cfg["aviso_evento"]:
                return None  # contagem "Em N min" precisa dos quadros por minuto
            seg = min(seg, falta - cfg["aviso_evento"])  # acorda a tempo do aviso
            break
    desde = agora - timedelta(seconds=ocioso)
    return max(60, int(seg)), f"PC ocioso desde {desde:%H:%M}"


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
    if estado["clima_ts"] and agora - estado["clima_ts"] < timedelta(seconds=CFG["clima_cache"]):
        return
    url = ("https://api.open-meteo.com/v1/forecast"
           f"?latitude={CFG['lat']}&longitude={CFG['lon']}"
           "&current=temperature_2m,weather_code"
           "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max"
           "&hourly=temperature_2m,precipitation_probability"
           "&timezone=America%2FFortaleza&forecast_days=2")
    try:
        estado["clima"] = clima_de_json(json.loads(baixar(url)))
    except Exception as e:  # sem rede: mantém último clima
        print("clima falhou:", e)
    estado["clima_ts"] = agora


def clima_de_json(d):
    h = d["hourly"]
    return {
        "temp": d["current"]["temperature_2m"],
        "desc": CLIMA_TXT.get(d["current"]["weather_code"], ""),
        "max": d["daily"]["temperature_2m_max"][0],
        "min": d["daily"]["temperature_2m_min"][0],
        "chuva": d["daily"]["precipitation_probability_max"][0],
        "horas": [(datetime.fromisoformat(t).replace(tzinfo=TZ), temp, prob)
                  for t, temp, prob in zip(h["time"], h["temperature_2m"], h["precipitation_probability"])],
    }


def proximas_horas(horas, agora, n=6):
    """n horas cheias a partir da próxima: [(datetime, temp, %chuva)]."""
    return [x for x in horas if x[0] > agora][:n]


def eventos_do_ical(dados, agora):
    """[(inicio datetime, titulo, dia_todo)] dos próximos DIAS_AGENDA dias, ainda não terminados, ordenados."""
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
    return sorted(saida)


def atualizar_agenda(agora):
    """Junta a agenda principal (ical_url) e as extras (ical_extras: URLs ou arquivos .ics locais,
    ex.: aniversários exportados do Google). Fonte que falhar é pulada."""
    fontes = [f for f in [CFG["ical_url"], *CFG["ical_extras"]] if f]
    if not fontes:
        return
    if estado["agenda_ts"] and agora - estado["agenda_ts"] < timedelta(seconds=CFG["agenda_cache"]):
        return
    eventos, ok = [], False
    for f in fontes:
        try:
            dados = baixar(f) if f.startswith("http") else (AQUI / f).read_bytes()
            eventos += eventos_do_ical(dados, agora)
            ok = True
        except Exception as e:
            print("agenda falhou:", f[:40], e)
    if ok:
        estado["agenda"] = sorted(eventos)
    estado["agenda_ts"] = agora


def aplicar_evento(ev, agora):
    """Valida e grava evento externo (sensor). Levanta ValueError se inválido."""
    if ev.get("tipo") != "sensor":
        raise ValueError("tipo desconhecido")
    nome = str(ev.get("nome", ""))[:20].strip() or "Sensor"
    estado["sensores"][nome] = {"temp": float(ev["temp"]), "ts": agora}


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
            "capa": anterior.get("capa") if mesma_faixa else None}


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
        sessoes.append({"titulo": (p.title or "")[:100], "artista": (p.artist or "")[:100],
                        "album": (p.album_title or "")[:100],
                        "app": nome_app_midia(s.source_app_user_model_id),
                        "tocando": s.get_playback_info().playback_status == Status.PLAYING,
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


def coletor():
    from winrt.windows.ui.notifications.management import UserNotificationListener
    async def pedir_acesso():  # asyncio.run do Python <= 3.14 só aceita corrotina, não IAsyncOperation
        return await UserNotificationListener.current.request_access_async()
    status = asyncio.run(pedir_acesso())
    if status != 1:  # 1 = Allowed
        print("Sem acesso às notificações: Configurações > Privacidade > Notificações > permitir apps")
    while True:
        try:
            sessoes, itens = asyncio.run(ler_windows())
            m = escolher_musica(sessoes, estado["musica"], datetime.now(TZ))
            if m and m["capa"] is None and m["thumb"]:  # faixa nova: busca a capa uma vez
                try:
                    m["capa"] = preparar_capa(asyncio.run(ler_bytes(m["thumb"])))
                except Exception as e:
                    print("capa falhou:", e)
            with lock:
                estado["notificacoes"] = escolher_notificacoes(itens, CFG["apps_ignorados"])
                estado["musica"] = m
                msgs = vigiar(datetime.now(TZ))
            for msg in msgs:
                avisar(msg)
        except Exception as e:
            print("coletor falhou:", e)
        relogio_sys.sleep(CFG["coletor_intervalo"])


# ---------- render ----------

@functools.lru_cache(maxsize=None)
def fonte(tamanho, negrito=False):
    nome = "segoeuib.ttf" if negrito else "segoeui.ttf"
    try:
        return ImageFont.truetype(f"C:/Windows/Fonts/{nome}", tamanho)
    except OSError:
        return ImageFont.load_default(tamanho)


def cortar(d, texto, f, largura):
    if d.textlength(texto, font=f) <= largura:
        return texto
    while texto and d.textlength(texto + "…", font=f) > largura:
        texto = texto[:-1]
    return texto + "…"


def quebrar(d, texto, f, largura):
    """Quebra por palavras em linhas que cabem na largura."""
    linhas, atual = [], ""
    for p in texto.split():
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


def render(agora, preview=False, topo=None):
    """Paisagem 800x600 com a hora de `agora`. Sem preview: girada para os 600x800 nativos do Kindle.
    topo: (título, legenda) no lugar do relógio, para telas paradas ("Sem conexão", "Em repouso")."""
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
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
    extras = [f"{n} {s['temp']:.1f}°C" for n, s in estado["sensores"].items()]
    b = estado["bateria"]
    if b is not None and b < 20:  # só com bateria baixa (evita trocar imagem a cada 1%)
        extras.append(f"Kindle {b}%")
    if extras:
        d.text((M, 158), cortar(d, " · ".join(extras), fonte(22), MEIO - 2 * M), font=fonte(22), fill=0)

    # --- faixa de cima, direita: clima + próximas horas
    c = estado["clima"]
    x0 = MEIO + M
    if c:
        d.text((x0, 2), f"{round(c['temp'])}°", font=fonte(76, True), fill=0)
        d.text((x0 + 130, 12), cortar(d, c["desc"], fonte(28), W - M - x0 - 130), font=fonte(28), fill=0)
        d.text((x0 + 130, 50), f"máx {round(c['max'])}°  mín {round(c['min'])}°", font=fonte(20), fill=0)
        d.text((x0 + 130, 74), f"chuva hoje {c['chuva']}%", font=fonte(20), fill=0)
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

    # --- agenda e notificações empilhadas, largura toda (ocupam o que sobrar)
    # sem notificações, a seção some e a agenda fica com a tela toda
    tem_notif = bool(estado["notificacoes"])
    y += 8
    total = (H - 12 - y - (2 if tem_notif else 1) * 32) // LH  # linhas que cabem (títulos + separador)
    n_ag, n_no = dividir(total, max(len(estado["agenda"]), 1), len(estado["notificacoes"]))

    # compromisso com hora nos próximos minutos: faixa invertida no lugar do título "Agenda"
    # (cada imagem do pacote é de um minuto, então a contagem anda sozinha)
    aviso = next((e for e in estado["agenda"] if not e[2]
                  and 0 <= (e[0] - agora).total_seconds() <= CFG["aviso_evento"]), None)
    if aviso:
        falta = int((aviso[0] - agora).total_seconds() // 60)
        d.rectangle((M - 8, y - 2, W - M + 8, y + 29), fill=0)
        txt = f"{'Agora' if falta == 0 else f'Em {falta} min'} · {aviso[0]:%H:%M} {aviso[1]}"
        d.text((M, y), cortar(d, txt, fonte(22, True), W - 2 * M), font=fonte(22, True), fill=255)
    else:
        d.text((M, y), "Agenda", font=fonte(22, True), fill=0)
    y += 32
    if not estado["agenda"]:
        d.text((M, y), f"Nada nos próximos {DIAS_AGENDA} dias", font=fonte(24), fill=0)
    for ini, titulo, dia_todo in estado["agenda"][:n_ag]:
        dias = (ini.date() - agora.date()).days
        quando = ("Hoje" if dias <= 0 else "Amanhã" if dias == 1
                  else f"{DIAS_CURTO[ini.weekday()]} {ini:%d/%m}")
        mista(M, W - M, y, quando + ("" if dia_todo else ini.strftime(" %H:%M")), titulo)
        y += LH
    if not estado["agenda"]:
        y += LH

    if tem_notif:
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

    if not preview:
        img = img.rotate(CFG["rotacao"], expand=True)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def dividir(total, n_agenda, n_notif):
    """Reparte `total` linhas: cada lista leva o que precisa; se faltar espaço, metade para cada,
    e a sobra de uma vai para a outra."""
    ag = min(n_agenda, max(total // 2, total - n_notif))
    return ag, min(n_notif, total - ag)


def pacote(agora, segundos, legenda_noturno=None):
    """tar: uma imagem por minuto (nome HHMM em UTC) cobrindo até a próxima checagem + 2 min de
    folga (Wi-Fi lenta), e o arquivo "info" com o intervalo e a hora UTC para o Kindle.
    Modo noturno: só "noturno.png" (Kindle mostra e dorme direto até a próxima checagem)."""
    inicio = agora.replace(second=0, microsecond=0)
    utc = agora.astimezone(timezone.utc)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        def add(nome, dados):
            ti = tarfile.TarInfo(nome)
            ti.size = len(dados)
            tar.addfile(ti, io.BytesIO(dados))
        add("info", f"{segundos} {utc:%m%d%H%M%Y.%S}\n".encode())
        add("offline.png", render(inicio, topo=("Sem conexão", f"com o PC desde {inicio:%H:%M}")))
        if legenda_noturno:
            add("noturno.png", render(inicio, topo=("Modo noturno", legenda_noturno)))
        antes = None
        for k in range(0 if legenda_noturno else min(segundos // 60 + 2, 63)):
            t = inicio + timedelta(minutes=k)
            nome = f"{t.astimezone(timezone.utc):%H%M}"
            png = render(t)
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
        return hmac.compare_digest(recebido.encode(), CFG["token"].encode())

    def _resp(self, codigo, corpo, tipo="application/json"):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.end_headers()
        self.wfile.write(corpo)

    def do_GET(self):
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self._token_ok(q.get("t", "")):
            return self._resp(403, b'{"erro":"token"}')
        agora = datetime.now(TZ)
        with lock:
            atualizar_clima(agora)
            atualizar_agenda(agora)
            if url.path == "/painel.png":
                return self._resp(200, render(agora, q.get("preview") == "1"), "image/png")
            if url.path == "/pacote.tar":
                car = q.get("carregando") == "1"
                # na tomada nunca entra no noturno (SSH acessível, energia sobrando)
                noite = None if car else noturno(agora, ocioso_seg(), estado["musica"], estado["agenda"])
                seg = 60 if car else noite[0] if noite else proxima_em(
                    agora, estado["musica"], estado["notificacoes"], estado["agenda"])
                estado["kindle"] = {**(estado["kindle"] or {"alertou_bateria": False}), "visto": agora,
                                    "esperado": agora + timedelta(seconds=seg), "alertou_contato": False}
                if q.get("bateria", "").isdigit():
                    estado["bateria"] = int(q["bateria"])
                    for m in vigiar(agora, estado["bateria"], car):
                        threading.Thread(target=avisar, args=(m,), daemon=True).start()
                    with open(AQUI / "bateria.log", "a") as f:  # histórico para calibrar intervalos
                        f.write(f"{agora:%Y-%m-%d %H:%M} {estado['bateria']}"
                                f" {'carregando' if car else 'noturno' if noite else ''}"
                                f" proxima_em={seg}s\n")
                return self._resp(200, pacote(agora, seg, noite and noite[1]), "application/x-tar")
        self._resp(404, b'{"erro":"rota"}')

    def do_POST(self):
        if urlparse(self.path).path != "/event":
            return self._resp(404, b'{"erro":"rota"}')
        if not self._token_ok(self.headers.get("X-Token", "")):
            return self._resp(403, b'{"erro":"token"}')
        n = int(self.headers.get("Content-Length") or 0)
        if n > 8192:
            return self._resp(413, b'{"erro":"grande"}')
        try:
            ev = json.loads(self.rfile.read(n))
            with lock:
                aplicar_evento(ev, datetime.now(TZ))
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return self._resp(400, json.dumps({"erro": str(e)}).encode())
        self._resp(200, b'{"ok":true}')


def carregar_config():
    arq = AQUI / "config.local.json"
    local = json.loads(arq.read_text(encoding="utf-8-sig")) if arq.exists() else {}  # Inno grava com BOM
    if not local.get("token"):  # primeira execução (instalador): gera o segredo que o Kindle vai usar
        import secrets
        local["token"] = secrets.token_urlsafe(24)
        arq.write_text(json.dumps(local, ensure_ascii=False, indent=2), encoding="utf-8")
    CFG.update(local)
    if local.get("cidade") and "lat" not in local:  # instalador grava só o nome da cidade
        try:
            from urllib.parse import quote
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


if __name__ == "__main__":
    if sys.stdout is None:  # pythonw (Agendador de Tarefas): sem console, loga em arquivo
        sys.stdout = sys.stderr = open(AQUI / "servidor.log", "a", buffering=1, encoding="utf-8")
    carregar_config()
    threading.Thread(target=coletor, daemon=True).start()
    print(f"Painel em http://0.0.0.0:{CFG['porta']}/painel.png?t=...&preview=1")
    ThreadingHTTPServer(("0.0.0.0", CFG["porta"]), Handler).serve_forever()
