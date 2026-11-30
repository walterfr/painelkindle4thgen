# Painel e-ink no Kindle 4 (Non-Touch)

Kindle 4 com jailbreak vira um painel em paisagem: relógio, clima, agenda (Google Agenda), música tocando no PC (com capa) e notificações do Windows. O PC renderiza tudo em PNG; o Kindle só baixa pela Wi-Fi e desenha.

- [PLANO.md](PLANO.md) — arquitetura, decisões, fases
- [JAILBREAK.md](JAILBREAK.md) — jailbreak + SSH pela Wi-Fi
- `servidor/` — servidor Python (Windows): `pip install -r requirements.txt`, copiar `config.example.json` para `config.local.json`, `python servidor.py`. Teste: `python test_servidor.py`
- `kindle/` — acesso SSH ao Kindle (`ssh_config.example`), `painel.sh` (ciclo no Kindle, vai para `/mnt/us/painel/`), `painel.init` (vai para `/etc/init.d/painel` + link `/etc/rc5.d/S99painel`)

## Operação

- PC: `servidor\instalar_tarefa.ps1` uma vez → servidor sobe ao fazer logon. Log: `servidor\servidor.log`.
- Kindle: inicia sozinho 90 s após ligar. Na bateria dorme entre minutos (SSH indisponível); na tomada fica acordado com SSH.
- Parar o painel: `ssh -F kindle/ssh_config kindle 'touch /tmp/PARAR'` (volta para a tela normal do Kindle em até 1 min).
- Desligar de vez / emergência: criar `painel/DESLIGADO` no pendrive do Kindle (nos 90 s após ligar ele ainda é um Kindle normal).
