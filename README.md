# DockPilot

<p align="center">
  <img src="docs/screenshots/dashboard.png" alt="DockPilot — painel de controle do Docker" width="920">
</p>

<p align="center">
  <strong>Seu Docker, sob controle.</strong><br>
  Uma interface web local, completa e bonita para administrar containers, imagens, volumes, redes e terminais — no <strong>Linux</strong> e no <strong>Windows</strong>.
</p>

<p align="center">
  <a href="https://github.com/lalaio1/dockpilot">Repositório</a> ·
  <a href="https://github.com/lalaio1">Autor no GitHub</a> ·
  <a href="https://t.me/lalaio1">Telegram</a>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/vers%C3%A3o-1.4.1-e8a33d" alt="Versão 1.4.1">
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/testes-830%20passando-brightgreen" alt="830 testes passando">
  <img src="https://img.shields.io/badge/Linux%20%7C%20Windows-suportado-555" alt="Linux e Windows">
  <img src="https://img.shields.io/badge/licen%C3%A7a-MIT-blue" alt="Licença MIT">
</p>

> **Aviso de segurança:** o DockPilot concede controle equivalente ao usuário que executa o
> Docker. Por padrão escuta apenas em `127.0.0.1` e não exige login. Bind em interface
> externa (por exemplo `--host 0.0.0.0`) sem autenticação é recusado, a menos que você passe
> `--allow-insecure` explicitamente. Prefira `--auth-file` a `--auth` (a senha em `--auth`
> aparece em `argv` e no histórico do shell). O modo `--tunnel` sempre exige autenticação
> (gera uma senha aleatória forte se `--auth`/`--auth-file` não forem informados). Nunca
> compartilhe as credenciais com pessoas não autorizadas e encerre o túnel quando terminar.

---

## Índice

- [Capturas de tela](#capturas-de-tela)
- [Principais recursos](#principais-recursos)
- [Download](#download)
- [Instalação rápida (Linux)](#instalação-rápida-linux)
- [Requisitos](#requisitos)
- [Execução no Linux](#execução-no-linux)
- [Execução no Windows](#execução-no-windows)
- [Como usar](#como-usar)
- [Linha de comando](#linha-de-comando)
- [Variáveis de ambiente](#variáveis-de-ambiente)
- [Compartilhar pela internet (--tunnel)](#compartilhar-pela-internet---tunnel)
- [Backup e restauração](#backup-e-restauração)
- [API e documentação interativa](#api-e-documentação-interativa)
- [Estrutura do projeto](#estrutura-do-projeto)
- [Testes](#testes)
- [Segurança](#segurança)
- [Solução de problemas](#solução-de-problemas)
- [Contribuindo](#contribuindo)
- [Licença e autor](#licença-e-autor)

---

## Capturas de tela

Todas as imagens abaixo são da interface real do DockPilot, com dados de exemplo.

<table>
  <tr>
    <td width="50%">
      <img src="docs/screenshots/monitor.png" alt="Monitoramento em tempo real">
      <br><strong>Monitoramento</strong> — CPU, memória, rede, disco e processos em tempo real, com gráficos de histórico e intervalo configurável (2–30 s).
    </td>
    <td width="50%">
      <img src="docs/screenshots/containers.png" alt="Lista de containers">
      <br><strong>Containers</strong> — inicie, pare, reinicie, pause, remova, abra logs, arquivos, terminal ou o editor completo; busque, filtre por estado e use ações em lote.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/container-details.png" alt="Detalhes do container com variáveis mascaradas">
      <br><strong>Detalhes do container</strong> — status, portas, redes, volumes, labels e variáveis de ambiente com segredos mascarados por padrão.
    </td>
    <td>
      <img src="docs/screenshots/container-logs.png" alt="Logs do container">
      <br><strong>Logs</strong> — filtro por texto, timestamps, quebra de linhas, acompanhamento automático, cópia, download e segredos mascarados.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/container-editor.png" alt="Editor de container">
      <br><strong>Editar container</strong> — portas, volumes, ambiente, labels, redes, recursos, segurança, healthcheck e terminal, com prévia do <code>docker create</code> e rollback automático.
    </td>
    <td>
      <img src="docs/screenshots/container-new.png" alt="Criar novo container">
      <br><strong>Novo container</strong> — formulário guiado com prévia em tempo real, perfis salvos (modelos) e comandos de inicialização do terminal.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/container-files.png" alt="Arquivos do container">
      <br><strong>Arquivos do container</strong> — navegue pela árvore, crie arquivos/pastas, renomeie, mova, exclua, filtre, copie caminhos, baixe em <code>.tar.gz</code> e envie arquivos por arrastar-e-soltar com progresso e cancelamento.
    </td>
    <td>
      <img src="docs/screenshots/container-file-preview.png" alt="Pré-visualização de arquivo do container">
      <br><strong>Pré-visualização e edição de arquivo</strong> — veja arquivos de texto (até 2 MiB) com destaque de sintaxe, números de linha e busca interna; edite com <code>Ctrl+S</code> e confirme o diff antes de salvar.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/container-terminal.png" alt="Terminal web do container">
      <br><strong>Terminal web</strong> — terminal interativo (xterm.js) com shell detectado automaticamente, comandos de inicialização por container e cópia/colagem.
    </td>
    <td>
      <img src="docs/screenshots/command-palette.png" alt="Busca rápida (Ctrl+K)">
      <br><strong>Busca rápida (Ctrl+K)</strong> — navegue para qualquer tela, limpe recursos, exporte backup e abra containers sem tirar as mãos do teclado.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/images.png" alt="Imagens locais">
      <br><strong>Imagens</strong> — liste, puxe, construa via Dockerfile (contexto no servidor, <code>.tar.gz</code> enviado pelo navegador ou repositório Git), execute, inspecione, marque tags, remova e limpe imagens não utilizadas.
    </td>
    <td>
      <img src="docs/screenshots/image-store.png" alt="Loja interna de imagens">
      <br><strong>Loja de imagens</strong> — catálogo 100% offline com 28 imagens oficiais (7 Windows, 16 Linux e 5 Outros), filtros por sistema operacional e versões reais.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/volumes.png" alt="Gerenciamento de volumes">
      <br><strong>Volumes</strong> — crie, inspecione (JSON com segredos mascarados), limpe volumes sem uso e visualize driver, escopo, data e labels.
    </td>
    <td>
      <img src="docs/screenshots/networks.png" alt="Gerenciamento de redes">
      <br><strong>Redes</strong> — crie, inspecione e remova redes do usuário; redes padrão do Docker aparecem protegidas contra remoção.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/cleanup.png" alt="Limpeza segura de recursos">
      <br><strong>Limpeza segura</strong> — pré-visualize o que será removido e o espaço recuperável; nada é apagado sem sua confirmação.
    </td>
    <td>
      <img src="docs/screenshots/login.png" alt="Tela de login do DockPilot">
      <br><strong>Acesso protegido</strong> — login por sessão (12 h) com limite de tentativas, proteção CSRF e encerramento dos terminais no logout.
    </td>
  </tr>
  <tr>
    <td>
      <img src="docs/screenshots/settings.png" alt="Configurações do DockPilot">
      <br><strong>Configurações</strong> — shell e comandos padrão, intervalo de atualização, confirmações, fonte e scrollback do terminal, cor de destaque, backup, auditoria local e dados do Docker Engine.
    </td>
    <td>
      <img src="docs/screenshots/help.png" alt="Ajuda e guia rápido">
      <br><strong>Ajuda e guia rápido</strong> — primeiros passos, glossário, atalhos de teclado, boas práticas e perguntas frequentes direto na interface.
    </td>
  </tr>
</table>

<p align="center">
  <img src="docs/screenshots/mobile.png" alt="DockPilot no celular" width="300">
  <br><strong>No celular</strong> — a interface se adapta a telas pequenas; com <code>--tunnel</code>, funciona em qualquer navegador sem instalar nada no cliente.
</p>

---

## Principais recursos

- **Visão geral:** status do Docker, contadores, uso de disco, resumo de recursos com gráficos compactos (CPU, memória, rede e processos), containers em destaque, uso de disco por tipo e atalhos para monitoramento, limpeza, backup e ajuda.
- **Monitoramento:** página com CPU, memória, rede e disco em tempo real — medidores do host, gráficos de histórico, busca, ordenação, pausar/retomar e intervalo de coleta configurável (2–30 s), com **histórico leve por container** (CPU, RAM e rede em sparklines) e **destaque/alerta para containers `unhealthy` ou reiniciando**, inclusive quando aparecem sem métricas.
- **Containers:** iniciar, parar, reiniciar, pausar, remover, logs, inspeção, execução de comandos, terminal web (xterm.js), filtros por estado, busca, **ações em lote** (selecionar vários e iniciar/parar/reiniciar/pausar/retomar) e **duplicar container** como modelo no editor. A lista é atualizada em tempo quase real pelos **eventos do Docker** (`GET /api/system/events/stream`), com debounce e fallback de atualização periódica.
- **Arquivos de containers em execução:** botão **Arquivos** na linha, no menu e nos detalhes do container (somente em execução). Navegue pela árvore de pastas com carga preguiçosa, filtre, copie caminhos, vá para a raiz ou para o `WorkingDir`, **crie arquivos e pastas**, **renomeie**, **mova** (um ou vários itens) e **exclua** com confirmação, sempre com validação de caminhos e proteção contra traversal/symlinks. Pré-visualize arquivos de texto (até 2 MiB, com detecção de binários) com **destaque de sintaxe, números de linha e busca interna** (`Ctrl+F`), e **edite/salve** com `Ctrl+S` mediante **confirmação com diff de linhas** antes de gravar (a gravação é atômica no container e preserva permissões quando possível). Baixe um arquivo individual ou uma pasta/seleção múltipla em `.tar.gz` (até 100 itens, 2000 arquivos, 5000 entradas, 128 MiB por arquivo, 256 MiB no total e profundidade 64) e envie arquivos por **arrastar-e-soltar** ou pelo seletor, com **barra de progresso e cancelamento** (até 64 MiB por arquivo) e confirmação antes de sobrescrever. A árvore indica links simbólicos e arquivos especiais sem segui-los. Usa scripts POSIX fixos via `docker exec` dentro do container; por isso requer um container Linux/POSIX com `/bin/sh` (funciona também em containers Linux no Docker Desktop do Windows) e mostra mensagem clara em containers Windows nativos sem shell POSIX.
- **Logs:** filtro por texto, timestamps, quebra de linhas, acompanhamento automático **via streaming SSE** (`GET /api/containers/{name}/logs/stream`, sem polling), reconexão automática, cópia e download, com segredos mascarados por padrão.
- **Abrir no terminal do PC:** gera o comando `docker exec -it` pronto para copiar e colar no terminal da máquina que executa o Docker (inclui shell, diretório de trabalho e variáveis do terminal; inicia ou retoma o container antes, se necessário). Quando o DockPilot roda na mesma máquina com ambiente gráfico e um emulador instalado (gnome-terminal, konsole, xterm etc.), tenta abrir direto; no Windows, abre uma janela do PowerShell com o comando codificado, quando `powershell.exe`/`pwsh` está disponível.
- **Terminal com init commands:** cada container pode ter shell, variáveis e uma lista de comandos executados automaticamente ao abrir uma nova sessão de terminal — útil para containers efêmeros que perdem alterações ao serem reiniciados. No Windows, o terminal web usa ConPTY via `pywinpty`; no Linux/POSIX continua usando o PTY nativo.
- **Editor completo de containers:** portas, volumes, ambiente, labels, redes, recursos, segurança, healthcheck, política de reinício, argumentos extras etc., com prévia do comando `docker create` e opção de começar a partir de um perfil salvo (modelo).
- **Edição sem recriar:** alterações estruturais ficam salvas como pendentes; ao aplicar, o container é recriado preservando a configuração e o terminal. Mudanças apenas de terminal valem sem recriar.
- **Imagens e loja interna:** listar, puxar, construir via Dockerfile, executar container avulso, inspecionar, marcar tag, remover e limpar imagens não utilizadas. **Pull e build mostram o progresso em tempo real via SSE** (`POST /api/images/pull/stream` e `/api/images/build/stream`), com painel de log com contagem de linhas e cronômetro, botão **Cancelar** e fallback automático para os endpoints bloqueantes quando o streaming não está disponível. O modal **Construir imagem** oferece **três origens de contexto**: **Servidor** (caminho local, como antes), **Upload .tar.gz** (envio do contexto pelo navegador com barra de progresso e cancelamento) e **Git** (clone raso de repositório `http://`/`https://` com branch ou tag opcional). Contextos de upload e Git são **gerenciados e temporários** (até 6 horas, descartados ao fechar o modal) e o modal traz um **editor de Dockerfile no navegador**: se preenchido, o texto é gravado no contexto antes do build; se ficar em branco, vale o Dockerfile enviado/clonado. O modal também oferece modelos prontos (Node, Python, Go e multi-stage), argumentos e labels em editor chave/valor, switches de `--no-cache` e `--pull`, opções avançadas (`--target`, `--network`, `--add-host`, `--cache-from`, `--cache-to`, `--no-cache-filter`), pré-visualização ao vivo do comando com valores sensíveis mascarados, histórico local dos últimos 8 builds (sem armazenar segredos) e, ao concluir, um atalho para criar um container com a imagem recém-construída. A tela tem duas abas: **Minhas imagens** (busca, filtros Todas/Em uso/Ociosas/Dangling, ordenação, badge de sistema operacional, 4º indicador de imagens do catálogo já baixadas, cópia de referência/comando) e **Loja de imagens** — catálogo curado 100% offline com **28 imagens** (7 Windows, 16 Linux e 5 Outros, 87 referências/versões reais), busca sem acento, filtros por categoria, filtro “Já baixadas”, seleção de versão por card ou no modal de detalhes, comando `docker pull`, download com bloqueio de pulls duplicados, modo “Usar”/“Executar” e estado local atualizado automaticamente. O catálogo de imagens Windows é destinado a hosts Windows com containers Windows (Docker Desktop em modo Windows containers ou Windows Server); em hosts Linux elas aparecem com aviso e o pull depende do Docker local.
- **Aplicações prontas:** catálogo com **52 aplicativos em 8 categorias** (Linguagens, Bancos de dados, Web e proxy, DevOps, Monitoramento, Mídia, Produtividade e Segurança), 100% offline e somente leitura (`GET /api/apps` e `GET /api/apps/{id}`), com busca sem acento, filtros por categoria, versões reais, detalhes e indicação de apps já instalados. O modal de implantação configura nome, versão, variáveis, portas, volumes, política de reinício, capacidades extras e healthcheck, mostra a prévia do `docker create` com segredos mascarados e cria o container pelo fluxo existente (`POST /api/containers`). Segredos obrigatórios são gerados no próprio navegador com `crypto.getRandomValues` (o `APP_KEY` do 2FAuth é gerado com exatamente 32 caracteres) e nunca são salvos no histórico local, que guarda apenas metadados das implantações.
- **Volumes e redes:** criar, listar, inspecionar (JSON com segredos mascarados), remover (com proteção contra remoção destrutiva), limpar recursos sem uso e visualizar uso/labels.
- **Limpeza segura (prune):** modal com pré-visualização do que será removido e do espaço potencialmente recuperável, escolhendo containers parados, imagens sem uso (inclusive com tag, opcional), volumes, redes e cache de build — nada é removido sem confirmação.
- **Backup e restauração:** exportação/importação em JSON das preferências e dos perfis salvos, com revisão do conteúdo e modos **mesclar** ou **substituir tudo**.
- **Busca rápida (Ctrl+K) e Ajuda:** paleta de comandos para navegar, limpar recursos, exportar backup e abrir containers; página de ajuda com primeiros passos, glossário, atalhos de teclado, boas práticas e perguntas frequentes.
- **Configurações:** shell e comandos padrão, intervalo de atualização, confirmações de ações destrutivas, fonte e scrollback do terminal, intervalo de monitoramento, **cor de destaque** (caramelo, azul, esmeralda, violeta, rosa ou ciano), backup/restauração, **cartão de atualizações** com versão atual/última release e verificação manual, e **auditoria local** (ativável, com retenção configurável de 1 a 10.000 entradas, visualização e limpeza do registro). O histórico fica em `data/audit.jsonl` e registra ações administrativas e eventos de autenticação (`auth.login`, `auth.login.failed`, `auth.login.blocked`, `auth.logout`) com status, ator, origem e motivo, sem gravar senhas, tokens, sessões, corpos ou parâmetros de consulta.
- **Atualizações e notificações:** a versão vem de `VERSION` (fonte única, exibida na barra lateral e na API) e a interface consulta `GET /api/system/update` com cache em memória (6 h; 5 min em caso de erro), sem token e com timeout curto. Quando há uma release mais nova no GitHub, a barra superior e as Configurações mostram o aviso com link para a release; a verificação pode ser desativada com `DOCKPILOT_UPDATE_CHECK=0` e o repositório alterado com `DOCKPILOT_UPDATE_REPO=owner/repo`.
- **Windows nativo:** inicializadores `run.ps1` (PowerShell) e `run.bat` (Prompt de Comando) que chamam `run.py`; Docker Desktop/CLI via PowerShell/CMD sem depender de Bash/WSL; PID e `--stop` com Win32 (`OpenProcess`/`WaitForSingleObject`, `taskkill /T` e `TerminateProcess`); encerramento por árvore de processos; `cloudflared.exe` oficial verificado; terminal web por ConPTY (`pywinpty`); e mesmo conjunto de recursos da versão Linux, com validação automatizada por mocks no Linux.
- **Acessibilidade:** foco visível, armadilha de foco em modais, navegação por teclado na paleta e nos menus, botões com estado de carregamento e respeito a `prefers-reduced-motion`.
- **Acesso protegido:** login por sessão stateful (cookie `HttpOnly`, `SameSite=Lax`, `Secure` atrás de HTTPS, validade de 12 horas), botão **Sair** na barra lateral, proteção de todas as rotas da API e do WebSocket do terminal, limite de tentativas de login e proteção CSRF por `Origin`/`Referer`. O logout revoga a sessão no servidor e encerra os terminais abertos com ela. Login/logout (sucesso, falha e bloqueio por rate-limit/origem) são auditados sem registrar senhas ou tokens.
- **Segredos mascarados na interface:** variáveis de ambiente e labels sensíveis (nomes com `PASSWORD`, `SECRET`, `TOKEN`, `KEY`, `CREDENTIAL`), valores em logs e JSONs de inspeção aparecem mascarados por padrão, com botões **Revelar**/**Ocultar**. Os botões de cópia copiam sempre o conteúdo integral.
- **Compartilhamento gratuito:** `--tunnel` publica o DockPilot por uma URL HTTPS temporária do Cloudflare Quick Tunnel, sem domínio, sem abrir portas no roteador e sem conta.

---

## Download

### Via Git (recomendado)

```bash
git clone https://github.com/lalaio1/dockpilot.git
cd dockpilot
```

Para atualizar depois:

```bash
git pull
```

### Via ZIP

1. Acesse [github.com/lalaio1/dockpilot](https://github.com/lalaio1/dockpilot).
2. Clique em **Code → Download ZIP** (ou baixe um pacote da página de releases, se houver).
3. Extraia o conteúdo em uma pasta de sua preferência, por exemplo `C:\dockpilot` no Windows ou `~/dockpilot` no Linux.
4. Abra a pasta extraída: os arquivos `run.sh`, `run.ps1`, `run.bat` e `run.py` devem ficar juntos na raiz.

> Se o ZIP for extraído por uma ferramenta que não preserva permissões de execução no Linux,
> use `bash run.sh` (ou execute `chmod +x run.sh`) no lugar de `./run.sh`.

---

## Instalação rápida (Linux)

O instalador oficial **`install.sh`** faz uma instalação user-local (sem `sudo`/root),
cria a `.venv`, instala as dependências com `--require-hashes`, instala o comando
`dockpilot` em `~/.local/bin` (opcional) e configura o auto-update (opcional):

```bash
curl -fsSL https://raw.githubusercontent.com/lalaio1/dockpilot/main/install.sh | bash -s -- --yes
```

Ou, a partir de um clone local:

```bash
git clone https://github.com/lalaio1/dockpilot.git
cd dockpilot
./install.sh
```

Sem `--yes`, o instalador pergunta se deseja instalar o comando `dockpilot` no PATH e
ativar o auto-update. Flags principais: `--with-path`/`--no-path`,
`--auto-update`/`--no-auto-update`, `--dir DIR`, `--branch BRANCH` e `-y/--yes`
(veja o guia completo em [`docs/INSTALL.md`](docs/INSTALL.md)).

Com o comando instalado:

```bash
dockpilot                         # inicia em http://127.0.0.1:8765
dockpilot start --port 9000       # repassa opções ao app.py
dockpilot stop                    # encerra a instância e o túnel
dockpilot update                  # git pull --ff-only + dependências se necessário
dockpilot status                  # versão, diretório, auto-update e estado
dockpilot auto-update on|off      # liga/desliga o auto-update persistido
dockpilot --version               # mostra a versão de VERSION
```

- **Auto-update:** quando ativado, ao iniciar o wrapper faz `git fetch` com timeout e
  aplica `git merge --ff-only` se houver commits novos; árvore suja ou falha de rede não
  quebram a inicialização. Se `requirements.txt` mudar, as dependências são reinstaladas
  com `--require-hashes`.
- **Notificação de novas versões:** ao iniciar/atualizar, o wrapper consulta a release mais
  recente na API pública do GitHub (timeout curto, cache de 6 h, sem token) e avisa
  `DockPilot: nova versão disponível ... Atualize com: dockpilot update`. Desative com
  `DOCKPILOT_UPDATE_CHECK=0`; troque o repositório com `DOCKPILOT_UPDATE_REPO=owner/repo`.
- **Sem webhooks:** o instalador, o wrapper e a verificação de releases não cadastram nem
  dependem de webhooks.
- **Somente Linux:** no Windows continue usando `run.ps1`/`run.bat`/`run.py`; no WSL siga
  o guia de instalação Linux.

---

## Requisitos

- **Linux:** Docker Engine/CLI acessível ao usuário atual (ou grupo `docker`).
- **Windows:** Windows 10/11 (ou Windows Server) com **Docker Desktop** (containers Linux ou Windows) ou Docker CLI/Engine acessível pelo PowerShell/CMD; PowerShell 5.1+ para `run.ps1` (ou use `run.bat` no Prompt de Comando). O Docker Desktop deve estar rodando e o usuário precisa ter acesso ao daemon.
- Python **3.11+** (testado com 3.11 e 3.13). No Windows, instale pelo site oficial com **“Add python.exe to PATH”** marcado (ou use o launcher `py -3`). Os inicializadores `run.sh`, `run.ps1`, `run.bat` e `run.py` verificam a versão e mostram uma mensagem clara (em ASCII nos scripts) quando o Python está ausente ou é inferior a 3.11.
- Acesso à internet na primeira execução (para baixar dependências Python e, no modo `--tunnel`, o `cloudflared`).
- Opcional para desenvolvimento/testes: `pytest` e `httpx` (Python); Node.js **18+** com `npm ci` e Playwright **1.55.0** (devDependency) para os testes de front-end e E2E. O uso normal do DockPilot não exige Node.js.
- `git` no `PATH` do servidor é necessário apenas para o Build pelo navegador com origem **Git**.

> **Observação sobre containers Windows:** o terminal web e o navegador de arquivos executam
> um shell dentro do container. O navegador de arquivos usa scripts POSIX fixos via
> `docker exec ... /bin/sh`, então funciona em containers Linux (inclusive no Docker Desktop
> do Windows) e requer um container com `/bin/sh`; em containers Windows nativos (sem shell
> POSIX) ele mostra uma mensagem clara de indisponibilidade. O terminal web no Windows usa
> ConPTY (`pywinpty`) para abrir o shell configurado do container (por exemplo `cmd.exe` em
> containers Windows ou `/bin/sh` em containers Linux).

---

## Execução no Linux

Se você instalou com o `install.sh`, use `dockpilot` (ou `dockpilot start`). Para executar
diretamente a partir do checkout, na pasta do projeto:

```bash
chmod +x run.sh   # apenas se necessário
./run.sh
```

Acesse [http://127.0.0.1:8765](http://127.0.0.1:8765). O `run.sh` é um wrapper POSIX fino
que delega ao `run.py` (o mesmo bootstrap cross-platform usado no Windows); na primeira
execução, uma `venv` é criada em `.venv` e as dependências são instaladas automaticamente.

Exemplos:

```bash
./run.sh                                      # inicia em 127.0.0.1:8765 (sem login)
./run.sh --tunnel                             # local + internet, com login automático
./run.sh --auth ana:'MinhaSenhaForte123'      # local com login (senha visível em argv)
./run.sh --auth-file ~/.dockpilot-auth        # local com login lido de arquivo 0600
./run.sh --host 0.0.0.0 --auth-file ~/.dockpilot-auth   # rede local com login
./run.sh --host 0.0.0.0 --allow-insecure      # SEM login, só em rede confiável (explícito)
./run.sh --install                            # instala/verifica dependências e cloudflared
./run.sh --stop                               # encerra a instância em execução e o túnel
./run.sh --port 9000                          # usa outra porta
python3 app.py --help
```

### Instalação manual das dependências (Linux)

Se preferir não usar o `run.sh` para preparar o ambiente:

```bash
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements.txt
.venv/bin/python app.py
```

### Instalação automática (o que o `run.sh` faz)

- O bootstrap é único: `run.sh` (wrapper POSIX) e `run.ps1`/`run.bat` (wrappers Windows) apenas localizam um Python 3.11+ e delegam para o `run.py`, que verifica as dependências, cria a `venv` em `.venv` (`.venv/bin/python` no POSIX, `.venv\Scripts\python.exe` no Windows) quando necessário e instala `requirements.txt` com `pip install --require-hashes -r requirements.txt`. Se a criação da `venv` não for possível, usa o Python do sistema quando ele já tiver as dependências.
- O arquivo fixa **22 pacotes** em versões exatas (`==`) com hashes SHA-256 de todos os artefatos publicados na PyPI (**622 hashes**), incluindo markers para `exceptiongroup` (apenas Python < 3.11), `uvloop` (fora de Windows/Cygwin/PyPy) e `pywinpty==3.1.2` (apenas `sys_platform == "win32"`, 17 hashes cobrindo wheels cp310–cp315 para `win_amd64`/`win_arm64` e sdist).
- `--tunnel` também baixa o `cloudflared` automaticamente para `.tools/cloudflared` (Linux) ou `.tools\cloudflared.exe` (Windows) quando necessário, com versão fixa **2026.12.2** e SHA-256 verificado. Plataformas Linux suportadas: amd64, arm64, arm, armhf e 386; Windows: amd64/ARM64 e 386. Em outras, use `DOCKPILOT_CLOUDFLARED_BIN`.
- `--stop`, `-h` e `--help` não instalam nada (funcionam sem as dependências Python, mas ainda exigem Python 3.11+), tanto via `run.sh` quanto via `run.ps1`/`run.bat`/`run.py`.
- Nada é configurado para iniciar junto com o PC: não há autostart, systemd, `cron`, Agendador de Tarefas ou registro do Windows. O DockPilot só é executado quando você roda `run.sh`/`run.ps1`/`run.bat`.

Para deixar tudo pré-instalado antes de compartilhar:

```bash
./run.sh --install
```

---

## Execução no Windows

Abra a pasta do projeto no **PowerShell**:

```powershell
.\run.ps1                                     # inicia em 127.0.0.1:8765 (sem login)
.\run.ps1 --tunnel                            # local + internet, com login automático
.\run.ps1 --auth-file "$env:USERPROFILE\.dockpilot-auth"
.\run.ps1 --host 0.0.0.0 --auth-file "$env:USERPROFILE\.dockpilot-auth"
.\run.ps1 --install                           # instala/verifica dependências e cloudflared.exe
.\run.ps1 --stop                              # encerra a instância em execução e o túnel
```

No **Prompt de Comando** (ou clique duplo em `run.bat`):

```bat
run.bat
run.bat --tunnel
run.bat --stop
```

Ou, de forma equivalente, `py -3 run.py` (ou `python run.py`) com as mesmas opções.
Os launchers `run.ps1`/`run.bat` procuram primeiro o Python 3.11+ (`py -3`, depois
`python`) e exibem uma mensagem clara em ASCII quando ele não existe ou é antigo demais.
Acesse [http://127.0.0.1:8765](http://127.0.0.1:8765).

> Se o PowerShell bloquear a execução de scripts por política (`ExecutionPolicy`), rode uma
> vez `powershell -ExecutionPolicy Bypass -File .\run.ps1` ou use `run.bat` / `py -3 run.py`.
> Se o Windows marcar os arquivos baixados da internet como bloqueados (Mark of the Web),
> desbloqueie o ZIP em **Propriedades → Desbloquear** antes de extrair, ou use `run.bat`.

### Instalação manual das dependências (Windows)

```powershell
py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.txt
.venv\Scripts\python.exe app.py
```

---

## Como usar

1. **Inicie o DockPilot** com `./run.sh` (Linux) ou `.\run.ps1` / `run.bat` (Windows) e abra `http://127.0.0.1:8765`.
2. **Baixe, puxe ou construa uma imagem:** abra **Imagens** e use a **Loja de imagens** (catálogo offline), o botão **Puxar imagem** (por exemplo `nginx:alpine`) ou **Construir imagem**. No build, escolha a origem do contexto em **Servidor**, **Upload .tar.gz** ou **Git**; nos contextos enviados/clonados, edite o Dockerfile no próprio navegador se quiser. O modal também tem modelos prontos, labels, cache e outras opções avançadas.
3. **Implante um app pronto (opcional):** abra **Aplicações**, escolha um dos 52 apps, revise portas, volumes e variáveis — os segredos obrigatórios são gerados no navegador — e clique em **Implantar**.
4. **Crie um container:** clique em **Novo container**, escolha a imagem, ajuste portas, volumes, variáveis e recursos e acompanhe a prévia do comando `docker create`.
5. **Opere o dia a dia:** inicie, pare, reinicie, pause ou remova containers; abra **detalhes**, **logs**, **arquivos** ou o **terminal web**; acompanhe o consumo em **Monitoramento**.
6. **Faça manutenção com segurança:** use **Limpar recursos** para revisar o que será removido e **Configurações → Backup** para exportar preferências e perfis antes de mudanças importantes.
7. **Opcional:** ative o login com `--auth-file` e compartilhe pela internet com `--tunnel` (veja abaixo).

Atalhos úteis: `Ctrl+K` abre a busca rápida; `Esc` fecha modais e drawers; nos detalhes do
container, `Revelar`/`Ocultar` controla os segredos mascarados (o botão de cópia sempre copia
o valor integral).

---

## Linha de comando

| Opção | Descrição |
| --- | --- |
| `--host HOST` | Endereço de escuta (padrão `127.0.0.1`). Bind externo sem login é recusado, salvo `--allow-insecure` |
| `--port PORT` | Porta HTTP (padrão `8765`) |
| `--reload` | Recarrega ao editar o código (desenvolvimento; incompatível com `--tunnel`) |
| `--tunnel`, `--share`, `--online` | Publica via Cloudflare Quick Tunnel; exige login (gera senha forte se não houver `--auth`/`--auth-file`) |
| `--auth USUARIO:SENHA` | Protege o acesso com login e senha (também via `DOCKPILOT_AUTH`); evite em produção por ficar visível em `argv` |
| `--auth-file ARQUIVO` | Lê `USUARIO:SENHA` de um arquivo regular, no máximo 4096 bytes; no Linux exige permissão `0600` (sem bits de grupo/outros), no Windows proteja o arquivo com ACL NTFS restrita ao seu usuário |
| `--allow-insecure` | Permite explicitamente bind externo **sem** autenticação (não recomendado; só em redes confiáveis) |
| `--install` | Instala/verifica o `cloudflared` e sai (`run.sh`/`run.ps1`/`run.bat` também instalam as dependências Python) |
| `--stop` | Encerra a instância registrada no arquivo de PID e o túnel associado |

O arquivo de PID fica em `DOCKPILOT_DATA_DIR/dockpilot.pid` (JSON com `pid`, `host`,
`port`, `tunnel`, `tunnel_pid`, `started_at`, permissão `0600` no Linux). Uma segunda
instância que use o mesmo diretório de dados é recusada com mensagem clara. No Linux,
`--stop` envia `SIGTERM`, aguarda até 8 segundos (com `SIGKILL` como fallback), encerra o
túnel e remove o PID. No Windows, a existência do processo é verificada por APIs Win32
(`OpenProcess`/`WaitForSingleObject` — nunca `os.kill(pid, 0)`, que no Windows encerraria o
processo), o encerramento usa `taskkill /T` e `TerminateProcess` com timeout, e a árvore de
processos do servidor e do túnel também é controlada por Job Object. Use o mesmo
`DOCKPILOT_DATA_DIR` ao iniciar e ao parar.

---

## Variáveis de ambiente

| Variável | Padrão | Descrição |
| --- | --- | --- |
| `DOCKPILOT_HOST` | `127.0.0.1` | Endereço de escuta |
| `DOCKPILOT_PORT` | `8765` | Porta HTTP |
| `DOCKPILOT_DATA_DIR` | `./data` | Diretório de `settings.json`, `profiles.json`, `audit.jsonl` e `dockpilot.pid` (backs de estado corrompido usam o sufixo `.corrupt`) |
| `DOCKPILOT_DOCKER_BIN` | `docker` | Binário do Docker CLI |
| `DOCKPILOT_AUTH` | — | Credenciais no formato `USUARIO:SENHA` (equivale a `--auth`) |
| `DOCKPILOT_AUTH_USER` / `DOCKPILOT_AUTH_PASSWORD` | — | Alternativa separada para definir usuário e senha (ignorada se `DOCKPILOT_AUTH` existir) |
| `DOCKPILOT_CLOUDFLARED_BIN` | — | Caminho explícito de um `cloudflared`/`cloudflared.exe` próprio (deve existir e ser executável; não baixa nada e não é usado o `PATH`) |
| `DOCKPILOT_TUNNEL_DNS_CHECK` | `1` | `0`/`false`/`no`/`off` desativa a confirmação periódica de DNS do Quick Tunnel (DoH + resolvedor do sistema) e o aviso `URL pronta para acesso`; o banner continua alertando que a URL pode demorar a resolver |
| `DOCKPILOT_ALLOWED_HOSTS` | — | Hosts extras permitidos no WebSocket/Origin (separados por vírgula/espaço; aceita `*.dominio.com`), além de `localhost`, IPs, `*.trycloudflare.com` |
| `DOCKPILOT_BUILD_ROOT` | — | Se definida, o contexto de build precisa estar dentro dessa raiz (o Dockerfile precisa estar dentro do contexto); a raiz de contextos gerenciados também precisa ficar dentro dela |
| `DOCKPILOT_BUILD_CONTEXTS_DIR` | `DATA_DIR/build-contexts` | Diretório dos contextos temporários do Build pelo navegador (upload/Git); criado com permissão `0700`, cada contexto expira em 6 h e é limpo automaticamente |
| `DOCKPILOT_DEBUG_ERRORS` | — | `1`/`true`/`yes`/`on` inclui detalhes truncados do daemon Docker nas respostas de erro; apenas para desenvolvimento (padrão: mensagem genérica) |
| `DOCKPILOT_VENV` | `.venv` | Diretório da `venv` criada pelo `run.sh`/`run.ps1`/`run.bat`/`run.py` |
| `DOCKPILOT_UPDATE_CHECK` | `1` | `0`/`false`/`no`/`off` desativa a verificação de novas releases (tanto na interface/API quanto no aviso do wrapper `dockpilot`) |
| `DOCKPILOT_UPDATE_REPO` | `lalaio1/dockpilot` | Repositório `owner/repo` consultado na API pública de releases do GitHub (sem token) |
| `DOCKPILOT_DIR` / `DOCKPILOT_HOME` | — | Diretório do checkout/instalação usado pelo wrapper `dockpilot` (sobrepõe o caminho embutido pelo instalador) |
| `DOCKPILOT_AUTO_UPDATE` | — | `1`/`0` (ou `on`/`off`) sobrepõe o auto-update persistido em `.auto-update` |
| `DOCKPILOT_UPDATE_TIMEOUT` | `15` | Timeout em segundos para `git fetch`/`git pull` no wrapper (`dockpilot update` usa 20 s por padrão) |

---

## Compartilhar pela internet (`--tunnel`)

O modo `--tunnel` publica o DockPilot por uma URL HTTPS temporária do Cloudflare Quick
Tunnel, sem domínio, sem abrir portas no roteador e sem conta. O acesso é sempre protegido
por login.

```bash
./run.sh --tunnel          # Linux
```

```powershell
.\run.ps1 --tunnel         # Windows (PowerShell)
run.bat --tunnel           # Windows (Prompt de Comando)
```

Na primeira vez, o DockPilot baixa automaticamente o binário oficial `cloudflared`
**2026.12.2** de um release fixo do GitHub e confere o **SHA-256 oficial** antes de executá-lo.
No Linux ele é gravado em `.tools/cloudflared` (diretório `0700`, download em arquivo
temporário `0600`, hash verificado antes de `chmod`/execução); no Windows, em
`.tools\cloudflared.exe` (binários `cloudflared-windows-amd64.exe` e
`cloudflared-windows-386.exe`, com SHA-256 fixo no código). O DockPilot **não usa um
`cloudflared` qualquer encontrado no `PATH`**. Para usar um binário próprio, aponte
explicitamente:

```bash
DOCKPILOT_CLOUDFLARED_BIN=/caminho/confiavel/cloudflared ./run.sh --tunnel
```

```powershell
$env:DOCKPILOT_CLOUDFLARED_BIN = "C:\caminho\confiavel\cloudflared.exe"
.\run.ps1 --tunnel
```

Depois de alguns segundos (a URL pode levar um pouco para aparecer na primeira vez), o
`cloudflared` cria a URL, mas o DNS público do Quick Tunnel **pode levar de segundos a
vários minutos** para começar a resolver. Por isso o primeiro aviso mostra a URL como
pendente, e não como pronta:

```text
========================================================================
  DockPilot — túnel Cloudflare criado; aguardando DNS do Quick Tunnel
  URL pública : https://exemplo-aleatorio.trycloudflare.com
  Usuário     : dockpilot
  Senha       : Xy7...  (gerada automaticamente para esta execução)
  A URL ainda NÃO está pronta para acesso: o Cloudflare pode levar de
  segundos a vários minutos para publicar o DNS do Quick Tunnel.
  NÃO abra nem compartilhe antes de aparecer "URL pronta para acesso";
  um erro de DNS pode ficar em cache no navegador/provedor (até ~30 min).
  A URL muda a cada nova execução. Ctrl+C encerra servidor e túnel.
========================================================================
```

Em segundo plano, o DockPilot consulta DNS-over-HTTPS (Cloudflare e Google) a cada ~3 s,
com fallback para o resolvedor do sistema, por até 15 minutos. Quando o hostname começa a
resolver, é exibida a confirmação:

```text
========================================================================
  URL pronta para acesso — DNS confirmado em 12.3 s
  URL pública : https://exemplo-aleatorio.trycloudflare.com
  Envie a URL e as credenciais exibidas acima para quem vai acessar.
  A URL muda a cada nova execução. Ctrl+C encerra servidor e túnel.
========================================================================
```

- **Só abra e compartilhe a URL depois de `URL pronta para acesso`.** Abrir antes pode fazer o navegador ou o provedor guardar um erro de DNS (`NXDOMAIN`) em cache negativo por até cerca de 30 minutos; mesmo depois de o DNS ser publicado, aquele dispositivo pode continuar falhando até o cache expirar. Se isso acontecer, aguarde o cache expirar, teste em outra rede/aba anônima ou reinicie o túnel para gerar outra URL.
- Se o DNS ainda não for confirmado após 15 minutos, o DockPilot mostra um aviso e **mantém o túnel ativo**. Verifique a internet/DNS da rede ou pare com `Ctrl+C` e inicie novamente para gerar outra URL. A publicação DNS do Quick Tunnel é feita pela Cloudflare e pode atrasar ou ficar instável; para uso mais confiável, use um túnel nomeado da Cloudflare com domínio próprio (e, se quiser, Cloudflare Access).
- A confirmação de DNS pode ser desativada com `DOCKPILOT_TUNNEL_DNS_CHECK=0` (por exemplo, em testes ou depuração); nesse caso o banner continua alertando que a URL pode demorar a resolver, mas não exibe `URL pronta para acesso`.
- Envie a URL, o usuário e a senha para quem vai acessar **depois da confirmação** — funciona em qualquer navegador, inclusive no celular, sem instalar nada no cliente.
- Sem login (ou com cookie inválido), as páginas redirecionam para `/login`, a API responde `401` e o WebSocket do terminal é fechado com o código `4401`.
- A URL é aleatória, temporária e muda a cada nova execução; o túnel não abre portas no seu roteador nem exige domínio ou conta na Cloudflare.
- `Ctrl+C` encerra o servidor e o túnel. Em outra janela, `./run.sh --stop` (Linux) ou `.\run.ps1 --stop` / `run.bat --stop` (Windows) encerra a instância em execução (servidor + túnel + arquivo de PID). No Linux, o `cloudflared` é iniciado por um launcher com `PR_SET_PDEATHSIG`, então também é encerrado se o servidor morrer de forma abrupta. No Windows, o `cloudflared.exe` é executado diretamente dentro de um **Job Object** com `KILL_ON_JOB_CLOSE`, garantindo o encerramento dos processos filhos; na inicialização seguinte e no `--stop`, túneis órfãos registrados no PID são limpos. Se ainda houver um túnel ativo conhecido e o servidor fosse subir sem login, o DockPilot recusa iniciar (fail-closed).
- Para definir suas próprias credenciais:

```bash
./run.sh --tunnel --auth maria:MinhaSenhaForte123
# ou, preferível (senha não aparece em argv):
printf '%s\n' 'maria:MinhaSenhaForte123' > ~/.dockpilot-auth
chmod 600 ~/.dockpilot-auth
./run.sh --tunnel --auth-file ~/.dockpilot-auth
```

- Em modo `--tunnel`, uma senha manual precisa ter **pelo menos 12 caracteres**. Se você omitir `--auth`/`--auth-file`/`DOCKPILOT_AUTH`, o DockPilot gera uma senha aleatória (24 caracteres, `secrets.token_urlsafe(18)`) e a exibe apenas no banner local.
- `--share` e `--online` são apelidos de `--tunnel`. O modo `--tunnel` não pode ser combinado com `--reload`.
- Enquanto `--tunnel` estiver ativo, o login é exigido inclusive para quem acessar por `http://127.0.0.1:8765` na própria máquina.
- O WebSocket do terminal só aceita `Host`/`Origin` de `localhost`, IPs literais, `*.trycloudflare.com` ou nomes listados em `DOCKPILOT_ALLOWED_HOSTS` (vírgula/espaço; aceita curinga `*.exemplo.com`), sempre com `Origin` igual ao `Host`. Para usar um domínio próprio atrás de proxy reverso, inclua-o nessa variável.
- O Quick Tunnel **não** aplica Cloudflare Access por conta própria: a barreira de acesso é o login do DockPilot. Para uma camada extra (e-mail/SSO/OTP), coloque um aplicativo do Cloudflare Access (Zero Trust) na frente do hostname ou use um túnel nomeado com Access. O tráfego passa pela Cloudflare (HTTPS) até o túnel; use senha forte, mantenha as dependências atualizadas e encerre o túnel quando terminar.

---

## Backup e restauração

Em **Configurações → Backup** (ou pela busca rápida, ação **Exportar backup**) você baixa um
JSON com as preferências e os perfis salvos. Na importação, o conteúdo é revisado antes de
aplicar e você escolhe entre **mesclar** (mantém o que já existe e adiciona/atualiza o que
veio do arquivo) ou **substituir tudo**. A restauração aceita no máximo 200 perfis e
revalida cada configuração; tudo ou nada é aplicado.

> O backup inclui variáveis de ambiente e outros dados sensíveis dos perfis. Guarde o
> arquivo baixado com o mesmo cuidado das suas credenciais.

---

## API e documentação interativa

O DockPilot expõe uma API HTTP e um WebSocket (terminal). A documentação interativa fica em
[`http://127.0.0.1:8765/api/docs`](http://127.0.0.1:8765/api/docs) (exige login quando a
autenticação está ativa). Os arquivos do Swagger UI são servidos localmente a partir de
`/static/vendor/swagger/` (sem CDN) e a página tem CSP própria.

Rotas principais: `/api/system/*` (incluindo eventos `/api/system/events/stream`, auditoria
`/api/system/audit`, verificação de versão `/api/system/update` e exports/restauração),
`/api/containers/*`, `/api/containers/{name}/files*` (incluindo `PUT .../files/content` para
edição de texto, `POST .../files/create`, `.../files/rename`, `.../files/move`,
`.../files/delete`, `DELETE .../files` com query e `/logs/stream` para logs em SSE),
`/api/containers/{name}/terminal/ws`, `/api/images/*` (incluindo `/api/images/store`,
`POST /api/images/pull/stream` e `POST /api/images/build/stream` em SSE,
`POST /api/images/contexts/upload`, `POST /api/images/contexts/git` e
`DELETE /api/images/contexts/{context_id}`),
`/api/apps` e `/api/apps/{id}` (catálogo de aplicações prontas, somente leitura),
`/api/volumes/*`, `/api/networks/*`, `/api/profiles/*` e `/api/auth/*`. Todas seguem a
mesma autenticação e proteção CSRF quando o login está ativo.

O **Build pelo navegador** usa os contextos gerenciados: `POST /api/images/contexts/upload`
recebe o `.tar.gz` como corpo bruto em streaming (o cabeçalho `Content-Length` é obrigatório,
limite de 64 MiB; `filename` opcional via query define o rótulo), `POST /api/images/contexts/git`
recebe `{"url": "https://...", "ref": "main"}` e `DELETE /api/images/contexts/{context_id}`
descarta o contexto. As respostas de criação incluem `context_id`, `source`, `label`, `files`,
`bytes`, `created_at`, `expires_at`, `has_dockerfile` e `dockerfile_content` (quando o
`Dockerfile` da raiz é um texto UTF-8 de até 256 KiB). Em `POST /api/images/build` e
`POST /api/images/build/stream`, informe exatamente um contexto (`context` legado do servidor
ou `context_id` gerenciado; no gerenciado o `dockerfile` é relativo ao contexto) e,
opcionalmente, `dockerfile_content` (até 256 KiB) para gravar o Dockerfile no contexto
gerenciado antes do build.

---

## Estrutura do projeto

```text
app.py                      # CLI: --tunnel, --auth/--auth-file, --allow-insecure, --install, --stop, PID e órfãos
install.sh                  # instalador Linux user-local: .venv, comando dockpilot, PATH e auto-update
VERSION                     # fonte única da versão semver (lida por config/updates/wrapper)
run.sh                      # wrapper POSIX que localiza Python 3.11+ e delega o bootstrap ao run.py
run.ps1                     # wrapper Windows (PowerShell) que valida Python 3.11+ e chama run.py
run.bat                     # wrapper Windows (Prompt de Comando) que valida Python 3.11+ e chama run.py
run.py                      # bootstrap cross-platform (venv, pip --require-hashes e app.py)
requirements.txt            # 22 pacotes fixados com hashes SHA-256 (lockfile Linux/Windows)
package.json                # scripts npm test/test:e2e e Playwright 1.55.0 (somente desenvolvimento/testes)
package-lock.json           # lockfile npm usado por npm ci no CI
LICENSE                     # licença MIT
scripts/
  dockpilot                 # wrapper POSIX: start/stop/update/status/auto-update/version, auto-update e aviso de release
  bump_version.py           # bump semver por Conventional Commits e geração de notas de release
.github/workflows/
  ci.yml                    # CI: Python 3.11/3.12 (--require-hashes, shell e pytest), frontend Node (npm test) e E2E Playwright/Chromium
  auto-release.yml          # bump automático, tag anotada e GitHub Release em pushes na main
docs/INSTALL.md             # guia de instalação Linux, flags, PATH, auto-update e desinstalação
docker_admin/
  main.py                   # app FastAPI, login/logout, CSP com nonce, headers, limites (upload/edição de arquivos e contexto de build), auditoria e erros
  auth.py                   # sessões stateful (12h), HMAC-SHA256, middleware HTTP/WS, CSRF Origin, rate-limit e /login
  audit.py                  # registro local de auditoria (JSONL, retenção limitada, escrita não fatal, sanitização e eventos de auth)
  platform_compat.py        # Windows x POSIX: detecção, PID/processos Win32, taskkill, Job Objects, quoting PowerShell
  tunnel.py                 # cloudflared/cloudflared.exe fixo + SHA-256, parsing da URL e processo do túnel
  tunnel_launcher.py        # launcher POSIX com PR_SET_PDEATHSIG + execv do cloudflared
  container_files.py        # árvore, preview, edição/salvamento atômico, criar/renomear/mover/excluir, download, archive e upload
  build_contexts.py         # contextos temporários de build: upload .tar.gz, clone Git, TTL/limpeza, Dockerfile atômico e limites
  monitoring.py             # enriquecimento puro de stats com estado/saúde e alertas (unhealthy/reiniciando)
  updates.py                # verificação da última release no GitHub com cache, semver e degradação graciosa
  image_catalog.py          # catálogo offline da loja de imagens (28 itens, 87 referências, Windows/Linux/Outros)
  apps_catalog.py           # catálogo de aplicações prontas (52 apps, 8 categorias), filtros e resolução de ContainerSpec
  models.py                 # modelos Pydantic e validações
  specs.py                  # ContainerSpec <-> argumentos docker / inspect
  docker_client.py          # execução segura do Docker CLI (sem shell, buffers limitados, timeouts, locks; pipes via threads no Windows)
  docker_helpers.py         # helpers puros do cliente Docker (erros, buffers, parsers e validações), reexportados por docker_client.py
  store.py                  # SettingsStore e ProfileStore (JSON atômico; preserva estado corrompido em *.corrupt)
  runtime.py                # instâncias compartilhadas
  api/                      # routers: system, containers, profiles, images, apps, resources, files, streams, terminal_ws
static/                     # front-end SPA (JS puro + CSS próprio, xterm e Swagger vendorizados)
  js/pages/                 # telas: visão geral, containers, editor, monitoramento, imagens (com loja e build), aplicações, volumes, redes, configurações (com auditoria/atualizações), ajuda
  js/components/            # modais (limpeza, inspeção, diálogos, arquivos de containers com editor, diff), paleta de comandos, terminal do host
  css/image-store.css       # estilos da loja de imagens, do progresso SSE e do modal de build (contextos e editor de Dockerfile)
  css/app-catalog.css       # estilos do catálogo de aplicações, detalhes e implantação
  css/monitor.css           # estilos do histórico por container e alertas de monitoramento
  css/updates.css           # estilos do aviso de atualização e cartão de releases
templates/index.html        # shell da SPA (meta csp-nonce, versão dinâmica e botão de atualização)
docs/screenshots/           # capturas de tela usadas neste README
tests/                      # suíte Python: unitários, API, autenticação, segurança, túnel, CLI, Windows (mocks), arquivos, streams, auditoria, imagens, contextos de build, releases e instalador
tests/js/                   # testes Node (node --test) dos módulos ES reais static/js/utils.js e static/js/ui.js
tests/e2e/                  # smoke E2E Playwright (node --test) com login real e SPA mockada
data/                       # settings.json, profiles.json, audit.jsonl e dockpilot.pid (gerado em tempo de execução)
.tools/                     # cloudflared baixado automaticamente (gerado em tempo de execução)
.venv/                      # ambiente Python criado automaticamente pelo run.sh/run.ps1/run.bat/run.py ou install.sh
```

---

## Testes

```bash
python3 -m pytest -q          # 830 testes Python
npm test                      # 25 testes de front-end (utils.js e ui.js)
npm run test:e2e              # 2 testes E2E (Playwright/Chromium)
```

A suíte Python (**830 testes**) não precisa do daemon Docker nem de internet: cobre validações
e endurecimento de modelos, tradução de argumentos, stores, API, autenticação (login,
cookie/sessão, revogação, logout, redirecionamento, rate-limit, CSRF e WebSocket),
cabeçalhos/CSP/nonce/limites HTTP, túnel (parsing de URL, confirmação de DNS via DoH com
fallback e callbacks de prontidão/timeout, download verificado do `cloudflared`, processo
e launcher), lockfile (`--require-hashes`), CLI (PID, locks, `--stop`, `--install`,
`--auth-file`, `--allow-insecure`, túnel órfão, banners de aguardando/pronta/timeout e
integração completa do `--tunnel` com um `cloudflared` falso), os recursos de gestão
(métricas/stats serializadas, limpeza com pré-visualização, backup/restauração de perfis e
preferências, ações em lote com lock, inspeção/prune de volumes e redes e validação de
preferências de aparência) e:

- **Suporte Windows (83 testes em `tests/test_windows_support.py`):** validado por mocks no Linux (sem hardware Windows real), cobrindo detecção de plataforma e dicas, quoting PowerShell, PID/processos e `--stop` via Win32 (`pid_alive` nunca usa `os.kill(pid, 0)`), `taskkill`/`TerminateProcess`, Job Objects, `--auth-file` sem checagem de modo POSIX no Windows, PID sem `chmod`, caminhos de `cloudflared.exe` e hashes das builds Windows, inicializadores `run.ps1`/`run.bat`/`run.py`, terminal ConPTY (`pywinpty`) — incluindo teardown blindado contra cancelamento do escopo anyio do `TestClient` — e pipes do CLI Docker via threads.
- **Arquivos de containers (114 testes em `tests/test_container_files.py`):** validação de caminhos, listagem, workdir, preview texto/binário, edição e salvamento atômico de texto (UTF-8, permissões, conflitos e limites), criação de arquivos/pastas, renomeação, movimentação e exclusão (incluindo validação de nomes, conflitos, symlinks, seleção máxima e códigos de erro), download individual, archive `.tar.gz` (seleção, limites, symlinks ignorados), upload com conflito/`overwrite`, streaming e limites de tamanho, erros e autenticação/CSRF.
- **Gerenciador de arquivos e editor no front-end (9 testes em `tests/test_file_manager_frontend.py`):** marcadores e contratos do cliente REST/SSE, criação/renomeação/movimento/exclusão na interface, upload por arrastar-e-soltar com progresso e cancelamento, destaque de sintaxe com números de linha, busca interna e confirmação com diff antes de salvar.
- **Streams em tempo real (8 testes em `tests/test_streams.py`):** SSE de logs (`docker logs --follow`) e de eventos do Docker (`docker events`), parâmetros inválidos, falhas do daemon, normalização de eventos, autenticação/revogação de sessão e marcadores do front-end (sem polling de 2 s).
- **Streaming de imagens (17 testes em `tests/test_image_stream.py`):** argumentos compartilhados de pull/build, endpoints SSE com eventos `progress`/`done`/`error`, cancelamento, liberação de slots e locks, validação de entrada, autenticação e marcadores do front-end (progresso, cancelar e fallback bloqueante).
- **Auditoria (17 testes em `tests/test_audit.py`):** mapeamento de ações e sanitização, retenção/limpeza/linhas corrompidas, escrita não fatal, filtragem de rotas, gravação sem vazar query/corpo/senhas, modo desativado, ator autenticado, eventos de login/logout (sucesso, falha e bloqueio por rate-limit/origem sem senhas/tokens), endpoints e marcadores da interface.
- **Monitoramento (10 testes em `tests/test_monitor_enhancements.py`):** enriquecimento puro de métricas com estado/saúde/alerta, preservação de dados e não mutação, detecção de `unhealthy`, healthcheck iniciando, containers reiniciando sem métricas, ordenação canônica de alertas, integração em `/api/system/stats`, tolerância a falha de inventário e marcadores de histórico/sparklines na interface.
- **Loja de imagens (22 testes em `tests/test_image_store.py`):** catálogo offline (28 itens/87 referências, categorias Windows/Linux/Outros, unicidade), API `GET /api/images/store`, sincronização com imagens locais e marcadores do front-end (modal de detalhes com seleção de versão acessível e carga inicial do contador).
- **Catálogo de aplicações (17 testes em `tests/test_apps_catalog.py`):** 52 apps em 8 categorias, integridade de versões/metadados/ícones, busca sem acento, cópias profundas, resolução de `ContainerSpec` com placeholders (incluindo `APP_KEY` do 2FAuth com 32 caracteres, Vault dev, WireGuard, OpenSSH, Adminer, Neo4j e Vaultwarden), endpoints `/api/apps` e `/api/apps/{id}`, autenticação, auditoria (`app.list`/`app.view`) e contratos de UI/CSS do catálogo e do modal de implantação.
- **Opções avançadas de build (11 testes em `tests/test_build_options.py`):** defaults e validação do `ImageBuildPayload` (`target`, `labels`, `pull`, `network`, `extra_hosts`, `cache_from`, `cache_to`, `no_cache_filter`), `_build_args` legado idêntico byte a byte e ordem completa das novas opções, `build_image`, rotas bloqueante e SSE com Docker falso, e contratos do modal de build (modelos, editor chave/valor, prévia mascarada, histórico local sem segredos e painel de sucesso).
- **Build pelo navegador (65 testes: 50 em `tests/test_build_contexts.py` e 15 em `tests/test_build_contexts_api.py`):** validação de URL/ref Git e do payload de build (`context_id`, `dockerfile_content`, exclusividade de contexto), upload em streaming com `Content-Length`, extração segura de `.tar.gz` (path traversal, symlinks/hardlinks/especiais, duplicatas/colisões, profundidade e limites), TTL/limpeza e interação com `DOCKPILOT_BUILD_ROOT`, clone Git com ambiente isolado, timeout e kill do grupo de processos, Dockerfile atômico e caminho relativo efetivo, rotas `/api/images/contexts/*`, build bloqueante/SSE com contexto gerenciado, auditoria (`image.context.upload`, `image.context.git`, `image.context.delete`) e contratos de UI/CSS do modal.
- **Versão e atualizações (12 testes em `tests/test_version_update.py`):** `VERSION` como fonte única, semver e comparação de releases, cache/erros/desativação e repositório configurável, restrição de URL, endpoint `/api/system/update` com e sem `force`, e marcadores de versão/notificação na interface.
- **Instalador, auto-update e releases (59 testes em `tests/test_install_release.py`):** sintaxe e comportamento do `install.sh` (Linux, sem root, flags, PATH, banner ASCII com links de contato/repositório, `.auto-update`, `HOME` ausente e reparo de `.venv`), wrapper `dockpilot` (start/stop/update/status/version, execução sem argumentos em `sh`/`bash`, fast-forward, árvore suja, timeout, aviso de nova versão, reparo de `.venv`, remote upstream e validação de semver), `bump_version.py` (Conventional Commits, breaking, notas, stdin/arquivo e `existing_tag`) e validação dos workflows de CI (jobs Python, frontend Node e E2E Playwright/Chromium, `npm ci`, `--require-hashes`) e auto-release (permissões, tag, GitHub Release, `--initial-release`, rerun e loop de commits).
- **Túnel e prontidão DNS (38 testes em `tests/test_tunnel.py`, mais 9 em `tests/test_tunnel_security.py`):** parsing de hostname/URL, respostas DoH (A/CNAME/AAAA), NXDOMAIN seguido de sucesso, respostas inválidas, falhas de rede e fallback para o resolvedor do sistema, callbacks `on_ready`/`on_ready_timeout`, timeout, interrupção por `stop()` e isolamento de exceções; o fluxo CLI com `cloudflared` falso usa `DOCKPILOT_TUNNEL_DNS_CHECK=0` para não depender de rede.

Além da suíte Python, há **25 testes de front-end** em `tests/js/` executados com
`node --test` sobre os módulos ES reais (`16` para `static/js/utils.js` e `9` para
`static/js/ui.js`) e **2 testes E2E de fumaça** em `tests/e2e/ui-smoke.test.mjs`, que sobem
o FastAPI real (`uvicorn`) e usam Playwright/Chromium para validar o login real (credenciais
inválidas e válidas), o carregamento das páginas da SPA com API mockada e as três origens do
modal de build, sem erros de página. O E2E procura um Python com FastAPI/Uvicorn (pode ser
indicado em `DOCKPILOT_E2E_PYTHON`), usa o Chromium do Playwright (ou `DOCKPILOT_E2E_CHROMIUM`)
e exige Node.js 18+, `npm ci`, `npx playwright install chromium` e o ambiente Python do
projeto — não precisa do daemon Docker nem de internet durante a execução. No CI,
`.github/workflows/ci.yml` roda os jobs `test` (Python 3.11/3.12), `frontend` (`npm ci` +
`npm test`) e `e2e` (Python + Node + `npx playwright install --with-deps chromium` +
`npm run test:e2e`).

Testes end-to-end (Chromium/Playwright) também foram executados com um Docker simulado,
cobrindo a loja (7/7 cenários) e o navegador de arquivos (5/5 cenários), incluindo mobile.

---

## Segurança

- **Docker CLI:** execução sem `shell=True`, com `Popen` sem shell, ambiente saneado (`config.sanitized_env`), `start_new_session` e `killpg(SIGKILL)` em timeout no POSIX; no Windows, pipes lidos por threads, `CREATE_NO_WINDOW`, encerramento da árvore com `taskkill /T`/`TerminateProcess` e Job Objects. Saída e logs são capturados em buffers limitados (200 KB; logs com 400 KB preservando a cauda), há timeouts por operação (criação 120 s, pull 300 s, build 600 s, container avulso até 300 s) e rollback de recriação por ID com verificação de dono.
- **Validação de entrada:** modelos Pydantic endurecidos (controles/newlines em `default_shell`, bind absoluto sem `:`, `extra_args` restrito a `--add-host host:ip`/`--add-host=...`, regex de `platform`, nome de volume até 128 caracteres e driver apenas `local`, limites em `build_args`, `env`, `labels`, portas, recursos etc.). O contexto de build pode ser confinado com `DOCKPILOT_BUILD_ROOT` e o Dockerfile precisa estar dentro do contexto. No Build pelo navegador, `POST /api/images/build` e o stream exigem exatamente um contexto (`context` legado ou `context_id` gerenciado); `dockerfile_content` só é aceito com `context_id`, limitado a 256 KiB em UTF-8, sem caracteres de controle exceto `\n`, `\r` e `\t`, e não pode ficar em branco. Em contextos gerenciados, o caminho do Dockerfile é relativo (sem absoluto, `..` ou `\`) e o conteúdo é gravado atomicamente no contexto antes do build. As novas opções de build são validadas no payload e novamente em `_build_args` (estágios `--target`/`--no-cache-filter`, rede permitida, `host:ip` sem espaços, referências de cache até 32, destino de cache com regex restrita, labels até 128 itens/4096 caracteres) e só são emitidas quando informadas, mantendo o comando legado idêntico.
- **Contextos de build pelo navegador:** ficam em `DATA_DIR/build-contexts` (ou `DOCKPILOT_BUILD_CONTEXTS_DIR`, sempre `0700`), com IDs `ctx-<32 hex>` e layout `meta.json` + `context/`; expiram em 6 h, são limpos automaticamente (na inicialização sem derrubar o app se a limpeza falhar e ao serem acessados/descartados com 404/400 claros) e o staging usa diretórios privados `0700` (`meta.json` gravado atomicamente com `0600`) renomeados de forma atômica. O upload é streaming puro com `Content-Length` obrigatório (ausente `411`, inválido/incompleto/excedente `400`, acima do limite `413`), limite de 64 MiB no corpo, e o `.tar.gz` é extraído em streaming para o staging: são rejeitados caminhos absolutos, traversal, `\`, NUL, symlinks, hardlinks, arquivos especiais, duplicatas/colisões e entradas fora dos limites de 5.000 entradas, 64 MiB por arquivo, 256 MiB no total e profundidade 32; permissões são normalizadas (`0644`/`0755`, preservando execução) e falhas removem o staging. O `Dockerfile` da raiz só é lido para a resposta se for arquivo regular UTF-8 de até 256 KiB (symlinks são ignorados); a gravação do Dockerfile inline usa temporário + `os.replace`. Quando `DOCKPILOT_BUILD_ROOT` está definida, a raiz de contextos precisa ficar dentro dela (erro `500` com dica para ajustar `DOCKPILOT_BUILD_CONTEXTS_DIR`); a raiz de contextos não pode ser symlink nem arquivo.
- **Git no Build pelo navegador:** aceita apenas URLs `http://`/`https://` (até 2048 caracteres, sem credenciais, query string ou fragmento, com host e caminho) e referências validadas (até 256 caracteres, sem `-` inicial, espaços, `..`, `@{`, `//`, `~^:?*[\`, `.lock` etc., permitindo ramos com `/`). O clone roda `git` sem shell, com `--depth 1 --single-branch --no-tags` (e `--branch` quando informado), ambiente isolado (`GIT_*` removidas, `GIT_TERMINAL_PROMPT=0`, `GIT_ALLOW_PROTOCOL=https:http`, `GIT_CONFIG_NOSYSTEM=1`, `HOME`/XDG/config global no staging), timeout de 120 s com encerramento do grupo de processos e saída limitada a 16 KiB; depois do clone, `.git` é removido e a árvore é validada com os mesmos limites e tipos do upload. Falhas retornam erros claros (`400`/`413`/`504`/`500`) com dica limitada do stderr, sem expor credenciais.
- **Aplicações prontas:** o catálogo é offline e somente leitura (`apps_catalog.py`), com respostas em cópias profundas e auditoria sem query string; o deploy não tem rota própria e passa pelo mesmo `POST /api/containers` (autenticação, CSRF, validação de `ContainerSpec`, locks e limites). A resolução exige variáveis obrigatórias, valida o `APP_KEY` do 2FAuth com exatamente 32 caracteres, expande placeholders apenas em campos permitidos e adiciona labels `dockpilot.app`/`dockpilot.app.version`. No navegador, segredos obrigatórios são gerados com `crypto.getRandomValues`, a prévia mascara valores sensíveis e o `localStorage` guarda apenas metadados de implantação, nunca segredos.
- **Concorrência e limites:** lock não-bloqueante por nome de container nas operações estruturais (create/update/delete/terminal config), nas ações individuais e em lote devolve `409` em vez de corromper estado; operações pesadas (pull/build/run avulso e prune) têm limite global de 4 simultâneas (não-bloqueante, `429`); a coleta de métricas (`docker stats`) é serializada para evitar processos acumulados; `timeout` de container avulso fica entre 1 e 300 segundos.
- **Novos endpoints:** `/api/profiles`, `/api/system/stats`, `/api/system/update`, `/api/apps`, `cleanup-preview`, `cleanup`, `backup`, `restore`, `prune`, `/api/system/audit`, os streams SSE `/api/containers/{name}/logs/stream`, `/api/system/events/stream`, `/api/images/pull/stream` e `/api/images/build/stream`, inspeção de volumes/redes, os endpoints de arquivos (`/api/containers/{name}/files`, `/files/preview`, `/files/content`, `/files/create`, `/files/rename`, `/files/move`, `/files/delete`, `/files/download`, `/files/archive`, `/files/upload`) e os de contexto de build (`POST /api/images/contexts/upload`, `POST /api/images/contexts/git` e `DELETE /api/images/contexts/{context_id}`) seguem a mesma autenticação e proteção CSRF das demais rotas. Nomes de perfis/containers/volumes/redes são validados por regex; a restauração de backup aceita no máximo 200 perfis e revalida cada `ContainerSpec` e `TerminalConfig` (tudo ou nada); a limpeza exige payload explícito. O backup exportado inclui as configurações e os perfis salvos (inclusive variáveis de ambiente), por isso o arquivo baixado deve ser guardado com o mesmo cuidado das credenciais.
- **Arquivos de containers:** operações somente em containers em execução, via `docker exec` sem shell do host e scripts POSIX fixos com argumentos posicionais; caminhos normalizados e sem traversal, raiz protegida contra mutação, symlinks e arquivos especiais não são seguidos nem compactados. Criação/renomeação/movimento/exclusão validam nomes e caminhos no backend, limitam a seleção a 100 itens por mutação e retornam erros claros de conflito/permissão. Limites: listagem de até 5.000 entradas, preview e edição de 2 MiB por arquivo (a edição grava em temporário com `mv` atômico, preservando permissões/dono quando possível, e aceita corpo UTF-8 de até 16 MiB apenas em `PUT /files/content`), upload de 64 MiB por arquivo em streaming (rota própria fora do limite global de corpo), download individual de 512 MiB (respeitando `Content-Length`), archive `.tar.gz` com até 100 itens selecionados, 5.000 entradas, 2.000 arquivos, 128 MiB por arquivo, 256 MiB no total e profundidade máxima 64. Nomes de arquivo são validados e o conteúdo do archive é gerado pelo próprio servidor; respostas de download usam `Content-Disposition` seguro e `X-Content-Type-Options: nosniff`. No front-end, o conteúdo do editor é renderizado com DOM seguro/escape (nunca `innerHTML` com o conteúdo do arquivo) e o salvamento exige confirmação do diff.
- **Auditoria:** ações administrativas (`POST`/`PUT`/`PATCH`/`DELETE` em `/api/*`, exceto `/api/auth/*` e a própria limpeza) e eventos explícitos de autenticação (`auth.login`, `auth.login.failed`, `auth.login.blocked`, `auth.logout`) são registrados em `data/audit.jsonl` com data/hora UTC, ação, método, caminho, alvo, status, ator, origem e, quando aplicável, motivo/resultado. Corpos de requisição, query strings, senhas, tokens e sessões nunca são gravados; quebras de linha/controles são removidas dos campos. O registro tem retenção limitada (`audit_max_entries`, 1–10.000, padrão 1.000), pode ser desativado (`audit_enabled`), ignora linhas inválidas na leitura e falhas de I/O nunca interrompem a requisição. `GET /api/system/audit` e `DELETE /api/system/audit` seguem a autenticação/CSRF; a limpeza não gera nova entrada. Upload, clone e descarte de contextos de build são auditados como `image.context.upload`, `image.context.git` e `image.context.delete`.
- **Atualizações e releases:** `VERSION` é a fonte única da versão (`config.APP_VERSION` e `docker_admin.__version__`). A consulta de releases usa a API pública do GitHub com `urllib`, sem token, timeout curto (3 s), validação de `owner/repo`, URL de release restrita a `https://github.com/` e cache em memória (6 h para sucesso, 5 min para erro); falhas de rede nunca quebram a interface. O `install.sh` e o wrapper `scripts/dockpilot` não executam `sudo`, não gravam segredos e usam `pip --require-hashes`; o auto-update só aplica fast-forward em árvore limpa. O workflow de release usa `GITHUB_TOKEN` com `contents: write` apenas para criar tag anotada e GitHub Release, sem webhooks.
- **Loja de imagens:** catálogo 100% offline e somente leitura (`image_catalog.py`), exposto por `GET /api/images/store`; nenhuma referência vem do usuário para o catálogo. O pull continua usando o endpoint existente de imagens, com validação de referência, locks, limite global de operações e bloqueio de pulls duplicados na interface; o botão “Usar” só habilita a imagem quando ela está presente localmente.
- **Autenticação:** sessões stateful em memória no formato `sid.expiry.hmac` (`sid` aleatório de 24 bytes URL-safe, HMAC-SHA256, TTL de 12 horas e `Max-Age=43200`). O cookie `dockpilot_session` é `HttpOnly`, `SameSite=Lax`, `Path=/` e `Secure` automaticamente sob HTTPS (inclusive atrás do túnel). Reiniciar o servidor invalida as sessões. O logout exige sessão válida, revoga o `sid` no servidor, apaga o cookie e fecha os WebSockets de terminal daquela sessão. O parsing do cookie é estrito (header até 8192 bytes, token até 512 bytes, 3 partes, `sid` e expiração validados). A senha é comparada em tempo constante.
- **Rate-limit e corpo do login:** no máximo 5 falhas por IP e 100 falhas globais a cada 300 segundos (`429` com `Retry-After`); `CF-Connecting-IP` só é aceito quando o par TCP é loopback (túnel/proxy local), e as tentativas são registradas em log. O login aceita no máximo 8 KiB de corpo (declarado ou em streaming; acima disso `400`). Demais requisições têm limite global de 1 MiB (`413`), com exceções por rota: `PUT /api/containers/{name}/files/content` aceita até 16 MiB, `/files/upload` usa streaming com limite próprio de 64 MiB e `POST /api/images/contexts/upload` usa streaming próprio com `Content-Length` obrigatório e limite de 64 MiB.
- **CSRF e WebSocket:** métodos mutantes (`POST`/`PUT`/`PATCH`/`DELETE`) validam `Origin` (ou `Referer` na ausência) contra o `Host`; origens cruzadas recebem `403`. Requisições sem `Origin` nem `Referer` (curl/testes) são aceitas. O WebSocket do terminal valida `Host` e `Origin` antes do `accept` (allowlist: `localhost`, IPs literais, `*.trycloudflare.com` e `DOCKPILOT_ALLOWED_HOSTS`), fechando com `1008` quando inválido, e exige sessão válida (`4401`). O logout não é rota pública.
- **Cabeçalhos e CSP:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Permissions-Policy` restritiva, HSTS (`max-age=31536000; includeSubDomains`) quando a requisição é HTTPS (direta ou via `X-Forwarded-Proto: https`), `Cache-Control: no-store` em `/api/*`, `/login` e `/api/docs`. A CSP do app usa `script-src 'self'` (sem inline/eval), `style-src 'self' 'nonce-…'` com nonce aleatório por resposta para os `<style>` dinâmicos do xterm.js, `style-src-attr 'unsafe-inline'` para atributos de estilo do app, `connect-src 'self' ws://host wss://host` restrito ao próprio host, `img-src 'self' data:`, `object-src`/`frame-src`/`worker-src 'none'`, `frame-ancestors 'none'`, `base-uri 'self'` e `form-action 'self'`. `/login` tem CSP própria sem inline e CSS externo (`/static/css/login.css`). `/api/docs` tem CSP própria com assets locais. `Referrer-Policy` é `same-origin` em `/` e `/login` (para o navegador enviar `Origin` válido nos formulários same-origin; cross-origin continua sem referrer) e `no-referrer` nas demais respostas.
- **Erros:** erros internos respondem `500` genérico com `error_id` (detalhes só no log do servidor); `DockerError` não expõe detalhes do daemon por padrão (use `DOCKPILOT_DEBUG_ERRORS=1` apenas em desenvolvimento). O terminal devolve mensagens genéricas e saneia variáveis de ambiente.
- **Terminal web:** limite global de 4 sessões simultâneas (`4429`), timeout de inatividade de 30 minutos (`4408`), frame máximo de 64 KiB (`1009`), fila de saída de 32 blocos com pausa/retomada da leitura do PTY, buffer de escrita limitado a 256 KiB, descritor non-blocking, revalidação periódica da sessão e fechamento imediato em logout/revogação (`4401`). O shell é validado e o ambiente é saneado.
- **Front-end:** helpers escapam HTML por padrão (`escapeHtml`/`rawHtml`/`trustedHtml`), números coagidos com `safeInt`, segredos mascarados em env/labels/logs/inspeções com revelar/ocultar (cópia preserva o valor integral) e guarda contra redirecionamentos duplicados em respostas `401` concorrentes.
- **Cadeia de suprimentos:** `requirements.txt` fixa **22 pacotes** com **622 hashes** SHA-256 e o `run.sh`/`run.ps1`/`run.bat`/`run.py` instalam com `pip --require-hashes`; `pywinpty==3.1.2` é condicional (`sys_platform == "win32"`, com hashes das wheels Windows) e `uvloop` fica fora do Windows. O `cloudflared`/`cloudflared.exe` é baixado de release fixa (`2026.12.2`) com SHA-256 oficial por plataforma (incluindo `cloudflared-windows-amd64.exe` e `cloudflared-windows-386.exe`) e nunca é executado a partir do `PATH` sem override explícito. O front-end continua sem build step, sem CDN e com CSP `'self'`; Node.js/Playwright (`package.json` e `package-lock.json`, Playwright fixado em `1.55.0`) são usados apenas para testes de desenvolvimento/CI.
- **Dados e operação:** escrita atômica dos arquivos de dados em `DOCKPILOT_DATA_DIR`; se `settings.json` ou `profiles.json` estiverem corrompidos, o carregamento faz fallback seguro e o conteúdo inválido é preservado em `<arquivo>.corrupt` antes de ser sobrescrito; o registro de auditoria tem retenção configurável e nunca bloqueia a operação; confirmação para ações destrutivas (configurável nas Configurações); bind externo sem login só com `--allow-insecure` explícito; `--auth-file` exige arquivo regular de até 4096 bytes, com permissão `0600` no Linux e ACL NTFS restrita recomendada no Windows (onde não há bits POSIX de grupo/outros).
- **Privilégio:** o terminal executa comandos com o mesmo privilégio do usuário do daemon Docker; use apenas com usuários autorizados. Quem tiver a URL pública e as credenciais terá controle total do Docker desta máquina.

---

## Solução de problemas

**O DockPilot diz que o Docker não está disponível.**
Confirme que o Docker Desktop (Windows) ou o daemon do Docker (Linux) está rodando e que
`docker ps` funciona no mesmo terminal/usuário. No Linux, se aparecer permissão negada,
adicione seu usuário ao grupo `docker` (`sudo usermod -aG docker $USER`) e faça login
novamente. Se o binário estiver em outro caminho, use `DOCKPILOT_DOCKER_BIN`.

**No Windows, o PowerShell bloqueia `.\run.ps1`.**
Execute `powershell -ExecutionPolicy Bypass -File .\run.ps1` ou use `run.bat` / `py -3 run.py`.
Se o arquivo veio de um ZIP baixado da internet, desbloqueie-o em **Propriedades → Desbloquear**
antes de extrair.

**`./run.sh: Permissão negada` no Linux.**
O ZIP pode ter perdido o bit de execução. Rode `chmod +x run.sh` ou `bash run.sh`.

**A porta 8765 já está em uso.**
Inicie em outra porta com `./run.sh --port 9000` (ou `.\run.ps1 --port 9000`) e acesse
`http://127.0.0.1:9000`. Use `--stop` para encerrar uma instância anterior.

**A URL do `--tunnel` não abre.**
Aguarde a mensagem `URL pronta para acesso`; o DNS do Quick Tunnel pode levar de segundos a
vários minutos. Se você abriu antes, o navegador pode ter guardado um erro de DNS em cache
(veja [Compartilhar pela internet](#compartilhar-pela-internet---tunnel)). Reinicie o túnel
para gerar outra URL, se necessário.

**“Arquivos” aparece indisponível em um container.**
O navegador de arquivos requer um container em execução com `/bin/sh` (Linux/POSIX). Em
containers Windows nativos sem shell POSIX, use o terminal web (ConPTY) ou o Docker Desktop.

**O Python é antigo demais.**
Instale Python 3.11 ou superior. No Windows, marque **“Add python.exe to PATH”** durante a
instalação ou use o launcher `py -3`.

**`dockpilot: command not found` no Linux.**
Abra um novo terminal ou recarregue o shell (`source ~/.bashrc`) para aplicar o `PATH`
adicionado pelo `install.sh`. Confira se `~/.local/bin` está no `PATH` ou execute
`~/.local/share/dockpilot/scripts/dockpilot`. Para instalar sem alterar o `PATH`, use
`./install.sh --no-path`; para reinstalar o comando, `./install.sh --with-path`.

**`dockpilot update` falha ou o auto-update não aplica.**
O update só usa fast-forward e recusa alterações locais não commitadas; faça commit/stash ou
reinstale com `install.sh`. Falhas de rede/timeout no auto-update são ignoradas e o app
inicia com a versão local. Veja [`docs/INSTALL.md`](docs/INSTALL.md) para flags, variáveis e
desinstalação.

**Não quero verificação de novas versões.**
Use `DOCKPILOT_UPDATE_CHECK=0` ao iniciar o app/wrapper ou desative o auto-update com
`dockpilot auto-update off`. A verificação não envia tokens e pode ser apontada para outro
repositório com `DOCKPILOT_UPDATE_REPO=owner/repo`.

**O Build pelo navegador não aceita meu `.tar.gz`.**
Confirme que o arquivo é um `.tar.gz` válido, com até 64 MiB, no máximo 5.000 entradas,
64 MiB por arquivo, 256 MiB descompactados e profundidade 32 — e sem links simbólicos,
hardlinks, arquivos especiais ou caminhos absolutos/com `..`/`\`. O contexto é temporário
(6 h) e, no contexto gerenciado, o Dockerfile editado no modal deve usar caminho relativo.

**O clone de repositório Git falha no Build pelo navegador.**
Verifique se o `git` está disponível no `PATH` do processo do DockPilot e use somente URL
`http://` ou `https://` (sem credenciais, query string ou fragmento), com branch/tag válida
e sem `-` inicial. O clone é raso, tem timeout de 120 s e não usa credenciais do ambiente
ou configurações globais do sistema. Se `DOCKPILOT_BUILD_ROOT` estiver definido, o diretório
de contextos (`DOCKPILOT_BUILD_CONTEXTS_DIR`) precisa ficar dentro dessa raiz.

**Onde ficam meus dados e configurações?**
Em `data/` (ou em `DOCKPILOT_DATA_DIR`): `settings.json`, `profiles.json`, `audit.jsonl` e
`dockpilot.pid`. Se um arquivo de estado for corrompido, o DockPilot usa o fallback seguro e
preserva o original como `<arquivo>.corrupt` antes de sobrescrever. Faça backup pela própria
interface em **Configurações → Backup**; o registro de auditoria pode ser visualizado e
limpo em **Configurações → Registro de auditoria**. Os contextos temporários do Build pelo
navegador ficam em `data/build-contexts/` (ou em `DOCKPILOT_BUILD_CONTEXTS_DIR`), expiram
em 6 h e são limpos automaticamente.

**Esqueci a senha do túnel ou do login.**
A senha gerada automaticamente aparece apenas no banner local ao iniciar. Se você definiu
`--auth`/`--auth-file`, reinicie com as credenciais desejadas (por exemplo, um
`--auth-file` com permissão `0600`).

---

## Contribuindo

Contribuições são bem-vindas! Para enviar uma melhoria:

1. Faça um fork do repositório em [github.com/lalaio1/dockpilot](https://github.com/lalaio1/dockpilot).
2. Crie uma branch para sua mudança (`git checkout -b minha-melhoria`).
3. Mantenha o estilo do projeto e rode a suíte Python (`python3 -m pytest -q`). Para mudanças no front-end ou no fluxo de build pelo navegador, rode também os testes Node (`npm ci` na primeira vez; `npm test`) e, com o Chromium do Playwright instalado (`npx playwright install chromium`), o smoke E2E (`npm run test:e2e`); Node.js 18+ é necessário apenas para esses testes.
4. Use mensagens de commit no padrão **Conventional Commits** (`feat:`, `fix:`,
   `feat!:`/`BREAKING CHANGE`): em pushes na `main`, o workflow **Auto Release** calcula o
   próximo semver (`feat` → minor, breaking → major, demais → patch), atualiza `VERSION`,
   cria a tag anotada `vX.Y.Z` e publica a GitHub Release com notas geradas automaticamente.
   Commits `chore(release):` e `[skip ci]` não disparam novo release.
5. Abra um Pull Request descrevendo o problema e a solução.

Para relatar bugs ou sugerir recursos, abra uma issue no GitHub ou fale com o autor no
[Telegram](https://t.me/lalaio1). Ao relatar um problema, informe sistema operacional,
versão do Python, versão do Docker, comando usado para iniciar e os passos para reproduzir
(sem incluir senhas ou dados sensíveis).

---

## Licença e autor

Distribuído sob a licença **MIT** — veja [LICENSE](LICENSE).

- **Autor:** lalaio1
- **GitHub:** [github.com/lalaio1](https://github.com/lalaio1)
- **Repositório:** [github.com/lalaio1/dockpilot](https://github.com/lalaio1/dockpilot)
- **Telegram:** [t.me/lalaio1](https://t.me/lalaio1)

<p align="center">
  Feito com dedicação para quem usa Docker todos os dias.<br>
  <a href="https://github.com/lalaio1/dockpilot">GitHub</a> ·
  <a href="https://t.me/lalaio1">Telegram</a>
</p>
