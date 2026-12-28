"""Recursos extras exclusivos para Windows: detecção de chamada, ícone e bandeja."""

from __future__ import annotations

import csv
import ctypes
from ctypes import wintypes
import json
from datetime import datetime, timezone
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import threading

from PIL import Image, ImageDraw

_CONSENT_BASE = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"
)
_MIC_PATH = rf"{_CONSENT_BASE}\microphone"
_CAM_PATH = rf"{_CONSENT_BASE}\webcam"

_WM_NULL = 0x0000
_WM_DESTROY = 0x0002
_WM_CONTEXTMENU = 0x007B
_WM_TIMER = 0x0113
_WM_LBUTTONDBLCLK = 0x0203
_WM_RBUTTONUP = 0x0205
_WM_USER = 0x0400
_WM_TRAYICON = _WM_USER + 1

_NIM_ADD = 0x00000000
_NIM_MODIFY = 0x00000001
_NIM_DELETE = 0x00000002

_NIF_MESSAGE = 0x00000001
_NIF_ICON = 0x00000002
_NIF_TIP = 0x00000004

_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x00000010
_LR_DEFAULTSIZE = 0x00000040

_MF_STRING = 0x0000
_MF_GRAYED = 0x0001
_MF_SEPARATOR = 0x0800

_TPM_RIGHTBUTTON = 0x0002
_TPM_RETURNCMD = 0x0100

_TIMER_ID = 1
_TIMER_INTERVALO_MS = 15000

_ID_ABRIR_STATUS = 1001
_ID_ALTERNAR_NOTURNO = 1002
_ID_POMODORO_25 = 1003
_ID_LIMPAR_RECADO = 1004
_ID_ABRIR_PASTA = 1005
_ID_SAIR = 1006


def parsear_entradas_chamada(entradas, ignorados=()) -> list[str]:
    """Filtra entradas ativas de microfone/webcam e normaliza os nomes dos apps."""
    ign_set = {str(x).lower().strip() for x in (ignorados or ()) if str(x).strip()}
    vistos: set[str] = set()
    resultado: list[str] = []

    for raw_name, start_time, stop_time in entradas:
        if not isinstance(start_time, int) or isinstance(start_time, bool):
            continue
        if not isinstance(stop_time, int) or isinstance(stop_time, bool):
            continue
        if not (start_time > 0 and stop_time == 0):
            continue

        raw = str(raw_name).strip()
        if "#" in raw:
            nome = raw.split("#")[-1].strip()
        else:
            nome = raw.split("_", 1)[0].strip()
            for prefixo in ("Microsoft.", "Windows."):
                if nome.lower().startswith(prefixo.lower()):
                    nome = nome[len(prefixo) :]
                    break
        if nome.lower().endswith(".exe"):
            nome = nome[:-4]

        nome = nome.strip()
        if not nome:
            continue

        chave = nome.lower()
        if chave in ign_set or chave in vistos:
            continue
        vistos.add(chave)
        resultado.append(nome)

    return resultado


def _ler_qword(chave, nome_valor: str) -> int:
    """Lê um valor inteiro REG_QWORD do Registro; retorna 0 se ausente ou inválido."""
    import winreg

    try:
        valor, _ = winreg.QueryValueEx(chave, nome_valor)
    except OSError:
        return 0
    if isinstance(valor, int) and not isinstance(valor, bool):
        return valor
    return 0


def _ler_entradas_consent(caminho: str) -> list[tuple[str, int, int]]:
    """Lê subchaves diretas e de NonPackaged no ConsentStore do usuário atual."""
    import winreg

    entradas: list[tuple[str, int, int]] = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, caminho) as raiz:
            indice = 0
            while True:
                try:
                    subnome = winreg.EnumKey(raiz, indice)
                except OSError:
                    break
                indice += 1

                if subnome == "NonPackaged":
                    try:
                        with winreg.OpenKey(raiz, subnome) as np_chave:
                            np_idx = 0
                            while True:
                                try:
                                    app_nome = winreg.EnumKey(np_chave, np_idx)
                                except OSError:
                                    break
                                np_idx += 1
                                try:
                                    with winreg.OpenKey(np_chave, app_nome) as app_chave:
                                        entradas.append(
                                            (
                                                app_nome,
                                                _ler_qword(app_chave, "LastUsedTimeStart"),
                                                _ler_qword(app_chave, "LastUsedTimeStop"),
                                            )
                                        )
                                except OSError:
                                    continue
                    except OSError:
                        continue
                else:
                    try:
                        with winreg.OpenKey(raiz, subnome) as app_chave:
                            entradas.append(
                                (
                                    subnome,
                                    _ler_qword(app_chave, "LastUsedTimeStart"),
                                    _ler_qword(app_chave, "LastUsedTimeStop"),
                                )
                            )
                    except OSError:
                        continue
    except OSError:
        return []

    return entradas


def em_chamada(ignorados=()) -> dict:
    """Detecta uso ativo de microfone ou webcam via Registro do Windows."""
    if sys.platform != "win32":
        return {"mic": [], "cam": [], "ativo": False}

    mic = parsear_entradas_chamada(_ler_entradas_consent(_MIC_PATH), ignorados)
    cam = parsear_entradas_chamada(_ler_entradas_consent(_CAM_PATH), ignorados)
    return {"mic": mic, "cam": cam, "ativo": bool(mic or cam)}


def musica_do_titulo(titulo: str) -> dict | None:
    """Players que não aparecem no controle de mídia do Windows mostram a faixa no título da janela.
    VLC "Artista - Faixa - VLC media player"; Winamp "12. Artista - Faixa - Winamp [Paused]";
    foobar2000 "Artista - Faixa [foobar2000]". Parado (só o nome do player) -> None."""
    import re
    for sufixo, app in ((" - VLC media player", "VLC"), (" - Winamp", "Winamp"), (" [foobar2000]", "foobar2000")):
        i = titulo.rfind(sufixo)
        if i <= 0:
            continue
        resto = titulo[i + len(sufixo):]
        nome = re.sub(r"^\d+\.\s*", "", titulo[:i]) if app == "Winamp" else titulo[:i]
        artista, _, faixa = nome.partition(" - ")
        if not faixa:  # só o nome do arquivo/faixa
            artista, faixa = "", nome
        faixa = re.sub(r"\.(mp3|flac|m4a|ogg|opus|wav|wma|aac|mp4|mkv|avi|webm)$", "", faixa.strip(), flags=re.I)
        return {"titulo": faixa[:100], "artista": artista.strip()[:100], "album": "", "app": app,
                "tocando": "paus" not in resto.lower(), "pos": 0, "dur": 0, "pos_ts": None, "thumb": None}
    return None


def players_por_titulo() -> list[dict]:
    """Varre as janelas visíveis atrás de VLC/Winamp/foobar2000 tocando."""
    user32 = ctypes.windll.user32
    achados = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cada(hwnd, _):
        n = user32.GetWindowTextLengthW(hwnd)
        if n and user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            m = musica_do_titulo(buf.value)
            if m:
                achados.append(m)
        return True

    user32.EnumWindows(cada, 0)
    return achados


def criar_icone_ico(destino: Path) -> Path:
    """Gera um ícone .ico de Kindle minimalista se ainda não existir."""
    destino = Path(destino)
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.exists() and destino.stat().st_size > 0:
        return destino

    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Moldura do Kindle e tela e-ink
    draw.rounded_rectangle(
        (3, 1, 28, 30), radius=3, fill=(28, 30, 34, 255), outline=(64, 68, 74, 255)
    )
    draw.rectangle((6, 4, 25, 24), fill=(240, 239, 231, 255))

    # Relógio e linhas simuladas de texto
    draw.rectangle((8, 7, 17, 9), fill=(28, 30, 34, 255))
    draw.rectangle((8, 12, 23, 13), fill=(52, 56, 62, 255))
    draw.rectangle((8, 16, 21, 17), fill=(52, 56, 62, 255))
    draw.rectangle((8, 20, 19, 21), fill=(84, 88, 94, 255))
    draw.rectangle((15, 26, 16, 27), fill=(110, 114, 120, 255))

    img.save(destino, format="ICO", sizes=[(32, 32), (16, 16)])
    return destino


_WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
)


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", wintypes.BYTE * 8),
    ]


class _WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", _GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


def _configurar_win32():
    """Inicializa DLLs Win32 com argtypes e restype explícitos para 64 bits."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    user32.DefWindowProcW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.DefWindowProcW.restype = ctypes.c_ssize_t

    user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM

    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        wintypes.HMENU,
        wintypes.HINSTANCE,
        wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND

    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL

    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None

    user32.PostMessageW.argtypes = [
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    ]
    user32.PostMessageW.restype = wintypes.BOOL

    user32.GetMessageW.argtypes = [
        ctypes.POINTER(wintypes.MSG),
        wintypes.HWND,
        wintypes.UINT,
        wintypes.UINT,
    ]
    user32.GetMessageW.restype = wintypes.BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = ctypes.c_ssize_t

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU

    user32.AppendMenuW.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_size_t,
        wintypes.LPCWSTR,
    ]
    user32.AppendMenuW.restype = wintypes.BOOL

    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL

    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HWND,
        ctypes.c_void_p,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL

    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL

    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL

    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE

    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL

    user32.SetTimer.argtypes = [
        wintypes.HWND,
        ctypes.c_size_t,
        wintypes.UINT,
        ctypes.c_void_p,
    ]
    user32.SetTimer.restype = ctypes.c_size_t

    user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
    user32.KillTimer.restype = wintypes.BOOL

    shell32.Shell_NotifyIconW.argtypes = [
        wintypes.DWORD,
        ctypes.POINTER(_NOTIFYICONDATAW),
    ]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL

    return kernel32, user32, shell32


def _ler_resumo_seguro(obter_resumo) -> dict:
    """Normaliza o retorno de obter_resumo sem propagar exceções."""
    padrao = {
        "tooltip": "Kindle Painel",
        "noturno_pausado": False,
        "recado_ativo": False,
    }
    try:
        bruto = obter_resumo()
    except Exception:
        return padrao

    if isinstance(bruto, str):
        texto = bruto.strip() or padrao["tooltip"]
        return {**padrao, "tooltip": texto[:127]}
    if isinstance(bruto, dict):
        texto = str(bruto.get("tooltip") or padrao["tooltip"]).strip()
        return {
            "tooltip": (texto or padrao["tooltip"])[:127],
            "noturno_pausado": bool(bruto.get("noturno_pausado", False)),
            "recado_ativo": bool(bruto.get("recado_ativo", False)),
        }
    return padrao


def _chamar_callback(callbacks: dict, chave: str) -> None:
    """Executa um callback da bandeja com isolamento de exceções."""
    fn = (callbacks or {}).get(chave)
    if not callable(fn):
        return
    try:
        fn()
    except Exception as exc:
        print(f"[bandeja] erro ao executar '{chave}': {exc}")


def iniciar_bandeja(
    obter_resumo, callbacks: dict, icone_path: Path
) -> threading.Thread | None:
    """Inicia o ícone da bandeja Win32 em thread daemon; retorna None em falha."""
    if sys.platform != "win32":
        print("[bandeja] bandeja disponível apenas no Windows.")
        return None

    pronto = threading.Event()
    resultado = {"ok": False}

    def _executar():
        estado: dict = {
            "hwnd": None,
            "hicon": None,
            "nid_ativo": False,
            "encerrado": False,
        }
        try:
            kernel32, user32, shell32 = _configurar_win32()
            hinstance = kernel32.GetModuleHandleW(None)
            icone = criar_icone_ico(Path(icone_path))

            hicon = user32.LoadImageW(
                None,
                str(icone),
                _IMAGE_ICON,
                0,
                0,
                _LR_LOADFROMFILE | _LR_DEFAULTSIZE,
            )
            estado["hicon"] = hicon

            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.uID = 1

            def _limpar_recursos(hwnd_atual) -> None:
                if estado["encerrado"]:
                    return
                estado["encerrado"] = True
                if hwnd_atual:
                    user32.KillTimer(hwnd_atual, _TIMER_ID)
                if estado["nid_ativo"]:
                    shell32.Shell_NotifyIconW(_NIM_DELETE, ctypes.byref(nid))
                    estado["nid_ativo"] = False
                if estado["hicon"]:
                    user32.DestroyIcon(estado["hicon"])
                    estado["hicon"] = None

            def _mostrar_menu(hwnd_atual) -> None:
                resumo = _ler_resumo_seguro(obter_resumo)
                hmenu = user32.CreatePopupMenu()
                if not hmenu:
                    return
                cmd = 0
                try:
                    user32.AppendMenuW(
                        hmenu, _MF_GRAYED | _MF_STRING, 0, resumo["tooltip"]
                    )
                    user32.AppendMenuW(hmenu, _MF_SEPARATOR, 0, None)
                    user32.AppendMenuW(
                        hmenu, _MF_STRING, _ID_ABRIR_STATUS, "Abrir painel web"
                    )
                    rotulo_noturno = (
                        "Retomar modo noturno"
                        if resumo["noturno_pausado"]
                        else "Pausar modo noturno"
                    )
                    user32.AppendMenuW(
                        hmenu, _MF_STRING, _ID_ALTERNAR_NOTURNO, rotulo_noturno
                    )
                    user32.AppendMenuW(
                        hmenu, _MF_STRING, _ID_POMODORO_25, "Pomodoro 25 min"
                    )
                    user32.AppendMenuW(
                        hmenu, _MF_STRING, _ID_LIMPAR_RECADO, "Limpar recado/Pomodoro"
                    )
                    user32.AppendMenuW(
                        hmenu, _MF_STRING, _ID_ABRIR_PASTA, "Abrir pasta"
                    )
                    user32.AppendMenuW(hmenu, _MF_SEPARATOR, 0, None)
                    user32.AppendMenuW(hmenu, _MF_STRING, _ID_SAIR, "Sair")

                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    user32.SetForegroundWindow(hwnd_atual)
                    cmd = user32.TrackPopupMenu(
                        hmenu,
                        _TPM_RIGHTBUTTON | _TPM_RETURNCMD,
                        pt.x,
                        pt.y,
                        0,
                        hwnd_atual,
                        None,
                    )
                    user32.PostMessageW(hwnd_atual, _WM_NULL, 0, 0)
                finally:
                    user32.DestroyMenu(hmenu)

                acoes = {
                    _ID_ABRIR_STATUS: "abrir_status",
                    _ID_ALTERNAR_NOTURNO: "alternar_noturno",
                    _ID_POMODORO_25: "pomodoro_25",
                    _ID_LIMPAR_RECADO: "limpar_recado",
                    _ID_ABRIR_PASTA: "abrir_pasta",
                }
                if cmd in acoes:
                    _chamar_callback(callbacks, acoes[cmd])
                elif cmd == _ID_SAIR:
                    _limpar_recursos(hwnd_atual)
                    if estado["hwnd"]:
                        h = estado["hwnd"]
                        estado["hwnd"] = None
                        user32.DestroyWindow(h)
                    user32.PostQuitMessage(0)
                    _chamar_callback(callbacks, "sair")

            def _wndproc(hwnd_atual, msg, wparam, lparam):
                if msg == _WM_TRAYICON:
                    evento = lparam & 0xFFFF
                    if evento == _WM_LBUTTONDBLCLK:
                        _chamar_callback(callbacks, "abrir_status")
                        return 0
                    if evento in (_WM_RBUTTONUP, _WM_CONTEXTMENU):
                        _mostrar_menu(hwnd_atual)
                        return 0
                elif msg == _WM_TIMER and wparam == _TIMER_ID:
                    resumo = _ler_resumo_seguro(obter_resumo)
                    nid.uFlags = _NIF_TIP
                    nid.szTip = resumo["tooltip"][:127]
                    shell32.Shell_NotifyIconW(_NIM_MODIFY, ctypes.byref(nid))
                    return 0
                elif msg == _WM_DESTROY:
                    _limpar_recursos(hwnd_atual)
                    estado["hwnd"] = None
                    user32.PostQuitMessage(0)
                    return 0
                return user32.DefWindowProcW(hwnd_atual, msg, wparam, lparam)

            # Mantém referências vivas durante todo o loop de mensagens
            wndproc_cb = _WNDPROC(_wndproc)
            classe_nome = f"KindlePainelTray_{id(estado)}"
            wc = _WNDCLASSW()
            wc.lpfnWndProc = wndproc_cb
            wc.hInstance = hinstance
            wc.hIcon = hicon
            wc.lpszClassName = classe_nome

            if not user32.RegisterClassW(ctypes.byref(wc)):
                raise ctypes.WinError(ctypes.get_last_error())

            hwnd = user32.CreateWindowExW(
                0,
                classe_nome,
                "Kindle Painel",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinstance,
                None,
            )
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            estado["hwnd"] = hwnd

            resumo_inicial = _ler_resumo_seguro(obter_resumo)
            nid.hWnd = hwnd
            nid.uFlags = _NIF_MESSAGE | _NIF_ICON | _NIF_TIP
            nid.uCallbackMessage = _WM_TRAYICON
            nid.hIcon = hicon
            nid.szTip = resumo_inicial["tooltip"][:127]

            if not shell32.Shell_NotifyIconW(_NIM_ADD, ctypes.byref(nid)):
                raise ctypes.WinError(ctypes.get_last_error())
            estado["nid_ativo"] = True

            user32.SetTimer(hwnd, _TIMER_ID, _TIMER_INTERVALO_MS, None)

            resultado["ok"] = True
            pronto.set()

            msg = wintypes.MSG()
            while True:
                ret = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            _limpar_recursos(estado["hwnd"])
            # Referencia explícita após o loop para impedir GC prematuro
            _ = (wc, wndproc_cb, nid)
        except Exception as exc:
            print(f"[bandeja] falha ao iniciar ícone na bandeja: {exc}")
            _limpar_safe(estado)
            pronto.set()

    def _limpar_safe(estado: dict) -> None:
        try:
            _, user32, _ = _configurar_win32()
            if estado.get("hicon"):
                user32.DestroyIcon(estado["hicon"])
                estado["hicon"] = None
            if estado.get("hwnd"):
                user32.DestroyWindow(estado["hwnd"])
                estado["hwnd"] = None
        except Exception:
            pass

    thread = threading.Thread(
        target=_executar, name="KindlePainelBandeja", daemon=True
    )
    thread.start()
    pronto.wait(timeout=3.0)
    if not resultado["ok"]:
        return None
    return thread


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CPU_PREV: tuple[int, int, int] | None = None
_PING_HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,64}$")
_PING_TIME_RE = re.compile(r"(?:tempo|time)\s*([<=])\s*(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)
_PING_AVG_RE = re.compile(r"(?:M[eé]dia|Average)\s*=\s*(\d+(?:[.,]\d+)?)\s*ms", re.IGNORECASE)
_BT_SUFIXOS_RE = re.compile(
    r"\s*(?:Transporte de Avrcp|Avrcp Transport|Hands-Free(?:\s+AG Audio)?|Stereo|"
    r"Audio Sink|Perfil de .*?|Serviço de .*?|Low Energy|LE)\s*$",
    re.IGNORECASE,
)
_VPN_RE = re.compile(
    r"\b(?:vpn|wireguard|tailscale|zerotier|openvpn|wintun|tap-windows|"
    r"mullvad|proton(?:vpn)?|nordlynx|warp|anyconnect|globalprotect|fortinet|fortissl|ppp)\b",
    re.IGNORECASE,
)
_VM_RE = re.compile(r"\b(?:vmware|virtualbox|hyper-v|vethernet|loopback)\b", re.IGNORECASE)


class _FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]


class _MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [
        ("dwLength", wintypes.DWORD),
        ("dwMemoryLoad", wintypes.DWORD),
        ("ullTotalPhys", ctypes.c_uint64),
        ("ullAvailPhys", ctypes.c_uint64),
        ("ullTotalPageFile", ctypes.c_uint64),
        ("ullAvailPageFile", ctypes.c_uint64),
        ("ullTotalVirtual", ctypes.c_uint64),
        ("ullAvailVirtual", ctypes.c_uint64),
        ("ullAvailExtendedVirtual", ctypes.c_uint64),
    ]


def parsear_nvidia_smi(texto: str) -> dict | None:
    """Extrai uso, temperatura e VRAM de uma linha CSV do `nvidia-smi`."""
    if not texto or not texto.strip():
        return None
    linha = texto.strip().splitlines()[0]
    partes = [p.strip() for p in linha.split(",")]
    if len(partes) < 5:
        return None
    try:
        nome = partes[0].removeprefix("NVIDIA ").strip()[:40]
        uso = int(round(float(partes[1])))
        temp = int(round(float(partes[2])))
        vram_u = round(float(partes[3]) / 1024.0, 1)
        vram_t = round(float(partes[4]) / 1024.0, 1)
    except ValueError:
        return None
    return {
        "nome": nome,
        "uso": max(0, min(100, uso)),
        "temp": temp,
        "vram_usada_gb": vram_u,
        "vram_total_gb": vram_t,
    }


def parsear_bt_bateria(linhas: list[str]) -> list[dict]:
    """Lê linhas `Nome|pct`, limpa sufixos ruidosos do Windows e ordena pelo menor %."""
    vistos: dict[str, int] = {}
    for ln in linhas or ():
        s = str(ln).strip()
        if "|" not in s:
            continue
        bruto_nome, bruto_pct = s.rsplit("|", 1)
        try:
            pct = int(float(bruto_pct.strip().rstrip("%")))
        except ValueError:
            continue
        if not (0 <= pct <= 100):
            continue
        nome = bruto_nome.strip()
        for _ in range(2):
            nome = _BT_SUFIXOS_RE.sub("", nome).strip(" -·")
        nome = (nome or bruto_nome.strip())[:24]
        if nome not in vistos:
            vistos[nome] = pct
    itens = [{"nome": n, "pct": p} for n, p in vistos.items()]
    itens.sort(key=lambda x: (x["pct"], x["nome"]))
    return itens[:20]


def ler_batteryhub(caminho=None, agora: datetime | None = None, max_idade_s: int = 180):
    """Baterias do BatteryHub (github.com/krisgfx9/Wireless-Device-Battery-Monitor), que lê mouses,
    teclados e fones por receptor 2.4 GHz e Bluetooth. O app grava status.json a cada ~60 s e o
    apaga ao fechar; velho ou ausente = ([], None). Devolve ([{"nome", "pct"}], hora local ISO)."""
    caminho = Path(caminho) if caminho else Path(os.environ.get("LOCALAPPDATA", "")) / "WirelessBattery" / "status.json"
    try:
        doc = json.loads(caminho.read_text(encoding="utf-8-sig"))
        quando = datetime.fromisoformat(str(doc["updated"]).replace("Z", "+00:00"))
        devs = doc["devices"]
    except (OSError, ValueError, KeyError, TypeError):
        return [], None
    agora = agora or datetime.now(timezone.utc)
    if quando.tzinfo is None or not isinstance(devs, list) or abs((agora - quando).total_seconds()) > max_idade_s:
        return [], None
    itens = []
    for dv in devs:
        if not isinstance(dv, dict) or dv.get("connected") is False:
            continue
        pct, nome = dv.get("percent"), str(dv.get("name") or "").strip()[:24]
        if isinstance(pct, int) and not isinstance(pct, bool) and 0 <= pct <= 100 and nome:
            itens.append({"nome": nome, "pct": pct})
    itens.sort(key=lambda x: (x["pct"], x["nome"]))
    return itens[:20], quando.astimezone().isoformat(timespec="seconds")


def parsear_vpn_ativos(adaptadores: list[tuple[str, str]]) -> list[str]:
    """Detecta VPNs ativas a partir de `(nome, descricao)` ignorando adaptadores virtuais locais."""
    ativos: list[str] = []
    vistos: set[str] = set()
    for nome, desc in adaptadores or ():
        n = str(nome or "").strip()
        d = str(desc or "").strip()
        junto = f"{n} {d}"
        if not junto.strip() or _VM_RE.search(junto):
            continue
        if _VPN_RE.search(junto):
            rotulo = (n or d)[:24]
            chave = rotulo.lower()
            if chave not in vistos:
                vistos.add(chave)
                ativos.append(rotulo)
    return ativos


def ler_disco(caminho=None) -> dict | None:
    """Lê uso de disco do volume alvo e retorna uso %, livre e total em GB."""
    alvo = caminho or (
        (os.environ.get("SystemDrive", "C:") + "\\")
        if sys.platform == "win32"
        else "/"
    )
    try:
        total, used, free = shutil.disk_usage(alvo)
    except OSError:
        return None
    if total <= 0:
        return None
    drive = str(alvo).rstrip("\\/") or str(alvo)
    return {
        "drive": drive,
        "usado_pct": max(0, min(100, int(round(used * 100.0 / total)))),
        "livre_gb": round(free / (1024**3), 1),
        "total_gb": round(total / (1024**3), 1),
    }


def parsear_ping_ms(saida: str) -> int | None:
    """Extrai latência em ms de saída do ping (Windows PT-BR/EN e Unix)."""
    if not saida:
        return None
    m = _PING_TIME_RE.search(saida)
    if m:
        op, val = m.group(1), float(m.group(2).replace(",", "."))
        if op == "<" and val <= 1.0:
            return 1
        return int(round(val))
    m = _PING_AVG_RE.search(saida)
    if m:
        return int(round(float(m.group(1).replace(",", "."))))
    return None


def _decodificar_cmd(raw: bytes | str | None) -> str:
    """Decodifica stdout de ferramentas Windows sem falhar em bytes OEM (cp850/cp1252)."""
    if isinstance(raw, str):
        return raw
    if not raw:
        return ""
    for enc in ("utf-8", "cp850", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def ler_ping(host: str = "1.1.1.1") -> dict:
    """Executa 1 pacote ping para medir latência sem abrir janela de console."""
    if not isinstance(host, str) or host.startswith("-") or not _PING_HOST_RE.match(host):
        return {"ok": False, "ms": None, "host": str(host or "")[:64]}
    cmd = [
        "ping",
        "-n" if sys.platform == "win32" else "-c",
        "1",
        "-w" if sys.platform == "win32" else "-W",
        "2000" if sys.platform == "win32" else "2",
        host,
    ]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            timeout=4,
            creationflags=_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError):
        return {"ok": False, "ms": None, "host": host}
    ms = parsear_ping_ms(_decodificar_cmd(res.stdout))
    return {"ok": res.returncode == 0 and ms is not None, "ms": ms, "host": host}


def parsear_app_janela(titulo: str, exe: str = "") -> str:
    """Normaliza o nome do app ativo a partir do executável ou título da janela."""
    caminho = str(exe or "").strip()
    if caminho:
        nome = re.split(r"[\\/]", caminho)[-1].strip()
        if nome.lower().endswith(".exe"):
            nome = nome[:-4]
        if nome:
            return nome.lower()
    return re.sub(r"\s+", " ", str(titulo or "")).strip().lower()


def janela_ativa() -> dict:
    """Retorna executável e título da janela em primeiro plano no Windows."""
    if sys.platform != "win32":
        return {"exe": "", "titulo": ""}
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return {"exe": "", "titulo": ""}

        n = user32.GetWindowTextLengthW(hwnd)
        titulo = ""
        if n > 0:
            buf_t = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf_t, n + 1)
            titulo = buf_t.value

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe_path = ""
        if pid.value:
            hproc = kernel32.OpenProcess(0x1000, False, pid.value)
            if hproc:
                try:
                    buf_e = ctypes.create_unicode_buffer(1024)
                    tam = wintypes.DWORD(len(buf_e))
                    if kernel32.QueryFullProcessImageNameW(hproc, 0, buf_e, ctypes.byref(tam)):
                        exe_path = buf_e.value
                finally:
                    kernel32.CloseHandle(hproc)

        return {"exe": parsear_app_janela(titulo, exe_path), "titulo": titulo[:80]}
    except Exception:
        return {"exe": "", "titulo": ""}


def ler_cpu_ram_gpu() -> dict:
    """Lê CPU %, RAM usada/total, GPU NVIDIA e disco local via Win32/nvidia-smi."""
    global _CPU_PREV
    cpu: float | None = None
    ram_pct: int | None = None
    ram_usada_gb: float | None = None
    ram_total_gb: float | None = None

    if sys.platform == "win32":
        k32 = ctypes.windll.kernel32
        ft_to_int = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
        idle, kern, user = _FILETIME(), _FILETIME(), _FILETIME()
        if k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
            cur = (ft_to_int(idle), ft_to_int(kern), ft_to_int(user))
            if _CPU_PREV is not None:
                di = cur[0] - _CPU_PREV[0]
                dt = (cur[1] - _CPU_PREV[1]) + (cur[2] - _CPU_PREV[2])
                if dt > 0:
                    cpu = round(max(0.0, min(100.0, (dt - di) * 100.0 / dt)), 1)
            _CPU_PREV = cur

        mem = _MEMORYSTATUSEX(dwLength=ctypes.sizeof(_MEMORYSTATUSEX))
        if k32.GlobalMemoryStatusEx(ctypes.byref(mem)) and mem.ullTotalPhys > 0:
            total = mem.ullTotalPhys / (1024**3)
            usada = (mem.ullTotalPhys - mem.ullAvailPhys) / (1024**3)
            ram_pct = int(mem.dwMemoryLoad)
            ram_usada_gb = round(usada, 1)
            ram_total_gb = round(total, 1)

    gpu = None
    nv_bin = shutil.which("nvidia-smi")
    if nv_bin:
        try:
            res = subprocess.run(
                [nv_bin, "--query-gpu=name,utilization.gpu,temperature.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, encoding="utf-8", errors="replace", timeout=3, creationflags=_NO_WINDOW,
            )
            if res.returncode == 0:
                gpu = parsear_nvidia_smi(res.stdout)
        except (subprocess.TimeoutExpired, OSError):
            pass

    return {
        "cpu": cpu,
        "ram_pct": ram_pct,
        "ram_usada_gb": ram_usada_gb,
        "ram_total_gb": ram_total_gb,
        "gpu": gpu,
        "disco": ler_disco(),
    }


def parsear_tasklist(saida: str, n: int = 3) -> list[dict]:
    """CSV do `tasklist` -> os n programas com mais memória [{"nome", "gb"}], somando os processos de cada um."""
    soma: dict[str, int] = {}
    for ln in csv.reader(saida.splitlines()):
        if len(ln) < 5:
            continue
        nome = ln[0].removesuffix(".exe").strip()
        if nome.lower() in ("", "svchost", "memory compression", "system", "secure system", "registry"):
            continue  # do Windows: não dá para fechar
        soma[nome] = soma.get(nome, 0) + int("0" + re.sub(r"\D", "", ln[4]))  # "123.456 K" ou "123,456 K"
    maiores = sorted(soma.items(), key=lambda kv: -kv[1])[:n]
    return [{"nome": nome[:16], "gb": round(kb / 1024**2, 1)} for nome, kb in maiores if kb]


def ler_pesados() -> list[dict]:
    try:
        res = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, timeout=6, creationflags=_NO_WINDOW)
    except (subprocess.TimeoutExpired, OSError):
        return []
    return parsear_tasklist(_decodificar_cmd(res.stdout))


def ler_bt_e_vpn() -> dict:
    """Consulta bateria Bluetooth (PnP) e VPNs conectadas via PowerShell leve."""
    if sys.platform != "win32":
        return {"bluetooth": [], "vpn": []}
    ps = shutil.which("powershell.exe") or shutil.which("powershell")
    if not ps:
        return {"bluetooth": [], "vpn": []}
    script = (
        "$ErrorActionPreference='SilentlyContinue';"
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        "Get-PnpDevice -Class Bluetooth -Status OK | ForEach-Object {"
        "$p=Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName '{104EA319-6EE2-4701-BD47-8DDBF425BBE5} 2';"
        "if($p -and $p.Data -ne $null){Write-Output ('BT|'+$_.FriendlyName+'|'+$p.Data)}};"
        "Get-NetAdapter | Where-Object {$_.Status -eq 'Up'} | ForEach-Object {"
        "Write-Output ('NET|'+$_.Name+'|'+$_.InterfaceDescription)};"
        "Get-VpnConnection | Where-Object {$_.ConnectionStatus -eq 'Connected'} | ForEach-Object {"
        "Write-Output ('VPN|'+$_.Name)}"
    )
    try:
        res = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=6, creationflags=_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError):
        return {"bluetooth": [], "vpn": []}
    saida = _decodificar_cmd(res.stdout)
    if res.returncode != 0 and not saida:
        return {"bluetooth": [], "vpn": []}

    bt_linhas: list[str] = []
    adaptadores: list[tuple[str, str]] = []
    vpns_win: list[str] = []
    for ln in saida.splitlines():
        if ln.startswith("BT|"):
            bt_linhas.append(ln[3:])
        elif ln.startswith("NET|"):
            partes = ln[4:].split("|", 1)
            if len(partes) == 2:
                adaptadores.append((partes[0], partes[1]))
        elif ln.startswith("VPN|"):
            v = ln[4:].strip()[:24]
            if v:
                vpns_win.append(v)
    vpns = list(dict.fromkeys(vpns_win + parsear_vpn_ativos(adaptadores)))
    return {"bluetooth": parsear_bt_bateria(bt_linhas), "vpn": vpns}


def ler_saude_pc(anterior: dict | None = None, ler_lento: bool = False) -> dict:
    """Combina métricas rápidas (CPU/RAM/GPU/disco) com lentas (BT/VPN/ping a cada ~60 s)."""
    dados = ler_cpu_ram_gpu()
    if ler_lento or not isinstance(anterior, dict):
        lento = ler_bt_e_vpn()
        bluetooth_at = datetime.now().astimezone().isoformat(timespec="seconds")
        ping = ler_ping()
        pesados = ler_pesados()
    else:
        lento = {
            "bluetooth": list(anterior.get("bluetooth") or []),
            "vpn": list(anterior.get("vpn") or []),
        }
        bluetooth_at = anterior.get("bluetooth_at")
        ping = anterior.get("ping")
        pesados = list(anterior.get("pesados") or [])
    hub, hub_at = ler_batteryhub()  # arquivo pequeno: lido a cada coleta, sem esperar o lento
    if hub:
        nomes = {b["nome"] for b in hub}
        lento["bluetooth"] = sorted(hub + [b for b in lento["bluetooth"] if b["nome"] not in nomes],
                                    key=lambda x: (x["pct"], x["nome"]))[:20]
        bluetooth_at = hub_at
    dados["bluetooth"] = lento["bluetooth"]
    dados["bluetooth_at"] = bluetooth_at
    dados["vpn"] = lento["vpn"]
    dados["ping"] = ping
    dados["pesados"] = pesados
    return dados
