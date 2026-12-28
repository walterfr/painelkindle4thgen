"""Artes da tela de foco (Pomodoro): foguete da Terra à Lua e a chegada, só com Pillow.

Desenhadas no triplo do tamanho e reduzidas (bordas lisas), em 16 cinzas do e-ink."""

import functools
import math
import random

from PIL import Image, ImageChops, ImageDraw

LARG, ALT = 800, 600
E = 3  # escala do desenho antes de reduzir
TERRA, LUA = (95, 640, 235), (668, 158, 104)  # centro e raio
CAMINHO = ((205, 410), (300, 190), (548, 200))  # curva de Bézier: saída, controle, chegada


def _pt(p):
    """Ponto da rota (p de 0 a 1) e ângulo do foguete (0 = para cima, horário)."""
    (x0, y0), (x1, y1), (x2, y2) = CAMINHO
    q = 1 - p
    x, y = q * q * x0 + 2 * q * p * x1 + p * p * x2, q * q * y0 + 2 * q * p * y1 + p * p * y2
    dx, dy = q * (x1 - x0) + p * (x2 - x1), q * (y1 - y0) + p * (y2 - y1)
    return x, y, math.degrees(math.atan2(dx, -dy))


def _disco(d, x, y, r, **k):
    d.ellipse(((x - r) * E, (y - r) * E, (x + r) * E, (y + r) * E), **k)


def _elipse(d, x, y, rx, ry, **k):
    d.ellipse(((x - rx) * E, (y - ry) * E, (x + rx) * E, (y + ry) * E), **k)


def _pol(d, pts, **k):
    d.polygon([(x * E, y * E) for x, y in pts], **k)


def _reduzir(img):
    return img.resize((img.width // E, img.height // E), Image.LANCZOS).point(lambda v: round(v / 17) * 17)


def _suave(pts):
    """Arredonda os cantos de um polígono (corte de cantos de Chaikin)."""
    for _ in range(3):
        pts = [((3 * a[0] + b[0]) / 4, (3 * a[1] + b[1]) / 4) if k else ((a[0] + 3 * b[0]) / 4, (a[1] + 3 * b[1]) / 4)
               for a, b in zip(pts, pts[1:] + pts[:1]) for k in (1, 0)]
    return pts


def _estrelas(d, semente, n, y_max, livres):
    """livres: retângulos (x0, y0, x1, y1) de texto, onde estrela pareceria sujeira."""
    rnd = random.Random(semente)  # fixo: o céu não muda de um minuto para o outro
    ocupado = lambda x, y: any(a <= x <= c and b <= y <= e for a, b, c, e in livres)
    for _ in range(n):
        x, y, r = rnd.uniform(5, LARG - 5), rnd.uniform(5, y_max), rnd.choice((0.9, 1.2, 1.6))
        cor = rnd.choice((150, 200, 255))
        if not ocupado(x, y):
            _disco(d, x, y, r, fill=cor)
    for _ in range(5):  # brilhos de quatro pontas
        x, y, r = rnd.uniform(20, LARG - 20), rnd.uniform(20, y_max), rnd.uniform(5, 8)
        if not ocupado(x, y):
            _pol(d, [(x, y - r), (x + 1.3, y - 1.3), (x + r, y), (x + 1.3, y + 1.3),
                     (x, y + r), (x - 1.3, y + 1.3), (x - r, y), (x - 1.3, y - 1.3)], fill=255)


def _colar_disco(img, x, y, r, pintar):
    """Desenha com pintar(d) só dentro do disco."""
    camada, masc = img.copy(), Image.new("L", img.size, 0)
    pintar(ImageDraw.Draw(camada))
    _disco(ImageDraw.Draw(masc), x, y, r, fill=255)
    img.paste(camada, (0, 0), masc)


def _terra(img, cx, cy, r, sobe=0):
    """sobe: desloca os continentes para baixo quando o disco aparece inteiro (fração do raio)."""
    cy_disco = cy

    def pintar(d):
        _disco(d, cx, cy_disco, r, fill=119)
        k, cy = r / 235, cy_disco + sobe * r
        # América do Sul e África estilizadas, no alto do disco (a parte que aparece)
        for forma in (((-90, -205), (-45, -222), (-8, -205), (22, -178), (12, -140), (-14, -105), (-30, -50), (-52, -60), (-66, -120), (-96, -160)),
                      ((88, -205), (130, -185), (150, -140), (190, -110), (170, -60), (150, 0), (120, -20), (112, -80), (78, -110), (66, -160))):
            _pol(d, _suave([(cx + x * k, cy + y * k) for x, y in forma]), fill=221)
        for x, y, w in ((-150, -140, 60), (30, -215, 55), (60, -95, 50), (-120, -95, 45)):  # nuvens
            d.rounded_rectangle(((cx + x * k) * E, (cy + y * k) * E, (cx + (x + w) * k) * E, (cy + (y + 9) * k) * E),
                                round(4 * k * E), fill=255)
    _disco(ImageDraw.Draw(img), cx, cy, r + 7 * r / 235, fill=68)  # atmosfera
    _colar_disco(img, cx, cy, r, pintar)


CRATERAS = ((-38, -42, 19), (28, -58, 12), (44, -8, 22), (-12, 4, 13), (-62, 12, 12), (-30, 50, 20),
            (22, 40, 11), (62, 38, 9), (6, -82, 8), (4, 76, 9), (-72, -22, 7))


def _lua(img, cx, cy, r):
    def pintar(d):
        _disco(d, cx, cy, r, fill=170)
        _disco(d, cx - r * 0.12, cy - r * 0.08, r * 0.98, fill=238)  # sombra fina à direita
        for x, y, c in CRATERAS:
            x, y, c = cx + x * r / 100, cy + y * r / 100, c * r / 100
            _disco(d, x, y, c, fill=136)
            _disco(d, x + c * 0.14, y + c * 0.16, c * 0.84, fill=204)
    _colar_disco(img, cx, cy, r, pintar)


def _foguete(chama=None, pernas=False):
    """Foguete de pé em 120x220 (vezes E), centro do corpo em (60, 90). chama: 0, 1 ou None (desligado)."""
    img = Image.new("LA", (120 * E, 220 * E), (0, 0))
    d = ImageDraw.Draw(img)
    c = lambda v: (v, 255)
    if chama is not None:
        f = 1.0 if chama else 0.8
        _pol(d, [(44, 146), (38, 146 + 26 * f), (50, 146 + 40 * f), (60, 146 + 66 * f), (70, 146 + 40 * f), (82, 146 + 26 * f), (76, 146)], fill=c(153))
        _pol(d, [(50, 146), (48, 146 + 18 * f), (60, 146 + 42 * f), (72, 146 + 18 * f), (70, 146)], fill=c(255))
    if pernas:
        for s in (-1, 1):
            d.line([((60 + s * x) * E, y * E) for x, y in ((20, 128), (42, 170))], fill=c(204), width=5 * E)
            _pol(d, [(60 + s * 32, 168), (60 + s * 52, 168), (60 + s * 52, 174), (60 + s * 32, 174)], fill=c(255))
    for s in (-1, 1):  # aletas
        _pol(d, [(60 + s * 22, 92), (60 + s * 46, 126), (60 + s * 46, 156), (60 + s * 18, 138)], fill=c(119), outline=c(255), width=2 * E)
    _pol(d, [(46, 136), (74, 136), (79, 149), (41, 149)], fill=c(102))  # bocal
    lado = [(26 * math.sin(math.pi * (0.78 * i / 40)) ** 0.75, 8 + 130 * i / 40) for i in range(41)]
    corpo = [(60 - x, y) for x, y in lado] + [(60 + x, y) for x, y in reversed(lado)]
    _pol(d, corpo, fill=c(255))
    # bico, faixa e sombra do lado direito, recortados pelo corpo
    masc = Image.new("L", img.size, 0)
    _pol(ImageDraw.Draw(masc), corpo, fill=255)
    det = Image.new("L", img.size, 255)
    dd = ImageDraw.Draw(det)
    dd.rectangle((74 * E, 0, 120 * E, 220 * E), fill=204)
    dd.rectangle((0, 0, 120 * E, 42 * E), fill=119)
    dd.rectangle((0, 42 * E, 120 * E, 45 * E), fill=0)
    dd.rectangle((0, 112 * E, 120 * E, 122 * E), fill=119)
    img.paste(det.convert("LA"), (0, 0), masc)
    d = ImageDraw.Draw(img)
    _disco(d, 60, 74, 16, fill=c(85))
    _disco(d, 60, 74, 12, fill=c(0))
    d.arc((52 * E, 66 * E, 68 * E, 82 * E), 190, 260, fill=c(255), width=2 * E)
    _pol(d, [(57, 118), (63, 118), (63, 152), (57, 152)], fill=c(170))  # aleta de frente
    return img


@functools.lru_cache(maxsize=1)
def _ceu():
    """Fundo da viagem: estrelas, Terra, Lua e a rota tracejada (no triplo do tamanho)."""
    img = Image.new("L", (LARG * E, ALT * E), 0)
    d = ImageDraw.Draw(img)
    _estrelas(d, 11, 90, 590, ((20, 10, 470, 110), (400, 350, 800, 600)))
    _terra(img, *TERRA)
    _lua(img, *LUA)
    for i in range(41):
        x, y, _ = _pt(i / 40)
        _disco(d, x, y, 1.8, fill=136)
    return img


@functools.lru_cache(maxsize=128)
def viagem(p, chama=0):
    """Tela 800x600 com o foguete na fração p (0 a 1) do caminho."""
    p = min(1.0, max(0.0, p))
    img = _ceu().copy()
    d = ImageDraw.Draw(img)
    for i in range(5):  # fumaça que ficou para trás
        q = p - 0.16 - 0.055 * i
        if q > 0:
            x, y, _ = _pt(q)
            _disco(d, x, y, 9 - 1.4 * i, fill=(187, 153, 119, 102, 85)[i])
    x, y, ang = _pt(p)
    f = _foguete(chama)
    quadro = Image.new("LA", (240 * E, 240 * E), (0, 0))  # centro do corpo no meio: gira em torno dele
    quadro.paste(f, (60 * E, 30 * E))
    quadro = quadro.rotate(-ang, resample=Image.BICUBIC).resize((204 * E, 204 * E), Image.LANCZOS)
    img.paste(quadro.getchannel(0), (round((x - 102) * E), round((y - 102) * E)), quadro.getchannel(1))
    return _reduzir(img)


@functools.lru_cache(maxsize=1)
def chegada():
    """Tela 800x600 da pausa: foguete pousado, astronauta com a bandeira e a Terra no céu."""
    img = Image.new("L", (LARG * E, ALT * E), 0)
    d = ImageDraw.Draw(img)
    _estrelas(d, 5, 80, 400, ((20, 10, 390, 390),))
    _terra(img, 610, 96, 48, sobe=0.45)
    # chão da Lua
    _elipse(d, 400, 900, 760, 470, fill=238)
    for x, y, rx, ry in ((70, 520, 46, 11), (250, 566, 60, 13), (330, 492, 30, 7), (742, 556, 44, 11), (560, 580, 34, 8)):
        _elipse(d, x, y, rx, ry, fill=153)
        _elipse(d, x + 2, y + 3, rx * 0.88, ry * 0.75, fill=204)
    # foguete pousado
    _elipse(d, 642, 482, 70, 10, fill=136)
    f = _foguete(pernas=True).resize((round(120 * 1.35) * E, round(220 * 1.35) * E), Image.LANCZOS)
    img.paste(f.getchannel(0), ((642 - 81) * E, (480 - round(174 * 1.35)) * E), f.getchannel(1))
    # bandeira
    _elipse(d, 476, 487, 18, 4, fill=136)
    d.rectangle((474 * E, 352 * E, 478 * E, 486 * E), fill=170)
    d.rectangle((478 * E, 354 * E, 548 * E, 402 * E), fill=102, outline=255, width=2 * E)
    _pol(d, [(484, 378), (513, 359), (542, 378), (513, 397)], fill=221)
    _disco(d, 513, 378, 9, fill=51)
    # astronauta acenando
    ax, ay = 418, 486
    _elipse(d, ax, ay, 30, 5, fill=136)
    cont = dict(outline=0, width=2 * E)
    d.rounded_rectangle(((ax - 25) * E, (ay - 72) * E, (ax + 25) * E, (ay - 28) * E), 7 * E, fill=153, **cont)  # mochila
    for s in (-1, 1):  # pernas
        d.rounded_rectangle(((ax + s * 9 - 8) * E, (ay - 32) * E, (ax + s * 9 + 8) * E, (ay + 2) * E), 5 * E, fill=255, **cont)
    for a, b in (((ax + 14, ay - 58), (ax + 54, ay - 72)), ((ax - 14, ay - 58), (ax - 38, ay - 92))):  # braços: bandeira e aceno
        d.line((a[0] * E, a[1] * E, b[0] * E, b[1] * E), fill=0, width=17 * E)
        _disco(d, *b, 8.5, fill=0)
        d.line((a[0] * E, a[1] * E, b[0] * E, b[1] * E), fill=255, width=13 * E)
        _disco(d, *b, 6.5, fill=255)
    d.rounded_rectangle(((ax - 18) * E, (ay - 70) * E, (ax + 18) * E, (ay - 24) * E), 9 * E, fill=255, **cont)  # tronco
    d.rectangle(((ax - 9) * E, (ay - 52) * E, (ax + 9) * E, (ay - 40) * E), fill=136)
    _disco(d, ax, ay - 86, 22, fill=255, **cont)
    d.rounded_rectangle(((ax - 14) * E, (ay - 97) * E, (ax + 16) * E, (ay - 76) * E), 10 * E, fill=34)
    d.arc(((ax - 10) * E, (ay - 94) * E, (ax + 6) * E, (ay - 80) * E), 185, 265, fill=255, width=2 * E)
    return _reduzir(img)


@functools.lru_cache(maxsize=4)
def estrela(cheia, lado=30):
    """Marca de progresso: estrela branca cheia ou só o contorno (máscara L)."""
    m = Image.new("L", (lado * E, lado * E), 0)
    r = lado / 2
    forma = lambda k: [(r + (r - 1) * k * (1 if i % 2 == 0 else 0.45) * math.sin(i * math.pi / 5),
                        r - (r - 1) * k * (1 if i % 2 == 0 else 0.45) * math.cos(i * math.pi / 5)) for i in range(10)]
    _pol(ImageDraw.Draw(m), forma(1), fill=255)
    if not cheia:
        dentro = Image.new("L", m.size, 0)
        _pol(ImageDraw.Draw(dentro), forma(0.72), fill=255)
        m = ImageChops.subtract(m, dentro)
    return _reduzir(m)


@functools.lru_cache(maxsize=4)
def lua_mini(cheia, lado=34):
    """Marca de um foco completo: Lua pequena, ou só o contorno."""
    img = Image.new("L", (lado * E, lado * E), 0)
    if cheia:
        _lua(img, lado / 2, lado / 2, lado / 2 - 1)
    else:
        _disco(ImageDraw.Draw(img), lado / 2, lado / 2, lado / 2 - 1, outline=136, width=2 * E)
    return _reduzir(img)
