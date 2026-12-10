"""
BitBridge — 8BitDo (Bluetooth) -> controle de Xbox 360 virtual.

Lê o controle conectado por Bluetooth (que o Windows vê como controle
genérico/DirectInput) e espelha tudo num controle de Xbox 360 virtual
(via ViGEmBus), que jogos XInput como o Resident Evil 7 reconhecem.

Funciona sozinha em segundo plano:
- inicia com o Windows, escondida, com um ícone perto do relógio;
- o controle de Xbox virtual só existe enquanto o 8BitDo está conectado;
- se um jogo da lista de exceções estiver aberto (jogos em que a Steam já
  cuida do controle), a ponte se desliga sozinha e volta quando ele fecha.

Ideias trazidas do XOutput (github.com/csutorasa/XOutput, hoje arquivado):
janela com o controle ao vivo, calibração guiada, zona morta ajustável,
vibração repassada e diagnóstico do XInput.

Uso:  pythonw bitbridge.pyw                 -> BitBridge (app, com janela)
      pythonw bitbridge.pyw --segundo-plano -> BitBridge Daemon (só o ícone perto do relógio)
"""
import base64
import ctypes
import json
import os
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes

os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"
# Continua lendo o controle mesmo com o jogo em primeiro plano.
os.environ["SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"] = "1"

import tkinter as tk  # noqa: E402
from tkinter import messagebox, ttk  # noqa: E402

PASTA = os.path.dirname(os.path.abspath(__file__))
ARQ_MAPA = os.path.join(PASTA, "mapa.json")
ARQ_CONF = os.path.join(PASTA, "config.json")
ARQ_LOG = os.path.join(PASTA, "erro.log")
# Mapas prontos por controle (fabricante+produto do GUID do SDL). Fonte: SDL_GameControllerDB.
MAPAS_PRONTOS = {"c82d:1260": os.path.join(PASTA, "mapas", "8bitdo-ultimate-2.json")}
ATALHO_INICIAR = os.path.join(
    os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup\BitBridge Daemon.lnk"
)
NOME_EVENTO_MOSTRAR = "BitBridgeMostrarJanela"


def log_erro(msg):
    with open(ARQ_LOG, "a", encoding="utf-8") as fp:
        fp.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg + "\n")


def bipar(vezes):
    """Bipes curtos (ouvidos até com o jogo em tela cheia): 1 = Xbox, 2 = PlayStation."""
    def tocar():
        import winsound
        for i in range(vezes):
            winsound.Beep(1200 if vezes == 2 else 800, 120)
            time.sleep(0.08)
    threading.Thread(target=tocar, daemon=True).start()


# ===================================================================== Windows
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)
k32.CreateMutexW.restype = wintypes.HANDLE
k32.CreateEventW.restype = wintypes.HANDLE
k32.OpenEventW.restype = wintypes.HANDLE
k32.SetEvent.argtypes = [wintypes.HANDLE]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.OpenProcess.restype = wintypes.HANDLE
k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
u32.GetForegroundWindow.restype = wintypes.HWND


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
    ]


k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


def processos_abertos():
    """Nomes (minúsculos) dos executáveis rodando agora."""
    nomes = set()
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return nomes
    e = PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(e)
    ok = k32.Process32FirstW(snap, ctypes.byref(e))
    while ok:
        nomes.add(e.szExeFile.lower())
        ok = k32.Process32NextW(snap, ctypes.byref(e))
    k32.CloseHandle(snap)
    return nomes


def exe_em_primeiro_plano():
    hwnd = u32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    buf = ctypes.create_unicode_buffer(1024)
    n = wintypes.DWORD(1024)
    ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
    k32.CloseHandle(h)
    return os.path.basename(buf.value).lower() if ok else None


# Programas que não são jogos (não viram "último jogo" para a lista de exceções).
NAO_JOGOS = {
    "explorer.exe", "python.exe", "pythonw.exe", "steam.exe", "steamwebhelper.exe", "claude.exe",
    "shellexperiencehost.exe", "searchhost.exe", "startmenuexperiencehost.exe", "applicationframehost.exe",
    "textinputhost.exe", "lockapp.exe", "windowsterminal.exe", "powershell.exe", "pwsh.exe", "cmd.exe",
    "conhost.exe", "taskmgr.exe", "systemsettings.exe", "chrome.exe", "msedge.exe", "firefox.exe",
    "code.exe", "discord.exe", "whatsapp.exe", "spotify.exe", "epicgameslauncher.exe",
}


# ===================================================================== instância única
_mutex = k32.CreateMutexW(None, False, "BitBridgeInstanciaUnica")
if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS: já tem uma rodando
    if "--segundo-plano" not in sys.argv:
        h = k32.OpenEventW(0x0002, False, NOME_EVENTO_MOSTRAR)  # EVENT_MODIFY_STATE
        if h:
            k32.SetEvent(h)  # pede para a que já está rodando mostrar a janela
            k32.CloseHandle(h)
    sys.exit(0)
_evento_mostrar = k32.CreateEventW(None, False, False, NOME_EVENTO_MOSTRAR)

try:
    import pygame
    import pystray
    import vgamepad as vg
    from PIL import Image, ImageDraw
except Exception:
    log_erro(traceback.format_exc())
    r = tk.Tk()
    r.withdraw()
    messagebox.showerror(
        "BitBridge",
        "Faltam bibliotecas. Abra o PowerShell e rode:\n\npython -m pip install pygame vgamepad pystray pillow",
    )
    sys.exit(1)

import vgamepad.win.virtual_gamepad as _vgw  # noqa: E402


from vgamepad import api as _vapi  # noqa: E402


class _Fechavel:
    """Controle virtual que pode ser removido do Windows na hora (fechar()).
    Sem isso, o controle só sumia quando o Python resolvesse descartar o objeto."""

    _fechado = False

    def fechar(self):
        if self._fechado:
            return
        self._fechado = True
        if self.cmp_func is not None:
            self.unregister_notification()
            self.cmp_func = None
        _vgw.vcli.vigem_target_remove(self._busp, self._devicep)
        _vgw.vcli.vigem_target_free(self._devicep)

    def __del__(self):
        if not self._fechado:
            super().__del__()


class PadXbox(_Fechavel, vg.VX360Gamepad):
    """Saída "Xbox 360": jogos que usam XInput / Windows.Gaming.Input."""

    tipo = "xbox"

    def enviar(self, out):
        self.report.wButtons = out["botoes"]
        self.left_trigger_float(out["lt"])
        self.right_trigger_float(out["rt"])
        self.left_joystick_float(out["lx"], out["ly"])
        self.right_joystick_float(out["rx"], out["ry"])
        self.update()


def _byte(v):
    """0..255 -> c_byte (com sinal), que é como o vgamepad declara o relatório do DS4."""
    v = max(0, min(255, int(round(v))))
    return v - 256 if v > 127 else v


class PadDS4(_Fechavel, vg.VDS4Gamepad):
    """Saída "PlayStation": DualShock 4 virtual, para jogos com suporte próprio a
    controle de PlayStation (ex.: Ghost of Tsushima, que lê PS pela libScePad e
    controles de Xbox pela Steam)."""

    tipo = "ds4"
    D = _vapi.DS4_BUTTONS
    DE_XBOX = {  # botão do Xbox (chave do mapa) -> botão do DualShock 4
        "A": D.DS4_BUTTON_CROSS, "B": D.DS4_BUTTON_CIRCLE,
        "X": D.DS4_BUTTON_SQUARE, "Y": D.DS4_BUTTON_TRIANGLE,
        "LB": D.DS4_BUTTON_SHOULDER_LEFT, "RB": D.DS4_BUTTON_SHOULDER_RIGHT,
        "START": D.DS4_BUTTON_OPTIONS,
        "LS": D.DS4_BUTTON_THUMB_LEFT, "RS": D.DS4_BUTTON_THUMB_RIGHT,
    }
    H = _vapi.DS4_DPAD_DIRECTIONS
    HAT = {  # (direita-esquerda, baixo-cima) -> direção do D-pad
        (0, 0): H.DS4_BUTTON_DPAD_NONE, (0, -1): H.DS4_BUTTON_DPAD_NORTH,
        (1, -1): H.DS4_BUTTON_DPAD_NORTHEAST, (1, 0): H.DS4_BUTTON_DPAD_EAST,
        (1, 1): H.DS4_BUTTON_DPAD_SOUTHEAST, (0, 1): H.DS4_BUTTON_DPAD_SOUTH,
        (-1, 1): H.DS4_BUTTON_DPAD_SOUTHWEST, (-1, 0): H.DS4_BUTTON_DPAD_WEST,
        (-1, -1): H.DS4_BUTTON_DPAD_NORTHWEST,
    }

    # Deslizar no touchpad (1920 x 943): direção do dedo e duração do gesto.
    DESLIZES = {"deslizar_cima": (0, -1), "deslizar_baixo": (0, 1), "deslizar_esq": (-1, 0), "deslizar_dir": (1, 0)}
    DURACAO_DESLIZE = 0.25

    def __init__(self):
        super().__init__()
        self._gesto = None  # ((dx, dy), início)
        self._soltar = False  # falta mandar o "dedo levantou"
        self._dedo = 0  # número do toque (o DS4 muda a cada dedo novo)
        self._pacote = 0
        self._ts = 0
        self._xy = (960, 471)
        self._estendido = True  # relatório completo (com toque); False se o driver não aceitar

    def deslizar(self, acao):
        self._dedo = (self._dedo + 1) & 0x7F
        self._gesto = (self.DESLIZES[acao], time.time())

    def em_gesto(self):
        return self._gesto is not None or self._soltar

    def _toque(self, r):
        r.bTouchPacketsN = 1
        t = r.sCurrentTouch
        self._pacote = (self._pacote + 1) & 0xFF
        t.bPacketCounter = _byte(self._pacote)
        t.bIsUpTrackingNum2 = _byte(0x80)
        encostado = False
        if self._gesto:
            (dx, dy), t0 = self._gesto
            f = min(1.0, (time.time() - t0) / self.DURACAO_DESLIZE)
            self._xy = (int(960 + dx * (f - 0.5) * 1200), int(471 + dy * (f - 0.5) * 640))
            encostado = True
            if f >= 1.0:
                self._gesto = None
                self._soltar = True
        else:
            self._soltar = False
        x, y = self._xy
        t.bIsUpTrackingNum1 = _byte(self._dedo if encostado else 0x80 | self._dedo)
        for i, v in enumerate((x & 0xFF, ((x >> 8) & 0x0F) | ((y & 0x0F) << 4), (y >> 4) & 0xFF)):
            t.bTouchData1[i] = _byte(v)

    def enviar(self, out):
        if self._estendido:
            rep = self.get_default_extended_report()
            self._preencher(rep.Report, out)
            self._ts = (self._ts + 188) & 0xFFFF
            rep.Report.wTimestamp = self._ts
            self._toque(rep.Report)
            try:
                self.update_from_extended_report(rep)
                return
            except Exception:
                self._estendido = False  # ViGEmBus antigo: segue sem toque
                log_erro("DS4: relatório estendido não aceito; deslizar no touchpad desligado")
        r = _vapi.DS4_REPORT()
        _vapi.DS4_REPORT_INIT(r)
        self._preencher(r, out)
        self.update_from_report(r)

    def _preencher(self, r, out):
        b = out["botoes"]
        w = 0
        for chave, bit_ds4 in self.DE_XBOX.items():
            if b & BIT[chave]:
                w |= int(bit_ds4)
        if out["lt"] > 0.1:
            w |= int(self.D.DS4_BUTTON_TRIGGER_LEFT)
        if out["rt"] > 0.1:
            w |= int(self.D.DS4_BUTTON_TRIGGER_RIGHT)
        dx = (1 if b & BIT["RIGHT"] else 0) - (1 if b & BIT["LEFT"] else 0)
        dy = (1 if b & BIT["DOWN"] else 0) - (1 if b & BIT["UP"] else 0)
        w |= int(self.HAT[(dx, dy)])
        r.wButtons = w
        # SELECT vira clique do touchpad: no PS4 é o que abre mapa/menus (ex.: Ghost of Tsushima).
        esp = _vapi.DS4_SPECIAL_BUTTONS
        r.bSpecial = (
            (int(esp.DS4_SPECIAL_BUTTON_TOUCHPAD) if (b & BIT["BACK"] or out.get("touch")) else 0)
            | (int(esp.DS4_SPECIAL_BUTTON_PS) if b & GUIDE else 0)
        )
        r.bTriggerL = _byte(out["lt"] * 255)
        r.bTriggerR = _byte(out["rt"] * 255)
        # DS4: 0 = esquerda/cima, 255 = direita/baixo. No "out", Y positivo = cima.
        r.bThumbLX = _byte(128 + out["lx"] * 127.5)
        r.bThumbLY = _byte(128 - out["ly"] * 127.5)
        r.bThumbRX = _byte(128 + out["rx"] * 127.5)
        r.bThumbRY = _byte(128 - out["ry"] * 127.5)

    def reset(self):
        self.enviar(dict(SAIDA_NEUTRA))

    def update(self):
        pass  # enviar() já manda o relatório completo


SAIDAS = {"xbox": PadXbox, "ds4": PadDS4}
NOME_SAIDA = {"xbox": "controle de Xbox", "ds4": "DualShock 4 (PlayStation)"}


B = vg.XUSB_BUTTON
# chave, texto da calibração, tipo, bit do Xbox
ITENS = [
    ("A", "A  (botão de baixo)", "botao", B.XUSB_GAMEPAD_A),
    ("B", "B  (botão da direita)", "botao", B.XUSB_GAMEPAD_B),
    ("X", "X  (botão da esquerda)", "botao", B.XUSB_GAMEPAD_X),
    ("Y", "Y  (botão de cima)", "botao", B.XUSB_GAMEPAD_Y),
    ("LB", "LB  (ombro esquerdo)", "botao", B.XUSB_GAMEPAD_LEFT_SHOULDER),
    ("RB", "RB  (ombro direito)", "botao", B.XUSB_GAMEPAD_RIGHT_SHOULDER),
    ("BACK", "SELECT / View  (botão pequeno da esquerda)", "botao", B.XUSB_GAMEPAD_BACK),
    ("START", "START / Menu  (botão pequeno da direita)", "botao", B.XUSB_GAMEPAD_START),
    ("LS", "afundar o analógico ESQUERDO", "botao", B.XUSB_GAMEPAD_LEFT_THUMB),
    ("RS", "afundar o analógico DIREITO", "botao", B.XUSB_GAMEPAD_RIGHT_THUMB),
    ("UP", "direcional para CIMA", "botao", B.XUSB_GAMEPAD_DPAD_UP),
    ("DOWN", "direcional para BAIXO", "botao", B.XUSB_GAMEPAD_DPAD_DOWN),
    ("LEFT", "direcional para a ESQUERDA", "botao", B.XUSB_GAMEPAD_DPAD_LEFT),
    ("RIGHT", "direcional para a DIREITA", "botao", B.XUSB_GAMEPAD_DPAD_RIGHT),
    ("LT", "gatilho ESQUERDO (LT) até o fim", "gatilho", None),
    ("RT", "gatilho DIREITO (RT) até o fim", "gatilho", None),
    ("LX", "analógico ESQUERDO para a DIREITA e solte", "eixo", None),
    ("LY", "analógico ESQUERDO para BAIXO e solte", "eixo", None),
    ("RX", "analógico DIREITO para a DIREITA e solte", "eixo", None),
    ("RY", "analógico DIREITO para BAIXO e solte", "eixo", None),
]
BIT = {k: int(b) for k, _, t, b in ITENS if t == "botao"}
GUIDE = int(B.XUSB_GAMEPAD_GUIDE)  # botão do meio (Xbox) / PS (DualShock 4)
# Botões extras do 8BitDo Ultimate 2: chave, nome. O índice de cada um é detectado
# pelo botão "Detectar" (fica em conf["extras_botao"]).
EXTRAS = [
    ("PL", "botão TRASEIRO esquerdo (PL)"), ("PR", "botão TRASEIRO direito (PR)"),
    ("L4", "ombro EXTRA esquerdo (L4)"), ("R4", "ombro EXTRA direito (R4)"),
]
# O que cada botão extra faz. Deslizar e touchpad só existem no modo PlayStation.
ACOES_EXTRA = [
    ("nada", "Nada"),
    ("deslizar_analogico", "Segurar + analóg. dir. = deslizar"),
    ("deslizar_cima", "Deslizar touchpad ↑"), ("deslizar_baixo", "Deslizar touchpad ↓"),
    ("deslizar_esq", "Deslizar touchpad ←"), ("deslizar_dir", "Deslizar touchpad →"),
    ("touchpad", "Clique do touchpad"), ("PS", "Botão PS / Xbox (meio)"),
    ("A", "Igual ao A"), ("B", "Igual ao B"), ("X", "Igual ao X"), ("Y", "Igual ao Y"),
    ("LB", "Igual ao LB"), ("RB", "Igual ao RB"),
    ("LS", "Afundar analógico esq."), ("RS", "Afundar analógico dir."),
]
NOME_ACAO = dict(ACOES_EXTRA)
CONF_PADRAO = {
    "zona_morta": 0.10, "vibracao": True, "excecoes": [], "saida": "xbox",
    # Modo lembrado por jogo (exe -> "xbox" | "ds4"). Preenchido pelo atalho SELECT+START.
    # Ghost of Tsushima: lê Xbox pela Steam e desliga o XInput sem ela; PlayStation ele lê sozinho.
    "modo_por_jogo": {"ghostoftsushima.exe": "ds4"},
    # Botões extras -> ação (ver ACOES_EXTRA). Ghost of Tsushima: deslizar ↑ = vento guia.
    "extras": {"PL": "deslizar_analogico", "PR": "deslizar_baixo", "L4": "deslizar_esq", "R4": "deslizar_dir"},
    "extras_botao": {},  # botão extra -> índice do botão no 8BitDo (detectado)
}
SEGURAR_ATALHO = 2.0  # segundos segurando SELECT + START para trocar o modo
SAIDA_NEUTRA = {
    "botoes": 0, "lt": 0.0, "rt": 0.0, "lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0,
    "extras": (), "touch": False,  # botões extras apertados; clique do touchpad
}


def carregar(arq, padrao):
    try:
        with open(arq, encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:
        return padrao


def salvar(arq, dados):
    with open(arq, "w", encoding="utf-8") as fp:
        json.dump(dados, fp, indent=2, ensure_ascii=False)


def iniciar_com_windows(ligar):
    """Cria/apaga o atalho na pasta Inicializar do usuário (não precisa de administrador)."""
    if not ligar:
        if os.path.exists(ATALHO_INICIAR):
            os.remove(ATALHO_INICIAR)
        return
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    script = os.path.join(PASTA, "bitbridge.pyw")
    ps = (
        f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{ATALHO_INICIAR}');"
        f"$s.TargetPath='{pyw}';"
        f"$s.Arguments='\"{script}\" --segundo-plano';"
        f"$s.WorkingDirectory='{PASTA}';"
        f"$s.Description='BitBridge Daemon - 8BitDo para Xbox';"
        f"$s.Save()"
    )
    cod = base64.b64encode(ps.encode("utf-16-le")).decode()
    subprocess.run(
        ["powershell", "-NoProfile", "-EncodedCommand", cod],
        creationflags=0x08000000, check=True, timeout=30,  # CREATE_NO_WINDOW
    )


# ===================================================================== ponte
def escolher_controle():
    """Acha o 8BitDo, ignorando controles de Xbox/Microsoft (inclusive o virtual
    que esta própria ponte cria - senão ela leria a si mesma)."""
    reserva = None
    for i in range(pygame.joystick.get_count()):
        j = pygame.joystick.Joystick(i)
        fabricante = j.get_guid()[8:12]  # no GUID do SDL, o fabricante fica aqui (little-endian)
        if fabricante in ("5e04", "4c05"):  # Microsoft/Sony: inclusive os virtuais que esta ponte cria
            continue
        if fabricante == "c82d":  # 0x2DC8 = 8BitDo
            j.init()
            return j
        if reserva is None:
            reserva = j
    if reserva is not None:
        reserva.init()
    return reserva


class Ponte(threading.Thread):
    """Roda em segundo plano: lê o 8BitDo e alimenta o Xbox virtual."""

    def __init__(self):
        super().__init__(daemon=True)
        self.lock = threading.Lock()
        self.parar = threading.Event()
        self.pedir_calibrar = threading.Event()
        self.pedir_extras = threading.Event()  # "Detectar" botões extras
        self._extras_antes = ()
        # "Segurar + analógico = deslizar": segurando? já deslizou? analógico voltou ao centro?
        self._desl_segurando = False
        self._desl_usou = False
        self._desl_armado = True
        self.pular = threading.Event()
        self.cancelar = threading.Event()
        self.mapa = carregar(ARQ_MAPA, None)
        self.conf = {**CONF_PADRAO, **carregar(ARQ_CONF, {})}
        # Migra a lista antiga "jogos_ps" (versão anterior) para "modo_por_jogo".
        self.conf["modo_por_jogo"] = dict(self.conf.get("modo_por_jogo") or {})
        for e in self.conf.pop("jogos_ps", []) or []:
            self.conf["modo_por_jogo"].setdefault(e.lower(), "ds4")
        self.conf["extras"] = {**CONF_PADRAO["extras"], **(self.conf.get("extras") or {})}
        self.conf["extras_botao"] = dict(self.conf.get("extras_botao") or {})
        self.pad = None
        self.j = None
        self.pausa_manual = False
        self.pausado_por = None  # exe da lista de exceções que está aberto
        self.jogo_atual = None  # jogo em primeiro plano (ou com modo salvo) que está aberto
        self.aviso = None  # texto para a janela mostrar como notificação
        self._combo_desde = None
        self._combo_feito = False
        # Estado publicado para a janela
        self.status = "Iniciando..."
        self.nome = ""
        self.erro = None
        self.calibrando = None
        self.saida = dict(SAIDA_NEUTRA)
        self.vib_pedida = (0, 0)
        self.vib_suportada = None

    # ------------------------------------------------------------ estado geral
    def estado(self):
        """'erro' | 'sem_controle' | 'pausado' | 'calibrando' | 'ativo'"""
        if self.erro:
            return "erro"
        if self.j is None:
            return "sem_controle"
        if self.calibrando:
            return "calibrando"
        if self.pausa_manual or self.pausado_por:
            return "pausado"
        return "ativo" if self.pad is not None else "sem_controle"

    # ------------------------------------------------------------ Xbox virtual
    def _vibracao(self, client, target, large_motor, small_motor, led_number, user_data):
        self.vib_pedida = (large_motor, small_motor)

    def saida_efetiva(self):
        """Modo salvo para o jogo aberto; sem jogo (ou sem modo salvo), o modo geral."""
        salvo = self.conf["modo_por_jogo"].get(self.jogo_atual) if self.jogo_atual else None
        return salvo or self.conf.get("saida", "xbox")

    def _atualizar_jogo_atual(self, abertos):
        """Jogo atual = último jogo que esteve em primeiro plano, enquanto ele estiver aberto.
        Sem isso, um jogo com modo salvo já conta assim que o processo aparece (antes da janela)."""
        fg = exe_em_primeiro_plano()
        if fg and fg not in NAO_JOGOS:
            self.jogo_atual = fg
        elif self.jogo_atual and self.jogo_atual not in abertos:
            self.jogo_atual = None
        if self.jogo_atual is None:
            self.jogo_atual = next((e for e in self.conf["modo_por_jogo"] if e in abertos), None)

    def _checar_atalho(self, out):
        """SELECT + START segurados juntos: troca Xbox <-> PlayStation (e lembra pro jogo).
        Enquanto os dois estão apertados, nenhum dos dois vai pro jogo (não abre menus)."""
        combo = BIT["BACK"] | BIT["START"]
        if out["botoes"] & combo != combo:
            self._combo_desde = None
            self._combo_feito = False
            return out
        agora = time.time()
        if self._combo_desde is None:
            self._combo_desde = agora
        if not self._combo_feito and agora - self._combo_desde >= SEGURAR_ATALHO:
            self._combo_feito = True
            self._trocar_modo()
        out = dict(out)
        out["botoes"] &= ~combo
        return out

    def _deslizar_com_analogico(self, out):
        """Botão extra com "Segurar + analógico dir. = deslizar" (só no modo PlayStation):
        segurando, cada empurrão do analógico direito desliza no touchpad pra aquele lado
        (a câmera não mexe). Só um toque, sem mexer o analógico = deslizar pra cima."""
        if self.pad is None or self.pad.tipo != "ds4":
            self._desl_segurando = False
            return out
        segurando = any(self.conf["extras"].get(k) == "deslizar_analogico" for k in out["extras"])
        if not segurando:
            if self._desl_segurando and not self._desl_usou:
                self.pad.deslizar("deslizar_cima")  # só tocou: vento guia no Ghost of Tsushima
            self._desl_segurando = self._desl_usou = False
            self._desl_armado = True
            return out
        self._desl_segurando = True
        rx, ry = out["rx"], out["ry"]  # ry positivo = cima
        forca = max(abs(rx), abs(ry))
        if forca < 0.3:
            self._desl_armado = True
        elif forca > 0.7 and self._desl_armado:
            self._desl_armado = False
            self._desl_usou = True
            if abs(rx) > abs(ry):
                self.pad.deslizar("deslizar_dir" if rx > 0 else "deslizar_esq")
            else:
                self.pad.deslizar("deslizar_cima" if ry > 0 else "deslizar_baixo")
        out = dict(out)
        out["rx"] = out["ry"] = 0.0
        return out

    def _trocar_modo(self):
        novo = "xbox" if self.saida_efetiva() == "ds4" else "ds4"
        nome = "PlayStation (DualShock 4)" if novo == "ds4" else "Xbox 360"
        if self.jogo_atual:
            self.conf["modo_por_jogo"][self.jogo_atual] = novo
            self.aviso = f"{self.jogo_atual}: agora {nome}. Fica salvo pra esse jogo."
        else:
            self.conf["saida"] = novo
            self.aviso = f"Modo geral: agora {nome}."
        salvar(ARQ_CONF, self.conf)
        bipar(2 if novo == "ds4" else 1)

    def _ligar_pad(self):
        try:
            classe = SAIDAS.get(self.saida_efetiva(), PadXbox)
            self.pad = classe()
            self.pad.register_notification(callback_function=self._vibracao)
            self.erro = None
        except Exception:
            log_erro(traceback.format_exc())
            self.pad = None
            self.erro = "Não consegui criar o controle virtual. O driver ViGEmBus está instalado?"

    def _desligar_pad(self):
        if self.pad is not None:
            try:
                self.pad.reset()
                self.pad.update()
                self.pad.fechar()  # some do Windows (e da Steam) na hora
            except Exception:
                log_erro(traceback.format_exc())
            self.pad = None
            self.vib_pedida = (0, 0)
        with self.lock:
            self.saida = dict(SAIDA_NEUTRA)

    def neutro(self):
        if self.pad is not None:
            self.pad.reset()
            self.pad.update()
        with self.lock:
            self.saida = dict(SAIDA_NEUTRA)

    # ------------------------------------------------------------ util
    def ler(self):
        pygame.event.pump()
        j = self.j
        return {
            "axes": [j.get_axis(i) for i in range(j.get_numaxes())],
            "buttons": [j.get_button(i) for i in range(j.get_numbuttons())],
            "hats": [j.get_hat(i) for i in range(j.get_numhats())],
        }

    def _checar_removido(self):
        try:
            eventos = pygame.event.get()
        except Exception:
            # O pygame às vezes falha ao montar o evento de um controle que ele não
            # abriu (ex.: o Xbox virtual sumindo). Confere direto se o 8BitDo ainda está lá.
            eventos = []
            if self.j is not None and not self._ainda_conectado():
                self._perdeu_controle()
        for ev in eventos:
            if ev.type == pygame.JOYDEVICEREMOVED and self.j is not None and ev.instance_id == self.j.get_instance_id():
                self._perdeu_controle()

    def _ainda_conectado(self):
        alvo = self.j.get_instance_id()
        try:
            return any(pygame.joystick.Joystick(i).get_instance_id() == alvo for i in range(pygame.joystick.get_count()))
        except Exception:
            return False

    def _perdeu_controle(self):
        self.j = None
        self.status = "O 8BitDo desconectou. Esperando voltar..."

    # ------------------------------------------------------------ laço
    def run(self):
        try:
            pygame.init()
            pygame.joystick.init()
            self._laco()
        except Exception:
            log_erro(traceback.format_exc())
            self.erro = f"Erro inesperado. Detalhes em {ARQ_LOG}"
        finally:
            try:
                self._desligar_pad()
            except Exception:
                pass

    def _laco(self):
        vib_aplicada = (0, 0)
        ultimo = None
        ultimo_envio = 0.0
        proxima_checagem = 0.0
        while not self.parar.is_set():
            # A cada 1s: qual jogo está aberto? Algum da lista de exceções?
            if time.time() >= proxima_checagem:
                proxima_checagem = time.time() + 1
                abertos = processos_abertos()
                exc = [e.lower() for e in self.conf.get("excecoes", [])]
                self.pausado_por = next((e for e in exc if e in abertos), None)
                self._atualizar_jogo_atual(abertos)

            if self.j is None:
                self._desligar_pad()
                self._esperar_controle()
                ultimo = None
                continue
            self._checar_removido()
            if self.j is None:
                continue

            if self.pedir_extras.is_set() and self.mapa:
                self.pedir_extras.clear()
                self._detectar_extras()
                ultimo = None
                continue
            if self.pedir_calibrar.is_set() or not self.mapa:
                self.pedir_calibrar.clear()
                self._calibrar()
                ultimo = None
                continue

            deve_ligar = not (self.pausa_manual or self.pausado_por)
            if self.pad is not None and self.pad.tipo != self.saida_efetiva():
                self._desligar_pad()  # trocou Xbox <-> PlayStation: recria o controle virtual
            if deve_ligar and self.pad is None:
                self._ligar_pad()
                ultimo = None
            elif not deve_ligar and self.pad is not None:
                self._desligar_pad()
            if self.pad is None:
                pygame.event.pump()
                time.sleep(0.05)
                continue

            s = self.ler()
            try:
                out = self._traduzir(s)
            except (IndexError, KeyError, TypeError):
                time.sleep(0.01)
                continue
            out = self._checar_atalho(out)
            out = self._deslizar_com_analogico(out)
            # Botão extra com "deslizar": começa o gesto quando ele é apertado.
            novos = [k for k in out["extras"] if k not in self._extras_antes]
            self._extras_antes = out["extras"]
            for k in novos:
                acao = self.conf["extras"].get(k)
                if self.pad.tipo == "ds4" and acao in PadDS4.DESLIZES:
                    self.pad.deslizar(acao)
            # O DualShock virtual não guarda o estado pra quem começa a ler depois
            # (ex.: o jogo abrindo): reenvia a cada 100 ms mesmo sem mudança.
            # Durante um deslize no touchpad, manda o dedo andando a cada 10 ms.
            if self.pad.tipo == "ds4":
                intervalo = 0.01 if self.pad.em_gesto() else 0.1
                reenviar = time.time() - ultimo_envio > intervalo
            else:
                reenviar = False
            if out != ultimo or reenviar:
                self.pad.enviar(out)
                ultimo_envio = time.time()
                ultimo = out
                with self.lock:
                    self.saida = out

            # Vibração: repassa o que o jogo pediu ao controle físico.
            vib = self.vib_pedida if self.conf.get("vibracao", True) else (0, 0)
            if vib != vib_aplicada:
                vib_aplicada = vib
                try:
                    if vib == (0, 0):
                        self.j.stop_rumble()
                    else:
                        ok = self.j.rumble(vib[0] / 255, vib[1] / 255, 0)
                        if self.vib_suportada is None or ok:
                            self.vib_suportada = bool(ok)
                except Exception:
                    self.vib_suportada = False
            time.sleep(0.004)

    def _esperar_controle(self):
        self.status = "Esperando o 8BitDo conectar pelo Bluetooth..."
        self.nome = ""
        pygame.joystick.quit()
        pygame.joystick.init()
        j = escolher_controle()
        if j is None:
            time.sleep(1)
            return
        self.j = j
        if not self.mapa:
            # Controle conhecido: usa o mapa pronto e pula a calibração.
            g = j.get_guid()
            pronto = MAPAS_PRONTOS.get(f"{g[8:12]}:{g[16:20]}")
            if pronto and os.path.exists(pronto):
                self.mapa = carregar(pronto, None)
                if self.mapa:
                    salvar(ARQ_MAPA, self.mapa)
        self.nome = f"{j.get_numbuttons()} botões, {j.get_numaxes()} eixos"
        self.status = "Conectado"
        self.vib_suportada = None

    # ------------------------------------------------------------ tradução
    def _ativo(self, f, s):
        t = f["tipo"]
        if t == "botao":
            return bool(s["buttons"][f["i"]])
        if t == "hat":
            h = s["hats"][f["i"]]
            dx, dy = f["dir"]
            return (dx != 0 and h[0] == dx) or (dy != 0 and h[1] == dy)
        if t == "eixo":
            return self._gatilho(f, s) > 0.5
        return False

    def _gatilho(self, f, s):
        if f["tipo"] != "eixo":
            return 1.0 if self._ativo(f, s) else 0.0
        v = s["axes"][f["i"]]
        rep = f["repouso"]
        ext = 1.0 if f["sinal"] > 0 else -1.0
        if ext == rep:
            return 0.0
        return max(0.0, min(1.0, (v - rep) / (ext - rep)))

    def _eixo(self, f, s, zm):
        if not f:
            return 0.0
        v = s["axes"][f["i"]] * f["sinal"]
        if abs(v) < zm:
            return 0.0
        # Reescala depois da zona morta para não "pular" de 0 para zm.
        v = (abs(v) - zm) / (1 - zm) * (1 if v > 0 else -1)
        return max(-1.0, min(1.0, v))

    def _traduzir(self, s):
        m = self.mapa
        botoes = 0
        for k, f in m["botoes"].items():
            if self._ativo(f, s):
                botoes |= BIT[k]
        # Botões extras: cada um faz a ação escolhida na janela.
        extras, touch = [], False
        for k, _ in EXTRAS:
            i = self.conf["extras_botao"].get(k)
            if i is None or i >= len(s["buttons"]) or not s["buttons"][i]:
                continue
            extras.append(k)
            acao = self.conf["extras"].get(k, "nada")
            if acao in BIT:
                botoes |= BIT[acao]
            elif acao == "PS":
                botoes |= GUIDE
            elif acao == "touchpad":
                touch = True
        g, e = m["gatilhos"], m["eixos"]
        zm = float(self.conf.get("zona_morta", 0.10))
        # SDL: "para baixo" é positivo; Xbox: "para cima" é positivo.
        return {
            "botoes": botoes,
            "lt": round(self._gatilho(g["LT"], s), 3) if "LT" in g else 0.0,
            "rt": round(self._gatilho(g["RT"], s), 3) if "RT" in g else 0.0,
            "lx": round(self._eixo(e.get("LX"), s, zm), 3),
            "ly": round(-self._eixo(e.get("LY"), s, zm), 3),
            "rx": round(self._eixo(e.get("RX"), s, zm), 3),
            "ry": round(-self._eixo(e.get("RY"), s, zm), 3),
            "extras": tuple(extras), "touch": touch,
        }

    # ------------------------------------------------------------ calibração
    def _calibrar(self):
        self.neutro()  # o jogo não recebe nada durante a calibração
        self.cancelar.clear()
        time.sleep(0.3)
        repouso = self.ler()
        mapa = {"botoes": {}, "gatilhos": {}, "eixos": {}}
        grupo = {"botao": "botoes", "gatilho": "gatilhos", "eixo": "eixos"}
        for n, (chave, texto, tipo, _) in enumerate(ITENS, 1):
            self.calibrando = (chave, texto, n, len(ITENS))
            self.pular.clear()
            f = self._capturar(tipo, repouso)
            if self.cancelar.is_set() or self.j is None:
                self.calibrando = None
                if not self.mapa:  # sem calibração anterior: fica parado até clicar em Calibrar
                    self.mapa = {"botoes": {}, "gatilhos": {}, "eixos": {}}
                return
            if f:
                mapa[grupo[tipo]][chave] = f
            self._esperar_soltar(repouso)
        self.calibrando = None
        self.mapa = mapa
        salvar(ARQ_MAPA, mapa)

    def _detectar_extras(self):
        """Pede pra apertar cada botão extra e guarda o índice dele (Pular = não tem/não usa)."""
        self.neutro()
        self.cancelar.clear()
        time.sleep(0.3)
        repouso = self.ler()
        usados = {f["i"] for f in self.mapa.get("botoes", {}).values() if f.get("tipo") == "botao"}
        achados = {}
        for n, (k, texto) in enumerate(EXTRAS, 1):
            self.calibrando = (k, texto, n, len(EXTRAS))
            self.pular.clear()
            while True:
                f = self._capturar("botao", repouso)
                if f is None or (f["tipo"] == "botao" and f["i"] not in usados and f["i"] not in achados.values()):
                    break
                self._esperar_soltar(repouso)  # apertou um botão que já é outro: ignora e espera de novo
            if self.cancelar.is_set() or self.j is None:
                self.calibrando = None
                return
            if f:
                achados[k] = f["i"]
            self._esperar_soltar(repouso)
        self.calibrando = None
        self.conf["extras_botao"] = achados
        salvar(ARQ_CONF, self.conf)

    def _capturar(self, tipo, base):
        aceita_botao = tipo in ("botao", "gatilho")
        aceita_eixo = tipo in ("eixo", "gatilho")
        achado_botao = None
        prazo = None
        while not (self.pular.is_set() or self.cancelar.is_set() or self.parar.is_set()):
            self._checar_removido()
            if self.j is None:
                return None
            s = self.ler()
            if aceita_eixo:
                for i, v in enumerate(s["axes"]):
                    d = v - base["axes"][i]
                    if abs(d) > 0.6:
                        return {"tipo": "eixo", "i": i, "repouso": round(base["axes"][i]), "sinal": 1 if d > 0 else -1}
            if aceita_botao and achado_botao is None:
                for i, v in enumerate(s["buttons"]):
                    if v and not base["buttons"][i]:
                        achado_botao = {"tipo": "botao", "i": i}
                        break
                else:
                    for i, h in enumerate(s["hats"]):
                        if h != (0, 0) and h != base["hats"][i]:
                            achado_botao = {"tipo": "hat", "i": i, "dir": list(h)}
                            break
                if achado_botao is not None:
                    # Gatilho: espera um pouco pra ver se também tem eixo (analógico é melhor).
                    if tipo != "gatilho":
                        return achado_botao
                    prazo = time.time() + 0.5
            if prazo and time.time() > prazo:
                return achado_botao
            time.sleep(0.005)
        return None

    def _esperar_soltar(self, repouso):
        time.sleep(0.1)
        while not (self.cancelar.is_set() or self.parar.is_set() or self.pular.is_set()):
            if self.j is None:
                return
            s = self.ler()
            if (
                not any(s["buttons"])
                and all(h == (0, 0) for h in s["hats"])
                and all(abs(a - r) < 0.3 or abs(a) < 0.3 for a, r in zip(s["axes"], repouso["axes"]))
            ):
                break
            time.sleep(0.01)
        time.sleep(0.25)


# ===================================================================== xinput
class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("pkt", ctypes.c_uint32), ("b", ctypes.c_ushort), ("lt", ctypes.c_ubyte), ("rt", ctypes.c_ubyte),
        ("lx", ctypes.c_short), ("ly", ctypes.c_short), ("rx", ctypes.c_short), ("ry", ctypes.c_short),
    ]


try:
    _xinput = ctypes.windll.xinput1_4
except OSError:
    _xinput = None


def slots_xinput():
    if not _xinput:
        return []
    achados = []
    for i in range(4):
        st = XINPUT_STATE()
        if _xinput.XInputGetState(i, ctypes.byref(st)) == 0:
            achados.append(i + 1)
    return achados


# ===================================================================== ícone (bandeja)
CORES_ESTADO = {
    "ativo": "#3fb950", "pausado": "#e3b341", "calibrando": "#ffb020",
    "sem_controle": "#8b8f99", "erro": "#f85149",
}


def imagem_icone(cor):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((4, 16, 60, 50), radius=16, fill=cor)
    d.ellipse((10, 40, 28, 60), fill=cor)
    d.ellipse((36, 40, 54, 60), fill=cor)
    escuro = "#1e1f24"
    d.rectangle((14, 29, 26, 33), fill=escuro)
    d.rectangle((18, 25, 22, 37), fill=escuro)
    d.ellipse((40, 24, 46, 30), fill=escuro)
    d.ellipse((46, 31, 52, 37), fill=escuro)
    return img


# ===================================================================== janela
class ListaJogos:
    """Lista de executáveis guardada em conf[chave], com "Adicionar <último jogo>" e "Remover"."""

    def __init__(self, janela, chave, titulo, texto_vazio):
        self.jan = janela
        self.chave = chave
        self.texto_vazio = texto_vazio
        pai = janela.opcoes
        ttk.Label(pai, text=titulo, style="Secao.TLabel", wraplength=470).pack(anchor="w", pady=(12, 4))
        f = ttk.Frame(pai)
        f.pack(fill="x")
        self.lst = tk.Listbox(
            f, height=2, bg="#2a2c33", fg=janela.COR_TEXTO, selectbackground="#4c8dff",
            highlightthickness=0, borderwidth=0, font=("Segoe UI", 10), activestyle="none",
        )
        self.lst.pack(side="left", fill="x", expand=True)
        col = ttk.Frame(f)
        col.pack(side="left", padx=(8, 0))
        self.btn_add = ttk.Button(col, text="Adicionar último jogo", command=self.adicionar)
        self.btn_add.pack(fill="x")
        ttk.Button(col, text="Remover", command=self.remover).pack(fill="x", pady=(4, 0))
        self.recarregar()

    def itens(self):
        return self.jan.p.conf.get(self.chave, [])

    def recarregar(self):
        self.lst.delete(0, "end")
        for e in self.itens():
            self.lst.insert("end", e)
        if not self.itens():
            self.lst.insert("end", self.texto_vazio)

    def adicionar(self):
        jogo = self.jan.ultimo_jogo
        if jogo and jogo not in self.itens():
            self.jan.p.conf[self.chave] = self.itens() + [jogo]
            salvar(ARQ_CONF, self.jan.p.conf)
            self.recarregar()

    def remover(self):
        sel = self.lst.curselection()
        if not sel or not self.itens():
            return
        nome = self.lst.get(sel[0])
        self.jan.p.conf[self.chave] = [e for e in self.itens() if e != nome]
        salvar(ARQ_CONF, self.jan.p.conf)
        self.recarregar()

    def atualizar_botao(self, jogo):
        self.btn_add.configure(
            text=f"Adicionar {jogo}" if jogo else "Adicionar último jogo",
            state="normal" if jogo and jogo not in self.itens() else "disabled",
        )


class PainelExtras:
    """Botões extras (PL, PR, L4, R4): o que cada um faz + "Detectar"."""

    def __init__(self, janela):
        self.jan = janela
        pai = janela.opcoes
        cab = ttk.Frame(pai)
        cab.pack(fill="x", pady=(12, 0))
        ttk.Label(cab, text="Botões extras (atrás e nos ombros):", style="Secao.TLabel").pack(side="left")
        ttk.Button(cab, text="Detectar", command=janela.p.pedir_extras.set).pack(side="right")
        self.lbl = ttk.Label(pai, text="", style="Fraco.TLabel", wraplength=470)
        self.lbl.pack(anchor="w")
        g = ttk.Frame(pai)
        g.pack(fill="x", pady=(4, 0))
        rotulos = [t for _, t in ACOES_EXTRA]
        self.de_rotulo = {t: a for a, t in ACOES_EXTRA}
        self.vars = {}
        for n, (k, _) in enumerate(EXTRAS):
            lin, col = divmod(n, 2)
            ttk.Label(g, text=k, width=3, style="Secao.TLabel").grid(
                row=lin, column=col * 2, sticky="w", padx=(0 if col == 0 else 14, 4), pady=2)
            v = tk.StringVar(value=NOME_ACAO.get(self.extras().get(k, "nada"), "Nada"))
            cb = ttk.Combobox(g, textvariable=v, values=rotulos, state="readonly", width=23)
            cb.grid(row=lin, column=col * 2 + 1, sticky="w", pady=2)
            cb.bind("<<ComboboxSelected>>", lambda e, k=k: self.mudou(k))
            self.vars[k] = v
        self.texto = None

    def extras(self):
        return self.jan.p.conf["extras"]

    def mudou(self, k):
        self.extras()[k] = self.de_rotulo.get(self.vars[k].get(), "nada")
        salvar(ARQ_CONF, self.jan.p.conf)

    def atualizar(self):
        achados = [k for k, _ in EXTRAS if k in self.jan.p.conf["extras_botao"]]
        if not achados:
            t = "Clique em Detectar e aperte cada um quando pedir."
        else:
            t = f"Detectados: {', '.join(achados)}."
        t += " Touchpad: só no modo PS."
        if t != self.texto:
            self.texto = t
            self.lbl.configure(text=t)


class ListaModos:
    """Mostra conf["modo_por_jogo"] (exe -> modo), com "Trocar modo" e "Esquecer"."""

    NOMES = {"xbox": "Xbox 360", "ds4": "PlayStation"}

    def __init__(self, janela):
        self.jan = janela
        pai = janela.opcoes
        ttk.Label(pai, text="Modo salvo por jogo:", style="Secao.TLabel").pack(anchor="w", pady=(12, 0))
        ttk.Label(
            pai,
            text="No jogo: segure SELECT + START 2 s → troca Xbox ↔ PS (1 ou 2 bipes) e salva.",
            style="Fraco.TLabel", wraplength=470,
        ).pack(anchor="w", pady=(0, 4))
        f = ttk.Frame(pai)
        f.pack(fill="x")
        self.lst = tk.Listbox(
            f, height=2, bg="#2a2c33", fg=janela.COR_TEXTO, selectbackground="#4c8dff",
            highlightthickness=0, borderwidth=0, font=("Segoe UI", 10), activestyle="none",
        )
        self.lst.pack(side="left", fill="x", expand=True)
        col = ttk.Frame(f)
        col.pack(side="left", padx=(8, 0))
        ttk.Button(col, text="Trocar modo", command=self.trocar).pack(fill="x")
        ttk.Button(col, text="Esquecer", command=self.esquecer).pack(fill="x", pady=(4, 0))
        self.visto = None
        self.recarregar()

    def modos(self):
        return self.jan.p.conf["modo_por_jogo"]

    def recarregar(self):
        self.visto = dict(self.modos())
        self.lst.delete(0, "end")
        self.exes = sorted(self.visto)
        for e in self.exes:
            self.lst.insert("end", f"{e}  →  {self.NOMES.get(self.visto[e], self.visto[e])}")
        if not self.exes:
            self.lst.insert("end", "(nenhum ainda — use o atalho no jogo)")

    def atualizar(self):
        if dict(self.modos()) != self.visto:  # mudou pelo atalho no controle
            self.recarregar()

    def _selecionado(self):
        sel = self.lst.curselection()
        return self.exes[sel[0]] if sel and self.exes else None

    def trocar(self):
        e = self._selecionado()
        if e:
            self.modos()[e] = "xbox" if self.modos()[e] == "ds4" else "ds4"
            salvar(ARQ_CONF, self.jan.p.conf)
            self.recarregar()

    def esquecer(self):
        e = self._selecionado()
        if e:
            self.modos().pop(e, None)
            salvar(ARQ_CONF, self.jan.p.conf)
            self.recarregar()


class Janela:
    COR_FUNDO = "#1e1f24"
    COR_CORPO = "#2d2f36"
    COR_APAGADO = "#4a4d57"
    COR_TEXTO = "#e8e8ea"
    COR_DESTAQUE = "#ffb020"
    CORES = {"A": "#3fb950", "B": "#f85149", "X": "#4c8dff", "Y": "#e3b341"}

    def __init__(self, ponte, escondida):
        self.p = ponte
        self.r = tk.Tk()
        self.r.title("BitBridge — 8BitDo → Xbox")
        self.r.configure(bg=self.COR_FUNDO)
        self.r.resizable(False, False)
        self.r.protocol("WM_DELETE_WINDOW", self.esconder)
        self.piscar = False
        self.ultimo_xinput = 0
        self.txt_xinput = ""
        self.ultimo_jogo = None
        self.ultimo_fg = 0
        self.ja_avisou_bandeja = escondida
        self.pedido_mostrar = threading.Event()
        self.pedido_sair = threading.Event()
        self.estado_icone = None

        self._montar()
        # Abre no topo da tela (centralizada): a janela é alta e não pode ficar atrás da barra de tarefas.
        self.r.update_idletasks()
        self.r.geometry(f"+{max(0, (self.r.winfo_screenwidth() - self.r.winfo_reqwidth()) // 2)}+0")
        self._iniciar_bandeja()
        threading.Thread(target=self._esperar_pedido_mostrar, daemon=True).start()
        if escondida:
            self.r.withdraw()
        self.r.after(30, self.atualizar)

    # ------------------------------------------------------------ montagem
    def _montar(self):
        st = ttk.Style()
        st.theme_use("clam")
        st.configure("TFrame", background=self.COR_FUNDO)
        st.configure("TLabel", background=self.COR_FUNDO, foreground=self.COR_TEXTO, font=("Segoe UI", 10))
        st.configure("Titulo.TLabel", font=("Segoe UI Semibold", 13))
        st.configure("Cal.TLabel", font=("Segoe UI Semibold", 14), foreground=self.COR_DESTAQUE)
        st.configure("Fraco.TLabel", foreground="#9a9ca5", font=("Segoe UI", 9))
        st.configure("Secao.TLabel", font=("Segoe UI Semibold", 10))
        st.configure("TCheckbutton", background=self.COR_FUNDO, foreground=self.COR_TEXTO, font=("Segoe UI", 10))
        st.map("TCheckbutton", background=[("active", self.COR_FUNDO)])
        st.configure("TButton", font=("Segoe UI", 10), padding=(10, 4))
        st.configure("Horizontal.TScale", background=self.COR_FUNDO)
        st.map("TCombobox", fieldbackground=[("readonly", "#2a2c33")], foreground=[("readonly", self.COR_TEXTO)],
               selectbackground=[("readonly", "#2a2c33")], selectforeground=[("readonly", self.COR_TEXTO)])
        self.r.option_add("*TCombobox*Listbox.background", "#2a2c33")
        self.r.option_add("*TCombobox*Listbox.foreground", self.COR_TEXTO)
        self.r.option_add("*TCombobox*Listbox.selectBackground", "#4c8dff")

        f = ttk.Frame(self.r, padding=14)
        f.pack(fill="both")
        self.lbl_status = ttk.Label(f, text="", style="Titulo.TLabel", wraplength=470)
        self.lbl_status.pack(anchor="w")
        self.lbl_xinput = ttk.Label(f, text="", style="Fraco.TLabel", wraplength=470)
        self.lbl_xinput.pack(anchor="w", pady=(2, 8))

        self.cv = tk.Canvas(f, width=460, height=270, bg=self.COR_FUNDO, highlightthickness=0)
        self.cv.pack()
        self._desenhar_controle()

        self.lbl_cal = ttk.Label(f, text="", style="Cal.TLabel", wraplength=460, justify="center")
        self.lbl_cal.pack(pady=(6, 0))
        self.lbl_cal_sub = ttk.Label(f, text="", style="Fraco.TLabel", wraplength=460, justify="center")
        self.lbl_cal_sub.pack()

        self.botoes_cal = ttk.Frame(f)
        ttk.Button(self.botoes_cal, text="Pular este", command=self.p.pular.set).pack(side="left", padx=4)
        ttk.Button(self.botoes_cal, text="Cancelar calibração", command=self.p.cancelar.set).pack(side="left", padx=4)

        self.opcoes = ttk.Frame(f)
        self.opcoes.pack(fill="x", pady=(10, 0))
        linha = ttk.Frame(self.opcoes)
        linha.pack(fill="x")
        ttk.Label(linha, text="Zona morta dos analógicos:").pack(side="left")
        self.var_zm = tk.DoubleVar(value=self.p.conf["zona_morta"] * 100)
        self.lbl_zm = ttk.Label(linha, text="", width=5)
        ttk.Scale(linha, from_=0, to=30, variable=self.var_zm, length=180, command=self._mudou_zm).pack(
            side="left", padx=8
        )
        self.lbl_zm.pack(side="left")
        self._mudou_zm()

        linha_saida = ttk.Frame(self.opcoes)
        linha_saida.pack(fill="x", pady=(8, 0))
        ttk.Label(linha_saida, text="Modo geral:").pack(side="left")
        self.var_saida = tk.StringVar(value=self.p.conf.get("saida", "xbox"))
        st = ttk.Style()
        st.configure("TRadiobutton", background=self.COR_FUNDO, foreground=self.COR_TEXTO, font=("Segoe UI", 10))
        st.map("TRadiobutton", background=[("active", self.COR_FUNDO)])
        for valor, texto in (("xbox", "Xbox 360"), ("ds4", "PlayStation (DualShock 4)")):
            ttk.Radiobutton(
                linha_saida, text=texto, value=valor, variable=self.var_saida, command=self._mudou_saida,
            ).pack(side="left", padx=(8, 0))
        ttk.Label(
            self.opcoes,
            text="Vale para jogos sem modo salvo. No PlayStation, SELECT = clique do touchpad.",
            style="Fraco.TLabel", wraplength=470,
        ).pack(anchor="w")

        self.var_vib = tk.BooleanVar(value=self.p.conf["vibracao"])
        ttk.Checkbutton(
            self.opcoes, text="Repassar vibração do jogo para o controle", variable=self.var_vib,
            command=self._mudou_vib,
        ).pack(anchor="w", pady=(6, 0))
        self.var_iniciar = tk.BooleanVar(value=os.path.exists(ATALHO_INICIAR))
        ttk.Checkbutton(
            self.opcoes, text="Iniciar junto com o Windows (escondida, perto do relógio)",
            variable=self.var_iniciar, command=self._mudou_iniciar,
        ).pack(anchor="w", pady=(2, 0))

        self.painel_extras = PainelExtras(self)
        self.lista_modos = ListaModos(self)
        self.listas = [
            ListaJogos(
                self, "excecoes", "Jogos em que a ponte se desliga sozinha (a Steam cuida do controle):",
                "(nenhum — a ponte fica ligada em todos os jogos)",
            ),
        ]

        rod = ttk.Frame(self.opcoes)
        rod.pack(fill="x", pady=(12, 0))
        ttk.Button(rod, text="Calibrar botões", command=self.p.pedir_calibrar.set).pack(side="left")
        ttk.Label(
            rod,
            text="Fechar esta janela NÃO desliga a ponte: ela fica perto\n"
                 "do relógio. Para sair: botão direito no ícone → Sair.",
            style="Fraco.TLabel", justify="right",
        ).pack(side="right")

    def _desenhar_controle(self):
        c = self.cv
        c.create_polygon(
            70, 75, 160, 60, 300, 60, 390, 75, 430, 200, 410, 255, 360, 250, 310, 205,
            150, 205, 100, 250, 50, 255, 30, 200,
            smooth=True, fill=self.COR_CORPO, outline="#3a3d46", width=2,
        )
        self.it = {}
        ap = self.COR_APAGADO
        self.it["LT"] = c.create_rectangle(90, 8, 170, 24, outline=ap, width=2)
        self.lt_bar = c.create_rectangle(90, 8, 90, 24, fill=self.COR_DESTAQUE, width=0)
        self.it["RT"] = c.create_rectangle(290, 8, 370, 24, outline=ap, width=2)
        self.rt_bar = c.create_rectangle(290, 8, 290, 24, fill=self.COR_DESTAQUE, width=0)
        c.create_text(130, 16, text="LT", fill=self.COR_TEXTO, font=("Segoe UI", 8))
        c.create_text(330, 16, text="RT", fill=self.COR_TEXTO, font=("Segoe UI", 8))
        self.it["LB"] = c.create_rectangle(90, 32, 170, 48, fill=ap, outline=ap, width=2)
        self.it["RB"] = c.create_rectangle(290, 32, 370, 48, fill=ap, outline=ap, width=2)
        c.create_text(130, 40, text="LB", fill=self.COR_TEXTO, font=("Segoe UI", 8))
        c.create_text(330, 40, text="RB", fill=self.COR_TEXTO, font=("Segoe UI", 8))
        self.stick = {}
        for lado, (cx, cy) in {"L": (120, 120), "R": (280, 180)}.items():
            base = c.create_oval(cx - 30, cy - 30, cx + 30, cy + 30, fill="#24262c", outline=ap, width=2)
            dot = c.create_oval(cx - 13, cy - 13, cx + 13, cy + 13, fill=ap, outline="")
            self.stick[lado] = (cx, cy, base, dot)
        self.it["LS"] = self.it["LX"] = self.it["LY"] = self.stick["L"][2]
        self.it["RS"] = self.it["RX"] = self.it["RY"] = self.stick["R"][2]
        cx, cy, t = 180, 180, 11
        self.it["UP"] = c.create_rectangle(cx - t, cy - 3 * t, cx + t, cy - t, fill=ap, outline=ap, width=2)
        self.it["DOWN"] = c.create_rectangle(cx - t, cy + t, cx + t, cy + 3 * t, fill=ap, outline=ap, width=2)
        self.it["LEFT"] = c.create_rectangle(cx - 3 * t, cy - t, cx - t, cy + t, fill=ap, outline=ap, width=2)
        self.it["RIGHT"] = c.create_rectangle(cx + t, cy - t, cx + 3 * t, cy + t, fill=ap, outline=ap, width=2)
        cx, cy, d, r = 340, 120, 26, 13
        for k, (x, y) in {"Y": (cx, cy - d), "A": (cx, cy + d), "X": (cx - d, cy), "B": (cx + d, cy)}.items():
            self.it[k] = c.create_oval(x - r, y - r, x + r, y + r, fill=ap, outline=ap, width=2)
            c.create_text(x, y, text=k, fill=self.COR_TEXTO, font=("Segoe UI Semibold", 10))
        self.it["BACK"] = c.create_oval(195, 112, 215, 128, fill=ap, outline=ap, width=2)
        self.it["START"] = c.create_oval(245, 112, 265, 128, fill=ap, outline=ap, width=2)
        c.create_text(205, 138, text="select", fill="#9a9ca5", font=("Segoe UI", 7))
        c.create_text(255, 138, text="start", fill="#9a9ca5", font=("Segoe UI", 7))
        # Botões extras: L4/R4 ao lado dos ombros; PL/PR (traseiros) nas pegadas.
        for k, (x0, y0, x1, y1) in {
            "L4": (40, 32, 82, 48), "R4": (378, 32, 420, 48),
            "PL": (62, 212, 104, 228), "PR": (356, 212, 398, 228),
        }.items():
            self.it[k] = c.create_rectangle(x0, y0, x1, y1, fill=ap, outline=ap, width=2)
            c.create_text((x0 + x1) / 2, (y0 + y1) / 2, text=k, fill=self.COR_TEXTO, font=("Segoe UI", 8))

    def _pintar(self, saida, destaque):
        c, ap = self.cv, self.COR_APAGADO
        bts = saida["botoes"]
        for k, bit in BIT.items():
            if k in ("LS", "RS"):
                continue
            on = bool(bts & bit)
            c.itemconfigure(self.it[k], fill=self.CORES.get(k, "#c9ccd6") if on else ap, outline=ap, width=2)
        for lado, (bx, by) in {"L": ("lx", "ly"), "R": ("rx", "ry")}.items():
            cx, cy, base, dot = self.stick[lado]
            x, y = cx + saida[bx] * 17, cy - saida[by] * 17
            c.coords(dot, x - 13, y - 13, x + 13, y + 13)
            clic = bts & BIT["LS" if lado == "L" else "RS"]
            c.itemconfigure(base, fill="#5a6070" if clic else "#24262c", outline=ap, width=2)
            c.itemconfigure(dot, fill="#c9ccd6" if (saida[bx] or saida[by]) else ap)
        ext = saida.get("extras", ())
        for k, _ in EXTRAS:
            c.itemconfigure(self.it[k], fill="#9b6dff" if k in ext else ap, outline=ap, width=2)
        c.coords(self.lt_bar, 90, 8, 90 + 80 * saida["lt"], 24)
        c.coords(self.rt_bar, 290, 8, 290 + 80 * saida["rt"], 24)
        c.itemconfigure(self.lt_bar, state="normal" if saida["lt"] > 0.01 else "hidden")
        c.itemconfigure(self.rt_bar, state="normal" if saida["rt"] > 0.01 else "hidden")
        c.itemconfigure(self.it["LT"], outline=ap, width=2)
        c.itemconfigure(self.it["RT"], outline=ap, width=2)
        if destaque:
            c.itemconfigure(self.it[destaque], outline=self.COR_DESTAQUE if self.piscar else "#7a5a10", width=4)

    # ------------------------------------------------------------ bandeja
    def _iniciar_bandeja(self):
        p = self.p

        def alternar_pausa(icon, item):
            p.pausa_manual = not p.pausa_manual

        menu = pystray.Menu(
            pystray.MenuItem("Abrir janela", lambda i, it: self.pedido_mostrar.set(), default=True),
            pystray.MenuItem(lambda it: "Retomar ponte" if p.pausa_manual else "Pausar ponte", alternar_pausa),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Modo Xbox 360", lambda i, it: self._definir_saida("xbox"),
                checked=lambda it: p.conf.get("saida", "xbox") == "xbox", radio=True,
            ),
            pystray.MenuItem(
                "Modo PlayStation (DualShock 4)", lambda i, it: self._definir_saida("ds4"),
                checked=lambda it: p.conf.get("saida", "xbox") == "ds4", radio=True,
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Sair", lambda i, it: self.pedido_sair.set()),
        )
        self.icone = pystray.Icon("bitbridge", imagem_icone(CORES_ESTADO["sem_controle"]), "BitBridge Daemon", menu)
        threading.Thread(target=self.icone.run, daemon=True).start()

    def _esperar_pedido_mostrar(self):
        while True:
            if k32.WaitForSingleObject(_evento_mostrar, 1000) == 0:
                self.pedido_mostrar.set()

    def _texto_estado(self):
        p = self.p
        e = p.estado()
        if e == "erro":
            return "⚠ " + p.erro
        if e == "sem_controle":
            return "● " + p.status
        if e == "calibrando":
            return "● Calibrando — o jogo não recebe nada agora"
        if e == "pausado":
            if p.pausa_manual:
                return "● Pausada por você (ícone perto do relógio → Retomar)"
            return f"● Pausada — {p.pausado_por} está aberto (a Steam cuida do controle)"
        salvo = p.conf["modo_por_jogo"].get(p.jogo_atual) if p.jogo_atual else None
        if salvo:
            return f"● Ativa — 8BitDo → {NOME_SAIDA[salvo]} (salvo para {p.jogo_atual})"
        return f"● Ativa — 8BitDo ({p.nome}) → {NOME_SAIDA.get(p.conf.get('saida', 'xbox'))}"

    # ------------------------------------------------------------ ciclo
    def atualizar(self):
        p = self.p
        if self.pedido_sair.is_set():
            self.sair()
            return
        if self.pedido_mostrar.is_set():
            self.pedido_mostrar.clear()
            self.mostrar()
        if p.aviso:  # trocou o modo pelo atalho no controle
            aviso, p.aviso = p.aviso, None
            try:
                self.icone.notify(aviso, "BitBridge")
            except Exception:
                pass

        estado = p.estado()
        texto = self._texto_estado()
        if estado != self.estado_icone:
            self.estado_icone = estado
            try:
                self.icone.icon = imagem_icone(CORES_ESTADO[estado])
                self.icone.title = "BitBridge Daemon — " + texto.lstrip("●⚠ ")[:100]
            except Exception:
                pass

        # Guarda o último jogo em primeiro plano (para "Adicionar último jogo").
        if time.time() - self.ultimo_fg > 1:
            self.ultimo_fg = time.time()
            exe = exe_em_primeiro_plano()
            if exe and exe not in NAO_JOGOS:
                self.ultimo_jogo = exe

        if self.r.state() == "withdrawn":
            self.r.after(200, self.atualizar)
            return

        self.piscar = int(time.time() * 3) % 2 == 0
        self.lbl_status.configure(text=texto)
        if self.var_saida.get() != p.conf.get("saida", "xbox"):
            self.var_saida.set(p.conf.get("saida", "xbox"))  # mudou pelo menu do ícone
        if time.time() - self.ultimo_xinput > 1:
            self.ultimo_xinput = time.time()
            if p.pad is not None and p.pad.tipo == "ds4":
                self.txt_xinput = "DualShock 4 virtual ligado: jogos com suporte a controle de PlayStation veem ele."
            elif p.pad is not None:
                sl = slots_xinput()
                self.txt_xinput = (
                    f"O Windows/jogo vê o controle de Xbox como jogador {sl[0]}." if sl
                    else "O controle de Xbox ainda não apareceu no Windows."
                )
            else:
                self.txt_xinput = "Controle virtual desligado (não aparece pra Steam nem pros jogos)."
            if p.vib_suportada is False and p.conf.get("vibracao"):
                self.txt_xinput += "  Vibração: o controle não aceita neste modo Bluetooth."
        self.lbl_xinput.configure(text=self.txt_xinput)
        self.lista_modos.atualizar()
        self.painel_extras.atualizar()
        for lista in self.listas:
            lista.atualizar_botao(self.ultimo_jogo)

        cal = p.calibrando
        if cal:
            chave, texto_cal, n, total = cal
            self.lbl_cal.configure(text=f"Aperte: {texto_cal}")
            self.lbl_cal_sub.configure(text=f"Passo {n} de {total}. O jogo não recebe nada enquanto calibra.")
            self.botoes_cal.pack(pady=(6, 0))
            self.opcoes.pack_forget()
            self._pintar(dict(SAIDA_NEUTRA), chave)
        else:
            if p.mapa is not None and not p.mapa.get("botoes") and p.j is not None:
                self.lbl_cal.configure(text="Sem calibração: clique em \"Calibrar botões\".")
            elif not p.mapa and p.j is not None:
                self.lbl_cal.configure(text="Preparando calibração...")
            else:
                self.lbl_cal.configure(text="")
            self.lbl_cal_sub.configure(text="")
            self.botoes_cal.pack_forget()
            if not self.opcoes.winfo_ismapped():
                self.opcoes.pack(fill="x", pady=(10, 0))
            with p.lock:
                saida = dict(p.saida)
            self._pintar(saida, None)
        self.r.after(33, self.atualizar)

    # ------------------------------------------------------------ ações
    def _mudou_zm(self, *_):
        v = round(self.var_zm.get())
        self.lbl_zm.configure(text=f"{v}%")
        self.p.conf["zona_morta"] = v / 100
        salvar(ARQ_CONF, self.p.conf)

    def _mudou_vib(self):
        self.p.conf["vibracao"] = bool(self.var_vib.get())
        salvar(ARQ_CONF, self.p.conf)

    def _mudou_saida(self):
        self._definir_saida(self.var_saida.get())

    def _definir_saida(self, valor):
        # Pode vir do menu do ícone (outra thread): só mexe na config; a janela
        # sincroniza o botão de opção no próximo ciclo de atualizar().
        self.p.conf["saida"] = valor
        salvar(ARQ_CONF, self.p.conf)

    def _mudou_iniciar(self):
        try:
            iniciar_com_windows(bool(self.var_iniciar.get()))
        except Exception:
            log_erro(traceback.format_exc())
            messagebox.showerror("BitBridge", f"Não consegui mudar a inicialização. Detalhes em {ARQ_LOG}")
        self.var_iniciar.set(os.path.exists(ATALHO_INICIAR))

    def mostrar(self):
        self.r.deiconify()
        self.r.lift()
        self.r.focus_force()

    def esconder(self):
        self.r.withdraw()
        if not self.ja_avisou_bandeja:
            self.ja_avisou_bandeja = True
            try:
                self.icone.notify("O BitBridge Daemon continua ligado aqui perto do relógio.", "BitBridge")
            except Exception:
                pass

    def sair(self):
        self.p.cancelar.set()
        self.p.parar.set()
        self.p.join(timeout=2)
        try:
            self.icone.stop()
        except Exception:
            pass
        self.r.destroy()


def main():
    ponte = Ponte()
    ponte.start()
    Janela(ponte, escondida="--segundo-plano" in sys.argv).r.mainloop()


if __name__ == "__main__":
    main()
