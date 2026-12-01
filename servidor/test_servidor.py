"""Self-check: python test_servidor.py  (sem rede; gera preview.png)"""
from datetime import datetime, timedelta

import servidor as s

T = s.TZ
agora = datetime(2026, 11, 29, 14, 0, tzinfo=T)
m = 60

# intervalo
assert s.proxima_em(agora, None, [], []) == 30 * m
assert s.proxima_em(agora.replace(hour=3), None, [], []) == 60 * m
assert s.proxima_em(agora, {"tocando": True, "ts": agora}, [], []) == 5 * m
assert s.proxima_em(agora, {"tocando": False, "ts": agora}, [], []) == 30 * m
assert s.proxima_em(agora, None, [{"ts": agora - timedelta(minutes=10)}], []) == 5 * m
assert s.proxima_em(agora, None, [{"ts": agora - timedelta(minutes=40)}], []) == 30 * m
ev = [(agora + timedelta(minutes=12), "Reunião", False)]
assert s.proxima_em(agora, None, [], ev) == 2 * m  # acorda 10 min antes (aviso)
assert s.proxima_em(agora, None, [], [(agora + timedelta(minutes=7), "x", False)]) == 7 * m  # já no aviso
assert s.proxima_em(agora, None, [], [(agora + timedelta(hours=2), "x", False)]) == 30 * m
assert s.proxima_em(agora, None, [], [(agora + timedelta(seconds=5), "x", False)]) == 60  # piso
assert s.proxima_em(agora, None, [], [(agora, "Feriado", True)]) == 30 * m  # dia todo não acorda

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
from PIL import Image, ImageDraw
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
preto = lambda im: [y for y in range(190, 600) if im.getpixel((780, y)) == 0]  # fora das linhas (24..776)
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
assert "1700.reg" not in nomes and "1701.reg" in nomes and "1701.raw.gz" in nomes  # 1º quadro é inteiro
assert tar.extractfile("info").read() == b"1800 112917002026.40\n"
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
assert noite.getnames() == ["info", "offline.png", "noturno.png"]  # tela parada, sem quadros
Image.open(noite.extractfile("noturno.png")).rotate(-90, expand=True).save("preview_noturno.png")
print(f"pacote 30 min: {dt:.1f}s")
print("ok")
