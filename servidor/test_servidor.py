"""Self-check: python test_servidor.py  (sem rede; gera preview.png)"""
from datetime import datetime, timedelta

import agentes
import base64
import extras_feed
import hook_bridge
import instalar_hooks
import kindle_ssh
import monitores
import servidor as s

T = s.TZ
agora = datetime(2026, 11, 29, 14, 0, tzinfo=T)
m = 60

# intervalo
assert s.proxima_em(agora, None, [], []) == 5 * m
assert s.proxima_em(agora.replace(hour=3), None, [], []) == 60 * m
assert s.proxima_em(agora, {"tocando": True, "ts": agora}, [], []) == 5 * m
assert s.proxima_em(agora, {"tocando": False, "ts": agora}, [], []) == 5 * m
assert s.proxima_em(agora, None, [{"ts": agora - timedelta(minutes=10)}], []) == 5 * m
assert s.proxima_em(agora, None, [{"ts": agora - timedelta(minutes=40)}], []) == 5 * m
ev = [(agora + timedelta(minutes=12), "Reunião", False)]
assert s.proxima_em(agora, None, [], ev) == 2 * m  # acorda 10 min antes (aviso)
assert s.proxima_em(agora, None, [], [(agora + timedelta(minutes=4), "x", False)]) == 4 * m  # já no aviso
assert s.proxima_em(agora, None, [], [(agora + timedelta(hours=2), "x", False)]) == 5 * m
assert s.proxima_em(agora, None, [], [(agora + timedelta(seconds=5), "x", False)]) == 60  # piso
assert s.proxima_em(agora, None, [], [(agora, "Feriado", True)]) == 5 * m  # dia todo não acorda

# modo noturno: PC ocioso (20 min) e sem música
assert s.noturno(agora, 5 * m, None, []) is None
assert s.noturno(agora, 25 * m, None, []) == (30 * m, "PC ocioso desde 13:35")
assert s.noturno(agora, 25 * m, {"tocando": True}, []) is None  # filme/música sem mexer no mouse
assert s.noturno(agora, 25 * m, None, [(agora + timedelta(minutes=8), "x", False)]) is None  # aviso
assert s.noturno(agora, 25 * m, None, [(agora + timedelta(minutes=25), "x", False)])[0] == 15 * m
assert s.noturno(agora, 25 * m, None, [(agora + timedelta(minutes=8), "Feriado", True)])[0] == 30 * m

# vigia: Kindle sumido avisa uma vez; bateria baixa avisa uma vez por descarga
s.estado["kindle"] = {"visto": agora, "esperado": agora + 30 * timedelta(minutes=1),
                      "alertou_contato": False, "alertou_bateria": False}
assert s.vigiar(agora + timedelta(minutes=40)) == []
assert "sem contato desde 14:00" in s.vigiar(agora + timedelta(minutes=46))[0]
assert s.vigiar(agora + timedelta(minutes=50)) == []
assert "19%" in s.vigiar(agora, 19)[0] and s.vigiar(agora, 18) == []
assert s.vigiar(agora, 18, carregando=True) == [] and s.vigiar(agora, 17) != []
s.estado["kindle"] = None

# notificações do Windows
def notif(app, titulo, minutos_atras, texto=""):
    return {"app": app, "titulo": titulo, "texto": texto, "ts": agora - timedelta(minutes=minutos_atras)}

itens = ([notif("UniGetUI", "Atualizações", 1)] + [notif("Edge", f"n{i}", i) for i in range(2, 9)]
         + [notif("Claude", "c", 5), notif("Claude", "c-velha", 50)])
esc = s.escolher_notificacoes(itens, ["UniGetUI"])
assert [(g["app"], g["titulo"], g["qtd"]) for g in esc] == [("Edge", "n2", 7), ("Claude", "c", 2)]
assert len(s.escolher_notificacoes([notif(f"a{i}", "", i) for i in range(20)], [])) == 10
s.estado["notificacoes"] = s.escolher_notificacoes([
    notif("Microsoft Edge", "YouTube", 3, "Novo vídeo do canal que você segue no YouTube agora"),
    notif("Antigravity", "Antigravity", 18, "Agent finished: Status Atual do Projeto"),
    notif("Antigravity", "Antigravity", 19, "Agent finished: outro"),
    notif("WhatsApp", "Ana", 10, "tudo bem?")], [])

# música: prefere a que toca; ts fica estável na mesma faixa
pausada = {"titulo": "Podcast", "artista": "X", "app": "Chrome", "tocando": False, "thumb": None}
tocando = {"titulo": "Asa Branca", "artista": "Luiz Gonzaga", "app": "Spotify", "tocando": True, "thumb": None}
mu = s.escolher_musica([pausada, tocando], None, agora)
assert mu["titulo"] == "Asa Branca" and mu["ts"] == agora and mu["capa"] is None
assert s.escolher_musica([pausada, tocando], mu, agora + timedelta(minutes=3))["ts"] == agora

# capa: jpg colorido -> 112x112 cinza; mantida na mesma faixa (mesmo pausando), descartada ao trocar
from PIL import Image, ImageChops, ImageDraw
import io
jpg = Image.new("RGB", (300, 200), (200, 120, 40))
ImageDraw.Draw(jpg).ellipse((90, 40, 210, 160), fill=(30, 30, 90))
b = io.BytesIO(); jpg.save(b, "JPEG")
mu["capa"] = s.preparar_capa(b.getvalue())
assert mu["capa"].size == (140, 140) and mu["capa"].mode == "L"
assert {v for _, v in mu["capa"].getcolors()} <= {i * 17 for i in range(16)}  # só os 16 cinzas do Kindle
assert mu["capa"].getextrema() == (0, 255)  # autocontraste
pausou = s.escolher_musica([{**tocando, "tocando": False}], mu, agora + timedelta(minutes=5))
assert pausou["capa"] is mu["capa"] and pausou["ts"] != mu["ts"]
assert s.escolher_musica([{**tocando, "titulo": "Outra"}], mu, agora)["capa"] is None
assert s.escolher_musica([], mu, agora) is None
assert s.escolher_musica([{**tocando, "titulo": ""}], None, agora) is None
assert s.nome_app_midia("Spotify.exe") == "Spotify"
assert s.nome_app_midia("MSEdge") == "Edge"
assert s.nome_app_midia("foobar2000.exe") == "foobar2000"
s.estado["musica"] = mu

s.aplicar_evento({"tipo": "sensor", "nome": "Sala", "temp": "24.5"}, agora)
for ruim in ({"tipo": "?"}, {"tipo": "notificacao"}, {"tipo": "sensor", "temp": "abc"}):
    try:
        s.aplicar_evento(ruim, agora)
        raise AssertionError(ruim)
    except ValueError:
        pass

# iCal: evento normal, recorrente semanal, dia todo, já terminado
ICS = b"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:1
DTSTART:20261129T180000Z
DTEND:20261129T190000Z
SUMMARY:Reuniao
END:VEVENT
BEGIN:VEVENT
UID:2
DTSTART:20261101T113000Z
DTEND:20261101T123000Z
RRULE:FREQ=WEEKLY
SUMMARY:Academia
END:VEVENT
BEGIN:VEVENT
UID:3
DTSTART;VALUE=DATE:20261130
DTEND;VALUE=DATE:20261201
SUMMARY:Aniversario
END:VEVENT
BEGIN:VEVENT
UID:5
DTSTART:20261202T130000Z
DTEND:20261202T140000Z
SUMMARY:Dentista
END:VEVENT
BEGIN:VEVENT
UID:4
DTSTART:20261129T120000Z
DTEND:20261129T130000Z
SUMMARY:Ja passou
END:VEVENT
END:VCALENDAR
"""
evs = s.eventos_do_ical(ICS, agora)
titulos = [t for _, t, _ in evs]
# Academia de hoje (8h30) já passou; a de 6/12 entra nos 14 dias, a de 13/12 não; "Ja passou" fora
assert titulos == ["Reuniao", "Aniversario", "Dentista", "Academia"], titulos
assert evs[0][0].hour == 15  # 18Z -> 15h Fortaleza
# conflitos: 9-10h x 9h30 (sobrepõem); 10h-11h encosta e não conta; dia todo não conta
h9 = agora.replace(hour=9, minute=0, second=0, microsecond=0) + timedelta(days=1)
ag_c = [(h9, "A", False), (h9 + timedelta(minutes=30), "B", False), (h9 + timedelta(hours=1), "C", False), (h9, "Feriado", True)]
fins_c = {(h9, "A"): h9 + timedelta(hours=1), (h9 + timedelta(minutes=30), "B"): h9 + timedelta(minutes=45),
          (h9 + timedelta(hours=1), "C"): h9 + timedelta(hours=2)}
assert s.conflitos(ag_c, fins_c) == {(h9, "A"), (h9 + timedelta(minutes=30), "B")}
fins_ics = {}
s.eventos_do_ical(ICS, agora, fins_ics)
assert fins_ics and all(f >= i for (i, _), f in fins_ics.items())
s.estado["agenda"] = evs + [(agora + timedelta(days=d, hours=1), f"Extra {d}", False) for d in (4, 5, 6)]

# clima: formato da resposta do Open-Meteo
OM = {"current": {"temperature_2m": 29.4, "weather_code": 1},
      "daily": {"temperature_2m_max": [31], "temperature_2m_min": [24], "precipitation_probability_max": [40]},
      "hourly": {"time": [f"2026-11-29T{h:02d}:00" for h in range(24)],
                 "temperature_2m": [24 + h / 4 for h in range(24)],
                 "precipitation_probability": [h * 2 for h in range(24)]}}
c = s.clima_de_json(OM)
assert c["desc"] == "Poucas nuvens" and c["chuva"] == 40
ph = s.proximas_horas(c["horas"], agora)
assert [x[0].hour for x in ph] == [15, 16, 17, 18, 19, 20], ph  # 14:00 exato não conta
assert len(s.proximas_horas(c["horas"], agora.replace(hour=21))) == 2  # fim da lista
s.estado["clima"] = c
s.estado["bateria"] = 15

# divisão de linhas agenda/notificações
assert s.dividir(5, 4, 4) == (2, 3)
assert s.dividir(9, 1, 10) == (1, 8)
assert s.dividir(9, 8, 1) == (8, 1)
assert s.dividir(9, 2, 2) == (2, 2)

# título que se ajusta: curto = fonte grande, longo = menor/quebrado, enorme = cortado em 2 linhas
d = ImageDraw.Draw(Image.new("L", (10, 10)))
f, ln = s.caber(d, "Gloria", 560, 2, (44, 36, 28))
assert f.size == 44 and ln == ["Gloria"]
f, ln = s.caber(d, "Gloria: In Excelsis Deo (Live at the Electric Ballroom)", 560, 2, (44, 36, 28))
assert len(ln) <= 2
f, ln = s.caber(d, " ".join(["palavra"] * 60), 560, 2, (44, 36, 28))
assert f.size == 28 and len(ln) == 2 and ln[-1].endswith("…")
assert s.quebrar(d, "", s.fonte(28), 100) == []

s.CFG["auto_musica"] = False  # testes legados da página 0/rotativo assumem foco fixo mesmo com música tocando
s.estado["musica"]["titulo"] = "Gloria: In Excelsis Deo / Version (Live at the Electric Ballroom)"
s.estado["musica"]["album"] = "Horses (Legacy Edition)"
png = s.render(agora, preview=True)
img = Image.open(io.BytesIO(png))
assert img.size == (800, 600) and img.mode == "L"
assert Image.open(io.BytesIO(s.render(agora))).size == (600, 800)  # entregue girada
assert s.render(agora) == s.render(agora)  # determinístico -> hash estável
open("preview.png", "wb").write(png)

# aviso: compromisso em 8 min vira faixa preta no lugar do título "Agenda"
ag = s.estado["agenda"]
s.estado["agenda"] = [(agora + timedelta(minutes=8), "Reunião de pauta", False)] + ag
com = Image.open(io.BytesIO(s.render(agora, preview=True)))
preto = lambda im: [y for y in range(190, 580) if im.getpixel((780, y)) == 0]  # fora das linhas (24..776) e do aviso de bateria
assert not preto(img) and len(preto(com)) == 32, preto(com)
com.save("preview_aviso.png")
s.estado["agenda"] = ag

# pacote: info + 1 imagem por minuto (UTC) até a próxima checagem + 2 de folga
import tarfile, time as _t
t0 = _t.perf_counter()
tar = tarfile.open(fileobj=io.BytesIO(s.pacote(agora.replace(second=40), 30 * 60)))
dt = _t.perf_counter() - t0
nomes = tar.getnames()
pngs = [n for n in nomes if n[0].isdigit() and n.endswith(".png")]
assert nomes[:2] == ["info", "offline.png"] and len(pngs) == 32, nomes[:5]
assert pngs[0] == "1700.png" and pngs[-1] == "1731.png"  # 14:00 Fortaleza = 17:00 UTC
assert "1700.reg" in nomes and "1701.reg" in nomes and "1701.raw.gz" in nomes  # 1º quadro: recorte vs minuto anterior
import hashlib
assert tar.extractfile("ant.md5").read().decode().strip() == hashlib.md5(s.render(agora.replace(second=0) - s.timedelta(minutes=1), pagina=0)).hexdigest()
assert tar.extractfile("info").read() == b"1800 112917002026.40\n"
assert tar.extractfile("pagina").read() == b"0\n"
for pn in ("p0.png", "p1.png", "p2.png", "p3.png"):
    assert pn in nomes and Image.open(tar.extractfile(pn)).size == (600, 800)
conta = lambda seg: sum(n[0].isdigit() and n.endswith(".png") for n in tarfile.open(fileobj=io.BytesIO(s.pacote(agora, seg))).getnames())
assert conta(60) == 3 and conta(4 * 3600) == 63  # teto

# recorte: aplicar a faixa sobre o framebuffer do quadro anterior reproduz o quadro novo
import gzip
fb = lambda im: bytearray(255 - round(v / 17) * 17 for v in im.tobytes())
q0, q1 = (Image.open(tar.extractfile(n)) for n in ("1700.png", "1701.png"))
topo, esq, larg, alt = map(int, tar.extractfile("1701.reg").read().split())
faixa = gzip.decompress(tar.extractfile("1701.raw.gz").read())
assert len(faixa) == 600 * alt and 0 < larg * alt < 600 * 800 // 4  # só o relógio, não a tela
tela = fb(q0); tela[600 * topo:600 * (topo + alt)] = faixa
assert tela == fb(q1)
off = Image.open(tar.extractfile("offline.png"))
assert off.size == (600, 800) and off.tobytes() != q0.tobytes()
noite = tarfile.open(fileobj=io.BytesIO(s.pacote(agora, 30 * 60, "PC ocioso desde 13:35")))
assert noite.getnames() == ["info", "offline.png", "ota.md5", "estado.md5", "noturno.png"]
Image.open(noite.extractfile("noturno.png")).rotate(-90, expand=True).save("preview_noturno.png")

# aviso de bateria baixa: só abaixo de alerta_bateria e fora da tomada, só no canto inferior direito
ren = lambda: Image.open(io.BytesIO(s.render(agora, preview=True))).convert("L")
s.estado["bateria"], s.estado["carregando"] = None, False
sem = ren()
s.estado["bateria"] = 25
assert ren().tobytes() == sem.tobytes()
s.estado["bateria"] = 12
baixa = ren()
caixa = ImageChops.difference(sem, baixa).getbbox()
assert caixa and caixa[0] > 700 and caixa[1] >= 600 - 14, caixa  # só a margem de baixo
baixa.save("preview_bateria.png")
for p in (1, 2, 3):  # em todas as páginas
    assert s.render(agora, preview=True, pagina=p) != (s.estado.update(bateria=None) or s.render(agora, preview=True, pagina=p))
    s.estado["bateria"] = 12
s.estado["carregando"] = True
assert ren().tobytes() == sem.tobytes()
s.estado["bateria"], s.estado["carregando"] = None, False

# notificação com quebra de linha (07/12 derrubava o render e o Kindle ficava sem pacote)
ant_n = s.estado["notificacoes"]
s.estado["notificacoes"] = [{**ant_n[0], "titulo": "Linha 1\nLinha 2", "texto": "a\r\nb\tc"}] + ant_n[1:]
s.render(agora)
assert s.cortar(d, "x\ny  z", s.fonte(20), 500) == "x y z"
assert s.cortar(d, "✓ Fila 😀 ok", s.fonte(20), 500) == "Fila ok" and s.quebrar(d, "a ✅ b", s.fonte(20), 500) == ["a b"]
import tempfile, pathlib
with tempfile.TemporaryDirectory() as td:
    kl = pathlib.Path(td) / "kindle.log"
    kl.write_text("2026-12-07 18:29:12 07 21:23:51 ok real=100%\n"
                  "2026-12-07 18:40:00 07 21:40:00 falha 2 (rede_em=22s, cm=CONNECTED, roteador=0) real=95%\n"
                  "2026-12-07 18:50:48 07 21:40:56 reassociando a Wi-Fi: OK\n"
                  "2026-12-07 19:11:00 07 22:11:00 falha 2 (rede_em=3s, cm=CONNECTED, roteador=1) x\n"
                  "2026-12-07 20:01:00 07 23:01:00 falha 1 (rede_em=90s, cm=NA, roteador=0) x\n"
                  "2026-12-07 20:16:24 07 23:16:24 ok real=100%\n", encoding="utf-8")
    assert s.eventos_kindle(kl, 5) == ["07/12 18:40 falha: sem rede (roteador mudo)", "07/12 18:50 reassociando a Wi-Fi: OK",
                                       "07/12 19:11 falha: PC sem resposta", "07/12 20:01 falha: Wi-Fi NA"], s.eventos_kindle(kl, 5)
    assert s.eventos_kindle(pathlib.Path(td) / "nada.log") == []
s.estado["notificacoes"] = ant_n

# ---------- novos recursos: fuso, clima 7 dias, sensor/umid, recado/pomodoro, tarefas, chamada, bateria, web, HTTP ----------
import json
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path
from http.server import ThreadingHTTPServer
import web_status
import windows_extra

# fuso configurável (inclui fallback numérico se tzdata faltar)
assert s.resolver_tz({"tz": "America/Sao_Paulo", "tz_offset": -3}) is not None
assert s.resolver_tz({"tz": "Invalido/Agora", "tz_offset": -5}).utcoffset(None) == timedelta(hours=-5)

# clima estendido (UV, vento, sensação, pôr do sol, 7 dias)
OM7 = {
    "current": {"temperature_2m": 30.0, "apparent_temperature": 33.2, "weather_code": 2, "wind_speed_10m": 18.4, "uv_index": 7.1},
    "daily": {
        "time": [f"2026-11-{29 + d:02d}" for d in range(2)] + [f"2026-12-{d:02d}" for d in range(1, 6)],
        "temperature_2m_max": [31 + i for i in range(7)],
        "temperature_2m_min": [24 + i % 2 for i in range(7)],
        "precipitation_probability_max": [20 + i * 5 for i in range(7)],
        "weather_code": [0, 1, 2, 3, 61, 80, 1],
        "uv_index_max": [8, 7, 6, 9, 5, 4, 8],
        "sunset": [f"2026-11-29T17:3{i}" for i in range(7)],
    },
    "hourly": OM["hourly"],
}
c7 = s.clima_de_json(OM7)
assert len(c7["dias"]) == 7 and c7["uv"] == 7.1 and c7["vento"] == 18.4 and c7["por_do_sol"] == "17:30"
s.estado["clima"] = c7

# sensor com umidade + validação
s.aplicar_evento({"tipo": "sensor", "nome": "Sala", "temp": 24.5, "umid": 62}, agora)
assert s.estado["sensores"]["Sala"]["umid"] == 62.0
for bad_u in (-1, 101, "abc"):
    try:
        s.aplicar_evento({"tipo": "sensor", "nome": "Sala", "temp": 24.5, "umid": bad_u}, agora)
        raise AssertionError(bad_u)
    except ValueError:
        pass

# recado e pomodoro
s.aplicar_evento({"tipo": "pomodoro", "minutos": 25, "texto": "Escrever relatório"}, agora)
assert s.estado["recado"]["tipo"] == "pomodoro" and s.estado["recado"]["ate"] == agora + timedelta(minutes=25)
assert s.proxima_em(agora, None, [], [], recado=s.estado["recado"]) == min(5 * m, int((s.estado["recado"]["ate"] - agora).total_seconds()))
assert s.proxima_em(agora, None, [], [], recado={"ate": agora + timedelta(minutes=2)}) == 2 * m
assert s.noturno(agora, 25 * m, None, [], recado=s.estado["recado"]) is None
assert s.noturno(agora, 25 * m, None, [], pausado=True) is None
assert s.noturno(agora, 25 * m, None, [], chamada={"ativo": True}) is None
s.aplicar_evento({"tipo": "pomodoro", "minutos": 0}, agora)
assert s.estado["recado"] is None
s.aplicar_evento({"tipo": "recado", "texto": "Volto já", "duracao": 600}, agora)
assert s.estado["recado"]["tipo"] == "recado" and s.estado["recado"]["texto"] == "Volto já"
s.aplicar_evento({"tipo": "recado", "texto": "", "duracao": 600}, agora)
assert s.estado["recado"] is None
# tela de foco: fases, contagem do dia, cancelado não conta, pausa segura o noturno
assert s.estado["focos"] == []
s.aplicar_evento({"tipo": "pomodoro", "minutos": 25}, agora)
rec_f, seg_f = s.estado["recado"], lambda x: timedelta(seconds=x)
assert [s.fase_foco(agora + seg_f(x)) for x in (-60, -59, 0, 1499, 1500, 1799, 1800)] == [None, "foco", "foco", "foco", "pausa", "pausa", None]
assert s.noturno(agora + seg_f(1600), 25 * m, None, [], recado=rec_f) is None
assert s.proxima_em(agora + seg_f(1600), None, [], [], recado=rec_f) == 200
quadros_f = {s.render(agora + seg_f(x)) for x in (0, 60, 840, 1440, 1560)}
assert len(quadros_f) == 5 and s.render(agora + seg_f(60), pagina=0) not in quadros_f
for pag_t in (None, 3):  # cobre a página travada e devolve a tela normal depois da pausa
    tar_f = tarfile.open(fileobj=io.BytesIO(s.pacote(agora + seg_f(1700), 600, pagina=pag_t)))
    utc_f = lambda x: f"{(agora + seg_f(x)).astimezone(s.timezone.utc):%H%M}.png"
    assert tar_f.extractfile(utc_f(1740)).read() == s.render(agora.replace(second=0, microsecond=0) + seg_f(1740))
    if pag_t is not None:
        assert tar_f.extractfile(utc_f(2100)).read() == s.render(agora.replace(second=0, microsecond=0) + seg_f(2100), pagina=pag_t)
s.aplicar_evento({"tipo": "recado", "duracao": 0}, agora + seg_f(60))
assert s.estado["focos"] == [] and s.fase_foco(agora + seg_f(60)) is None
s.aplicar_evento({"tipo": "pomodoro", "minutos": 25}, agora)
s.aplicar_evento({"tipo": "recado", "duracao": 0}, agora + seg_f(1560))
assert s.estado["focos"] == [agora + seg_f(1500)]
s.estado["focos"] = []

# detecção de chamada (ConsentStore parser)
mt = windows_extra.musica_do_titulo
assert mt("Queen - Bohemian Rhapsody - VLC media player")["artista"] == "Queen"
assert mt("12. Eagles - Hotel California - Winamp [Paused]")["titulo"] == "Hotel California"
assert mt("12. Eagles - Hotel California - Winamp [Paused]")["tocando"] is False
assert mt("faixa01.mp3 - VLC media player")["titulo"] == "faixa01" and mt("faixa01.mp3 - VLC media player")["artista"] == ""
assert mt("Tom Jobim - Garota de Ipanema [foobar2000]")["app"] == "foobar2000"
assert mt("VLC media player") is None and mt("foobar2000") is None and mt("Documento - Word") is None
assert isinstance(windows_extra.players_por_titulo(), list)
chamadas = windows_extra.parsear_entradas_chamada([
    (r"C:#Program Files#Zoom#bin#Zoom.exe", 100, 0),
    ("Microsoft.Teams_8wekyb3d8bbwe", 200, 0),
    ("Slack.exe", 300, 400),
    ("Ignorado.exe", 500, 0),
], ignorados=["ignorado"])
assert chamadas == ["Zoom", "Teams"], chamadas
assert windows_extra.em_chamada()["ativo"] in (True, False)

# tarefas, bateria, páginas 0/1/2 e integração HTTP live
with tempfile.TemporaryDirectory() as tmp:
    tmp_dir = Path(tmp)
    aqui_orig = s.AQUI
    cfg_orig = dict(s.CFG)
    s.AQUI = tmp_dir
    try:
        tar_arq = tmp_dir / "tarefas.md"
        tar_arq.write_text("# Hoje\n- [ ] Pagar conta\n* [x] Já feita\n- [ ] Revisar PR\n", encoding="utf-8")
        assert s.ler_tarefas(tar_arq) == ["Pagar conta", "Revisar PR"]
        assert s.ler_tarefas(tmp_dir / "nao_existe.md") == []

        bat_log = tmp_dir / "bateria.log"
        bat_log.write_text(
            "2026-12-04 08:00 100 carregando proxima_em=60s\n"
            "2026-12-04 09:00 98  proxima_em=300s\n"
            "2026-12-04 11:00 90  proxima_em=300s\n"
            "2026-12-04 13:00 82  proxima_em=1800s\n"
            "linha invalida\n",
            encoding="utf-8",
        )
        binfo = web_status.analisar_bateria(bat_log, agora)
        assert len(binfo["pontos"]) == 4 and binfo["taxa_pct_hora"] == 4.0 and binfo["autonomia_horas"] == 20.5, binfo

        # config parcial: rejeita path traversal e chave desconhecida
        cfg_teste = dict(s.CFG, token="segredo-super-longo-1234", ical_url="https://privado.invalid/secret.ics")
        arq_cfg = tmp_dir / "config.local.json"
        arq_cfg.write_text(json.dumps(cfg_teste), encoding="utf-8")
        for ruim_cfg in ({"token": "hack"}, {"tarefas_arquivo": "../fora.md"}, {"tarefas_arquivo": "web_status.py"},
                         {"tarefas_arquivo": "CON.md"}, {"rotacao": 180}, {"pagina": 10}, {"rotativo": [0, 10]}, {"rotativo": "0,1"}, {"fotos_seg": 0}, {"fotos_seg": 45}, {"rotativo_seg": 25}, {"rotativo_seg": 90}, {"rotativo_seg": 5},
                         {"noturno_inicio": "25:00"}, {"noturno_estilo": "azul"}, {"relogio_modo": "azul"}):
            try:
                web_status.aplicar_config_parcial(ruim_cfg, cfg_teste, arq_cfg)
                raise AssertionError(ruim_cfg)
            except ValueError:
                pass
        mudou = web_status.aplicar_config_parcial({"pagina": 1, "apps_ignorados": ["Steam"]}, cfg_teste, arq_cfg)
        mudou2 = web_status.aplicar_config_parcial({"rotativo": [0, 4, 6], "rotativo_seg": 15, "fotos_seg": 20}, cfg_teste, arq_cfg)
        assert mudou2["rotativo"] == [0, 4, 6] and mudou2["fotos_seg"] == 20
        assert mudou["pagina"] == 1 and json.loads(arq_cfg.read_text(encoding="utf-8"))["token"] == "segredo-super-longo-1234"

        # layout página 0 com música + agenda vazia + 3 tarefas + notificações não estoura H=600
        ag_backup = s.estado["agenda"]
        s.estado["agenda"] = []
        tar_arq.write_text("- [ ] T1\n- [ ] T2\n- [ ] T3\n", encoding="utf-8")
        ov_im = Image.open(io.BytesIO(s.render(agora, preview=True, pagina=0)))
        assert all(ov_im.getpixel((x, y)) == 255 for y in range(590, 600) for x in range(24, 776, 8)
                   if not 332 <= x <= 468 and x < 700)  # fora os pontinhos de página e o aviso de bateria
        s.estado["agenda"] = ag_backup
        tar_arq.write_text("# Hoje\n- [ ] Pagar conta\n* [x] Já feita\n- [ ] Revisar PR\n", encoding="utf-8")

        # renderização das páginas 0, 1, 2 e 3 + ícone .ico
        s.estado["chamada"] = {"mic": ["Zoom"], "cam": [], "ativo": True}
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=0))).size == (800, 600)
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=1))).size == (800, 600)
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=2))).size == (800, 600)
        im3 = Image.open(io.BytesIO(s.render(agora, preview=True, pagina=3)))
        assert im3.size == (800, 600) and im3.getextrema() == (0, 255)
        im3.save("preview_relogio.png")
        im4 = Image.open(io.BytesIO(s.render(agora, preview=True, pagina=4)))  # tempo
        assert im4.size == (800, 600) and im4.getpixel((393, 593)) == 0  # 5º pontinho cheio
        # página 5: música com capa grande + progresso estimado; e sem nada tocando
        mus_bak, rec_bak = s.estado["musica"], s.estado["musicas_recentes"]
        png_capa = io.BytesIO(); Image.new("RGB", (64, 64), (200, 30, 30)).save(png_capa, "PNG")
        s.estado["musica"] = {"titulo": "Faixa longa " * 6, "artista": "Artista", "album": "Álbum", "app": "Spotify",
                              "tocando": True, "ts": agora, "pos": 30, "dur": 200, "pos_ts": agora,
                              "capa": None, "capa_g": s.preparar_capa(png_capa.getvalue(), 300)}
        s.estado["musicas_recentes"] = [{"titulo": f"T{i}", "artista": "A", "app": "Spotify", "ts": agora} for i in range(6)]
        im5 = Image.open(io.BytesIO(s.render(agora + s.timedelta(seconds=100), preview=True, pagina=5)))
        assert im5.size == (800, 600) and im5.getpixel((407, 593)) == 0
        assert s._mmss(130) == "2:10" and s._mmss(3725) == "1:02:05"
        s.estado["musica"] = None
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=5))).size == (800, 600)
        s.estado["musica"], s.estado["musicas_recentes"] = mus_bak, rec_bak
        clima_bak, s.estado["clima"] = s.estado["clima"], None
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=4))).size == (800, 600)
        # mar: extremos da maré numa senoide de 12 h (alta às 3h30, baixa às 9h30); longe do mar, nada
        dia0 = agora.replace(hour=0, minute=0, second=0, microsecond=0)
        mj = {"current": {"wave_height": 1.3, "sea_surface_temperature": 29.6}, "hourly": {
            "time": [f"{dia0 + timedelta(hours=i):%Y-%m-%dT%H:%M}" for i in range(72)],
            "sea_level_height_msl": [s.math.cos((i - 3.5) / 12 * 2 * s.math.pi) for i in range(72)]}}
        mar = s.mar_de_json(mj)
        (t1, v1, a1), (t2, v2, a2) = mar["mares"][:2]
        assert a1 and not a2 and abs(v1 - 1) < 0.02 and abs(v2 + 1) < 0.02
        assert abs(t1 - dia0 - timedelta(hours=3.5)) < timedelta(minutes=5) and abs(t2 - dia0 - timedelta(hours=9.5)) < timedelta(minutes=5)
        assert s.mar_de_json({"current": {"wave_height": None}, "hourly": {"time": mj["hourly"]["time"], "sea_level_height_msl": [None] * 72}}) is None
        s.estado["clima"] = {**clima_bak, "mar": mar}
        for q in (agora, agora + timedelta(days=5)):  # dados vencidos também não quebram
            assert Image.open(io.BytesIO(s.render(q, preview=True, pagina=4))).size == (800, 600)
        s.estado["clima"] = None
        s.estado["clima"] = clima_bak
        # INMET: só avisos cujo polígono cobre o ponto; repetido, encerrado e malformado ficam fora; mais grave primeiro
        def av_json(nome, nivel, h_ini, h_fim, lon0=-39, **extra):
            f = lambda h: f"{(dia0 + timedelta(hours=h)).astimezone(s.ZoneInfo('America/Sao_Paulo')):%Y-%m-%d %H:%M}"
            anel = [[lon0, -5], [lon0 + 2, -5], [lon0 + 2, -3], [lon0, -3], [lon0, -5]]
            return {"descricao": nome, "id_severidade": str(nivel), "severidade": "Perigo", "inicio": f(h_ini), "fim": f(h_fim),
                    "encerrado": "False", "poligono": s.json.dumps({"type": "Polygon", "coordinates": [anel]}), **extra}
        vento, calor = av_json("Vendaval", 6, 10, 21), av_json("Onda de Calor", 8, 34, 47)
        avs = s.avisos_de_json({"hoje": [vento, av_json("Longe", 8, 0, 23, lon0=-60), av_json("Fim", 8, 0, 23, encerrado="True"), {}],
                                "futuro": [vento, calor]}, -3.73, -38.53)
        assert [a[2] for a in avs] == ["Onda de Calor", "Vendaval"]
        s.estado["avisos_inmet"] = avs
        assert s.aviso_inmet(dia0 + timedelta(hours=9)) == ("Vendaval", "Perigo", "10h")
        assert s.aviso_inmet(dia0 + timedelta(hours=20))[::2] == ("Vendaval", "até 21h")  # em vigor vem antes do futuro mais grave
        assert s.aviso_inmet(dia0 + timedelta(hours=21))[::2] == ("Onda de Calor", "amanhã 10h")
        assert s.aviso_inmet(dia0 + timedelta(hours=40))[2] == "até 23h" and s.aviso_inmet(dia0 + timedelta(hours=47)) is None
        s.estado["avisos_inmet"] = avs[1:]
        assert s.today_strip(dia0 + timedelta(hours=12), clima={}, cfg={})[0] == "INMET: Vendaval até 21h"
        assert Image.open(io.BytesIO(s.render(dia0 + timedelta(hours=12), preview=True, pagina=4))).size == (800, 600)
        s.estado["avisos_inmet"] = []
        assert s._rotulo_ar(44) == "Boa" and s._rotulo_ar(120) == "Ruim p/ sensíveis"
        # rotativo: página do minuto alterna pela lista; vazio = padrão
        cfg_bak = {k: s.CFG.get(k) for k in ("rotativo", "rotativo_seg", "pagina")}
        s.CFG.update(rotativo=[0, 4, 6], rotativo_seg=120, pagina=1)
        t0 = s.datetime(2026, 12, 13, 10, 0, tzinfo=s.timezone.utc)
        assert [s.pagina_auto(t0 + s.timedelta(minutes=k)) for k in range(7)] == [0, 0, 4, 4, 6, 6, 0]
        s.CFG["rotativo"] = []
        assert s.pagina_auto(t0) == 1 and s.passo_quadros() == 60
        # rotativo rápido (15 s): quadros HHMMSS a cada 15 s, página trocando a cada quadro
        s.CFG.update(rotativo=[0, 3], rotativo_seg=15)
        assert s.passo_quadros() == 15 and [s.pagina_auto(t0 + s.timedelta(seconds=k)) for k in (0, 14, 15, 30)] == [0, 0, 3, 0]
        tr = tarfile.open(fileobj=io.BytesIO(s.pacote(t0 + s.timedelta(seconds=7), 300)))
        nomes = tr.getnames()
        assert tr.extractfile("passo").read() == b"15\n" and "100000.png" in nomes and "100015.png" in nomes
        assert "100015.reg" in nomes and sum(n[0].isdigit() and n.endswith(".png") for n in nomes) == 28
        assert tr.extractfile("info").read().split()[0] == b"300"
        tr = tarfile.open(fileobj=io.BytesIO(s.pacote(t0, 1800)))  # 63 quadros x 15 s: baixa antes
        assert int(tr.extractfile("info").read().split()[0]) == 63 * 15 - 120
        assert tarfile.open(fileobj=io.BytesIO(s.pacote(t0, 7200, "PC ocioso"))).extractfile("info").read().split()[0] == b"7200"
        # na bateria (carregando=False): tela, rotativo e fotos a cada 150 s
        s.CFG["fotos_seg"] = 15
        assert s.passo_quadros(carregando=False) == 150 and s.passo_quadros(6, carregando=False) == 150
        assert s.pagina_auto(t0 + s.timedelta(seconds=149), carregando=False) == 0
        assert s.pagina_auto(t0 + s.timedelta(seconds=150), carregando=False) == 3
        tr_bat = tarfile.open(fileobj=io.BytesIO(s.pacote(t0, 1800, carregando=False)))
        nomes_bat = tr_bat.getnames()
        assert tr_bat.extractfile("passo").read() == b"150\n" and {"100000.png", "100230.png"} <= set(nomes_bat)
        assert int(tr_bat.extractfile("info").read().split()[0]) == 1800
        # pior caso (baixou no fim de um passo e só viu o prazo um passo depois): ainda há quadro
        fim = t0 + s.timedelta(seconds=149)
        nomes_fim = tarfile.open(fileobj=io.BytesIO(s.pacote(fim, 1800, carregando=False))).getnames()
        limite = int((fim + s.timedelta(seconds=1800 + 150)).timestamp()) // 150 * 150
        assert f"{datetime.fromtimestamp(limite, s.timezone.utc):%H%M%S}.png" in nomes_fim
        assert tr_bat.extractfile("info").read().split()[0] == b"1800"
        assert "limpar_pagina" not in nomes_bat
        tr_limp = tarfile.open(fileobj=io.BytesIO(s.pacote(t0, 1800, limpar_pagina=True)))
        assert "limpar_pagina" in tr_limp.getnames()
        # painel.sh: sinal de tomada com a carga caindo 5 pontos = bateria; volta ao subir 2; 100 -> 96 é normal
        sh_bin = s.shutil.which("sh") or next((c for c in ("C:/Program Files/Git/bin/sh.exe",) if s.Path(c).exists()), None)
        if sh_bin:
            fonte_sh = (s.Path(__file__).resolve().parent.parent / "kindle" / "painel.sh").read_text(encoding="utf-8")
            func = fonte_sh[fonte_sh.index("PICO=/tmp"):fonte_sh.index("# Espera a rede at")].replace("/tmp/painel.pico", "pico.teste")
            casos = [(1, 98), (1, 100), (1, 96), (1, 99), (1, 97), (1, 95), (1, 90), (1, 80), (1, 81), (1, 82), (1, 80), (0, 80), (1, 70), (1, "")]
            prog = func + 'log() { :; }\ncabo() { echo $C; }\nbateria() { echo $B; }\n' + "".join(
                f"C={c}; B={b}; carregando\n" for c, b in casos) + "rm -f pico.teste\n"
            saida = s.subprocess.run([sh_bin], input=prog.encode(), capture_output=True, cwd=tmp_dir, timeout=30)
            assert saida.stdout.split() == [b"1"] * 5 + [b"0"] * 4 + [b"1", b"1", b"0", b"1", b"1"], saida
        else:
            print("sem sh: teste do sinal de tomada pulado")
        sh_disk = (s.Path(__file__).resolve().parent.parent / "kindle" / "painel.sh").read_bytes()
        assert b"limpar_pagina" in sh_disk and b"\r" not in sh_disk
        s.CFG.update(cfg_bak)
        # fotos: sem pasta = aviso; com fotos = alterna a cada fotos_seg, ocupa a tela
        aqui_bak = s.AQUI
        s.AQUI = tmp_dir
        assert s.listar_fotos() == [] and Image.open(io.BytesIO(s.render(agora, preview=True, pagina=6))).size == (800, 600)
        (tmp_dir / "fotos").mkdir(exist_ok=True)
        Image.new("RGB", (1600, 1200), (0, 0, 0)).save(tmp_dir / "fotos" / "a.jpg")
        Image.new("RGB", (300, 600), (255, 255, 255)).save(tmp_dir / "fotos" / "b.png")
        (tmp_dir / "fotos" / "notas.txt").write_text("x")
        (tmp_dir / "fotos" / "ruim.png").write_bytes(b"nao e imagem")
        assert [p.name for p in s.listar_fotos()] == ["a.jpg", "b.png", "ruim.png"]
        s.CFG["fotos_seg"] = 15
        ims = [Image.open(io.BytesIO(s.render(t0 + s.timedelta(seconds=15 * k), preview=True, pagina=6))) for k in range(3)]
        assert s.passo_quadros(6) == 15 and s.passo_quadros(0) == 60  # página 6 escolhida no Kindle: quadros de 15 s
        s.CFG["fotos_seg"] = 600
        assert ims[0].getpixel((400, 300)) != ims[1].getpixel((400, 300))  # foto preta x foto branca
        assert ims[0].getpixel((421, 593)) == 0  # 7º pontinho (fotos) cheio
        s.AQUI = aqui_bak
        s.estado["chamada"] = {"mic": [], "cam": [], "ativo": False}
        ico = windows_extra.criar_icone_ico(tmp_dir / "icone.ico")
        assert ico.exists() and ico.stat().st_size > 0

        # agentes.py: parsers de Copilot, Codex, Claude, Agy + alertas + leitores locais
        cop = agentes.parsear_copilot_json({
            "copilot_plan": "individual", "quota_reset_date": "2027-01-01",
            "quota_snapshots": {
                "premium_interactions": {"has_quota": False, "entitlement": 0},
                "chat": {"has_quota": True, "entitlement": 200, "percent_remaining": 90.0, "remaining": 180, "unlimited": False},
                "completions": {"has_quota": True, "entitlement": 2000, "percent_remaining": 100.0, "remaining": 2000, "unlimited": False},
            },
        })
        assert cop["plano"] == "Individual" and [(j["rotulo"], j["usado_pct"]) for j in cop["janelas"]] == [("Chat", 10.0), ("Comp", 0.0)]
        fut = int(agora.timestamp() + 3600)
        assert [j["rotulo"] for j in agentes.parsear_codex_rate_limits({
            "primary": {"used_percent": 25, "window_minutes": 300, "resets_at": fut},
            "secondary": {"used_percent": 40, "window_minutes": 43200, "resets_at": fut},
        }, agora.timestamp())] == ["5h", "30d"]
        cl_out = agentes.parsear_claude_oauth_json({"five_hour": {"utilization": 33.4, "resets_at": fut}})
        assert len(cl_out) == 1 and cl_out[0]["rotulo"] == "5h" and cl_out[0]["usado_pct"] == 33.4 and cl_out[0]["resets_at"] == fut and cl_out[0]["duracao_seg"] == 18000
        agy_out = agentes.parsear_agy_usage_json({"gemini-5h": {"remainingFraction": 0.75}, "3p-weekly": {"remainingFraction": 0.2}})
        assert [(j["rotulo"], j["usado_pct"], j["duracao_seg"]) for j in agy_out] == [
            ("Gem 5h", 25.0, 18000),
            ("3P 7d", 80.0, 604800),
        ]
        al_map = {}
        agentes.registrar_alerta(al_map, {"agente": "claude", "estado": "esperando", "projeto": "p1"}, agora)
        agentes.registrar_alerta(al_map, {"agente": "codex", "estado": "permissao", "projeto": "p2", "mensagem": "Run bash"}, agora)
        assert agentes.alerta_prioritario(al_map, agora)["agente"] == "codex"
        agentes.registrar_alerta(al_map, {"agente": "codex", "estado": "ocioso"}, agora)
        assert agentes.alerta_prioritario(al_map, agora)["agente"] == "claude"
        assert agentes.alerta_prioritario(al_map, agora + s.timedelta(minutes=20)) is None

        # leitores locais de Antigravity, Muse e Duet em diretório temporário
        ag_dir = tmp_dir / "gem" / "antigravity" / "brain" / "conv1" / ".system_generated" / "logs"
        ag_dir.mkdir(parents=True)
        (ag_dir / "transcript.jsonl").write_text(json.dumps({
            "created_at": datetime.now(s.timezone.utc).isoformat(), "model": "gemini-4-neon-high",
            "input_tokens": 1000, "cache_read_tokens": 200, "output_tokens": 300,
        }) + "\n", encoding="utf-8")
        assert agentes.ler_antigravity(datetime.now(s.timezone.utc), gemini_dir=tmp_dir / "gem", usar_cli=False)["tokens_hoje"] == 1500
        muse_dir = tmp_dir / "muse_data" / "sessions"
        muse_dir.mkdir(parents=True)
        (muse_dir / "s1.jsonl").write_text(json.dumps({
            "timestamp": datetime.now(s.timezone.utc).isoformat(), "model": "muse-spark", "usage": {"total_tokens": 420}
        }) + "\n", encoding="utf-8")
        assert agentes.ler_muse(datetime.now(s.timezone.utc), muse_dir=tmp_dir / "muse_data")["tokens_hoje"] == 420
        duet_d = agentes.ler_duet(datetime.now(s.timezone.utc), {"instalado": True, "janelas": [{"rotulo": "5h", "usado_pct": 12, "reset": "18:00"}]}, duet_dir=tmp_dir / "duet_vazio")
        assert duet_d["plano"] == "Pool Claude" and duet_d["janelas"][0]["usado_pct"] == 12

        # windows_extra: GPU, BT e VPN
        assert windows_extra.parsear_nvidia_smi("NVIDIA GeForce RTX 4060, 12, 52.0, 2048, 8192") == {
            "nome": "GeForce RTX 4060", "uso": 12, "temp": 52, "vram_usada_gb": 2.0, "vram_total_gb": 8.0
        }
        assert windows_extra.parsear_bt_bateria([
            "Mouse Pro Transporte de Avrcp|90", "Fone Legal|25", "Mouse Pro|90", "Invalido|abc", "Estranho|150"
        ]) == [{"nome": "Fone Legal", "pct": 25}, {"nome": "Mouse Pro", "pct": 90}]
        # BatteryHub: status.json recente vale; velho, quebrado ou ausente não; -1/desconectado fora
        from datetime import timezone as _tz
        hub_json = Path(tmp) / "status.json"
        t_hub = datetime(2026, 12, 21, 21, 48, 31, tzinfo=_tz.utc)
        hub_json.write_text(json.dumps({"version": 1, "updated": "2026-12-21T21:48:31Z", "devices": [
            {"name": "Logitech wireless device", "percent": 90, "connected": True},
            {"name": "Attack Shark X11", "percent": 75, "connected": True, "asleep": True},
            {"name": "Fone sem leitura", "percent": -1}, {"name": "Teclado", "percent": 50, "connected": False},
            {"name": "Errado", "percent": "80"}, {"name": "Verdadeiro", "percent": True}]}), encoding="utf-8")
        hub, hub_at = windows_extra.ler_batteryhub(hub_json, t_hub + timedelta(seconds=60))
        assert hub == [{"nome": "Attack Shark X11", "pct": 75}, {"nome": "Logitech wireless device", "pct": 90}], hub
        assert datetime.fromisoformat(hub_at) == t_hub
        assert windows_extra.ler_batteryhub(hub_json, t_hub + timedelta(minutes=4)) == ([], None)
        assert windows_extra.ler_batteryhub(Path(tmp) / "nao_existe.json") == ([], None)
        (Path(tmp) / "ruim.json").write_text("{", encoding="utf-8")
        assert windows_extra.ler_batteryhub(Path(tmp) / "ruim.json") == ([], None)
        muitas_baterias = windows_extra.parsear_bt_bateria([f"Dispositivo {i}|{i}" for i in range(1, 25)])
        assert len(muitas_baterias) == 20 and muitas_baterias[0]["pct"] == 1 and muitas_baterias[-1]["pct"] == 20
        from unittest.mock import patch
        with patch.object(windows_extra, "ler_cpu_ram_gpu", return_value={}), \
             patch.object(windows_extra, "ler_bt_e_vpn", return_value={"bluetooth": [], "vpn": []}) as ler_bt, \
             patch.object(windows_extra, "ler_ping", return_value={"ok": True, "ms": 1}), \
             patch.object(windows_extra, "ler_batteryhub", return_value=([], None)):
            pc_fresco = windows_extra.ler_saude_pc(ler_lento=True)
            assert datetime.fromisoformat(pc_fresco["bluetooth_at"]).tzinfo is not None
            pc_cache = windows_extra.ler_saude_pc(pc_fresco)
            assert pc_cache["bluetooth_at"] == pc_fresco["bluetooth_at"] and ler_bt.call_count == 1
        with patch.object(windows_extra, "ler_cpu_ram_gpu", return_value={}), \
             patch.object(windows_extra, "ler_bt_e_vpn", return_value={"bluetooth": [
                 {"nome": "Fone", "pct": 40}, {"nome": "Attack Shark X11", "pct": 70}], "vpn": []}), \
             patch.object(windows_extra, "ler_ping", return_value=None), \
             patch.object(windows_extra, "ler_batteryhub", return_value=(hub, hub_at)):
            pc_hub = windows_extra.ler_saude_pc(ler_lento=True)  # BatteryHub vence no mesmo nome; Windows completa
            assert pc_hub["bluetooth"] == [{"nome": "Fone", "pct": 40}, {"nome": "Attack Shark X11", "pct": 75},
                                           {"nome": "Logitech wireless device", "pct": 90}], pc_hub["bluetooth"]
            assert pc_hub["bluetooth_at"] == hub_at
        assert windows_extra.parsear_vpn_ativos([
            ("VMware Network Adapter VMnet8", "VMware Virtual"), ("WireGuard", "WireGuard Tunnel"), ("Ethernet", "Realtek")
        ]) == ["WireGuard"]

        # noturno agendado + today_strip + auto_musica + página 7 + página 2 PC + relógio escuro
        assert s.em_horario_noturno(s.datetime(2026, 12, 17, 23, 30, tzinfo=s.TZ), "23:00", "07:00") is not None
        assert s.em_horario_noturno(s.datetime(2026, 12, 17, 14, 0, tzinfo=s.TZ), "23:00", "07:00") is None
        cfg_hor = {**s.CFG, "noturno_inicio": "23:00", "noturno_fim": "07:00", "noturno_estilo": "relogio_escuro"}
        assert s.noturno(s.datetime(2026, 12, 17, 23, 30, tzinfo=s.TZ), 0, None, [], cfg_hor) is not None
        assert s.noturno(s.datetime(2026, 12, 17, 23, 30, tzinfo=s.TZ), 0, None, [], cfg_hor, alerta_agente={"estado": "esperando"}) is None

        ts_items = s.today_strip(agora, clima={"uv": 8, "aqi": 120, "horas": [(agora + s.timedelta(hours=1), 27, 70)]},
                                cfg={**s.CFG, "contagens": [{"titulo": "Férias", "data": (agora + s.timedelta(days=2)).strftime("%Y-%m-%d")}]})
        assert any("Chuva 70%" in x for x in ts_items) and any("UV alto" in x for x in ts_items) and any("Em 2d: Férias" in x for x in ts_items)

        s.estado["musica"] = {"titulo": "Música Teste", "artista": "A", "app": "Spotify", "tocando": True, "ts": agora}
        s.CFG["auto_musica"] = True
        assert s.pagina_auto(agora) == 5
        s.CFG["auto_musica"] = False
        assert s.pagina_auto(agora) != 5
        s.CFG["auto_musica"] = True
        s.estado["musica"] = None

        s.estado["pc"] = {"cpu": 18.0, "ram_pct": 50, "ram_usada_gb": 16.0, "ram_total_gb": 32.0,
                          "gpu": {"nome": "RTX 4060", "uso": 12, "temp": 49}, "vpn": ["WireGuard"],
                          "bluetooth": [{"nome": "Fone", "pct": 65}], "bluetooth_at": agora.isoformat(),
                          "disco": {"drive": "C:", "usado_pct": 72, "livre_gb": 120.5, "total_gb": 500.0},
                          "ping": {"ok": True, "ms": 14, "host": "1.1.1.1"}}
        s.estado["valores"] = {"Backup": {"texto": "OK 03:00", "ate": agora + s.timedelta(hours=1), "ts": agora}}
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=2))).size == (800, 600)

        # burn-rate, hook_bridge, instalar_hooks em tmp_dir
        now_t = agora.timestamp()
        assert agentes.calcular_ritmo(10.0, now_t + 9000, 18000, agora_ts=now_t)["status"] == "calmo"
        assert agentes.calcular_ritmo(50.0, now_t + 9000, 18000, agora_ts=now_t)["status"] == "ritmo"
        r_acel = agentes.calcular_ritmo(80.0, now_t + 9000, 18000, agora_ts=now_t, tz=s.TZ)
        assert r_acel["status"] == "acelerado" and r_acel["acaba_txt"].startswith("~")
        assert hook_bridge.mapear_evento("PermissionRequest") == "permissao"
        assert hook_bridge.mapear_evento("Stop") == "esperando"
        assert hook_bridge.mapear_evento("PreToolUse") == "ocioso"
        assert hook_bridge.mapear_evento("SessionEnd") == "limpar"

        h_home = tmp_dir / "fake_home"
        (h_home / ".claude").mkdir(parents=True)
        (h_home / ".claude" / "settings.json").write_text('{"hooks":{"Stop":[{"matcher":"*","hooks":[{"type":"command","command":"echo user"}]}]}}', encoding="utf-8")
        instalar_hooks.instalar_hooks(agentes=("claude", "codex", "copilot"), home=h_home)
        st_h = instalar_hooks.status_hooks(home=h_home)
        assert st_h["claude"]["instalado"] and st_h["codex"]["instalado"] and st_h["copilot"]["instalado"]
        assert (h_home / ".claude" / "settings.json.bak").is_file()
        instalar_hooks.remover_hooks(agentes=("claude", "codex", "copilot"), home=h_home)
        st_h2 = instalar_hooks.status_hooks(home=h_home)
        assert not st_h2["claude"]["instalado"] and not st_h2["codex"]["instalado"] and not st_h2["copilot"]["instalado"]
        assert "echo user" in (h_home / ".claude" / "settings.json").read_text(encoding="utf-8")

        # disco, ping, janela_ativa, monitores
        dsk = windows_extra.ler_disco()
        assert isinstance(dsk, dict) and "usado_pct" in dsk and dsk["total_gb"] > 0
        assert windows_extra.parsear_ping_ms(windows_extra._decodificar_cmd(b"Resposta: tempo=12ms\nM\xa1nimo = 10ms")) == 12
        assert windows_extra.parsear_ping_ms("Reply from 1.1.1.1: time<1ms TTL=56") == 1
        assert windows_extra.parsear_ping_ms("Request timed out.") is None
        assert windows_extra.parsear_app_janela("Projeto", r"C:\VSCode\Code.exe") == "code"
        assert len(monitores.parsear_gh_prs([{"repository": {"nameWithOwner": "a/b"}, "number": 7, "title": "Fix"}])) == 1
        assert len(monitores.parsear_gh_runs([{"name": "CI", "conclusion": "failure"}], "a/b")) == 1
        assert monitores.checar_site("ftp://invalido")["ok"] is False
        # todo repositório configurado aparece, não só o que falhou
        assert monitores.estado_repo(None, "a/b")["estado"] == "erro" and monitores.estado_repo([], "a/b")["estado"] == "sem_ci"
        assert [monitores.estado_repo([{"name": "CI", "conclusion": c}], "a/b")["estado"] for c in ("success", "failure", "")] == ["ok", "falhou", "rodando"]
        # trocar os repositórios durante a espera de uma falha busca na hora; os mesmos esperam
        chamadas_gh, gh_real, which_real = [], monitores._executar_gh, monitores.shutil.which
        monitores.shutil.which = lambda _n: "gh"
        monitores._executar_gh = lambda _b, a: (chamadas_gh.append(a), (False, None))[1]
        try:
            monitores._CACHE.pop("github", None); monitores._BACKOFF.pop("github", None)
            assert monitores.coletar_github(["a/b"])["repos"][0]["estado"] == "erro"
            n_gh = len(chamadas_gh)
            assert monitores.coletar_github(["a/b"])["repos"][0]["repo"] == "a/b" and len(chamadas_gh) == n_gh
            assert monitores.coletar_github(["c/d"])["repos"][0]["repo"] == "c/d" and len(chamadas_gh) > n_gh
        finally:
            monitores._executar_gh, monitores.shutil.which = gh_real, which_real
            monitores._CACHE.pop("github", None); monitores._BACKOFF.pop("github", None)

        # regras_pagina + sites caídos -> pág 0 e faixa invertida + github strip na pág 7
        s.estado["janela_ativa"] = {"exe": "code", "titulo": "VS Code"}
        s.CFG["regras_pagina"] = [{"apps": ["code"], "pagina": 7}]
        s.CFG["auto_regras"] = True
        assert s.pagina_auto(agora) == 7
        s.estado["sites"] = {"itens": [], "caidos": [{"nome": "API", "url": "https://api.invalid", "ok": False}]}
        assert s.pagina_auto(agora) == 0
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=0))).size == (800, 600)
        s.estado["sites"] = None
        s.CFG["regras_pagina"] = []
        s.estado["janela_ativa"] = None

        s.estado["github"] = {"reviews": [{"repo": "walterfr/painel", "num": 4, "titulo": "PR"}], "ci_falhas": [{"repo": "walterfr/painel", "nome": "Build", "conclusao": "failure"}], "ok": True}
        s.estado["agentes"] = {
            "alerta_ativo": {"agente": "claude", "nome": "Claude", "estado": "permissao", "projeto": "app", "mensagem": "Bash"},
            "itens": {k: {"nome": agentes.AGENTES_NOMES[k], "plano": "Pro", "modelo": "Model",
                          "janelas": [{"rotulo": "5h", "usado_pct": 80, "reset": "15:00", "ritmo": r_acel}] if k in ("claude", "copilot") else [],
                          "tokens_hoje": 12000, "tokens_5h": 4000, "status": "OK",
                          "alerta": {"estado": "permissao"} if k == "claude" else None}
                      for k in agentes.AGENTES_ORDEM},
        }
        im7 = Image.open(io.BytesIO(s.render(agora, preview=True, pagina=7)))
        assert im7.size == (800, 600) and im7.getpixel((435, 593)) == 0

        # extras_feed, kindle_ssh, playlists, mini-tar manter, página 9 e palavra/relógio
        assert extras_feed.hora_por_extenso(agora.replace(hour=12, minute=0)) == "Meio-dia"
        assert extras_feed.hora_por_extenso(agora.replace(hour=0, minute=30)) == "Meia-noite e meia"
        assert extras_feed.hora_por_extenso(agora.replace(hour=10, minute=15)) == "Dez horas e quinze"
        assert len(extras_feed.parsear_rss(b"<rss><channel><item><title>Manchete &amp; <b>teste</b></title></item></channel></rss>", "HN")) == 1
        assert extras_feed.parsear_cotacoes_awesome({"USDBRL": {"code": "USD", "bid": "5.80", "pctChange": "0.5"}})[0]["codigo"] == "USD"
        assert extras_feed.parsear_xkcd({"num": 1, "title": "T", "alt": "A", "img": "https://evil.invalid/x.png"}) is None
        assert kindle_ssh.acao_kindle("192.168.1.50", tmp_dir / "nope", tmp_dir / "kh", "rm_rf")[0] is False
        assert kindle_ssh.acao_kindle("0.0.0.0", tmp_dir / "nope", tmp_dir / "kh", "ota")[0] is False

        cfg_pl_bak = s.CFG.get("playlists")
        s.CFG["playlists"] = [{"inicio": "13:00", "fim": "15:00", "paginas": [9, 4], "seg": 300}]
        assert s.playlist_ativa(agora) == ([9, 4], 300) and s.pagina_auto(agora) in (9, 4)
        s.CFG["playlists"] = cfg_pl_bak

        tr_n1 = tarfile.open(fileobj=io.BytesIO(s.pacote(t0, 1800, "PC ocioso")))
        est_h = tr_n1.extractfile("estado.md5").read().decode().strip()
        tr_n2 = tarfile.open(fileobj=io.BytesIO(s.pacote(t0, 1800, "PC ocioso", estado_md5=est_h)))
        assert tr_n2.getnames() == ["info", "manter"]

        # mapa: Sol e Lua contra datas conhecidas (equinócio 20/03/2026 14:46 UTC; eclipse 12/08/2026 17:46 UTC)
        utc = lambda *a: datetime(*a, tzinfo=s.timezone.utc)
        assert abs(s.mapa_mundi.sol(utc(2026, 3, 20, 14, 46))[0]) < 0.1 and abs(s.mapa_mundi.sol(utc(2026, 6, 21, 12))[0] - 23.44) < 0.1
        assert abs(s.mapa_mundi.sol(utc(2026, 4, 15, 12))[1]) < 0.5  # equação do tempo ~0
        (la1, lo1), (la2, lo2) = s.mapa_mundi.sol(utc(2026, 8, 12, 17, 46)), s.mapa_mundi.lua(utc(2026, 8, 12, 17, 46))
        assert abs(la1 - la2) < 3 and abs(lo1 - lo2) < 3, (la1, lo1, la2, lo2)
        mp = s.mapa_mundi.mapa(utc(2026, 3, 20, 12))
        assert mp.size == (800, 400) and mp.getpixel(s.mapa_mundi.xy(0, -25)) == 255 and mp.getpixel(s.mapa_mundi.xy(0, -160)) == 102
        assert mp.getpixel(s.mapa_mundi.xy(10, 20)) == 170 and mp.getpixel(s.mapa_mundi.xy(-25, 135)) < 5  # África dia, Austrália noite
        # relógio: 4 modelos diferentes; configuração antiga (caixinhas) continua valendo
        cl_r, s.estado["clima"] = s.estado["clima"], clima_bak
        telas = set()
        for modo in ("mapa", "simples", "extenso", "ilustrado"):
            s.CFG["relogio_modo"] = modo
            telas.add(s.render(agora, preview=True, pagina=3))
        assert len(telas) == 4
        s.estado["clima"] = cl_r
        assert [s.modo_relogio_antigo(x) for x in ({"relogio_mapa": True, "relogio_extenso": True}, {"relogio_extenso": True}, {})] == ["mapa", "extenso", "ilustrado"]
        # coletor parado: aviso só depois do limite; gráficos do PC só na tomada
        assert s.coletor_parado() is None
        s.estado["coletor_ts"] = datetime.now(s.TZ) - timedelta(minutes=2)
        assert s.coletor_parado() is None
        em_dia = s.render(agora, preview=True, pagina=2)
        s.estado["coletor_ts"] = velho = datetime.now(s.TZ) - timedelta(minutes=6)
        assert s.coletor_parado() == velho and s.render(agora, preview=True, pagina=2) != em_dia
        s.estado["coletor_ts"] = None
        pc_b, car_b = s.estado["pc"], s.estado["carregando"]
        s.estado["pc"] = {"cpu": 32.0, "ram_pct": 46, "gpu": None, "pesados": [{"nome": "chrome", "gb": 3.2}]}
        s.estado["pc_hist"] = [(agora - timedelta(seconds=10 * i), None if i == 5 else i % 100, 46) for i in range(300, 0, -1)]
        s.estado["carregando"] = False
        sem_g = s.render(agora, preview=True, pagina=2)
        s.estado["carregando"] = True
        assert s.render(agora, preview=True, pagina=2) != sem_g
        s.estado["pc"], s.estado["carregando"], s.estado["pc_hist"] = pc_b, car_b, []
        assert s.windows_extra.parsear_tasklist('"chrome.exe","1","Console","1","2.097.152 K"\n"chrome.exe","2","Console","1","1,048,576 K"\n"svchost.exe","3","S","0","9.999.999 K"\nlixo') == [{"nome": "chrome", "gb": 3.0}]

        s.estado["rss"] = [{"titulo": "Notícia de teste", "fonte": "HN"}]
        s.estado["cotacoes"] = [{"codigo": "USD", "valor": 5.82, "var_pct": 0.45}]
        # Neste dia: limpa "(imagem)", ignora lixo, 1 consulta por data, falha não vira cache
        assert extras_feed.parsear_neste_dia({"selected": [{"year": 1895, "text": "Irmãos Lumière (imagem) em Paris."}, {"text": "x"}, 3]}) == [
            {"ano": 1895, "texto": "Irmãos Lumière em Paris."}]
        assert extras_feed.parsear_neste_dia([]) == [] and extras_feed.parsear_neste_dia({"selected": None}) == []
        baixar_real, respostas = extras_feed._baixar_bytes, [None, b'{"selected": [{"year": 1826, "text": "Iowa"}]}']
        extras_feed._baixar_bytes = lambda *a, **k: respostas.pop(0)
        try:
            assert extras_feed.coletar_neste_dia(12, 28) == [] and len(respostas) == 1
            assert extras_feed.coletar_neste_dia(12, 28) == [] and len(respostas) == 1  # espera antes de repetir
            extras_feed._BACKOFF.pop("neste_dia")
            assert extras_feed.coletar_neste_dia(12, 28) == extras_feed.coletar_neste_dia(12, 28) == [{"ano": 1826, "texto": "Iowa"}]
        finally:
            extras_feed._baixar_bytes = baixar_real
            extras_feed._CACHE.pop("neste_dia", None); extras_feed._BACKOFF.pop("neste_dia", None)
        # tirinha: muda a cada hora, pula a alta demais e, sem rede, mantém a anterior
        def png_xkcd(w, h):
            b = io.BytesIO(); Image.new("L", (w, h), 255).save(b, "PNG"); return b.getvalue()
        pedidos, rede = [], [True]
        def baixar_xkcd(url, **_k):
            pedidos.append(url)
            if not rede[0]:
                return None
            if url.startswith("https://imgs"):
                return png_xkcd(500, 2000) if len(pedidos) <= 3 else png_xkcd(740, 280)
            n = url.split("/")[3]
            return json.dumps({"num": 3342 if n == "info.0.json" else int(n), "title": "T", "img": "https://imgs.xkcd.com/a.png"}).encode()
        hora_real, hora_x = extras_feed.time.time, [3600.0 * 1000]
        extras_feed._baixar_bytes, extras_feed.time.time = baixar_xkcd, lambda: hora_x[0]
        try:
            extras_feed._CACHE.pop("xkcd", None); extras_feed._BACKOFF.pop("xkcd", None)
            x1 = extras_feed.coletar_xkcd()
            assert len(pedidos) == 5 and extras_feed._escala_xkcd(x1["img_bytes"]) > 0.75  # 1ª sorteada era alta
            assert extras_feed.coletar_xkcd()["num"] == x1["num"] and len(pedidos) == 5
            hora_x[0] += 3600
            x2 = extras_feed.coletar_xkcd()
            assert x2["num"] != x1["num"]
            hora_x[0] += 3600; rede[0] = False
            assert extras_feed.coletar_xkcd()["num"] == x2["num"]
            # duas fontes: alterna por hora; a que falha cede a vez; crédito do autor no rótulo
            rede[0] = True
            extras_feed._baixar_bytes = lambda url, **_k: (png_xkcd(591, 188) if url.endswith(".jpg") else None) if "malvados" in url else baixar_xkcd(url)
            r1 = extras_feed.coletar_tirinha(True, True)["rotulo"]
            hora_x[0] += 3600
            r2 = extras_feed.coletar_tirinha(True, True)["rotulo"]
            assert {r1[:4], r2[:4]} == {"XKCD", "Malv"} and "André Dahmer" in r1 + r2
            assert extras_feed.coletar_tirinha(False, True)["rotulo"].startswith("Malvados")
            assert extras_feed.coletar_tirinha(False, False) is None
            extras_feed._CACHE.pop("malvados"); extras_feed._baixar_bytes = lambda url, **_k: None if "malvados" in url else baixar_xkcd(url)
            assert all(extras_feed.coletar_tirinha(True, True)["rotulo"].startswith("XKCD") for hora_x[0] in (3600.0 * 2000, 3600.0 * 2001))
        finally:
            extras_feed._CACHE.pop("malvados", None); extras_feed._BACKOFF.pop("malvados", None)
            extras_feed._baixar_bytes, extras_feed.time.time = baixar_real, hora_real
            extras_feed._CACHE.pop("xkcd", None); extras_feed._BACKOFF.pop("xkcd", None)
        sem_fato = s.render(agora, preview=True, pagina=9)
        s.estado["neste_dia"] = [{"ano": 1895, "texto": "Primeira projeção"}]
        assert s.render(agora, preview=True, pagina=9) != sem_fato
        # progresso do ano: primeiro e último dia, bissexto
        assert s.progresso_ano(s.datetime(2026, 1, 1)) == (0, 53, 0, 364) and s.progresso_ano(s.datetime(2026, 12, 31)) == (52, 53, 100, 0)
        assert s.progresso_ano(s.datetime(2028, 12, 31)) == (52, 53, 100, 0) and s.progresso_ano(s.datetime(2026, 12, 28))[3] == 3
        im9 = Image.open(io.BytesIO(s.render(agora, preview=True, pagina=9)))
        assert im9.size == (800, 600) and im9.getpixel((463, 593)) == 0
        cfg_est_bak = s.CFG["noturno_estilo"]
        s.CFG["noturno_estilo"] = "relogio_escuro"
        im_esc = Image.open(io.BytesIO(s.render(agora, preview=True, topo=("Modo noturno", "PC ocioso"))))
        assert im_esc.size == (800, 600) and im_esc.getpixel((10, 10)) == 0
        s.CFG["noturno_estilo"] = cfg_est_bak

        # log do Kindle: sem controle, sem repetir, máx 300
        s.gravar_log_kindle(agora, "04 12:00:01 falha 1\x1b[0m")
        s.gravar_log_kindle(agora, "04 12:00:01 falha 1\x1b[0m")
        s.gravar_log_kindle(agora, "x" * 400)
        kl = (tmp_dir / "kindle.log").read_text(encoding="utf-8").splitlines()
        assert kl == ["2026-11-29 14:00:00 04 12:00:01 falha 1[0m", "2026-11-29 14:00:00 " + "x" * 300], kl

        # HTTP integration test em porta efêmera
        s.CFG.update({"token": "tok-teste-1234567890", "ical_url": "https://secreto/agenda.ics", "ical_extras": []})
        s.estado["clima_ts"] = datetime.now(s.TZ)
        s.estado["agenda_ts"] = datetime.now(s.TZ)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), s.Handler)
        t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
        t_srv.start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            def req(path, method="GET", body=None, tok="tok-teste-1234567890"):
                headers = {"X-Token": tok} if tok else {}
                data = json.dumps(body).encode() if body is not None else None
                if data is not None:
                    headers["Content-Type"] = "application/json"
                r = urllib.request.Request(base + path, data=data, headers=headers, method=method)
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, resp.read()

            # 403 sem token; /favicon.ico público
            fav_code, fav_bytes = req("/favicon.ico", tok="")
            assert fav_code == 200 and len(fav_bytes) > 0
            try:
                req("/api/status", tok="errado")
                raise AssertionError("esperava 403")
            except urllib.error.HTTPError as e:
                assert e.code == 403

            st_code, html = req("/status?t=tok-teste-1234567890", tok="")
            assert st_code == 200 and b"Kindle Painel" in html
            assert b"btn-acordar" in html and b"banner-pagina" in html and b"pc-box" in html and b"agentes-list" in html and b"extras-monitor" in html
            assert b"btn-fullscreen" in html and b"fotos-list" in html and b"kindle-diag-out" in html and b"cfg-rss" in html
            assert b"bt-battery-list" in html and b"Baterias sem fio" in html
            assert b'tarefas.join("\\n")' in html and b"split(/\\r?\\n/)" in html
            import re, shutil, subprocess
            node = shutil.which("node")
            if node:
                js_m = re.search(rb"<script>(.*)</script>", html, re.S)
                assert js_m is not None
                js_arq = tmp_dir / "status_check.js"
                js_arq.write_bytes(js_m.group(1))
                assert subprocess.run([node, "--check", str(js_arq)], check=False).returncode == 0
            _, js_bytes = req("/api/status")
            pv = json.loads(js_bytes)["pagina_versao"]
            html_st = web_status.render_status_html("x" * 16).decode()
            assert f"data.pagina_versao === {pv})" in html_st and "__PAGINA_VERSAO__" not in html_st
            js_txt = js_bytes.decode("utf-8")
            assert "tok-teste-1234567890" not in js_txt and "secreto/agenda.ics" not in js_txt
            dados_st = json.loads(js_txt)
            assert dados_st["tarefas"] == ["Pagar conta", "Revisar PR"]
            assert dados_st["pc"]["bluetooth_at"] == agora.isoformat()
            assert dados_st["pc"]["bluetooth"][0] == {"nome": "Fone", "pct": 65}

            _, sh_bytes = req("/painel.sh")
            assert b"\r" not in sh_bytes and b"escolher_servidor" in sh_bytes
            _, png1 = req("/painel.png?pagina=1")
            assert Image.open(io.BytesIO(png1)).size == (600, 800)
            _, png3 = req("/painel.png?pagina=3")
            assert Image.open(io.BytesIO(png3)).size == (600, 800)

            req("/event", "POST", {"tipo": "pomodoro", "minutos": 15, "texto": "Foco"})
            assert s.estado["recado"]["texto"] == "Foco"
            req("/event", "POST", {"tipo": "recado", "duracao": 0})
            assert s.estado["recado"] is None
            req("/api/noturno", "POST", {"pausado": True})
            assert s.estado["noturno_pausado"] is True
            req("/api/tarefas", "POST", {"tarefas": ["Nova tarefa 1", "Nova tarefa 2"]})
            assert s.ler_tarefas() == ["Nova tarefa 1", "Nova tarefa 2"]
            req("/api/config", "POST", {
                "pagina": 7, "apps_ignorados": ["Discord"], "noturno_inicio": "23:00", "noturno_fim": "07:00",
                "noturno_estilo": "relogio_escuro", "auto_musica": False,
                "sites_monitor": ["https://example.com"], "github_repos": ["walterfr/painel"],
                "regras_pagina": [{"apps": ["code"], "pagina": 7}], "auto_regras": True,
            })
            assert s.CFG["pagina"] == 7 and s.CFG["noturno_estilo"] == "relogio_escuro" and s.CFG["auto_musica"] is False
            assert s.CFG["sites_monitor"][0]["url"] == "https://example.com" and s.CFG["github_repos"] == ["walterfr/painel"]
            req("/event", "POST", {"tipo": "agente", "agente": "claude", "estado": "esperando", "projeto": "kindle", "mensagem": "Responder"})
            req("/api/push/deploy", "POST", {"texto": "Verde", "ttl": 300})
            _, st_ag = req("/api/status")
            st_ag_j = json.loads(st_ag)
            assert st_ag_j["alerta_agente"]["agente"] == "claude" and st_ag_j["valores"]["deploy"]["texto"] == "Verde"
            req("/event", "POST", {"tipo": "agente", "agente": "claude", "estado": "ocioso"})
            # checar_site contra servidor efêmero local
            assert monitores.checar_site(base + "/favicon.ico")["ok"] is True
            assert monitores.checar_site(base + "/nao-existe")["ok"] is False

            # limpar_pagina: Kindle trava na página 3, /api/config com rotativo agenda limpar_pagina e devolve passo=30
            s.estado["limpar_pagina"] = False
            _, pac_man = req("/pacote.tar?bateria=50&carregando=1&pagina=3")
            _, st_man = req("/api/status")
            assert json.loads(st_man)["kindle"]["pagina_manual"] == 3
            req("/api/config", "POST", {"rotativo": [3, 4], "rotativo_seg": 30})
            assert s.estado["limpar_pagina"] is True
            _, pac_rot = req("/pacote.tar?bateria=50&carregando=1&pagina=3")
            tr_rot = tarfile.open(fileobj=io.BytesIO(pac_rot))
            assert "limpar_pagina" in tr_rot.getnames()
            assert tr_rot.extractfile("passo").read() == b"30\n"
            assert s.estado["limpar_pagina"] is False
            assert s.estado["kindle"]["pagina_manual"] is None

            # fotos API: upload, listagem, fetch, mostrar, apagar + bloqueio de path traversal
            s.AQUI = tmp_dir
            up_buf = io.BytesIO(); Image.new("RGB", (100, 80), (10, 20, 30)).save(up_buf, "PNG")
            req("/api/fotos", "POST", {"nome": "teste_up.png", "dados_b64": base64.b64encode(up_buf.getvalue()).decode()})
            _, fl_b = req("/api/fotos")
            assert any(f["nome"] == "teste_up.png" for f in json.loads(fl_b)["fotos"])
            assert req("/fotos/teste_up.png")[0] == 200
            try:
                req("/fotos/..%2Fconfig.local.json")
                raise AssertionError("esperava 404 traversal")
            except urllib.error.HTTPError as e:
                assert e.code in (400, 404)
            req("/api/fotos/mostrar", "POST", {"nome": "teste_up.png"})
            assert s.estado["foto_fixa"]["nome"] == "teste_up.png"
            req("/api/fotos/apagar", "POST", {"nome": "teste_up.png"})
            assert s.estado["foto_fixa"] is None
            s.AQUI = aqui_orig

            # /api/config: novos campos (playlists, rss_urls, cotacoes, xkcd_ativo, relogio_modo)
            req("/api/config", "POST", {
                "playlists": [{"inicio": "08:00", "fim": "18:00", "paginas": [0, 7], "seg": 60}],
                "rss_urls": ["https://hnrss.org/frontpage"], "cotacoes": ["USD-BRL"],
                "xkcd_ativo": True, "relogio_modo": "simples",
            })
            assert s.CFG["cotacoes"] == ["USD-BRL"] and s.CFG["xkcd_ativo"] is True and s.CFG["relogio_modo"] == "simples"

            # /api/acordar: SSH ok (200) vs SSH indisponível (503, ou 200 agendado se limpar_pagina=True)
            ac_orig = s.acordar_kindle
            try:
                s.acordar_kindle = lambda ip=None, limpar_pagina=False: (True, "Kindle acordado e atualizando.")
                ac_code, ac_body = req("/api/acordar", "POST", {})
                assert ac_code == 200 and json.loads(ac_body)["acordou"] is True
                s.acordar_kindle = lambda ip=None, limpar_pagina=False: (False, "Kindle não respondeu via SSH.")
                try:
                    req("/api/acordar", "POST", {})
                    raise AssertionError("esperava 503")
                except urllib.error.HTTPError as e:
                    assert e.code == 503
                s.estado["limpar_pagina"] = False
                ac_l_code, ac_l_body = req("/api/acordar", "POST", {"limpar_pagina": True})
                ac_l_json = json.loads(ac_l_body)
                assert ac_l_code == 200 and ac_l_json["acordou"] is False and ac_l_json["limpar_pagina"] is True
                assert s.estado["limpar_pagina"] is True
            finally:
                s.acordar_kindle = ac_orig
        finally:
            srv.shutdown()
            srv.server_close()
    finally:
        s.AQUI = aqui_orig
        s.CFG.clear()
        s.CFG.update(cfg_orig)
        s.atualizar_tz()
        s.estado["recado"] = None
        s.estado["noturno_pausado"] = False
        s.estado["limpar_pagina"] = False
        s.estado["kindle"] = None
        s.estado["carregando"] = False
        s.estado["pc"] = None
        s.estado["agentes"] = None
        s.estado["alertas_agentes"] = {}
        s.estado["valores"] = {}
        s.estado["sites"] = None
        s.estado["github"] = None
        s.estado["janela_ativa"] = None
        s.estado["rss"] = []
        s.estado["neste_dia"] = []
        s.estado["cotacoes"] = []
        s.estado["tirinha"] = None
        s.estado["foto_fixa"] = None

print(f"pacote 30 min: {dt:.1f}s")
# GitHub: sequência (hoje zerado não quebra), recorde, semanas; página 8 desenha com e sem dados
import monitores
dias_gh = [(f"2026-12-{d:02d}", n) for d, n in zip(range(1, 18), [1,1,1,0,2,2,2,2,0,0,1,1,1,1,1,3,0])]
rg = monitores.resumir_contribuicoes(dias_gh, "2026-12-17")
assert (rg["sequencia"], rg["recorde"], rg["total"]) == (6, 6, 19), rg
assert (rg["semana"], rg["semana_ant"]) == (8, 8), rg
assert monitores.resumir_contribuicoes(dias_gh, "2026-12-16")["sequencia"] == 6
s.estado["contribuicoes"] = None
Image.open(io.BytesIO(s.render(agora, preview=True, pagina=8)))
s.estado["contribuicoes"] = {"login": "x", "dias": dias_gh}
s.estado["github"] = {"reviews": [], "ci_falhas": [], "repos": [], "ok": True}
sem_repos = s.render(agora, preview=True, pagina=8)
s.estado["github"]["repos"] = [{"repo": "a/b", "nome": "CI", "estado": "ok"}]
assert s.render(agora, preview=True, pagina=8) != sem_repos
s.estado["github"] = None
Image.open(io.BytesIO(s.render(agora, preview=True, pagina=8)))
s.estado["contribuicoes"] = None

# relógio ilustrado: período pelo sol do local, cena pelo código, todas desenham; sem clima volta ao simples
c_il = {"temp": 29.0, "desc": "Parcialmente nublado", "codigo": 2, "max": 31, "min": 24,
        "nascer_do_sol": "05:20", "por_do_sol": "17:30"}
def h_il(h, m=0): return agora.replace(hour=h, minute=m)
assert [s.periodo_do_dia(h_il(*x), c_il) for x in ((5, 19), (5, 20), (8, 20), (15, 59), (16, 0), (17, 30))] == \
    ["noite", "manha", "dia", "dia", "tarde", "noite"]
assert s.periodo_do_dia(h_il(12), {}) == "dia"  # sem horários do sol: 6h-18h
assert [s.cena_do_codigo(x) for x in (None, 0, 2, 3, 45, 61, 82, 95)] == \
    ["nublado", "sol", "parcial", "nublado", "neblina", "chuva", "chuva", "trovoada"]
clima_ant = s.estado["clima"]
for cod in (0, 2, 3, 45, 61, 95):
    for hh in (7, 12, 17, 22):
        s.estado["clima"] = {**c_il, "codigo": cod}
        im_il = Image.open(io.BytesIO(s.render(h_il(hh), preview=True, pagina=3)))
        assert im_il.size == (800, 600) and im_il.getpixel((2, 590)) == (0 if hh == 22 else 255)
        assert len(s._cena_clima(s.cena_do_codigo(cod), s.periodo_do_dia(h_il(hh), c_il)).getcolors()) <= 16
s.estado["clima"] = None
assert Image.open(io.BytesIO(s.render(h_il(22), preview=True, pagina=3))).getpixel((2, 300)) == 255
s.estado["clima"] = clima_ant

# fuzz de resiliência: todas as 10 páginas (0..9) com estado vazio e com lixo extremo
est_bak = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in s.estado.items()}
try:
    s.estado.update({"notificacoes": [], "musica": None, "musicas_recentes": [], "sensores": {}, "bateria": None,
                     "clima": None, "agenda": [], "agenda_conflitos": set(), "kindle": None, "recado": None,
                     "chamada": {"mic": [], "cam": [], "ativo": False}, "pc": None, "agentes": None,
                     "alertas_agentes": {}, "valores": {}, "sites": None, "github": None, "contribuicoes": None,
                     "rss": [], "neste_dia": [], "cotacoes": [], "tirinha": None, "foto_fixa": None})
    for p in s.PAGINAS:
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=p))).size == (800, 600), p
    s.estado.update({
        "rss": [{"titulo": "X" * 300, "fonte": "Y" * 80}] * 10,
        "neste_dia": [{"ano": -44, "texto": "Z" * 200}, {"ano": 1900, "texto": "z " * 100}] * 2,
        "cotacoes": [{"codigo": "BTC", "valor": 999999.99, "var_pct": -12.34}],
        "tirinha": {"num": 1, "rotulo": "T" * 100, "img_bytes": b"lixo-nao-png"},
        "valores": {f"k{i}": {"texto": "V" * 100, "ate": agora + timedelta(hours=1), "ts": agora} for i in range(5)},
        "notificacoes": [{"app": "A\nB", "titulo": "T" * 120, "texto": "X" * 300, "qtd": 9, "ts": agora}],
    })
    for p in s.PAGINAS:
        assert Image.open(io.BytesIO(s.render(agora, preview=True, pagina=p))).size == (800, 600), p
finally:
    s.estado.update(est_bak)

print("ok")
