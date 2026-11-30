"""Servidor do painel Kindle 4: gera PNG 600x800 e diz ao Kindle quando checar de novo.

GET  /painel.png?t=TOKEN[&preview=1]   imagem 600x800 girada; preview=1: paisagem com relógio
GET  /hash?t=TOKEN[&bateria=87]        {"hash": "...", "proxima_em": segundos}
POST /event  (header X-Token)          JSON: sensor

Notificações e música vêm do próprio Windows (central de notificações + controles de mídia),
lidas a cada 10 s pelo coletor. Abrange Spotify, players e abas do navegador (YouTube etc.).
"""
import asyncio
import hashlib
import hmac
import io
import json
import threading
import time as relogio_sys
import urllib.request
from datetime import datetime, time, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image, ImageDraw, ImageFont, ImageOps

# ponytail: Fortaleza é UTC-3 fixo (sem horário de verão); zoneinfo no Windows exigiria pacote tzdata.
TZ = timezone(timedelta(hours=-3))
W, H = 800, 600       # layout em paisagem; girado para 600x800 na entrega
RELOGIO = (24, 8, 376, 118)  # área (x0, y0, x1, y1) em paisagem onde o Kindle desenha a hora
ALTURA_MUSICA = 212   # bloco com capa 176x176 + respiros

AQUI = Path(__file__).parent
CFG = {
    "porta": 8080,
    "lat": -3.7319,
    "lon": -38.5267,
    "ical_url": "",
    "token": "",
    # intervalos (segundos) — calibrar com o histórico de bateria
    "intervalo_parado": 30 * 60,
    "intervalo_ativo": 5 * 60,
    "intervalo_madrugada": 60 * 60,
    "janela_notificacao": 30 * 60,
    "clima_cache": 30 * 60,
    "agenda_cache": 15 * 60,
    "coletor_intervalo": 10,
    "rotacao": 90,  # 90 ou 270: lado em que ficam os botões do Kindle
    "apps_ignorados": [],  # nomes como aparecem no Windows, ex.: ["UniGetUI"]
}

DIAS = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]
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
            candidatos.append((inicio - agora).total_seconds())  # acorda na hora do evento
            break  # eventos ordenados: só o próximo importa
    return max(60, int(min(candidatos)))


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
    """[(inicio datetime, titulo, dia_todo)] dos próximos 7 dias, ainda não terminados, ordenados."""
    import icalendar
    import recurring_ical_events
    cal = icalendar.Calendar.from_ical(dados)
    hoje = datetime.combine(agora.date(), time(), TZ)
    saida = []
    for ev in recurring_ical_events.of(cal).between(hoje, hoje + timedelta(days=7)):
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
    if not CFG["ical_url"]:
        return
    if estado["agenda_ts"] and agora - estado["agenda_ts"] < timedelta(seconds=CFG["agenda_cache"]):
        return
    try:
        estado["agenda"] = eventos_do_ical(baixar(CFG["ical_url"]), agora)
    except Exception as e:
        print("agenda falhou:", e)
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


def preparar_capa(dados, lado=176):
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
    status = asyncio.run(UserNotificationListener.current.request_access_async())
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
        except Exception as e:
            print("coletor falhou:", e)
        relogio_sys.sleep(CFG["coletor_intervalo"])


# ---------- render ----------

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


def render(agora, preview=False):
    """Paisagem 800x600. Sem preview: girada para os 600x800 nativos do Kindle e sem relógio
    (o Kindle desenha a hora na área RELOGIO)."""
    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    M, MEIO = 24, W // 2
    LH = 38  # altura de linha das listas
    m = estado["musica"]
    tem_musica = bool(m and m["titulo"])

    def mista(x0, x1, y, negrito, normal, direita=""):
        """Uma linha entre x0 e x1: negrito + normal (cortado) + texto pequeno à direita."""
        fn, fr, fp = fonte(26, True), fonte(26), fonte(20)
        fim = x1 - (d.textlength(direita, font=fp) + 10 if direita else 0)
        negrito = cortar(d, negrito, fn, fim - x0)
        d.text((x0, y), negrito, font=fn, fill=0)
        x = x0 + d.textlength(negrito + "  ", font=fn)
        if normal and x < fim:
            d.text((x, y), cortar(d, normal, fr, fim - x), font=fr, fill=0)
        if direita:
            d.text((x1, y + 4), direita, font=fp, fill=0, anchor="ra")

    # --- faixa de cima, esquerda: relógio (Kindle) + data + sensores/bateria
    if preview:
        d.text((M, RELOGIO[1] - 6), agora.strftime("%H:%M"), font=fonte(104, True), fill=0)
    d.text((M, 124), f"{DIAS[agora.weekday()]}, {agora.day} de {MESES[agora.month - 1]}",
           font=fonte(26, True), fill=0)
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

    # --- música: faixa inteira, capa grande + título que se ajusta
    if tem_musica:
        y += 12
        x = M
        if m.get("capa"):
            img.paste(m["capa"], (M, y))
            x = M + m["capa"].width + 20
        larg = W - M - x
        rotulo = "Tocando" if m["tocando"] else "Pausado"
        d.text((x, y), f"{rotulo} · {m['app']} · {m['ts']:%H:%M}", font=fonte(20), fill=0)
        f, linhas = caber(d, m["titulo"], larg, 2, (44, 40, 36, 32, 28))
        ty = y + 30
        for ln in linhas:
            d.text((x, ty), ln, font=f, fill=0)
            ty += round(f.size * 1.2)
        if m["artista"]:
            d.text((x, ty + 6), cortar(d, m["artista"], fonte(28), larg), font=fonte(28), fill=0)
            ty += 44
        if m.get("album") and m["album"] != m["titulo"]:
            d.text((x, ty + 6), cortar(d, m["album"], fonte(22), larg), font=fonte(22), fill=0)
        y += ALTURA_MUSICA
        d.line((M, y, W - M, y), fill=0, width=2)

    # --- duas colunas: agenda | notificações (ocupam o que sobrar)
    topo = y + 10
    base = H - 8
    d.line((MEIO, topo, MEIO, base), fill=0, width=2)

    y = topo
    d.text((M, y), "Agenda", font=fonte(26, True), fill=0)
    y += 38
    if not estado["agenda"]:
        d.text((M, y), "Nada nos próximos 7 dias", font=fonte(26), fill=0)
    for ini, titulo, dia_todo in estado["agenda"][:8]:
        if y + LH > base:
            break
        dias = (ini.date() - agora.date()).days
        quando = ("Hoje" if dias <= 0 else "Amanhã" if dias == 1
                  else f"{DIAS_CURTO[ini.weekday()]} {ini:%d/%m}")
        mista(M, MEIO - M, y, quando + ("" if dia_todo else ini.strftime(" %H:%M")), titulo)
        y += LH

    y = topo
    d.text((MEIO + M, y), "Notificações", font=fonte(26, True), fill=0)
    y += 38
    if not estado["notificacoes"]:
        d.text((MEIO + M, y), "Nenhuma", font=fonte(26), fill=0)
    for g in estado["notificacoes"]:
        if y + LH > base:
            break
        app = f"{g['app']} ({g['qtd']})" if g["qtd"] > 1 else g["app"]
        titulo = "" if g["titulo"] == g["app"] else g["titulo"]  # "Antigravity · Antigravity"
        resumo = ": ".join(x for x in (titulo, g["texto"]) if x)
        mista(MEIO + M, W - M, y, app, resumo, g["ts"].strftime("%H:%M"))
        y += LH

    if not preview:
        img = img.rotate(CFG["rotacao"], expand=True)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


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
            if url.path == "/hash":
                if q.get("bateria", "").isdigit():
                    estado["bateria"] = int(q["bateria"])
                    with open(AQUI / "bateria.log", "a") as f:  # histórico para calibrar intervalos
                        f.write(f"{agora:%Y-%m-%d %H:%M} {estado['bateria']}\n")
                corpo = {"hash": hashlib.sha1(render(agora)).hexdigest()[:16],
                         "proxima_em": proxima_em(agora, estado["musica"], estado["notificacoes"],
                                                  estado["agenda"])}
                return self._resp(200, json.dumps(corpo).encode())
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
    if arq.exists():
        CFG.update(json.loads(arq.read_text(encoding="utf-8")))
    if len(CFG["token"]) < 16:
        raise SystemExit("Defina 'token' (16+ caracteres) em config.local.json — ver config.example.json")


if __name__ == "__main__":
    carregar_config()
    threading.Thread(target=coletor, daemon=True).start()
    print(f"Painel em http://0.0.0.0:{CFG['porta']}/painel.png?t=...&preview=1")
    ThreadingHTTPServer(("0.0.0.0", CFG["porta"]), Handler).serve_forever()
