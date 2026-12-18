"""Leitura somente leitura de uso/quotas dos agentes de IA e alertas de espera.

Agentes suportados: Antigravity, Claude, Codex, GitHub Copilot, Muse e Duet.
Lê apenas métricas de tokens, modelos, timestamps e endpoints de quota já autenticados
(nunca renova tokens, nunca lê textos de prompts, nunca registra segredos).
"""

from __future__ import annotations

import base64
import calendar
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

AGENTES_ORDEM = ("antigravity", "claude", "codex", "copilot", "muse", "duet")
AGENTES_NOMES = {
    "antigravity": "Antigravity",
    "claude": "Claude",
    "codex": "Codex",
    "copilot": "Copilot",
    "muse": "Muse",
    "duet": "Duet",
}

_ESTADOS_ALERTA = frozenset({"esperando", "permissao", "ativo", "ocioso", "limpar"})
_MODELO_SUFIXOS = frozenset({"low", "medium", "high", "thinking", "preview", "latest"})
_CACHE_LOCAL_SEG = 60
_CACHE_API_SEG = 180
_MAX_ARQS = 40
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_cache: dict[str, dict] = {}
_backoff_ate: dict[str, float] = {}


def fmt_tokens(n: int | float | None) -> str:
    """Formata contagem de tokens de forma compacta (ex.: 1450 -> '1.4k', 1250000 -> '1.2M')."""
    v = int(n or 0)
    if v <= 0:
        return "0"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{v / 1_000:.1f}k"
    return str(v)


def _nome_modelo(modelo: str | None) -> str:
    raw = (modelo or "").strip()
    if not raw or raw.startswith("<"):
        return ""
    partes = [p for p in raw.split("-") if p]
    while len(partes) > 2 and partes[-1].lower() in _MODELO_SUFIXOS:
        partes.pop()
    if partes and partes[0].lower() == "gpt" and len(partes) > 1:
        return ("GPT-" + partes[1] + (" " + " ".join(p.title() for p in partes[2:]) if partes[2:] else ""))[:18]
    if partes and partes[0].lower() == "claude":
        return " ".join(p.title() for p in partes[:3])[:18]
    if partes and partes[0].lower() == "gemini":
        return " ".join(p.title() for p in partes[:3])[:18]
    return " ".join(p.upper() if len(p) <= 3 else p.title() for p in partes)[:18]


def _ts_utc(valor) -> float | None:
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return float(valor / 1000) if valor > 1e11 else float(valor)
    if not isinstance(valor, str) or not valor.strip():
        return None
    try:
        dt = datetime.fromisoformat(valor.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _fmt_reset(reset_val, tz=None) -> str:
    if isinstance(reset_val, str) and len(reset_val) >= 10 and reset_val[4] == "-":
        # Ex.: "2027-01-01"
        return f"{reset_val[8:10]}/{reset_val[5:7]}"
    ts = _ts_utc(reset_val)
    if not ts or ts <= 0:
        return ""
    dt = datetime.fromtimestamp(ts, tz=tz or timezone.utc)
    if ts - time.time() > 36 * 3600:
        return dt.strftime("%d/%m")
    return dt.strftime("%H:%M")


def _jwt_expira(token: str) -> float:
    try:
        partes = token.split(".")
        if len(partes) < 2:
            return 0.0
        b = partes[1] + "=" * (-len(partes[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(b))
        return float(payload.get("exp") or 0)
    except Exception:
        return 0.0


def _http_get_json(url: str, headers: dict[str, str], timeout: int = 8) -> tuple[int, dict | None, int]:
    """GET JSON sem logar credenciais. Retorna (status_http, json_ou_none, retry_after)."""
    req = urllib.request.Request(url, headers={"Accept": "application/json", **headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.load(resp), 0
    except urllib.error.HTTPError as err:
        ra = 900
        try:
            if err.headers and err.headers.get("Retry-After"):
                ra = max(300, int(err.headers.get("Retry-After")))
        except ValueError:
            pass
        return err.code, None, ra
    except Exception:
        return 0, None, 300


def calcular_ritmo(
    usado_pct: float,
    resets_at: int | float,
    duracao_seg: int,
    agora_ts: float | None = None,
    tz=None,
) -> dict | None:
    """Calcula ritmo de consumo da janela em relação ao tempo decorrido."""
    if not resets_at or resets_at <= 0 or duracao_seg <= 0:
        return None
    agora = float(agora_ts if agora_ts is not None else time.time())
    restante = float(resets_at) - agora
    if restante <= 0:
        return None
    decorrido = max(0.0, float(duracao_seg) - restante)
    tempo_pct = round(max(0.0, min(100.0, decorrido * 100.0 / float(duracao_seg))), 1)
    usado = max(0.0, min(100.0, float(usado_pct)))

    acaba_txt = ""
    if decorrido >= 60 and usado > tempo_pct + 5.0:
        status = "acelerado"
        taxa = usado / decorrido
        if taxa > 0:
            falta_seg = (100.0 - usado) / taxa
            if 0 < falta_seg < restante:
                fmt = _fmt_reset(agora + falta_seg, tz=tz)
                if fmt:
                    acaba_txt = "~" + fmt
    elif usado >= max(0.0, tempo_pct - 10.0):
        status = "ritmo"
    else:
        status = "calmo"
    return {"tempo_pct": tempo_pct, "status": status, "acaba_txt": acaba_txt}


def _copilot_mes_reset(reset_data: str) -> tuple[float, int]:
    """Retorna (resets_at_utc, duracao_seg) para data YYYY-MM-DD, ou (0.0, 0)."""
    if len(reset_data) != 10:
        return 0.0, 0
    try:
        dt_fim = datetime.strptime(reset_data, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0, 0
    prev_y, prev_m = (dt_fim.year - 1, 12) if dt_fim.month == 1 else (dt_fim.year, dt_fim.month - 1)
    dia = min(dt_fim.day, calendar.monthrange(prev_y, prev_m)[1])
    dt_ini = datetime(prev_y, prev_m, dia, 0, 0, tzinfo=timezone.utc)
    return dt_fim.timestamp(), int((dt_fim - dt_ini).total_seconds())


def parsear_copilot_json(dados: dict, tz=None) -> dict:
    """Extrai plano e janelas ativas de `/copilot_internal/user`."""
    if not isinstance(dados, dict):
        return {"plano": "", "janelas": [], "resumo": ""}
    plano = str(dados.get("copilot_plan") or "").strip().capitalize()
    reset_data = str(dados.get("quota_reset_date") or "").strip()
    resets_at, duracao_seg = _copilot_mes_reset(reset_data)
    snaps = dados.get("quota_snapshots") if isinstance(dados.get("quota_snapshots"), dict) else {}

    mapa = (
        ("premium_interactions", "Prem"),
        ("chat", "Chat"),
        ("completions", "Comp"),
    )
    janelas = []
    algum_ilimitado = False
    for chave, rot in mapa:
        s = snaps.get(chave)
        if not isinstance(s, dict):
            continue
        if s.get("unlimited"):
            algum_ilimitado = True
            continue
        ent = s.get("entitlement")
        if s.get("has_quota") and isinstance(ent, (int, float)) and ent > 0:
            pct_rem = s.get("percent_remaining")
            if isinstance(pct_rem, (int, float)):
                usado = round(max(0.0, min(100.0, 100.0 - float(pct_rem))), 1)
            else:
                rem = float(s.get("quota_remaining", s.get("remaining", ent)))
                usado = round(max(0.0, min(100.0, (1.0 - rem / float(ent)) * 100.0)), 1)
            janelas.append({
                "rotulo": rot,
                "usado_pct": usado,
                "restante": s.get("remaining"),
                "total": ent,
                "reset": reset_data or _fmt_reset(s.get("quota_reset_at"), tz=tz),
                "duracao_seg": duracao_seg,
                "ritmo": calcular_ritmo(usado, resets_at, duracao_seg, tz=tz) if duracao_seg > 0 else None,
            })
        if len(janelas) >= 2:
            break
    resumo = "Ilimitado" if not janelas and algum_ilimitado else ""
    return {"plano": plano, "janelas": janelas, "resumo": resumo}


def parsear_codex_rate_limits(rl: dict, agora_ts: float | None = None, tz=None) -> list[dict]:
    """Mapeia janelas `primary`/`secondary` do Codex para 5h / 7d / 30d."""
    if not isinstance(rl, dict):
        return []
    agora = float(agora_ts if agora_ts is not None else time.time())
    janelas = []
    for chave in ("primary", "secondary"):
        w = rl.get(chave)
        if not isinstance(w, dict):
            continue
        pct = w.get("used_percent")
        reset = w.get("resets_at")
        mins = w.get("window_minutes")
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (pct, reset, mins)):
            continue
        if float(reset) <= agora:
            continue
        rot = "5h" if mins <= 360 else ("7d" if mins <= 11520 else "30d")
        usado = round(max(0.0, min(100.0, float(pct))), 1)
        res_int = int(reset)
        duracao_seg = int(mins * 60)
        janelas.append({
            "rotulo": rot,
            "usado_pct": usado,
            "resets_at": res_int,
            "reset": _fmt_reset(res_int, tz=tz),
            "duracao_seg": duracao_seg,
            "ritmo": calcular_ritmo(usado, res_int, duracao_seg, agora_ts=agora, tz=tz),
        })
    return janelas


def parsear_claude_oauth_json(dados: dict, tz=None) -> list[dict]:
    """Extrai janelas `five_hour` (5h) e `seven_day` (7d) do endpoint OAuth do Claude."""
    if not isinstance(dados, dict):
        return []
    janelas = []
    for chave, rot, duracao_seg in (("five_hour", "5h", 18000), ("seven_day", "7d", 604800)):
        w = dados.get(chave)
        if not isinstance(w, dict):
            continue
        util = w.get("utilization")
        if not isinstance(util, (int, float)) or isinstance(util, bool):
            continue
        res = w.get("resets_at")
        usado = round(max(0.0, min(100.0, float(util))), 1)
        resets_at = int(_ts_utc(res) or 0)
        janelas.append({
            "rotulo": rot,
            "usado_pct": usado,
            "resets_at": resets_at,
            "reset": _fmt_reset(res, tz=tz),
            "duracao_seg": duracao_seg,
            "ritmo": calcular_ritmo(usado, resets_at, duracao_seg, tz=tz),
        })
    return janelas


def parsear_agy_usage_json(dados: dict, tz=None) -> list[dict]:
    """Extrai cotas restantes de `agy --print /usage --output-format json` em usado_%."""
    if not isinstance(dados, dict):
        return []
    janelas = []
    pools = dados.get("pools") if isinstance(dados.get("pools"), dict) else dados
    candidatos = (
        ("gemini_five_hour", "Gem 5h", 18000),
        ("gemini-5h", "Gem 5h", 18000),
        ("gemini_weekly", "Gem 7d", 604800),
        ("gemini-weekly", "Gem 7d", 604800),
        ("third_party_five_hour", "3P 5h", 18000),
        ("3p-5h", "3P 5h", 18000),
        ("third_party_weekly", "3P 7d", 604800),
        ("3p-weekly", "3P 7d", 604800),
    )
    vistos = set()
    for chave, rot, duracao_seg in candidatos:
        if rot in vistos:
            continue
        w = pools.get(chave) if isinstance(pools, dict) else None
        if not isinstance(w, dict):
            continue
        rem = w.get("remainingFraction", w.get("remaining_fraction", w.get("remaining")))
        if not isinstance(rem, (int, float)) or isinstance(rem, bool):
            continue
        frac = float(rem)
        usado = round(max(0.0, min(100.0, (1.0 - frac) * 100.0 if frac <= 1.0 else 100.0 - frac)), 1)
        vistos.add(rot)
        res = w.get("resetTime", w.get("resets_at", w.get("reset_at")))
        res_ts = _ts_utc(res)
        janelas.append({
            "rotulo": rot,
            "usado_pct": usado,
            "reset": _fmt_reset(res, tz=tz),
            "duracao_seg": duracao_seg,
            "ritmo": calcular_ritmo(usado, res_ts, duracao_seg, tz=tz) if res_ts else None,
        })
        if len(janelas) >= 2:
            break
    return janelas


def _arquivos_recentes(padrao_itens: list[Path], limite_seg: int) -> list[Path]:
    agora = time.time()
    achados = []
    for p in padrao_itens:
        try:
            st = p.stat()
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and agora - st.st_mtime <= limite_seg:
            achados.append((st.st_mtime, p))
    achados.sort(key=lambda it: it[0], reverse=True)
    return [p for _, p in achados[:_MAX_ARQS]]


def _encontrar_agy() -> str | None:
    found = shutil.which("agy")
    if found:
        return found
    home = Path.home()
    local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
    for cand in (
        local / "agy" / "bin" / "agy.exe",
        local / "Programs" / "antigravity" / "bin" / "agy.cmd",
        home / ".local" / "bin" / "agy.exe",
        home / ".agy" / "bin" / "agy.exe",
    ):
        if cand.is_file():
            return str(cand)
    return None


def ler_antigravity(agora: datetime, gemini_dir: Path | None = None, usar_cli: bool = True) -> dict:
    """Lê tokens recentes nos logs do Antigravity (App/IDE/CLI) e opcionalmente `agy` CLI."""
    base = gemini_dir or Path(os.environ.get("ANTIGRAVITY_HOME") or (Path.home() / ".gemini"))
    roots = [base] if (base / "brain").is_dir() else [
        base / sub for sub in ("antigravity", "antigravity-ide", "antigravity-cli") if (base / sub).is_dir()
    ]
    instalado = bool(roots)
    arqs = []
    for r in roots:
        arqs.extend((r / "brain").glob("*/.system_generated/logs/transcript.jsonl"))
    recentes = _arquivos_recentes(arqs, 24 * 3600)

    inicio_dia = agora.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    inicio_5h = agora.timestamp() - 5 * 3600
    tok_hoje = 0
    tok_5h = 0
    ultimo_modelo = ""
    ultimo_ts = 0.0

    for arq in recentes:
        try:
            linhas = arq.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for ln in linhas:
            if not ln.strip():
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            ts = _ts_utc(obj.get("created_at") or obj.get("timestamp"))
            if ts is None or ts < inicio_dia:
                continue
            total = (
                int(obj.get("input_tokens") or 0)
                + int(obj.get("cache_read_tokens") or 0)
                + int(obj.get("output_tokens") or 0)
            )
            if total > 0:
                tok_hoje += total
                if ts >= inicio_5h:
                    tok_5h += total
            mod = obj.get("model")
            if isinstance(mod, str) and mod.strip() and ts >= ultimo_ts:
                ultimo_ts = ts
                ultimo_modelo = mod.strip()

    janelas = []
    if usar_cli:
        agy_bin = _encontrar_agy()
        if agy_bin and time.time() >= _backoff_ate.get("antigravity_cli", 0):
            cache_cli = _cache.get("antigravity_cli")
            if cache_cli and time.time() - cache_cli["ts"] < 300:
                janelas = cache_cli["janelas"]
            else:
                env = {k: v for k, v in os.environ.items()
                       if not (k.upper().startswith(("ANTIGRAVITY_", "AGY_")) and not k.upper().endswith("_HOME"))}
                env["AGY_CLI_DISABLE_AUTO_UPDATE"] = "true"
                try:
                    res = subprocess.run(
                        [agy_bin, "--print", "/usage", "--output-format", "json"],
                        capture_output=True, encoding="utf-8", errors="replace", timeout=10, env=env, creationflags=_NO_WINDOW,
                    )
                    if res.returncode == 0 and res.stdout.strip():
                        janelas = parsear_agy_usage_json(json.loads(res.stdout), tz=agora.tzinfo)
                        _cache["antigravity_cli"] = {"ts": time.time(), "janelas": janelas}
                    else:
                        _backoff_ate["antigravity_cli"] = time.time() + 300
                except (subprocess.TimeoutExpired, OSError, ValueError):
                    _backoff_ate["antigravity_cli"] = time.time() + 300

    modelo_fmt = _nome_modelo(ultimo_modelo)
    status = modelo_fmt or (f"{fmt_tokens(tok_hoje)} tok" if tok_hoje else ("Local" if instalado else "Não instalado"))
    return {
        "nome": AGENTES_NOMES["antigravity"],
        "instalado": instalado,
        "plano": modelo_fmt or "Local",
        "modelo": modelo_fmt,
        "janelas": janelas,
        "tokens_hoje": tok_hoje,
        "tokens_5h": tok_5h,
        "status": status,
    }


def descobrir_homes_wsl(timeout: int = 3) -> list[Path]:
    """Descobre diretórios `/home/<user>` de distros WSL no Windows (cache de 600s)."""
    if sys.platform != "win32":
        return []
    prev = _cache.get("wsl_homes")
    if prev and time.time() - prev["ts"] < 600:
        return list(prev["homes"])
    homes: list[Path] = []
    try:
        res = subprocess.run(
            ["wsl.exe", "-l", "-q"],
            capture_output=True, timeout=timeout, creationflags=_NO_WINDOW,
        )
        if res.returncode == 0 and res.stdout:
            enc = "utf-16-le" if b"\x00" in res.stdout else "utf-8"
            txt = res.stdout.decode(enc, errors="replace").replace("\x00", "")
            distros = [ln.strip("\ufeff \t\r\n") for ln in txt.splitlines() if ln.strip("\ufeff \t\r\n")]
            for distro in distros[:2]:
                home_root = Path(f"\\\\wsl.localhost\\{distro}\\home")
                try:
                    if not home_root.is_dir():
                        continue
                    for sub in home_root.iterdir():
                        try:
                            if sub.is_dir() and not sub.name.startswith("."):
                                homes.append(sub)
                                if len(homes) >= 3:
                                    break
                        except OSError:
                            continue
                except OSError:
                    continue
                if len(homes) >= 3:
                    break
    except (OSError, subprocess.TimeoutExpired, ValueError):
        pass
    _cache["wsl_homes"] = {"ts": time.time(), "homes": list(homes)}
    return homes


def _somar_claude_jsonl(raiz: Path | list[Path], agora: datetime) -> tuple[int, int, str]:
    inicio_dia = agora.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    inicio_5h = agora.timestamp() - 5 * 3600
    tok_hoje = 0
    tok_5h = 0
    ultimo_modelo = ""
    ultimo_ts = 0.0
    pastas = [raiz] if isinstance(raiz, Path) else list(raiz)
    arqs: list[Path] = []
    for p in pastas:
        try:
            if p.is_dir():
                arqs.extend(p.rglob("*.jsonl"))
        except OSError:
            continue
    if not arqs:
        return 0, 0, ""
    for arq in _arquivos_recentes(arqs, 24 * 3600):
        try:
            linhas = arq.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for ln in linhas:
            if '"usage"' not in ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            msg = obj.get("message") if isinstance(obj.get("message"), dict) else obj
            u = msg.get("usage") if isinstance(msg, dict) else None
            if not isinstance(u, dict):
                continue
            ts = _ts_utc(obj.get("timestamp") or obj.get("created_at"))
            if ts is None or ts < inicio_dia:
                continue
            total = (
                int(u.get("input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0)
                + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("output_tokens") or 0)
            )
            tok_hoje += total
            if ts >= inicio_5h:
                tok_5h += total
            mod = msg.get("model")
            if isinstance(mod, str) and mod.strip() and ts >= ultimo_ts:
                ultimo_ts = ts
                ultimo_modelo = mod.strip()
    return tok_hoje, tok_5h, _nome_modelo(ultimo_modelo)


def ler_claude(
    agora: datetime,
    claude_dir: Path | None = None,
    usar_api: bool = True,
    incluir_wsl: bool = True,
) -> dict:
    """Lê tokens locais do Claude Code e, se token válido, cota OAuth (somente leitura)."""
    pasta = claude_dir or Path(os.environ.get("CLAUDE_CONFIG_DIR") or (Path.home() / ".claude"))
    wsl_pastas: list[Path] = []
    if incluir_wsl and claude_dir is None:
        for h in descobrir_homes_wsl():
            cand = h / ".claude"
            try:
                if cand.is_dir():
                    wsl_pastas.append(cand)
            except OSError:
                continue
    instalado = pasta.is_dir() or bool(wsl_pastas)
    tok_hoje, tok_5h, modelo = _somar_claude_jsonl(
        [pasta / "projects", *(wp / "projects" for wp in wsl_pastas)], agora
    )

    janelas = []
    plano = ""
    cred_arq = pasta / ".credentials.json"
    if not cred_arq.is_file() and wsl_pastas:
        for wp in wsl_pastas:
            cand = wp / ".credentials.json"
            try:
                if cand.is_file():
                    cred_arq = cand
                    break
            except OSError:
                continue
    if usar_api and cred_arq.is_file():
        try:
            oauth = json.loads(cred_arq.read_text(encoding="utf-8")).get("claudeAiOauth") or {}
            plano = str(oauth.get("subscriptionType") or "").strip().capitalize()
            token = oauth.get("accessToken")
            exp = float(oauth.get("expiresAt") or 0) / 1000.0
            if token and exp > time.time() + 30:
                if time.time() >= _backoff_ate.get("claude_api", 0):
                    cache_api = _cache.get("claude_api")
                    if cache_api and time.time() - cache_api["ts"] < _CACHE_API_SEG:
                        janelas = cache_api["janelas"]
                    else:
                        cod, dados, ra = _http_get_json(
                            "https://api.anthropic.com/api/oauth/usage?cedar_ember=1&skip_spend=1",
                            {
                                "Authorization": f"Bearer {token}",
                                "anthropic-beta": "oauth-2025-04-20",
                                "User-Agent": "claude-cli/2.1.0 (external, cli)",
                            },
                        )
                        if cod == 200 and isinstance(dados, dict):
                            janelas = parsear_claude_oauth_json(dados, tz=agora.tzinfo)
                            _cache["claude_api"] = {"ts": time.time(), "janelas": janelas}
                        elif cod in (401, 403):
                            _backoff_ate["claude_api"] = time.time() + 600
                        else:
                            _backoff_ate["claude_api"] = time.time() + ra
                            if cache_api:
                                janelas = cache_api["janelas"]
                elif "claude_api" in _cache:
                    janelas = _cache["claude_api"]["janelas"]
        except (OSError, ValueError, TypeError):
            pass

    return {
        "nome": AGENTES_NOMES["claude"],
        "instalado": instalado,
        "plano": plano or modelo or ("Token exp." if cred_arq.is_file() else ""),
        "modelo": modelo,
        "janelas": janelas,
        "tokens_hoje": tok_hoje,
        "tokens_5h": tok_5h,
        "status": plano or modelo or ("Sem dados" if instalado else "Não instalado"),
    }


def ler_duet(agora: datetime, claude_dados: dict | None = None, duet_dir: Path | None = None) -> dict:
    """Claude Duet: compartilha o pool do plano Claude + lê sessões locais se houver."""
    pasta = duet_dir or Path(os.environ.get("DUET_HOME") or (Path.home() / ".duet"))
    tok_hoje, tok_5h, modelo = _somar_claude_jsonl(pasta / "sessions", agora)
    base = claude_dados or {}
    janelas = [dict(j) for j in (base.get("janelas") or [])]
    instalado = bool(pasta.is_dir() or base.get("instalado"))
    return {
        "nome": AGENTES_NOMES["duet"],
        "instalado": instalado,
        "plano": "Pool Claude" if janelas else ("Local" if pasta.is_dir() else "Pool Claude"),
        "modelo": modelo or base.get("modelo", ""),
        "janelas": janelas,
        "tokens_hoje": tok_hoje,
        "tokens_5h": tok_5h,
        "status": "Pool Claude" if janelas else ("Sem sessões" if not tok_hoje else f"{fmt_tokens(tok_hoje)} tok"),
    }


def ler_codex(
    agora: datetime,
    codex_dir: Path | None = None,
    usar_api: bool = True,
    incluir_wsl: bool = True,
) -> dict:
    """Lê `rate_limits` e tokens do Codex em `~/.codex/sessions/` (fallback API se token válido)."""
    pasta = codex_dir or Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex"))
    wsl_pastas: list[Path] = []
    if incluir_wsl and codex_dir is None:
        for h in descobrir_homes_wsl():
            cand = h / ".codex"
            try:
                if cand.is_dir():
                    wsl_pastas.append(cand)
            except OSError:
                continue
    instalado = pasta.is_dir() or bool(wsl_pastas)
    inicio_dia = agora.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    inicio_5h = agora.timestamp() - 5 * 3600

    arqs = []
    for base_p in [pasta, *wsl_pastas]:
        for sub in ("sessions", "archived_sessions"):
            try:
                if (base_p / sub).is_dir():
                    arqs.extend((base_p / sub).rglob("*.jsonl"))
            except OSError:
                continue
    recentes = _arquivos_recentes(arqs, 7 * 86400)

    janelas = []
    rl_ts = 0.0
    plano = ""
    tok_hoje = 0
    tok_5h = 0
    modelo = ""

    for arq in recentes:
        try:
            linhas = arq.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        arq_mtime = 0.0
        try:
            arq_mtime = arq.stat().st_mtime
        except OSError:
            pass
        vistos_total = set()
        for ln in linhas:
            if '"token_count"' not in ln and '"turn_context"' not in ln and '"model"' not in ln:
                continue
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            ts = _ts_utc(obj.get("timestamp")) or arq_mtime
            p = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            if obj.get("type") == "turn_context" and isinstance(p.get("model"), str):
                modelo = p["model"].strip()
            if p.get("type") != "token_count":
                continue
            rl = p.get("rate_limits")
            if isinstance(rl, dict) and ts >= rl_ts:
                cands = parsear_codex_rate_limits(rl, agora.timestamp(), tz=agora.tzinfo)
                if cands or rl.get("plan_type"):
                    rl_ts = ts
                    janelas = cands
                    if rl.get("plan_type"):
                        plano = str(rl["plan_type"]).strip().capitalize()
            info = p.get("info") if isinstance(p.get("info"), dict) else {}
            ult = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
            if ult and ts >= inicio_dia:
                tot = int(ult.get("total_tokens") or 0)
                chave_dedup = (str(arq), obj.get("timestamp") or str(tot))
                if tot > 0 and chave_dedup not in vistos_total:
                    vistos_total.add(chave_dedup)
                    tok_hoje += tot
                    if ts >= inicio_5h:
                        tok_5h += tot

    auth_arq = pasta / "auth.json"
    if not auth_arq.is_file() and wsl_pastas:
        for wp in wsl_pastas:
            cand = wp / "auth.json"
            try:
                if cand.is_file():
                    auth_arq = cand
                    break
            except OSError:
                continue
    if usar_api and not janelas and auth_arq.is_file() and time.time() >= _backoff_ate.get("codex_api", 0):
        try:
            tokens = json.loads(auth_arq.read_text(encoding="utf-8")).get("tokens") or {}
            tk = tokens.get("access_token")
            if tk and _jwt_expira(tk) > time.time() + 30:
                cache_api = _cache.get("codex_api")
                if cache_api and time.time() - cache_api["ts"] < _CACHE_API_SEG:
                    janelas = cache_api["janelas"]
                    plano = plano or cache_api.get("plano", "")
                else:
                    cod, dados, ra = _http_get_json(
                        "https://chatgpt.com/backend-api/wham/usage",
                        {
                            "Authorization": f"Bearer {tk}",
                            "ChatGPT-Account-Id": str(tokens.get("account_id") or ""),
                            "User-Agent": "codex_cli_rs",
                        },
                    )
                    if cod == 200 and isinstance(dados, dict):
                        rl = dados.get("rate_limit") or dados
                        janelas = parsear_codex_rate_limits(
                            {"primary": rl.get("primary_window"), "secondary": rl.get("secondary_window")},
                            agora.timestamp(), tz=agora.tzinfo,
                        )
                        if dados.get("plan_type"):
                            plano = str(dados["plan_type"]).strip().capitalize()
                        _cache["codex_api"] = {"ts": time.time(), "janelas": janelas, "plano": plano}
                    else:
                        _backoff_ate["codex_api"] = time.time() + (600 if cod in (401, 403) else ra)
        except (OSError, ValueError, TypeError):
            pass

    modelo_fmt = _nome_modelo(modelo)
    return {
        "nome": AGENTES_NOMES["codex"],
        "instalado": instalado,
        "plano": plano or modelo_fmt,
        "modelo": modelo_fmt,
        "janelas": janelas,
        "tokens_hoje": tok_hoje,
        "tokens_5h": tok_5h,
        "status": plano or modelo_fmt or ("Sem dados" if instalado else "Não instalado"),
    }


def ler_copilot(agora: datetime, copilot_dir: Path | None = None, usar_cli: bool = True) -> dict:
    """Lê cotas do GitHub Copilot via `gh api /copilot_internal/user` + sessões locais."""
    pasta = copilot_dir or (Path.home() / ".copilot")
    sess_dir = pasta / "session-state"
    sessoes_hoje = 0
    if sess_dir.is_dir():
        limite = time.time() - 24 * 3600
        try:
            sessoes_hoje = sum(1 for p in sess_dir.iterdir() if p.is_dir() and not p.name.startswith(".") and p.stat().st_mtime >= limite)
        except OSError:
            pass
    instalado = bool(pasta.is_dir() or shutil.which("gh"))

    janelas = []
    plano = ""
    resumo = ""
    if usar_cli:
        gh_bin = shutil.which("gh")
        if gh_bin and time.time() >= _backoff_ate.get("copilot_gh", 0):
            cache_gh = _cache.get("copilot_gh")
            if cache_gh and time.time() - cache_gh["ts"] < 300:
                janelas, plano, resumo = cache_gh["janelas"], cache_gh["plano"], cache_gh["resumo"]
            else:
                try:
                    res = subprocess.run(
                        [gh_bin, "api", "/copilot_internal/user"],
                        capture_output=True, encoding="utf-8", errors="replace", timeout=8, creationflags=_NO_WINDOW,
                    )
                    if res.returncode == 0 and res.stdout.strip():
                        p = parsear_copilot_json(json.loads(res.stdout), tz=agora.tzinfo)
                        janelas, plano, resumo = p["janelas"], p["plano"], p["resumo"]
                        _cache["copilot_gh"] = {"ts": time.time(), "janelas": janelas, "plano": plano, "resumo": resumo}
                    else:
                        _backoff_ate["copilot_gh"] = time.time() + 300
                except (subprocess.TimeoutExpired, OSError, ValueError):
                    _backoff_ate["copilot_gh"] = time.time() + 300
                    if cache_gh:
                        janelas, plano, resumo = cache_gh["janelas"], cache_gh["plano"], cache_gh["resumo"]

    status = plano or resumo or (f"{sessoes_hoje} sessões" if sessoes_hoje else ("Sem dados" if instalado else "Não instalado"))
    return {
        "nome": AGENTES_NOMES["copilot"],
        "instalado": instalado,
        "plano": plano or resumo,
        "modelo": "",
        "janelas": janelas,
        "tokens_hoje": 0,
        "tokens_5h": 0,
        "sessoes_hoje": sessoes_hoje,
        "status": status,
    }


def ler_muse(
    agora: datetime,
    muse_dir: Path | None = None,
    muse_cfg: Path | None = None,
    incluir_wsl: bool = True,
) -> dict:
    """Lê sessões/tokens locais do Muse Code CLI (`~/.local/share/muse/sessions`)."""
    data_dir = muse_dir or Path(os.environ.get("MUSE_HOME") or (Path.home() / ".local" / "share" / "muse"))
    cfg_dir = muse_cfg or (Path.home() / ".config" / "muse")
    wsl_dirs: list[Path] = []
    wsl_tem = False
    if incluir_wsl and muse_dir is None:
        for h in descobrir_homes_wsl():
            d_cand = h / ".local" / "share" / "muse"
            c_cand = h / ".config" / "muse"
            try:
                if d_cand.is_dir():
                    wsl_dirs.append(d_cand)
                    wsl_tem = True
                elif c_cand.is_dir():
                    wsl_tem = True
            except OSError:
                continue
    sess_dirs = [d / "sessions" for d in [data_dir, *wsl_dirs]]
    instalado = bool(data_dir.is_dir() or cfg_dir.is_dir() or wsl_tem or shutil.which("muse"))

    inicio_dia = agora.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    inicio_5h = agora.timestamp() - 5 * 3600
    tok_hoje = 0
    tok_5h = 0
    modelo = ""
    arqs: list[Path] = []
    for sd in sess_dirs:
        try:
            if sd.is_dir():
                arqs.extend(sd.rglob("*.jsonl"))
        except OSError:
            continue
    if arqs:
        for arq in _arquivos_recentes(arqs, 24 * 3600):
            try:
                linhas = arq.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for ln in linhas:
                if not ln.strip():
                    continue
                try:
                    obj = json.loads(ln)
                except ValueError:
                    continue
                ts = _ts_utc(obj.get("timestamp") or obj.get("created_at"))
                if ts is None or ts < inicio_dia:
                    continue
                u = obj.get("usage") if isinstance(obj.get("usage"), dict) else obj
                tot = int(u.get("total_tokens") or (int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)))
                if tot > 0:
                    tok_hoje += tot
                    if ts >= inicio_5h:
                        tok_5h += tot
                if isinstance(obj.get("model"), str) and obj["model"].strip():
                    modelo = _nome_modelo(obj["model"])

    status = modelo or (f"{fmt_tokens(tok_hoje)} tok" if tok_hoje else ("Local" if instalado else "Sem sessões"))
    return {
        "nome": AGENTES_NOMES["muse"],
        "instalado": instalado,
        "plano": modelo or ("Local" if instalado else ""),
        "modelo": modelo,
        "janelas": [],
        "tokens_hoje": tok_hoje,
        "tokens_5h": tok_5h,
        "status": status,
    }


def registrar_alerta(alertas: dict, ev: dict, agora: datetime) -> dict:
    """Registra ou limpa alerta de espera enviado via `POST /event` (`tipo='agente'`)."""
    raw_ag = str(ev.get("agente") or "").strip().lower()
    if not raw_ag or len(raw_ag) > 24 or not all(c.isalnum() or c in "-_" for c in raw_ag):
        raise ValueError("agente inválido")
    est = str(ev.get("estado") or "esperando").strip().lower()
    if est not in _ESTADOS_ALERTA:
        raise ValueError("estado de agente inválido")
    if est in ("ocioso", "limpar"):
        alertas.pop(raw_ag, None)
        return alertas
    ttl = 600
    if ev.get("ttl") is not None:
        if isinstance(ev["ttl"], bool) or not isinstance(ev["ttl"], (int, float)):
            raise ValueError("ttl inválido")
        ttl = int(ev["ttl"])
        if not (10 <= ttl <= 3600):
            raise ValueError("ttl fora de 10..3600")
    nome = AGENTES_NOMES.get(raw_ag, raw_ag.capitalize())
    proj = " ".join(str(ev.get("projeto") or "").split())[:40]
    msg = " ".join(str(ev.get("mensagem") or "").split())[:120]
    alertas[raw_ag] = {
        "agente": raw_ag,
        "nome": nome,
        "estado": est,
        "projeto": proj,
        "mensagem": msg,
        "ate": agora + timedelta(seconds=ttl),
        "ts": agora,
    }
    return alertas


def alerta_prioritario(alertas: dict | None, agora: datetime) -> dict | None:
    """Remove alertas expirados e devolve o mais urgente (`permissao` > `esperando`)."""
    if not isinstance(alertas, dict) or not alertas:
        return None
    for k in [k for k, v in alertas.items() if not isinstance(v, dict) or not v.get("ate") or v["ate"] <= agora]:
        alertas.pop(k, None)
    candidatos = [v for v in alertas.values() if v.get("estado") in ("permissao", "esperando")]
    if not candidatos:
        return None
    candidatos.sort(key=lambda v: (1 if v["estado"] == "permissao" else 0, v["ts"].timestamp()), reverse=True)
    return candidatos[0]


def coletar_agentes(agora: datetime, alertas: dict | None = None, forcar: bool = False) -> dict:
    """Coleta estado resumido dos 6 agentes com cache interno de 60 s."""
    prev = _cache.get("resumo_geral")
    if not forcar and prev and time.time() - prev["ts"] < _CACHE_LOCAL_SEG:
        itens = {k: dict(v) for k, v in prev["itens"].items()}
    else:
        claude_d = ler_claude(agora)
        itens = {
            "antigravity": ler_antigravity(agora),
            "claude": claude_d,
            "codex": ler_codex(agora),
            "copilot": ler_copilot(agora),
            "muse": ler_muse(agora),
            "duet": ler_duet(agora, claude_d),
        }
        _cache["resumo_geral"] = {"ts": time.time(), "itens": {k: dict(v) for k, v in itens.items()}}

    al_prio = alerta_prioritario(alertas, agora)
    for k, item in itens.items():
        al_k = (alertas or {}).get(k)
        item["alerta"] = dict(al_k) if (isinstance(al_k, dict) and al_k.get("ate") and al_k["ate"] > agora) else None
    return {"itens": itens, "alerta_ativo": dict(al_prio) if al_prio else None, "atualizado": agora}
