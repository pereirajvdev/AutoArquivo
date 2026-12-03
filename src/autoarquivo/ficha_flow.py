"""Estado da integração Ficha → Excel e fila de execução por pasta (sem Qt).

``FichaState`` descreve em que ponto do fluxo a página está; ``ExcelBatch``
controla a fila "uma pasta por vez", acumulando sucessos e falhas sem nunca
interromper as demais pastas quando uma falha.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .ficha_result import STATUS_PARCIAL, STATUS_TOTAL, FichaResult
from .launch import Launch
from .models import Registro


class FichaState(Enum):
    # (rótulo exibido, estado visual do chip: idle | running | success | error | cancelled)
    AGUARDANDO = ("Aguardando", "idle")
    PROCESSANDO = ("Processando fichas", "running")
    PRONTO = ("Pronto para gerar Excel", "success")
    GERANDO = ("Gerando Excel", "running")
    CONCLUIDO = ("Concluído", "success")
    PARCIAL = ("Concluído parcialmente", "cancelled")
    SEM_FICHAS = ("Sem fichas", "cancelled")
    ERRO = ("Erro", "error")

    @property
    def label(self) -> str:
        return self.value[0]

    @property
    def chip(self) -> str:
        return self.value[1]


@dataclass
class FichaStep:
    """Uma execução de script de ficha (AutoFicha ou JMSFicha) com os seus registros.

    ``retorno`` é o JSON temporário criado só quando a etapa começa.
    """

    nome: str
    key: str
    registros: list[Registro]
    launch: Launch
    servidores: Path | None
    pasta: Path | None = None
    retorno: Path | None = None


# Estados em que "Gerar Excel das Fichas" pode ser acionado (desde que haja pastas retornadas).
EXCEL_ENABLED_STATES = frozenset({FichaState.PRONTO, FichaState.CONCLUIDO,
                                  FichaState.PARCIAL, FichaState.ERRO})


@dataclass
class ExcelBatch:
    """Fila sequencial de pastas. Cada pasta termina em sucesso, falha ou "não processada"."""

    pastas: list[Path]
    sucessos: list[Path] = field(default_factory=list)
    falhas: list[tuple[Path, str]] = field(default_factory=list)
    current: Path | None = None
    cancelled: bool = False
    origem: str = "AutoFicha"   # nome do script que entregou as pastas (texto do resumo)
    titulo: str = ""           # se preenchido, o resumo usa o formato "Total/Sucessos/Falhas"
    _next: int = 0

    @property
    def recebidas(self) -> int:
        return len(self.pastas)

    @property
    def processadas(self) -> int:
        return len(self.sucessos) + len(self.falhas)

    @property
    def total(self) -> int:
        return len(self.pastas)

    @property
    def position(self) -> int:
        """Posição (1-based) da pasta atual/última iniciada."""
        return self._next

    def begin_next(self) -> Path | None:
        """Passa para a próxima pasta e a devolve; ``None`` quando acabou ou foi cancelado."""
        if self.current is not None:
            raise RuntimeError("Há uma pasta em andamento.")
        if self.cancelled or self._next >= len(self.pastas):
            return None
        self.current = self.pastas[self._next]
        self._next += 1
        return self.current

    def finish_current(self, ok: bool, message: str = "") -> Path:
        if self.current is None:
            raise RuntimeError("Nenhuma pasta em andamento.")
        pasta, self.current = self.current, None
        if ok:
            self.sucessos.append(pasta)
        else:
            self.falhas.append((pasta, message or "Falha sem detalhes."))
        return pasta

    def cancel(self) -> None:
        """Interrompe a fila (ação do usuário); as pastas restantes ficam como não processadas."""
        self.cancelled = True

    @property
    def nao_processadas(self) -> list[Path]:
        return self.pastas[self._next:] if self.cancelled else []

    @property
    def done(self) -> bool:
        return self.current is None and (self.cancelled or self._next >= len(self.pastas))

    # ------------------------------------------------------------------ relatório
    def final_state(self) -> FichaState:
        if not self.falhas and not self.nao_processadas:
            return FichaState.CONCLUIDO
        if not self.sucessos:
            return FichaState.ERRO
        return FichaState.PARCIAL

    def summary(self) -> str:
        if self.titulo:
            lines = [self.titulo, "", f"Total de pastas: {self.total}",
                     f"Sucessos: {len(self.sucessos)}", f"Falhas: {len(self.falhas)}"]
            if self.nao_processadas:
                lines.append(f"Não processadas (execução cancelada): {len(self.nao_processadas)}")
            if not self.sucessos and self.falhas:
                lines.append("Falha total: nenhuma pasta foi convertida.")
            return "\n".join(lines)
        lines = [
            f"Pastas recebidas do {self.origem}: {self.recebidas}",
            f"Pastas processadas: {self.processadas}",
            f"Sucessos: {len(self.sucessos)}",
            f"Falhas: {len(self.falhas)}",
        ]
        if self.nao_processadas:
            lines.append(f"Não processadas (execução cancelada): {len(self.nao_processadas)}")
        return "\n".join(lines)

    def failure_details(self) -> str:
        parts = [f"{pasta}\n    {motivo}" for pasta, motivo in self.falhas]
        parts += [f"{pasta}\n    Não processada (execução cancelada)." for pasta in self.nao_processadas]
        return "\n".join(parts)


# ------------------------------------------------------------ avaliação de uma etapa
@dataclass(frozen=True)
class AvaliacaoFicha:
    """Resultado da avaliação de uma etapa (AutoFicha/JMSFicha).

    ``state``: ``PRONTO`` (total), ``PARCIAL`` (há pastas válidas, mas com falhas/código != 0),
    ``SEM_FICHAS`` ou ``ERRO``. ``pastas`` vem só do JSON de retorno.
    """

    state: FichaState
    detail: str = ""
    pastas: tuple[Path, ...] = ()
    fichas: int = 0

    @property
    def parcial(self) -> bool:
        return self.state is FichaState.PARCIAL


def avaliar_execucao(run_status: str, run_message: str, parsed: FichaResult | None,
                     read_error: str, nome: str) -> AvaliacaoFicha:
    """Combina (1) o resultado do processo, (2) o JSON, (3) o status, (4) as pastas, (5) as falhas.

    O código de saída NUNCA decide sozinho se houve PDFs: com JSON válido e pastas processadas,
    um código != 0 (ou um status parcial/falha) resulta em ``PARCIAL``, e as pastas são aproveitadas.
    ``run_status``: success | failed | cancelled | error (ver ``RunResult``).
    """
    if run_status == "cancelled":
        return AvaliacaoFicha(FichaState.ERRO, "Execução cancelada pelo usuário.",
                              parsed.pastas if parsed else ())
    processo_ok = run_status == "success"

    if parsed is None:
        if processo_ok:
            return AvaliacaoFicha(FichaState.ERRO, (
                f"O {nome} terminou, mas o retorno é inválido; "
                f"o botão 'Gerar Excel das Fichas' permanece bloqueado.\n{read_error}"))
        return AvaliacaoFicha(FichaState.ERRO, (
            f"{run_message}\n{read_error}\n"
            "Sem retorno válido não é possível saber se alguma ficha foi salva; confira as pastas."))

    partes: list[str] = []
    if not processo_ok:
        partes.append(run_message)
    if parsed.status != STATUS_TOTAL:
        partes.append(f"O {nome} informou resultado "
                      f"{'parcial' if parsed.status == STATUS_PARCIAL else 'com falha'}.")
    if parsed.erro:
        partes.append(f"{nome}: {parsed.erro}")
    if parsed.falhas:
        partes.append(f"{len(parsed.falhas)} falha(s) informada(s) pelo {nome}.")

    if not parsed.pastas:
        if processo_ok and parsed.status == STATUS_TOTAL and not parsed.falhas:
            return AvaliacaoFicha(FichaState.SEM_FICHAS, f"O {nome} terminou, mas nenhuma ficha foi salva.")
        return AvaliacaoFicha(FichaState.ERRO, "\n".join(partes) or f"O {nome} informou falha no retorno.")

    if partes:  # há pastas válidas, mas algo deu errado: resultado parcial (pastas aproveitadas)
        return AvaliacaoFicha(FichaState.PARCIAL, "\n".join(partes), parsed.pastas, parsed.total_fichas)
    return AvaliacaoFicha(FichaState.PRONTO, "", parsed.pastas, parsed.total_fichas)
