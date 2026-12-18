"""Instalador idempotente de hooks para Claude Code, Codex CLI e GitHub Copilot CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys

_TAG = "hook_bridge.py"
_AGENTES_SUPORTADOS = ("claude", "codex", "copilot")
_EVENTOS_CLAUDE_CODEX = (
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "Notification",
    "Stop",
    "SessionEnd",
)
_EVENTOS_COPILOT = (
    "sessionStart",
    "userPromptSubmitted",
    "preToolUse",
    "permissionRequest",
    "postToolUse",
    "agentStop",
    "sessionEnd",
    "notification",
)


def _caminho_hooks(base_home: Path, agente: str) -> Path:
    if agente == "claude":
        return base_home / ".claude" / "settings.json"
    if agente == "codex":
        return base_home / ".codex" / "hooks.json"
    if agente == "copilot":
        return base_home / ".copilot" / "hooks" / "kindle-painel.json"
    raise ValueError(f"Agente inválido: {agente}")


def _eh_nosso_item(item) -> bool:
    if not isinstance(item, dict):
        return False
    for campo in ("command", "bash", "powershell"):
        if _TAG in str(item.get(campo) or ""):
            return True
    sub = item.get("hooks")
    if isinstance(sub, list):
        return any(_eh_nosso_item(x) for x in sub)
    return False


def _filtrar_lista(lista: list) -> tuple[list, bool]:
    """Remove apenas entradas do hook_bridge.py, preservando hooks do usuário."""
    nova = []
    removeu = False
    for item in lista:
        if isinstance(item, dict) and isinstance(item.get("hooks"), list):
            sub_nova = [s for s in item["hooks"] if not _eh_nosso_item(s)]
            if len(sub_nova) != len(item["hooks"]):
                removeu = True
            if sub_nova:
                copia = dict(item)
                copia["hooks"] = sub_nova
                nova.append(copia)
        elif _eh_nosso_item(item):
            removeu = True
        else:
            nova.append(item)
    return nova, removeu


def _ler_json(arq: Path) -> dict:
    if not arq.is_file():
        return {}
    txt = arq.read_text(encoding="utf-8").strip()
    if not txt:
        return {}
    dados = json.loads(txt)
    if not isinstance(dados, dict):
        raise ValueError(f"JSON inválido (esperado objeto) em {arq}")
    return dados


def _garantir_backup(arq: Path) -> None:
    if arq.is_file():
        bak = arq.with_name(arq.name + ".bak")
        if not bak.exists():
            shutil.copy2(arq, bak)


def _salvar_json(arq: Path, dados: dict) -> None:
    arq.parent.mkdir(parents=True, exist_ok=True)
    _garantir_backup(arq)
    arq.write_text(json.dumps(dados, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _validar_agentes(agentes) -> list[str]:
    lista = []
    for ag in agentes:
        nome = str(ag).strip().lower()
        if nome not in _AGENTES_SUPORTADOS:
            raise ValueError(f"Agente inválido: {ag}")
        if nome not in lista:
            lista.append(nome)
    return lista


def instalar_hooks(
    agentes=("claude", "codex", "copilot"),
    home=None,
    bridge_path=None,
    python_exe=None,
) -> dict:
    """Instala hooks do `hook_bridge.py` de forma idempotente preservando chaves existentes."""
    base_home = Path(home) if home is not None else Path.home()
    bridge = Path(bridge_path) if bridge_path is not None else (Path(__file__).resolve().parent / _TAG)
    py = str(python_exe) if python_exe is not None else sys.executable
    resultado = {}

    for ag in _validar_agentes(agentes):
        arq = _caminho_hooks(base_home, ag)
        dados = _ler_json(arq)
        hooks = dados.get("hooks") if isinstance(dados.get("hooks"), dict) else {}

        if ag in ("claude", "codex"):
            eventos = _EVENTOS_CLAUDE_CODEX
            for ev in eventos:
                lista = hooks.get(ev) if isinstance(hooks.get(ev), list) else []
                limpa, _ = _filtrar_lista(lista)
                cmd = f'"{py}" "{bridge}" {ag} {ev}'
                limpa.append({"matcher": "*", "hooks": [{"type": "command", "command": cmd}]})
                hooks[ev] = limpa
            dados["hooks"] = hooks
        else:
            eventos = _EVENTOS_COPILOT
            dados.setdefault("version", 1)
            for ev in eventos:
                lista = hooks.get(ev) if isinstance(hooks.get(ev), list) else []
                limpa, _ = _filtrar_lista(lista)
                cmd = f'"{py}" "{bridge}" {ag} {ev}'
                limpa.append({"type": "command", "bash": cmd, "powershell": cmd})
                hooks[ev] = limpa
            dados["hooks"] = hooks

        _salvar_json(arq, dados)
        resultado[ag] = {"arquivo": str(arq), "instalado": True, "eventos": list(eventos)}

    return resultado


def remover_hooks(agentes=("claude", "codex", "copilot"), home=None) -> dict:
    """Remove apenas entradas do `hook_bridge.py` (apaga `kindle-painel.json` se ficar vazio)."""
    base_home = Path(home) if home is not None else Path.home()
    resultado = {}

    for ag in _validar_agentes(agentes):
        arq = _caminho_hooks(base_home, ag)
        if not arq.is_file():
            resultado[ag] = {"arquivo": str(arq), "removido": False, "existe": False}
            continue

        dados = _ler_json(arq)
        hooks = dados.get("hooks")
        if not isinstance(hooks, dict):
            resultado[ag] = {"arquivo": str(arq), "removido": False, "existe": True}
            continue

        removeu_algo = False
        novos_hooks = {}
        for ev, lista in hooks.items():
            if not isinstance(lista, list):
                novos_hooks[ev] = lista
                continue
            limpa, rem = _filtrar_lista(lista)
            if rem:
                removeu_algo = True
            if limpa:
                novos_hooks[ev] = limpa

        if not removeu_algo:
            resultado[ag] = {"arquivo": str(arq), "removido": False, "existe": True}
            continue

        if novos_hooks:
            dados["hooks"] = novos_hooks
        else:
            dados.pop("hooks", None)

        if ag == "copilot" and not novos_hooks and set(dados.keys()) <= {"version"}:
            _garantir_backup(arq)
            arq.unlink()
        else:
            _salvar_json(arq, dados)

        resultado[ag] = {"arquivo": str(arq), "removido": True, "existe": arq.is_file()}

    return resultado


def status_hooks(home=None) -> dict:
    """Inspeciona quais agentes têm hooks do `hook_bridge.py` instalados."""
    base_home = Path(home) if home is not None else Path.home()
    resultado = {}

    for ag in _AGENTES_SUPORTADOS:
        arq = _caminho_hooks(base_home, ag)
        eventos_ativos = []
        existe = arq.is_file()
        if existe:
            try:
                dados = _ler_json(arq)
                hooks = dados.get("hooks")
                if isinstance(hooks, dict):
                    for ev, lista in hooks.items():
                        if isinstance(lista, list) and any(_eh_nosso_item(it) for it in lista):
                            eventos_ativos.append(ev)
            except (OSError, ValueError):
                pass
        resultado[ag] = {
            "arquivo": str(arq),
            "existe": existe,
            "instalado": bool(eventos_ativos),
            "eventos": eventos_ativos,
        }
    return resultado


def _parse_agentes_cli(valores: list[str] | None) -> list[str]:
    if not valores:
        return list(_AGENTES_SUPORTADOS)
    itens = []
    for v in valores:
        for p in v.split(","):
            if p.strip():
                itens.append(p.strip().lower())
    return _validar_agentes(itens)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Instala ou remove hooks do Kindle Painel.")
    parser.add_argument("--remove", action="store_true", help="Remove apenas hooks do Kindle Painel")
    parser.add_argument("--status", action="store_true", help="Mostra status atual dos hooks")
    parser.add_argument(
        "--agentes",
        nargs="+",
        default=None,
        help="Lista de agentes (claude, codex, copilot)",
    )
    args = parser.parse_args(argv)

    if args.status:
        out = status_hooks()
    elif args.remove:
        out = remover_hooks(agentes=_parse_agentes_cli(args.agentes))
    else:
        out = instalar_hooks(agentes=_parse_agentes_cli(args.agentes))

    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
