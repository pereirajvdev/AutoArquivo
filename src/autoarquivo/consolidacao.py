"""Consolidação dos arquivos das pastas retornadas em uma única pasta (sem Qt).

Move os arquivos das demais pastas de ``pastas_processadas`` para a pasta de destino escolhida
(que precisa ser uma delas), preservando a subestrutura relativa de cada pasta de origem.

Garantias:

* nenhum arquivo é sobrescrito: em colisão de nome o arquivo chega com sufixo `` (2)``, `` (3)``...
  (criação exclusiva/atômica, sem checar-e-depois-gravar) e a ocorrência é informada;
* a movimentação é link+remoção (ou cópia verificada+remoção); se a remoção da origem falhar,
  a cópia no destino é desfeita, então o arquivo nunca fica perdido nem "meio movido";
* uma falha não interrompe os demais arquivos; cada falha traz arquivo, origem e motivo;
* nenhuma pasta de origem é excluída, mesmo vazia.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


class ConsolidacaoError(Exception):
    """Operação impossível de iniciar (destino inválido); nada foi alterado."""


@dataclass(frozen=True)
class ArquivoMovido:
    origem: Path
    destino: Path
    renomeado: bool = False


@dataclass(frozen=True)
class ArquivoFalha:
    arquivo: Path
    pasta_origem: Path
    motivo: str


@dataclass
class ResultadoConsolidacao:
    destino: Path
    encontrados: int = 0
    movidos: list[ArquivoMovido] = field(default_factory=list)
    falhas: list[ArquivoFalha] = field(default_factory=list)
    pastas_inacessiveis: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def renomeados(self) -> list[ArquivoMovido]:
        return [m for m in self.movidos if m.renomeado]

    @property
    def pastas_restantes(self) -> list[Path]:
        """Pastas de origem que ainda precisam ser consideradas (têm arquivos não movidos ou ficaram ilegíveis)."""
        vistas: set[str] = set()
        resto: list[Path] = []
        candidatas = [f.pasta_origem for f in self.falhas] + [p for p, _ in self.pastas_inacessiveis]
        for pasta in candidatas:
            chave = _key(pasta)
            if chave not in vistas:
                vistas.add(chave)
                resto.append(pasta)
        return resto

    def resumo(self) -> str:
        linhas = [f"Arquivos encontrados: {self.encontrados}",
                  f"Arquivos movidos: {len(self.movidos)}",
                  f"Arquivos que falharam: {len(self.falhas)}"]
        if self.renomeados:
            linhas.append(f"Movidos com novo nome (nome já existia no destino): {len(self.renomeados)}")
        if self.pastas_inacessiveis:
            linhas.append(f"Pastas inacessíveis: {len(self.pastas_inacessiveis)}")
        return "\n".join(linhas)

    def detalhes(self) -> str:
        partes = [f"{f.arquivo}\n    Origem: {f.pasta_origem}\n    Motivo: {f.motivo}" for f in self.falhas]
        partes += [f"{p}\n    Pasta não lida: {m}" for p, m in self.pastas_inacessiveis]
        partes += [f"{m.origem}\n    Movido como: {m.destino.name}" for m in self.renomeados]
        return "\n".join(partes)


def _key(path: Path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _dentro_de(path: Path, base: Path) -> bool:
    try:
        a, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(base))
        return os.path.commonpath([a, b]) == b
    except (ValueError, OSError):
        return False


# ------------------------------------------------------------ movimentação segura
def _copiar_e_remover(src: Path, alvo: Path) -> None:
    criado = False
    try:
        with open(src, "rb") as entrada, open(alvo, "xb") as saida:  # "x": nunca sobrescreve
            criado = True
            shutil.copyfileobj(entrada, saida)
        if alvo.stat().st_size != src.stat().st_size:
            raise OSError("Tamanho divergente após a cópia.")
        try:
            shutil.copystat(src, alvo)
        except OSError:
            pass
        os.unlink(src)
    except BaseException:
        if criado:
            try:
                alvo.unlink()
            except OSError:
                pass
        raise


def _tentar_mover(src: Path, alvo: Path) -> None:
    """Move ``src`` para ``alvo`` sem sobrescrever (``FileExistsError`` se o nome estiver ocupado)."""
    try:
        os.link(src, alvo)  # atômico e falha se o destino existir
    except FileExistsError:
        raise
    except OSError:  # sem suporte a hardlink (outro volume, compartilhamento...): copia e verifica
        _copiar_e_remover(src, alvo)
        return
    try:
        os.unlink(src)
    except OSError:
        try:
            os.unlink(alvo)  # desfaz: o arquivo continua apenas na origem
        except OSError:
            pass
        raise


def _mover_sem_sobrescrever(src: Path, pasta_destino: Path) -> tuple[Path, bool]:
    base = src.name
    stem, suffix = os.path.splitext(base)
    for n in range(1, 10_000):
        nome = base if n == 1 else f"{stem} ({n}){suffix}"
        alvo = pasta_destino / nome
        try:
            _tentar_mover(src, alvo)
        except FileExistsError:
            continue
        return alvo, n > 1
    raise OSError("Não foi encontrado um nome livre no destino.")


# ------------------------------------------------------------------- principal
def consolidar(destino: str | Path, pastas: Iterable[str | Path]) -> ResultadoConsolidacao:
    """Move para ``destino`` os arquivos das demais ``pastas``. ``destino`` deve estar em ``pastas``."""
    destino = Path(destino)
    pastas = [Path(p) for p in pastas]
    if not any(_key(p) == _key(destino) for p in pastas):
        raise ConsolidacaoError("O destino não pertence às pastas retornadas pela execução.")
    try:
        if not destino.exists():
            raise ConsolidacaoError(f"A pasta de destino não existe:\n{destino}")
        if not destino.is_dir():
            raise ConsolidacaoError(f"O destino não é uma pasta:\n{destino}")
        if not os.access(destino, os.W_OK | os.X_OK):
            raise ConsolidacaoError(f"Sem permissão para gravar na pasta de destino:\n{destino}")
    except OSError as exc:
        raise ConsolidacaoError(f"A pasta de destino está inacessível:\n{destino}\n{exc}") from exc

    resultado = ResultadoConsolidacao(destino)
    origens: list[Path] = []
    vistas = {_key(destino)}
    for pasta in pastas:
        if _key(pasta) not in vistas:
            vistas.add(_key(pasta))
            origens.append(pasta)

    for origem in origens:
        if not origem.is_dir():
            resultado.pastas_inacessiveis.append((origem, "A pasta não existe ou não é uma pasta."))
            continue
        erros_listagem: list[OSError] = []
        for raiz, subpastas, arquivos in os.walk(origem, onerror=erros_listagem.append):
            raiz_p = Path(raiz)
            # Não desce no destino (ele pode estar dentro de uma origem).
            subpastas[:] = sorted(d for d in subpastas if not _dentro_de(raiz_p / d, destino))
            for nome in sorted(arquivos):
                arquivo = raiz_p / nome
                resultado.encontrados += 1
                try:
                    pasta_alvo = destino / raiz_p.relative_to(origem)
                    pasta_alvo.mkdir(parents=True, exist_ok=True)
                    alvo, renomeado = _mover_sem_sobrescrever(arquivo, pasta_alvo)
                except OSError as exc:
                    resultado.falhas.append(ArquivoFalha(arquivo, origem, str(exc) or exc.__class__.__name__))
                else:
                    resultado.movidos.append(ArquivoMovido(arquivo, alvo, renomeado))
        for exc in erros_listagem:
            local = Path(getattr(exc, "filename", None) or origem)
            resultado.pastas_inacessiveis.append((local, str(exc)))
    return resultado
