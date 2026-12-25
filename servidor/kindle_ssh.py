"""Operações remotas no Kindle via SSH (diagnóstico, OTA e reinício) em stdlib."""

from __future__ import annotations

import ipaddress
import shutil
import subprocess
from pathlib import Path

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_ACOES_VALIDAS = ("ota", "reiniciar_painel", "reiniciar_kindle")

_COMANDOS_ACAO = {
    "ota": (
        'rm -f /tmp/ota.tentou; : > /tmp/painel.agora; '
        'p=$(cat /tmp/painel.sleep 2>/dev/null); '
        '[ -n "$p" ] && kill "$p" 2>/dev/null; true'
    ),
    "reiniciar_painel": (
        ': > /tmp/PARAR; p=$(cat /tmp/painel.sleep 2>/dev/null); '
        '[ -n "$p" ] && kill "$p" 2>/dev/null; sleep 2; '
        'rm -f /tmp/PARAR 2>/dev/null; rmdir /tmp/painel.lock 2>/dev/null; '
        '/sbin/start-stop-daemon -S -b -x /bin/sh -- /mnt/us/painel/painel.sh; true'
    ),
    "reiniciar_kindle": "sync; /sbin/reboot",
}

_CMD_DIAGNOSTICO = (
    'echo "MD5=$(md5sum /mnt/us/painel/painel.sh 2>/dev/null | awk \'{print $1}\')"; '
    'echo "BAT=$(cat /sys/devices/system/yoshi_battery/yoshi_battery0/battery_capacity 2>/dev/null | tr -d \'\\r\\n\')"; '
    'echo "MV=$(cat /sys/devices/system/yoshi_battery/yoshi_battery0/battery_voltage 2>/dev/null | tr -d \'\\r\\n\')"; '
    'echo "PAG=$(cat /tmp/painel.pagina 2>/dev/null | tr -d \'\\r\\n\')"; '
    'echo "PASSO=$(cat /tmp/painel/passo 2>/dev/null | tr -d \'\\r\\n\')"; '
    'w=$(cat /tmp/painel.wfk 2>/dev/null | tr -d \'\\r\\n\'); '
    '[ -n "$w" ] && [ -d "/proc/$w" ] || w=""; '
    'echo "WFK=$w"; '
    'echo "LOG_START"; '
    'tail -n 10 /mnt/us/painel/log.txt 2>/dev/null'
)


def _ssh_base(ip, chave, known_hosts) -> list[str] | None:
    """Valida parâmetros e monta o prefixo do comando `ssh` não interativo."""
    try:
        addr_obj = ipaddress.ip_address(str(ip or "").strip())
    except ValueError:
        return None
    if addr_obj.is_unspecified or addr_obj.is_multicast or addr_obj.is_loopback:
        return None
    addr = str(addr_obj)

    ssh_bin = shutil.which("ssh")
    if not ssh_bin or not chave:
        return None
    chave_path = Path(chave)
    if not chave_path.is_file():
        return None

    return [
        ssh_bin,
        "-i",
        str(chave_path),
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o",
        "HostKeyAlgorithms=+ssh-rsa",
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f'UserKnownHostsFile="{known_hosts}"',
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=4",
        f"root@{addr}",
    ]


def executar_ssh(ip, chave, known_hosts, cmd: str, timeout: int = 8) -> tuple[bool, str, str]:
    """Executa comando remoto no Kindle via SSH sem lançar exceções de processo."""
    argv = _ssh_base(ip, chave, known_hosts)
    if argv is None:
        return False, "", "Configuração SSH ou IP inválido."

    try:
        res = subprocess.run(
            argv + [cmd],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return False, "", "Tempo esgotado na conexão SSH."
    except OSError as exc:
        return False, "", f"Erro ao executar SSH: {exc}"

    return res.returncode == 0, res.stdout or "", res.stderr or ""


def diagnostico_kindle(ip, chave, known_hosts, local_md5: str = "") -> dict:
    """Coleta estado resumido do painel e últimas 10 linhas do log em um único SSH."""
    ok, stdout, stderr = executar_ssh(ip, chave, known_hosts, _CMD_DIAGNOSTICO)
    if not ok:
        return {
            "ok": False,
            "md5": "",
            "md5_ok": False,
            "bateria": "",
            "mv": "",
            "pagina_manual": "",
            "passo": "",
            "wfk": "",
            "log": [],
            "erro": stderr.strip() or stdout.strip() or "Falha na conexão SSH.",
        }

    campos: dict[str, str] = {}
    log_linhas: list[str] = []
    em_log = False

    for linha in stdout.splitlines():
        limpa = linha.rstrip("\r")
        if em_log:
            if limpa:
                log_linhas.append(limpa)
            continue
        if limpa == "LOG_START":
            em_log = True
            continue
        chave_campo, sep, valor = limpa.partition("=")
        if sep:
            campos[chave_campo] = valor.strip()

    md5 = campos.get("MD5", "")
    md5_local = str(local_md5 or "").strip().lower()
    md5_ok = bool(md5_local and md5 and md5.lower() == md5_local)

    return {
        "ok": True,
        "md5": md5,
        "md5_ok": md5_ok,
        "bateria": campos.get("BAT", ""),
        "mv": campos.get("MV", ""),
        "pagina_manual": campos.get("PAG", ""),
        "passo": campos.get("PASSO", ""),
        "wfk": campos.get("WFK", ""),
        "log": log_linhas,
        "erro": "",
    }


def acao_kindle(ip, chave, known_hosts, acao: str) -> tuple[bool, str]:
    """Executa uma ação permitida (`ota`, `reiniciar_painel`, `reiniciar_kindle`) via SSH."""
    if acao not in _ACOES_VALIDAS:
        return False, "Ação inválida."

    ok, stdout, stderr = executar_ssh(ip, chave, known_hosts, _COMANDOS_ACAO[acao])
    if ok:
        mensagens = {
            "ota": "OTA solicitada.",
            "reiniciar_painel": "Painel reiniciado.",
            "reiniciar_kindle": "Reinício do Kindle enviado.",
        }
        return True, mensagens[acao]

    return False, stderr.strip() or stdout.strip() or "Falha ao executar ação via SSH."
