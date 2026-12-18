"""Bridge leve de hooks de agentes (Claude, Codex, Copilot) para POST /event.

Uso: python hook_bridge.py <agente> <evento>
Lê apenas campos seguros do stdin JSON (`cwd`/`project` e `message`/`tool_name`).
Nunca registra ou lê prompts, credenciais ou tokens. Sempre sai com código 0.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import urllib.error
import urllib.request

_MAPA_EVENTOS = {
    "PermissionRequest": "permissao",
    "permissionRequest": "permissao",
    "Notification": "esperando",
    "notification": "esperando",
    "Stop": "esperando",
    "agentStop": "esperando",
    "StopFailure": "esperando",
    "PreToolUse": "ocioso",
    "preToolUse": "ocioso",
    "PostToolUse": "ocioso",
    "postToolUse": "ocioso",
    "UserPromptSubmit": "ocioso",
    "userPromptSubmitted": "ocioso",
    "SessionStart": "ocioso",
    "sessionStart": "ocioso",
    "SessionEnd": "limpar",
    "sessionEnd": "limpar",
}
_MAPA_LOWER = {k.lower(): v for k, v in _MAPA_EVENTOS.items()}


def mapear_evento(evento: str) -> str:
    """Converte nome do evento de hook para estado esperado por `registrar_alerta`."""
    ev = str(evento or "").strip()
    if ev in _MAPA_EVENTOS:
        return _MAPA_EVENTOS[ev]
    return _MAPA_LOWER.get(ev.lower(), "ocioso")


def _ler_stdin_seguro() -> tuple[str, str]:
    """Extrai somente `(projeto, mensagem)` do stdin JSON sem ler prompts ou segredos."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return "", ""
        raw = sys.stdin.read(65536)
        if not raw or not raw.strip():
            return "", ""
        dados = json.loads(raw)
    except (OSError, ValueError):
        return "", ""
    if not isinstance(dados, dict):
        return "", ""

    raw_cwd = dados.get("cwd") or dados.get("project") or ""
    projeto = ""
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        nome = Path(raw_cwd.strip().rstrip("/\\")).name
        projeto = " ".join(nome.split())[:40]

    raw_msg = dados.get("message")
    if not isinstance(raw_msg, str) or not raw_msg.strip():
        raw_msg = dados.get("tool_name")
    mensagem = " ".join(raw_msg.split())[:120] if isinstance(raw_msg, str) else ""
    return projeto, mensagem


def _carregar_config() -> tuple[int, str]:
    """Procura `(porta, token)` em `config.local.json` nos caminhos suportados."""
    cands = [Path(__file__).resolve().parent / "config.local.json"]
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app:
        cands.append(Path(local_app) / "Programs" / "Kindle Painel" / "config.local.json")
    cands.append(Path.home() / "AppData" / "Local" / "Programs" / "Kindle Painel" / "config.local.json")

    for arq in cands:
        try:
            if not arq.is_file():
                continue
            cfg = json.loads(arq.read_text(encoding="utf-8"))
            if not isinstance(cfg, dict):
                continue
            token = str(cfg.get("token") or "").strip()
            if not token:
                continue
            try:
                porta = int(cfg.get("porta") or 8080)
            except (TypeError, ValueError):
                porta = 8080
            if not (1 <= porta <= 65535):
                porta = 8080
            return porta, token
        except (OSError, ValueError):
            continue
    return 8080, ""


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) < 2:
        return 0
    agente = str(args[0] or "").strip().lower()
    if not agente:
        return 0
    estado = mapear_evento(args[1])

    porta, token = _carregar_config()
    if not token:
        return 0

    projeto, mensagem = _ler_stdin_seguro()
    corpo = json.dumps({
        "tipo": "agente",
        "agente": agente,
        "estado": estado,
        "projeto": projeto,
        "mensagem": mensagem,
    }).encode("utf-8")

    req = urllib.request.Request(
        f"http://127.0.0.1:{porta}/event",
        data=corpo,
        headers={"X-Token": token, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=2):
            pass
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
