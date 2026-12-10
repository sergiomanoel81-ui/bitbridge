<p align="center"><img src="docs/banner.png" alt="BitBridge — seu 8BitDo pelo Bluetooth vira controle de Xbox ou PlayStation no Windows"></p>

# BitBridge

**Faz o 8BitDo conectado por Bluetooth virar um controle de Xbox ou de PlayStation no Windows** — para jogos que não reconhecem o 8BitDo sozinhos, como *Resident Evil 7* (Xbox) e *Ghost of Tsushima* (PlayStation).

<p align="center"><img src="docs/janela.png" width="440" alt="Janela do BitBridge mostrando o controle ao vivo"></p>

O mesmo programa tem dois jeitos de rodar:

| | O que é | Quando usar |
|---|---|---|
| **BitBridge** (app) | Janela com o controle desenhado ao vivo, calibração e configurações | Primeira vez, conferir botões, mudar ajustes |
| **BitBridge Daemon** (serviço) | Roda escondido, só com um ícone perto do relógio, e inicia junto com o Windows | No dia a dia: liga o PC, liga o controle e joga |

---

## Por que isso existe

O **8BitDo Ultimate 2 Wireless** tem 3 formas de conectar no PC:

- **Receptor 2.4G ou cabo USB** → o Windows vê um controle de Xbox. Funciona em tudo.
- **Bluetooth** → o Windows vê um **controle genérico** (HID/DirectInput), o mesmo modo usado no Android.

Muitos jogos atuais (RE7, por exemplo) só leem controle de Xbox (**XInput**) e simplesmente ignoram o controle genérico. Pior: no Bluetooth, alguns botões do 8BitDo mandam comandos do sistema (como "Início"), e o **jogo minimiza**.

A Steam resolve isso com o *Steam Input*, mas só nos jogos dela e quando está configurada. O BitBridge resolve para **qualquer jogo**, mantendo o Bluetooth.

## Como funciona

```mermaid
graph LR
    A[8BitDo via Bluetooth<br/>controle genérico] -->|SDL / pygame lê<br/>botões e eixos| B[BitBridge]
    B -->|traduz com o mapa<br/>do controle| C[ViGEmBus<br/>driver de controle virtual]
    C --> D[Controle de Xbox 360 virtual]
    D -->|XInput| E[Jogo<br/>ex.: Resident Evil 7]
```

1. Lê o 8BitDo pelo **SDL** (via `pygame`), em segundo plano — mesmo com o jogo em foco.
2. Traduz botões, gatilhos, direcional e analógicos usando um **mapa** do controle.
3. Alimenta um **controle de Xbox 360 virtual** criado pelo driver **ViGEmBus** (via `vgamepad`).
4. O jogo enxerga um controle de Xbox comum, como "jogador 1".

### Modo PlayStation (DualShock 4)

Alguns jogos **não leem controle de Xbox sozinhos**: dependem da Steam pra isso e só têm suporte próprio a controle de PlayStation. É o caso do *Ghost of Tsushima* (ele lê PlayStation pela `libScePad` e Xbox pelo *Steam Input*).

Para esses, o BitBridge pode criar um **DualShock 4 virtual** em vez do Xbox:

- **Atalho no controle:** se o controle não responder num jogo, **segure SELECT + START por 2 segundos**. O BitBridge troca Xbox ↔ PlayStation (1 bipe = Xbox, 2 bipes = PlayStation) e **lembra a escolha para aquele jogo**: nas próximas vezes já abre no modo certo, sozinho. Enquanto os dois botões estão apertados juntos, eles não vão pro jogo.
- **Modo salvo por jogo:** a janela lista o que ficou salvo (já vem `ghostoftsushima.exe → PlayStation`), com *Trocar modo* e *Esquecer*.
- **Modo geral:** o que vale para jogos sem modo salvo — na janela ou no menu do ícone perto do relógio.

> Por que não detectar sozinho? Dá pra ver no executável quais tipos de controle o jogo *conhece*, mas não se ele vai *aceitar*: o Ghost of Tsushima tem código de XInput e mesmo assim desliga o XInput quando acha que a Steam vai cuidar do controle. Por isso a escolha é feita testando no jogo, com o atalho, e fica lembrada.

No modo PlayStation: A→✕, B→○, X→□, Y→△, LB/RB→L1/R1, LT/RT→L2/R2, START→Options e **SELECT→clique do touchpad** (que abre mapa/menus em jogos de PS).

### Botões extras (PL, PR, L4, R4)

O 8BitDo Ultimate 2 tem 2 botões **traseiros** (PL/PR) e 2 **ombros extras** (L4/R4). Na janela, em *Botões extras*:

1. Clique em **Detectar** e aperte cada um quando o BitBridge pedir (o botão pisca no desenho; *Pular este* se não quiser usar). Depois disso eles **acendem no desenho** quando apertados.
2. Escolha o que cada um faz:
   - **Segurar + analógico direito = deslizar** (modo PlayStation): segurando o botão, cada empurrão do analógico direito desliza no touchpad pra aquele lado (a câmera fica parada); volte ao centro para deslizar de novo. **Só um toque**, sem mexer o analógico, desliza pra cima. Um botão cobre as 4 direções.
   - **Deslizar no touchpad ↑ ↓ ← →** (modo PlayStation): o BitBridge "passa o dedo" no touchpad do DualShock virtual. No *Ghost of Tsushima*, deslizar pra cima chama o **vento guia**.
   - **Clique do touchpad**, **botão PS / Xbox (meio)**;
   - **Igual a** A, B, X, Y, LB, RB ou afundar os analógicos (vale nos dois modos).

Padrão: PL = segurar + analógico, PR = deslizar ↓, L4 = deslizar ←, R4 = deslizar →.

### Não atrapalha a Steam

- O controle de Xbox virtual **só existe enquanto o 8BitDo está conectado**. Controle desligado = nada aparece pra Steam nem pros jogos.
- **Lista de exceções:** se algum jogo da Steam já cuida do controle sozinho (e ficaria com o controle duplicado), abra o jogo, depois abra o BitBridge e clique em **"Adicionar &lt;jogo&gt;.exe"**. A partir daí, sempre que esse jogo estiver aberto o BitBridge se desliga sozinho e volta quando ele fecha.
- **Pausa manual:** botão direito no ícone perto do relógio → *Pausar ponte*.

O ícone muda de cor conforme o estado:
🟢 ativo · 🟡 pausado · ⚪ sem controle · 🔴 erro

## Recursos

- Saída como **Xbox 360** ou **DualShock 4**, com troca automática por jogo
- **Botões extras** (traseiros e L4/R4) com ação configurável, incluindo **deslizar no touchpad** do DualShock 4
- Controle desenhado **ao vivo** mostrando exatamente o que o jogo recebe
- **Mapa pronto** para o 8BitDo Ultimate 2 (vem da base pública [SDL_GameControllerDB](https://github.com/mdqinc/SDL_GameControllerDB)) — funciona sem calibrar
- **Calibração guiada** para outros controles: o botão a apertar pisca no desenho
- **Zona morta** dos analógicos ajustável
- **Vibração** do jogo repassada ao controle (quando o controle aceita)
- **Diagnóstico**: mostra se o Windows está vendo o controle de Xbox e como qual jogador
- **Instância única**: abrir de novo só traz a janela pra frente (não cria um segundo controle)
- **Inicia com o Windows** sem precisar de administrador

## Controles compatíveis

| Controle | Funciona? | Observação |
|---|---|---|
| **8BitDo Ultimate 2** | ✅ | Mapa pronto: funciona sem calibrar |
| **Outros 8BitDo** | ✅ | Calibração guiada na primeira vez (uns 2 minutos, fica salva) |
| **Controles genéricos** (USB Gamepad, marcas chinesas, por cabo ou Bluetooth) | ✅ | Calibração guiada na primeira vez |
| **Switch Pro Controller** e outros que o Windows vê como controle genérico | ✅ | Calibração guiada na primeira vez |
| **Controle de Xbox** original | ➖ | Não precisa: o Windows já vê ele como Xbox. O BitBridge ignora controles da Microsoft de propósito (é como ele evita ler o próprio controle virtual) |
| **DualShock 4 / DualSense** originais | ❌ | Ignorados pelo mesmo motivo (o modo PlayStation cria um DualShock virtual). Para eles, use o [DS4Windows](https://github.com/Ryochan7/DS4Windows) |

- **Um controle por vez:** com vários ligados, o BitBridge usa o 8BitDo; sem 8BitDo, o primeiro que o Windows listar.
- **Botões extras** (traseiros, L4/R4 e afins) funcionam em qualquer controle que mande esses botões pro Windows: é só usar **Detectar botões** na aba *Botões extras*.
- Funcionou com um controle que não está na lista? Dá pra transformar a calibração em mapa pronto — veja [Adicionar mapa pronto para outro controle](#adicionar-mapa-pronto-para-outro-controle).

## Requisitos

- Windows 10 ou 11
- [Python 3.10+](https://www.python.org/downloads/) (marque *"Add Python to PATH"* na instalação)
- Driver **[ViGEmBus](https://github.com/nefarius/ViGEmBus/releases)** instalado
  > O ViGEmBus foi descontinuado pelo autor em 2023, mas continua funcionando e é o mesmo driver usado por DS4Windows, XOutput e outros.

## Instalação

```powershell
git clone https://github.com/sergiomanoel81-ui/bitbridge.git
cd bitbridge
python -m pip install -r requirements.txt
```

## Uso

1. Pareie o 8BitDo com o Windows por **Bluetooth** (Configurações → Bluetooth e dispositivos).
2. Abra **`BitBridge.bat`** (o app, com janela).
   - Se for um **8BitDo Ultimate 2**, já sai funcionando.
   - Outro controle: clique em **Calibrar botões** e siga a tela (Enter/"Pular este" pula o que o controle não tiver).
3. Aperte uns botões e veja se acendem no lugar certo do desenho.
4. Marque **"Iniciar junto com o Windows"** para virar o **BitBridge Daemon**.
5. Abra o jogo. Se ele já estava aberto, **feche e abra de novo** — muitos jogos só procuram controle ao iniciar.

Fechar a janela **não** desliga o BitBridge: ele continua perto do relógio. Para sair de vez: botão direito no ícone → **Sair**.

| Arquivo | O que faz |
|---|---|
| `BitBridge.bat` | Abre o app com a janela |
| `BitBridge Daemon.bat` | Abre só o ícone perto do relógio (modo serviço) |
| `bitbridge.pyw` | O programa |
| `mapas/` | Mapas prontos por controle |
| `config.json` / `mapa.json` | Criados no seu PC: ajustes e calibração (não vão pro Git) |

### Por que "serviço" e não um Serviço do Windows de verdade?

Serviços do Windows rodam numa sessão isolada, sem acesso à área de trabalho do usuário — e de lá não dá pra ler controles Bluetooth/HID. Por isso o BitBridge Daemon inicia junto com o **login** (atalho na pasta *Inicializar* do usuário). Na prática dá o mesmo resultado: liga sozinho e fica invisível.

## Limitações conhecidas

- **Botão Home** (o do meio) ainda pode minimizar o jogo: no Bluetooth ele manda um comando direto pro Windows, antes de qualquer programa. Evite durante o jogo.
- **Vibração** pode não funcionar no Bluetooth — depende do controle aceitar. A janela avisa quando não aceita.
- **Gatilhos** do Ultimate 2 no Bluetooth são digitais (aperta/solta). Para a maioria dos jogos não faz diferença.
- **Um controle por vez** e sem suporte a DualShock 4 / DualSense originais (veja [Controles compatíveis](#controles-compatíveis)).

## Solução de problemas

| Problema | O que fazer |
|---|---|
| Aperto os botões e nada acende | Veja se o 8BitDo está conectado (o status mostra). Desligue e ligue o controle. |
| O jogo não reage | Feche e abra o jogo de novo depois do BitBridge estar ativo (🟢). |
| Controle duplicado num jogo da Steam | Adicione o jogo na lista de exceções. |
| "Não consegui criar o controle de Xbox virtual" | Instale o [ViGEmBus](https://github.com/nefarius/ViGEmBus/releases) e reinicie o PC. |
| Botões trocados | Clique em **Calibrar botões**. |
| Qualquer outro erro | Veja o arquivo `erro.log` na pasta do programa. |

## Adicionar mapa pronto para outro controle

1. Calibre o controle pela janela (gera `mapa.json`).
2. Copie para `mapas/<nome-do-controle>.json`.
3. Em `bitbridge.pyw`, adicione em `MAPAS_PRONTOS` a chave `"<fabricante>:<produto>"` — os trechos `[8:12]` e `[16:20]` do GUID do SDL do controle.

## Créditos

- Ideias de interface inspiradas no [XOutput](https://github.com/csutorasa/XOutput) (hoje arquivado)
- Mapa do 8BitDo Ultimate 2: [SDL_GameControllerDB](https://github.com/mdqinc/SDL_GameControllerDB)
- Controle virtual: [ViGEmBus](https://github.com/nefarius/ViGEmBus) + [vgamepad](https://github.com/yannbouteiller/vgamepad)
- Leitura do controle: [pygame](https://www.pygame.org/) / SDL
- Ícone na bandeja: [pystray](https://github.com/moses-palmer/pystray)

## Licença

[MIT](LICENSE)
