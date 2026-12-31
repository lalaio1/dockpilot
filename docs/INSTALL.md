# Instalação do DockPilot no Linux

Este guia cobre a instalação user-local do DockPilot em Linux (sem root),
o comando `dockpilot`, o auto-update e a desinstalação. O instalador oficial é
o `install.sh` na raiz do repositório.

> Requisitos: Linux, Python **3.11 ou superior** com `venv`/`pip`, e `git`
> (necessário para clonar e para auto-update/`dockpilot update`). Docker é
> necessário para o DockPilot administrar containers, mas não é instalado por
> este script. O instalador **não executa `sudo`** e não requer root.

## Instalação em uma linha (curl)

```bash
curl -fsSL https://raw.githubusercontent.com/lalaio1/dockpilot/main/install.sh | bash -s -- --yes
```

Sem `--yes`, o instalador pergunta (via terminal) se deseja instalar o comando
`dockpilot` no PATH e ativar o auto-update. Em um terminal interativo também é
possível usar:

```bash
curl -fsSL https://raw.githubusercontent.com/lalaio1/dockpilot/main/install.sh | bash
```

Ao ser executado fora de um checkout local, o instalador clona o repositório
em `~/.local/share/dockpilot` (ou em `$DOCKPILOT_HOME`, ou no caminho de
`--dir`). Para usar outra URL/branch:

```bash
DOCKPILOT_REPO_URL=https://github.com/seu-usuario/dockpilot.git \
DOCKPILOT_BRANCH=main \
curl -fsSL https://raw.githubusercontent.com/lalaio1/dockpilot/main/install.sh | bash -s -- --yes
```

## Instalação a partir do clone (checkout local)

```bash
git clone https://github.com/lalaio1/dockpilot.git
cd dockpilot
./install.sh
```

Quando executado dentro do repositório, o próprio checkout é usado (não há
cópia nem clone adicional), de forma idempotente. Rodar o instalador de novo
reaproveita a instalação existente, recria/valida o `.venv` apenas se
necessário e atualiza o wrapper/auto-update.

Com opções não interativas:

```bash
./install.sh --yes --with-path --auto-update
./install.sh --yes --no-path --no-auto-update
./install.sh --yes --dir /caminho/para/dockpilot --no-path
```

## Opções do `install.sh`

| Opção | Descrição |
| --- | --- |
| `-y`, `--yes` | Modo não interativo; aceita os padrões (instalar comando no PATH: sim; auto-update: sim). |
| `--with-path` | Instala o comando `dockpilot` em `~/.local/bin` (ou `$DOCKPILOT_BIN_DIR`) e adiciona esse diretório ao PATH do shell se necessário. |
| `--no-path` | Não instala o comando no PATH nem altera arquivos de shell. Use `~/.local/share/dockpilot/scripts/dockpilot` diretamente. |
| `--auto-update` | Grava auto-update **ativado** em `<instalação>/.auto-update`. |
| `--no-auto-update` | Grava auto-update **desativado** em `<instalação>/.auto-update`. |
| `--dir DIR` | Diretório de instalação (para clone/cópia ou instalação existente). Se omitido dentro de um checkout local, usa o checkout. |
| `--branch BRANCH` | Branch usado no `git clone` (padrão: `DOCKPILOT_BRANCH` ou `main`). |
| `-h`, `--help` | Mostra a ajuda. |

Variáveis de ambiente reconhecidas:

- `DOCKPILOT_HOME`: diretório de instalação quando o script não está em um
  checkout (padrão: `~/.local/share/dockpilot`).
- `DOCKPILOT_REPO_URL`: URL git para clone (padrão:
  `https://github.com/lalaio1/dockpilot.git`).
- `DOCKPILOT_BRANCH`: branch para clone (padrão: `main`).
- `DOCKPILOT_BIN_DIR`: diretório do comando `dockpilot` (padrão:
  `~/.local/bin`).
- `DOCKPILOT_AUTO_UPDATE`: `1`/`0` (ou `on`/`off`, `yes`/`no`) para definir o
  auto-update inicial sem perguntar.
- `PYTHON`: intérprete Python >= 3.11 específico a usar.

O instalador cria/valida `<instalação>/.venv` e instala as dependências com
`pip install --require-hashes -r requirements.txt`. Se as dependências já
estiverem funcionais, a instalação é pulada. O `requirements.txt` do projeto é
usado sem modificações e sem fontes extras de pacotes. Se a `.venv` estiver
incompleta ou com symlink quebrado (após atualização do Python ou mudança de
diretório), o instalador e o wrapper a recriam automaticamente com
`python -m venv --clear`. Com `--dir` absoluto e `--no-path`, o instalador não
exige `HOME` definido.

## PATH e comando `dockpilot`

Ao aceitar instalar o comando, o `install.sh` copia o wrapper para
`~/.local/bin/dockpilot` com o diretório da instalação embutido (assim o
comando continua funcionando mesmo que o checkout original seja movido, desde
que o caminho da instalação exista; rode `install.sh` novamente se mover o
diretório). Se `~/.local/bin` não estiver no `PATH`, um bloco gerenciado é
adicionado ao seu `~/.bashrc`, `~/.zshrc` ou `~/.profile`:

```sh
# >>> dockpilot PATH >>>
export PATH="$HOME/.local/bin:$PATH"
# <<< dockpilot PATH <<<
```

Abra um novo terminal ou recarregue o arquivo (ex.: `source ~/.bashrc`). Você
pode sobrescrever o diretório da instalação em tempo de execução com
`DOCKPILOT_DIR=/caminho/do/dockpilot dockpilot ...`; `DOCKPILOT_HOME` também é
respeitado quando o caminho embutido não existe.

## Usando o `dockpilot`

```text
dockpilot                         # inicia o app em foreground (http://127.0.0.1:8765)
dockpilot start                   # idem
dockpilot start --port 9000       # repassa opções ao app.py
dockpilot start --tunnel          # inicia com túnel HTTPS do Cloudflare
dockpilot stop                    # encerra a instância em execução (e túnel)
dockpilot update                  # git pull --ff-only + dependências se necessário
dockpilot status                  # versão, diretório, auto-update e estado
dockpilot auto-update on|off      # altera o auto-update persistido
dockpilot --version               # mostra a versão (VERSION)
dockpilot --help                  # ajuda do wrapper
```

O app roda em primeiro plano; use outro terminal (ou `Ctrl+C`) para encerrar,
ou `dockpilot stop`. Opções como `--host`, `--port`, `--auth`, `--auth-file` e
`--tunnel` são repassadas ao `app.py`. Sem subcomando, argumentos iniciados
com `-` também são repassados ao app (`dockpilot --port 9000`).

## Auto-update

O auto-update é controlado por, nesta ordem de precedência:

1. Variável de ambiente `DOCKPILOT_AUTO_UPDATE=1|0` (aceita `true/false`,
   `on/off`, `yes/no`);
2. Arquivo `<instalação>/.auto-update` (`on` ou `off`), gravado pelo
   `install.sh` e alterável com `dockpilot auto-update on|off`;
3. Padrão: desativado quando não há arquivo (ex.: execução direta de um
   checkout sem instalar).

Quando ativado, ao iniciar (`dockpilot`/`start`) o wrapper executa
`git fetch` com timeout e, se houver commits novos no upstream, aplica
`git merge --ff-only` (nunca sobrescreve alterações locais: se houver
modificações rastreadas não commitadas, o auto-update é ignorado com aviso).
Se `requirements.txt` mudar, reinstala as dependências no `.venv` com
`--require-hashes`. Falhas de rede/offline ou timeout **não são fatais** e o
app inicia com a versão local. O comando manual `dockpilot update` usa
`git pull --ff-only`, recusa árvore suja e retorna erro se a atualização ou a
instalação de dependências falhar.

A consulta de nova release é separada e leve: o wrapper consulta a API pública
de releases do GitHub (`https://api.github.com/repos/lalaio1/dockpilot/releases/latest`)
com timeout curto (padrão 3 s) e cache em `<instalação>/.update-check` com TTL
padrão de 6 horas. Ela nunca é fatal e pode ser desativada com
`DOCKPILOT_UPDATE_CHECK=0`. Não há webhooks nem envio de credenciais/tokens;
o repositório pode ser trocado com `DOCKPILOT_UPDATE_REPO=owner/repo`.

## Desinstalação

```bash
dockpilot stop                 # se estiver em execução
rm -f ~/.local/bin/dockpilot   # remove o comando (ou $DOCKPILOT_BIN_DIR/dockpilot)
```

Depois, remova o bloco `# >>> dockpilot PATH >>>` ... `# <<< dockpilot PATH <<<`
do seu arquivo de shell (`~/.bashrc`, `~/.zshrc` ou `~/.profile`).

Por fim, remova a instalação:

```bash
# Se instalado por clone em ~/.local/share/dockpilot:
rm -rf ~/.local/share/dockpilot

# Se instalado a partir de um checkout local, remova apenas artefatos de runtime:
rm -rf /caminho/do/checkout/.venv /caminho/do/checkout/data
rm -f /caminho/do/checkout/.auto-update /caminho/do/checkout/.update-check
```

Atenção: `data/` pode conter perfis, configurações e auditoria; faça backup
antes de removê-lo.

## Solução de problemas

- **Python ausente ou antigo**: verifique `python3 --version` (precisa ser
  >= 3.11). Instale conforme sua distribuição:
  - Debian/Ubuntu: `sudo apt update && sudo apt install python3 python3-venv python3-pip`
  - Fedora/RHEL: `sudo dnf install python3 python3-pip`
  - Arch: `sudo pacman -S --needed python python-pip`
  - openSUSE: `sudo zypper install python3 python3-pip`
  - Alpine: `sudo apk add python3 py3-pip py3-virtualenv`
- **`venv`/`ensurepip` ausente** (comum no Debian/Ubuntu): instale
  `python3-venv` (ou `python3.X-venv` correspondente à versão do Python).
- **`dockpilot: command not found`**: abra um novo terminal ou execute
  `source ~/.bashrc`; confira se `~/.local/bin` está no `PATH`; como
  alternativa execute `~/.local/share/dockpilot/scripts/dockpilot`.
- **Falha ao instalar dependências**: verifique conexão HTTPS e proxy; rode o
  `install.sh` novamente (a `.venv` existente é reaproveitada; se estiver
  incompleta ou com symlink quebrado, é recriada com `venv --clear`).
  Manualmente: `.venv/bin/python -m pip install --require-hashes -r requirements.txt`.
- **`git` ausente**: instale `git` (ex.: `sudo apt install git`) ou execute o
  instalador dentro de um checkout local. Sem git o auto-update e
  `dockpilot update` ficam indisponíveis.
- **Offline**: instale a partir de um checkout local; as dependências ainda
  precisam estar em cache ou já presentes no `.venv`. A falha de rede no
  auto-update/release check é ignorada.
- **Porta 8765 ocupada**: use `dockpilot stop` ou inicie com
  `dockpilot --port 9000` / `DOCKPILOT_PORT=9000`.
- **`dockpilot update` falha**: verifique `git status`; alterações locais
  precisam de commit/stash. Divergência de histórico exige intervenção manual
  (o update só faz fast-forward).
- **Docker sem permissão**: adicionar o usuário ao grupo `docker` ou ajustar o
  socket é uma decisão de segurança do sistema (equivalente a root); o
  instalador não altera grupos nem permissões do Docker.
- **Windows/macOS**: este instalador é exclusivo para Linux. No Windows use
  `run.ps1`/`run.bat`; no WSL siga este guia.

## Segurança e HTTPS local

- O DockPilot administra o Docker, o que equivale a privilégio de root no
  host. Mantenha o padrão de escuta em `127.0.0.1:8765`; não exponha a
  interface sem autenticação. Para acesso remoto prefira `--tunnel` (HTTPS do
  Cloudflare com login gerado) ou `--auth-file` com arquivo `chmod 600`.
  `--allow-insecure` só deve ser usado em redes confiáveis e explicitamente.
- O app fala HTTP no loopback. Para HTTPS local, coloque um proxy reverso
  (ex.: Caddy ou Nginx) escutando em `127.0.0.1`/TLS e encaminhando para
  `127.0.0.1:8765`, enviando `X-Forwarded-Proto: https`; ou use um túnel SSH:
  `ssh -L 8765:127.0.0.1:8765 usuario@host`. Se usar `--host 0.0.0.0`, o app
  exige autenticação (ou `--allow-insecure` explícito); ainda assim, prefira
  proxy reverso com TLS.
- O instalador não usa `sudo`, não grava segredos e instala apenas no espaço
  do usuário (`~/.local`). O wrapper não contém tokens; a consulta à API do
  GitHub é anônima.
- O auto-update executa código novo do branch remoto configurado; use apenas
  remotos confiáveis (HTTPS) e desative com `--no-auto-update`,
  `dockpilot auto-update off` ou `DOCKPILOT_AUTO_UPDATE=0` se preferir updates
  manuais revisados. O `install.sh` e o wrapper não usam webhooks.
