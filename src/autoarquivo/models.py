"""Modelos de dados do domínio (sem dependência de Qt)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .validators import (
    TIPO_MATRICULA,
    TIPO_NOME,
    ValidationError,
    name_key,
    normalize_matricula,
    parse_identificadores,
    parse_name,
    parse_period,
)


@dataclass(frozen=True)
class Registro:
    """Matrícula + intervalo de anos (um único ano => inicio == fim)."""

    matricula: str
    inicio: int
    fim: int

    @property
    def chave(self) -> tuple[str, int, int]:
        return (self.matricula, self.inicio, self.fim)

    def as_dict(self) -> dict[str, object]:
        return {"matricula": self.matricula, "inicio": self.inicio, "fim": self.fim}


@dataclass(frozen=True)
class Periodo:
    inicio: int
    fim: int


@dataclass(frozen=True)
class Nome:
    """Nome de servidor ou, na aba Férias, também uma matrícula (``tipo``).

    ``texto`` guarda o nome ou a matrícula (só dígitos). O padrão ``tipo=Nome``
    mantém o comportamento das demais abas.
    """

    texto: str
    origem: str = "Manual"
    tipo: str = TIPO_NOME

    @property
    def chave(self) -> tuple[str, str]:
        """Identidade para impedir duplicatas: o mesmo texto como nome e como matrícula não colide."""
        valor = self.texto if self.tipo == TIPO_MATRICULA else name_key(self.texto)
        return (self.tipo, valor)


def combinar_registros(
    matriculas: Iterable[str],
    periodos: Iterable[Periodo],
    importados: Iterable[Registro],
) -> list[Registro]:
    """Consolida a entrada manual (matrículas x períodos) com os registros importados.

    Registros idênticos (matrícula + início + fim) aparecem uma única vez.
    """
    periodos = list(periodos)
    vistos: set[tuple[str, int, int]] = set()
    resultado: list[Registro] = []

    def _add(reg: Registro) -> None:
        if reg.chave not in vistos:
            vistos.add(reg.chave)
            resultado.append(reg)

    for mat in matriculas:
        for per in periodos:
            _add(Registro(mat, per.inicio, per.fim))
    for reg in importados:
        _add(reg)
    return resultado


# ------------------------------------------------- edição direta nas tabelas
# Cada função recebe (item atual, coluna, texto digitado) e devolve o item novo
# ou lança ValidationError (a tabela mantém o valor anterior e exibe a mensagem).
def editar_matricula(_atual: str, _coluna: int, texto: str) -> str:
    return normalize_matricula(texto)


def editar_periodo(per: Periodo, coluna: int, texto: str) -> Periodo:
    inicio, fim = parse_period(texto, per.fim) if coluna == 0 else parse_period(per.inicio, texto)
    return Periodo(inicio, fim)


def editar_registro(reg: Registro, coluna: int, texto: str) -> Registro:
    if coluna == 0:
        return Registro(normalize_matricula(texto), reg.inicio, reg.fim)
    inicio, fim = parse_period(texto, reg.fim) if coluna == 1 else parse_period(reg.inicio, texto)
    return Registro(reg.matricula, inicio, fim)


def editar_nome(nome: Nome, _coluna: int, texto: str) -> Nome:
    return Nome(parse_name(texto), nome.origem, nome.tipo)


def editar_identificador(nome: Nome, _coluna: int, texto: str) -> Nome:
    """Nome OU matrícula (aba Férias); o tipo é recalculado pelo que foi digitado."""
    entradas = parse_identificadores(texto)
    if len(entradas) != 1:
        raise ValidationError("Informe apenas um nome ou uma matrícula por vez.")
    tipo, valor = entradas[0]
    return Nome(valor, nome.origem, tipo)
