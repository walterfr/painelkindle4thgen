# Painel e-ink no Kindle 4 (Non-Touch)

Kindle 4 com jailbreak vira um painel em paisagem: relógio, clima, agenda (Google Agenda), música tocando no PC (com capa) e notificações do Windows. O PC renderiza tudo em PNG; o Kindle só baixa pela Wi-Fi e desenha.

- [PLANO.md](PLANO.md) — arquitetura, decisões, fases
- [JAILBREAK.md](JAILBREAK.md) — jailbreak + SSH pela Wi-Fi
- `servidor/` — servidor Python (Windows): `pip install -r requirements.txt`, copiar `config.example.json` para `config.local.json`, `python servidor.py`. Teste: `python test_servidor.py`
- `kindle/` — acesso SSH ao Kindle (`ssh_config.example`)
