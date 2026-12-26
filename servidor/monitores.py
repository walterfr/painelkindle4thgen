"""Monitores externos (GitHub PRs/CI e disponibilidade de sites) em stdlib."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_CACHE: dict = {}
_BACKOFF: dict = {}
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

_GH_CACHE_TTL = 300.0
_SITES_CACHE_TTL = 120.0
_USER_AGENT = "kindle-painel/1.0"
_FALHAS_CI = ("failure", "timed_out", "cancelled")


def parsear_gh_prs(dados: list) -> list[dict]:
    """Converte saída JSON de `gh search prs` para lista resumida (máx. 5)."""
    prs: list[dict] = []
    for item in dados or ():
        if not isinstance(item, dict):
            continue
        repo_raw = item.get("repository")
        if isinstance(repo_raw, dict):
            repo = str(repo_raw.get("nameWithOwner") or repo_raw.get("name") or "").strip()
        else:
            repo = str(repo_raw or "").strip()
        try:
            num = int(item.get("number") or 0)
        except (TypeError, ValueError):
            num = 0
        titulo = str(item.get("title") or "").strip()[:50]
        prs.append({"repo": repo, "num": num, "titulo": titulo})
        if len(prs) >= 5:
            break
    return prs


def parsear_gh_runs(dados: list, repo: str) -> list[dict]:
    """Filtra execuções do `gh run list` que falharam, expiraram ou foram canceladas."""
    falhas: list[dict] = []
    for item in dados or ():
        if not isinstance(item, dict):
            continue
        conclusao = str(item.get("conclusion") or "").strip().lower()
        if conclusao not in _FALHAS_CI:
            continue
        nome = str(item.get("name") or item.get("headBranch") or "").strip()[:30]
        falhas.append({"repo": repo, "nome": nome, "conclusao": conclusao})
    return falhas


def estado_repo(runs: list | None, repo: str) -> dict:
    """Última execução do repositório: ok, falhou, rodando, sem_ci ou erro (gh não respondeu)."""
    if runs is None:
        return {"repo": repo, "nome": "", "estado": "erro"}
    if not runs:
        return {"repo": repo, "nome": "", "estado": "sem_ci"}
    nome = str(runs[0].get("name") or runs[0].get("headBranch") or "").strip()[:30]
    conclusao = str(runs[0].get("conclusion") or "").strip().lower()
    estado = "rodando" if not conclusao else "falhou" if conclusao in _FALHAS_CI else "ok"
    return {"repo": repo, "nome": nome, "estado": estado}


def _executar_gh(gh_bin: str, args: list[str]) -> tuple[bool, list | None]:
    """Executa comando `gh` com timeout e retorna `(ok, json_list)`."""
    try:
        res = subprocess.run(
            [gh_bin, *args],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=_NO_WINDOW,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False, None
    if res.returncode != 0:
        return False, None
    try:
        dados = json.loads(res.stdout or "[]")
    except json.JSONDecodeError:
        return False, None
    if not isinstance(dados, list):
        return False, None
    return True, dados


def coletar_github(repos_ci=None, forcar: bool = False) -> dict:
    """Coleta PRs aguardando review e falhas de CI via `gh` com cache e backoff."""
    agora = time.monotonic()
    repos_validos: list[str] = []
    for r in repos_ci or ():
        rs = str(r or "").strip()
        if rs and not rs.startswith("-") and _REPO_RE.match(rs) and rs not in repos_validos:
            repos_validos.append(rs)
            if len(repos_validos) >= 5:
                break

    cache_atual = _CACHE.get("github")
    if not forcar:
        if (
            isinstance(cache_atual, dict)
            and (agora - cache_atual.get("ts", 0.0)) < _GH_CACHE_TTL
            and cache_atual.get("repos") == repos_validos
        ):
            return cache_atual["dados"]
        bo = _BACKOFF.get("github")
        if isinstance(bo, dict) and bo["repos"] == repos_validos and agora < bo["ate"]:
            return bo["dados"]

    gh_bin = shutil.which("gh")
    if not gh_bin:
        return {"reviews": [], "ci_falhas": [], "repos": [], "ok": False}

    prev = cache_atual["dados"] if isinstance(cache_atual, dict) else {}
    ok_prs, prs_json = _executar_gh(
        gh_bin,
        [
            "search",
            "prs",
            "--review-requested=@me",
            "--state=open",
            "--limit",
            "5",
            "--json",
            "repository,title,number",
        ],
    )
    reviews = parsear_gh_prs(prs_json) if ok_prs and prs_json is not None else list(prev.get("reviews") or [])

    ci_falhas: list[dict] = []
    repos: list[dict] = []
    ok_ci = True
    for repo in repos_validos:
        ok_repo, runs_json = _executar_gh(
            gh_bin,
            [
                "run",
                "list",
                "-R",
                repo,
                "--limit",
                "1",
                "--json",
                "name,status,conclusion,headBranch",
            ],
        )
        repos.append(estado_repo(runs_json if ok_repo else None, repo))
        if ok_repo and runs_json is not None:
            ci_falhas.extend(parsear_gh_runs(runs_json, repo))
        else:
            ok_ci = False

    if not ok_ci and not ci_falhas and prev.get("ci_falhas"):
        ci_falhas = [x for x in prev["ci_falhas"] if x.get("repo") in repos_validos]

    ok_geral = ok_prs and ok_ci
    resultado = {"reviews": reviews, "ci_falhas": ci_falhas, "repos": repos, "ok": ok_geral}

    if ok_geral:
        _BACKOFF.pop("github", None)
        _CACHE["github"] = {"ts": agora, "repos": repos_validos, "dados": resultado}
    else:
        tentativas = int((_BACKOFF.get("github") or {}).get("tentativas", 0)) + 1
        espera = min(900.0, 60.0 * (2 ** min(tentativas - 1, 4)))
        _BACKOFF["github"] = {"tentativas": tentativas, "ate": agora + espera, "repos": repos_validos, "dados": resultado}
        if isinstance(cache_atual, dict):
            _CACHE["github"] = {"ts": agora, "repos": repos_validos, "dados": resultado}

    return resultado


_CONTRIB_QUERY = ("query{viewer{login contributionsCollection{contributionCalendar{totalContributions "
                  "weeks{contributionDays{contributionCount date}}}}}}")


def resumir_contribuicoes(dias: list[tuple[str, int]], hoje: str) -> dict:
    """dias: [(AAAA-MM-DD, n)] em ordem. Sequência atual (hoje sem nada ainda não quebra), recorde,
    total e esta semana x a anterior (7 dias corridos)."""
    contagens = [n for d, n in dias if d <= hoje]
    atual = 0
    for i, n in enumerate(reversed(contagens)):
        if n > 0:
            atual += 1
        elif i > 0:  # hoje zerado não conta como quebra
            break
    recorde = corrida = 0
    for n in contagens:
        corrida = corrida + 1 if n > 0 else 0
        recorde = max(recorde, corrida)
    return {"total": sum(contagens), "sequencia": atual, "recorde": recorde,
            "semana": sum(contagens[-7:]), "semana_ant": sum(contagens[-14:-7])}


def coletar_contribuicoes(forcar: bool = False) -> dict | None:
    """Calendário de contribuições do usuário logado no `gh` (GraphQL), 1 consulta por hora."""
    agora = time.monotonic()
    c = _CACHE.get("contrib")
    if not forcar and isinstance(c, dict) and agora - c["ts"] < 3600:
        return c["dados"]
    gh_bin = shutil.which("gh")
    dados = c["dados"] if isinstance(c, dict) else None
    if gh_bin:
        try:
            res = subprocess.run([gh_bin, "api", "graphql", "-f", f"query={_CONTRIB_QUERY}"],
                                 capture_output=True, encoding="utf-8", errors="replace",
                                 timeout=15, creationflags=_NO_WINDOW)
            v = json.loads(res.stdout)["data"]["viewer"] if res.returncode == 0 else None
        except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError):
            v = None
        if v:
            cal = v["contributionsCollection"]["contributionCalendar"]
            dias = [(d["date"], int(d["contributionCount"])) for w in cal["weeks"] for d in w["contributionDays"]]
            dados = {"login": v.get("login", ""), "dias": dias}
    _CACHE["contrib"] = {"ts": agora if dados else agora - 3000, "dados": dados}  # falhou: tenta em 10 min
    return dados


def _requisitar_http(url: str, metodo: str, timeout: float) -> tuple[int, str]:
    """Executa requisição HTTP única retornando `(codigo, erro)` sem propagar exceções."""
    req = urllib.request.Request(
        url,
        method=metodo,
        headers={"User-Agent": _USER_AGENT},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", resp.getcode()) or 0), ""
    except urllib.error.HTTPError as exc:
        codigo = int(exc.code or 0)
        try:
            exc.close()
        except Exception:
            pass
        return codigo, "" if 200 <= codigo < 400 else f"HTTP {codigo}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        motivo = getattr(exc, "reason", exc)
        return 0, str(motivo)[:60]


def checar_site(item, timeout: int | float = 6) -> dict:
    """Verifica disponibilidade de uma URL HTTP/HTTPS via HEAD (fallback GET em 405/501)."""
    if isinstance(item, dict):
        url = str(item.get("url") or "").strip()
        nome_raw = str(item.get("nome") or "").strip()
    else:
        url = str(item or "").strip()
        nome_raw = ""

    parsed = urllib.parse.urlparse(url)
    nome = (nome_raw or parsed.netloc or url)[:30]
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return {
            "nome": nome,
            "url": url,
            "ok": False,
            "codigo": 0,
            "ms": 0,
            "erro": "URL inválida",
        }

    inicio = time.monotonic()
    codigo, erro = _requisitar_http(url, "HEAD", timeout)
    if codigo in (405, 501):
        codigo, erro = _requisitar_http(url, "GET", timeout)
    ms = max(0, int(round((time.monotonic() - inicio) * 1000)))
    ok = 200 <= codigo < 400
    return {
        "nome": nome,
        "url": url,
        "ok": ok,
        "codigo": codigo,
        "ms": ms,
        "erro": "" if ok else erro,
    }


def coletar_sites(sites, forcar: bool = False) -> dict:
    """Monitora até 8 sites HTTP/HTTPS com cache de 120 s."""
    lista = list(sites or ())[:8]
    if not lista:
        return {"itens": [], "caidos": []}

    chave = json.dumps(lista, sort_keys=True, ensure_ascii=False, default=str)
    agora = time.monotonic()
    cache_atual = _CACHE.get("sites")
    if (
        not forcar
        and isinstance(cache_atual, dict)
        and cache_atual.get("chave") == chave
        and (agora - cache_atual.get("ts", 0.0)) < _SITES_CACHE_TTL
    ):
        return cache_atual["dados"]

    itens = [checar_site(s) for s in lista]
    resultado = {"itens": itens, "caidos": [x for x in itens if not x["ok"]]}
    _CACHE["sites"] = {"ts": agora, "chave": chave, "dados": resultado}
    return resultado
