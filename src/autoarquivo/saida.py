"""Saída da Ficha: Excel gerado, pastas retornadas e abertura no Windows (sem Qt).

Reúne a lógica da barra superior da página Ficha que não depende da interface:

* identificação do Excel gerado pelo FichaPDFToExcel (``snapshot_excels`` / ``detectar_gerados``);
* validação das pastas (``classificar_pastas``) e atualização dos caminhos após a
  consolidação (``remapear_arquivos``);
* regra de habilitação dos botões (``estado_botoes``) e texto do feedback (``formatar_saida``);
* abertura de arquivos/pastas e organização das janelas do Explorer lado a lado
  (``abrir_arquivo`` / ``abrir_pastas`` / ``tile_rects``), só com ``ctypes`` (sem dependências).

O FichaPDFToExcel não devolve o caminho do que gravou (diferente do AutoFicha, que usa
``--retorno``). Por isso o painel fotografa os ``.xlsx``/``.xlsm`` da pasta ANTES de executar
e considera "gerado" o que for novo ou tiver sido alterado DEPOIS, na mesma pasta.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, NamedTuple, Protocol

EXCEL_SUFFIXES = frozenset({".xlsx", ".xlsm"})

Rect = tuple[int, int, int, int]  # esquerda, topo, direita, base (pixels)


def chave(path: str | Path) -> str:
    """Identidade de um caminho (ignora caixa no Windows e normaliza separadores)."""
    return os.path.normcase(os.path.abspath(str(path)))


def unicas(paths: Iterable[str | Path]) -> list[Path]:
    """Remove caminhos repetidos, mantendo a ordem."""
    vistas: set[str] = set()
    resultado: list[Path] = []
    for item in paths:
        path = Path(item)
        key = chave(path)
        if key not in vistas:
            vistas.add(key)
            resultado.append(path)
    return resultado


# ------------------------------------------------------------ Excel gerado
class ArquivoInfo(NamedTuple):
    path: Path
    mtime_ns: int
    size: int


def snapshot_excels(pasta: str | Path) -> dict[str, ArquivoInfo]:
    """``.xlsx``/``.xlsm`` do primeiro nível da pasta (ignora temporários ``~$``). Nunca lança exceção."""
    resultado: dict[str, ArquivoInfo] = {}
    try:
        with os.scandir(pasta) as it:
            for entry in it:
                nome = entry.name
                if nome.startswith("~$") or os.path.splitext(nome)[1].lower() not in EXCEL_SUFFIXES:
                    continue
                try:
                    if not entry.is_file():
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                resultado[chave(entry.path)] = ArquivoInfo(Path(entry.path), st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return resultado


def detectar_gerados(antes: dict[str, ArquivoInfo], pasta: str | Path) -> list[Path]:
    """Excel novo ou alterado em ``pasta`` desde o ``snapshot_excels`` anterior (``antes``)."""
    gerados: list[Path] = []
    for key, info in snapshot_excels(pasta).items():
        anterior = antes.get(key)
        if anterior is None or (anterior.mtime_ns, anterior.size) != (info.mtime_ns, info.size):
            gerados.append(info.path)
    return sorted(gerados, key=lambda p: p.name.casefold())


# ------------------------------------------------------------------ pastas
def classificar_pastas(pastas: Iterable[str | Path]) -> tuple[list[Path], list[tuple[Path, str]]]:
    """Separa pastas existentes e acessíveis das inválidas (com o motivo). Sem repetições."""
    validas: list[Path] = []
    invalidas: list[tuple[Path, str]] = []
    for pasta in unicas(pastas):
        try:
            if not pasta.exists():
                invalidas.append((pasta, "A pasta não existe."))
                continue
            if not pasta.is_dir():
                invalidas.append((pasta, "O caminho não é uma pasta."))
                continue
            with os.scandir(pasta) as it:  # confirma que dá para listar
                next(it, None)
        except OSError as exc:
            invalidas.append((pasta, f"Pasta inacessível: {exc}"))
            continue
        validas.append(pasta)
    return validas, invalidas


def pastas_validas(pastas: Iterable[str | Path]) -> list[Path]:
    return classificar_pastas(pastas)[0]


def remapear_arquivos(arquivos: Iterable[Path], movimentos: Iterable[tuple[Path, Path]]) -> list[Path]:
    """Acompanha arquivos movidos pela consolidação; descarta os que já não existem."""
    destinos = {chave(origem): Path(destino) for origem, destino in movimentos}
    resultado: list[Path] = []
    for arquivo in arquivos:
        novo = destinos.get(chave(arquivo), Path(arquivo))
        try:
            if novo.is_file():
                resultado.append(novo)
        except OSError:
            continue
    return unicas(resultado)


# ----------------------------------------------------- estado dos botões
@dataclass(frozen=True)
class EstadoBotoes:
    abrir_excel: bool
    consolidar: bool
    abrir_pasta: bool


def estado_botoes(*, tem_excel: bool, pastas_validas: int, consolidando: bool,
                  gerando_ficha: bool, gerando_excel: bool,
                  pastas_de_retorno: bool = True) -> EstadoBotoes:
    """Habilitação de "Abrir Excel", "Consolidar pastas" e "Abrir pasta".

    * geração das fichas em andamento: nada é liberado (resultado anterior descartado);
    * geração do Excel em andamento: só "Abrir pasta" (leitura apenas); o Excel novo ainda não
      existe e mover arquivos agora poderia interferir no script;
    * consolidação em andamento: só "Abrir Excel" (se houver), pois a movimentação está ativa;
    * parado: Excel conforme a disponibilidade; consolidar com 2+ pastas válidas retornadas pela
      execução; abrir pasta com 1+ pasta válida.
    """
    if gerando_ficha:
        return EstadoBotoes(False, False, False)
    if gerando_excel:
        return EstadoBotoes(False, False, pastas_validas >= 1)
    if consolidando:
        return EstadoBotoes(tem_excel, False, False)
    return EstadoBotoes(tem_excel, pastas_de_retorno and pastas_validas >= 2, pastas_validas >= 1)


# ------------------------------------------------------------ feedback
def formatar_saida(titulo: str, pastas: Iterable[str | Path], excels: Iterable[str | Path],
                   vazio: str) -> list[str]:
    """Linhas do feedback de saída: pastas (todas) e Excel gerado. ``vazio`` quando não há pastas."""
    lista = unicas(pastas)
    if not lista:
        return [vazio]
    titulo = titulo or "Pasta"
    if len(lista) == 1:
        linhas = [f"{titulo}: {lista[0]}"]
    else:
        linhas = [f"{titulo} ({len(lista)} pastas):", *(f"    {p}" for p in lista)]
    linhas += [f"Excel: {p}" for p in unicas(excels)]
    return linhas


# ------------------------------------------------------------ abrir arquivo
def abrir_arquivo(path: str | Path) -> None:
    """Abre o arquivo no aplicativo padrão do sistema. Lança ``OSError`` se não existir ou falhar."""
    path = Path(path)
    if not path.is_file():
        raise FileNotFoundError(f"Arquivo não encontrado: {path}")
    if sys.platform == "win32":
        os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


# ------------------------------------------------------ janelas lado a lado
def tile_rects(area: Rect, n: int) -> list[Rect]:
    """Divide a área em ``n`` colunas verticais contíguas (``| | |``), sem sobra nem sobreposição."""
    if n < 1:
        return []
    esquerda, topo, direita, base = area
    largura = direita - esquerda
    return [(esquerda + largura * i // n, topo, esquerda + largura * (i + 1) // n, base)
            for i in range(n)]


class Explorador(Protocol):
    suporta_posicionamento: bool

    def listar(self) -> set[int]: ...
    def abrir(self, pasta: Path, nova_janela: bool) -> None: ...
    def area_trabalho(self, referencia: int | None) -> Rect | None: ...
    def posicionar(self, janela: int, rect: Rect) -> None: ...


@dataclass
class ResultadoAbertura:
    abertas: list[Path] = field(default_factory=list)
    falhas: list[tuple[Path, str]] = field(default_factory=list)
    posicionadas: list[Path] = field(default_factory=list)
    nao_posicionadas: list[Path] = field(default_factory=list)


def abrir_pastas(pastas: Iterable[str | Path], explorador: Explorador, referencia: int | None = None, *,
                 timeout: float = 5.0, intervalo: float = 0.1,
                 relogio: Callable[[], float] = time.monotonic,
                 dormir: Callable[[float], None] = time.sleep) -> ResultadoAbertura:
    """Abre as pastas (todas já validadas); com 2+, organiza as janelas lado a lado.

    Uma pasta que falha ao abrir não interrompe as demais. As janelas são abertas uma a uma
    (esperando a nova janela do Explorer aparecer) e, ao final, divididas em colunas iguais da
    área de trabalho do monitor da janela ``referencia``.
    """
    lista = unicas(pastas)
    resultado = ResultadoAbertura()
    if not lista:
        return resultado
    if len(lista) == 1:
        try:
            explorador.abrir(lista[0], False)
        except OSError as exc:
            resultado.falhas.append((lista[0], str(exc) or exc.__class__.__name__))
        else:
            resultado.abertas.append(lista[0])
        return resultado

    posicionavel = explorador.suporta_posicionamento
    conhecidas = explorador.listar() if posicionavel else set()
    janelas: list[tuple[Path, int]] = []
    for pasta in lista:
        try:
            explorador.abrir(pasta, True)
        except OSError as exc:
            resultado.falhas.append((pasta, str(exc) or exc.__class__.__name__))
            continue
        resultado.abertas.append(pasta)
        if not posicionavel:
            continue
        limite = relogio() + timeout
        achada: int | None = None
        while True:
            novas = explorador.listar() - conhecidas
            if novas:
                achada = sorted(novas)[0]
                conhecidas |= novas
                break
            if relogio() >= limite:
                break
            dormir(intervalo)
        if achada is None:
            resultado.nao_posicionadas.append(pasta)
        else:
            janelas.append((pasta, achada))

    if janelas:
        area = explorador.area_trabalho(referencia)
        if area is None:
            resultado.nao_posicionadas.extend(p for p, _ in janelas)
        else:
            for (pasta, janela), rect in zip(janelas, tile_rects(area, len(janelas))):
                try:
                    explorador.posicionar(janela, rect)
                except OSError:
                    resultado.nao_posicionadas.append(pasta)
                else:
                    resultado.posicionadas.append(pasta)
    return resultado


class ExploradorGenerico:
    """Fora do Windows: abre as pastas, mas não organiza as janelas."""

    suporta_posicionamento = False

    def listar(self) -> set[int]:
        return set()

    def abrir(self, pasta: Path, nova_janela: bool) -> None:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(pasta)])

    def area_trabalho(self, referencia: int | None) -> Rect | None:
        return None

    def posicionar(self, janela: int, rect: Rect) -> None:
        raise OSError("Posicionamento de janelas indisponível nesta plataforma.")


class ExploradorWindows:
    """Windows Explorer via ``ctypes`` (user32/dwmapi); sem dependências externas."""

    suporta_posicionamento = True
    _CLASSES = ("CabinetWClass", "ExploreWClass")
    _DWMWA_EXTENDED_FRAME_BOUNDS = 9

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ct = ctypes
        self._wt = wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._user32 = user32
        try:
            self._dwm = ctypes.WinDLL("dwmapi")
            self._dwm.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
        except OSError:
            self._dwm = None

        self._enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = [self._enum_proc, wintypes.LPARAM]
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsZoomed.argtypes = [wintypes.HWND]
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.UINT]
        user32.SystemParametersInfoW.argtypes = [
            wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]

    def listar(self) -> set[int]:
        ctypes = self._ct
        encontradas: set[int] = set()
        buffer = ctypes.create_unicode_buffer(256)
        user32 = self._user32

        def callback(hwnd, _lparam):
            if user32.IsWindowVisible(hwnd) and user32.GetClassNameW(hwnd, buffer, 256) \
                    and buffer.value in self._CLASSES:
                encontradas.add(int(hwnd))
            return True

        user32.EnumWindows(self._enum_proc(callback), 0)
        return encontradas

    def abrir(self, pasta: Path, nova_janela: bool) -> None:
        if nova_janela:
            # explorer.exe sempre devolve código 1; o sucesso é visto pela janela que aparece.
            subprocess.Popen(["explorer.exe", str(pasta)])
        else:
            os.startfile(str(pasta))  # type: ignore[attr-defined]  # noqa: S606

    def area_trabalho(self, referencia: int | None) -> Rect | None:
        ctypes, wintypes = self._ct, self._wt

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        # 2 = monitor mais próximo da janela de referência; 1 = monitor principal.
        monitor = self._user32.MonitorFromWindow(referencia or 0, 2 if referencia else 1)
        if monitor:
            info = MONITORINFO()
            info.cbSize = ctypes.sizeof(MONITORINFO)
            if self._user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                r = info.rcWork
                return (r.left, r.top, r.right, r.bottom)
        rect = wintypes.RECT()
        if self._user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):  # SPI_GETWORKAREA
            return (rect.left, rect.top, rect.right, rect.bottom)
        return None

    def posicionar(self, janela: int, rect: Rect) -> None:
        ctypes, wintypes = self._ct, self._wt
        user32 = self._user32
        if user32.IsZoomed(janela):
            user32.ShowWindow(janela, 9)  # SW_RESTORE: janelas maximizadas ignoram SetWindowPos
        esquerda, topo, direita, base = rect
        x, y, largura, altura = esquerda, topo, direita - esquerda, base - topo
        # O Windows 10/11 desenha bordas invisíveis: compensa para as colunas encostarem.
        externo, visivel = wintypes.RECT(), wintypes.RECT()
        if self._dwm is not None and user32.GetWindowRect(janela, ctypes.byref(externo)) and \
                self._dwm.DwmGetWindowAttribute(
                    janela, self._DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(visivel),
                    ctypes.sizeof(visivel)) == 0:
            x -= visivel.left - externo.left
            y -= visivel.top - externo.top
            largura += (externo.right - externo.left) - (visivel.right - visivel.left)
            altura += (externo.bottom - externo.top) - (visivel.bottom - visivel.top)
        # SWP_NOZORDER | SWP_NOACTIVATE
        if not user32.SetWindowPos(janela, None, x, y, largura, altura, 0x0004 | 0x0010):
            raise ctypes.WinError(ctypes.get_last_error())


def criar_explorador() -> Explorador:
    return ExploradorWindows() if sys.platform == "win32" else ExploradorGenerico()
