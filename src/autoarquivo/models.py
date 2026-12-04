"""Modelos de dados do domínio (sem dependência de Qt)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Collection, Iterable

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


def gerar_registros(matriculas: Iterable[str], periodo: Periodo) -> list[Registro]:
    """Matrículas x um período (entrada manual) -> registros, sem repetir a combinação completa."""
    return combinar_registros(matriculas, [periodo], [])


def validar_registros(registros: Iterable[Registro]) -> tuple[Registro, ...]:
    """Cópia imutável e validada dos registros da tabela, no formato aceito pelos scripts.

    Cada linha é revalidada (matrícula numérica, anos de 4 dígitos, início <= fim). Linhas
    inválidas interrompem o envio, com o número da linha; combinações idênticas
    ``(matrícula, início, fim)`` aparecem uma única vez. Períodos sobrepostos NÃO são fundidos.
    """
    itens = list(registros)
    if not itens:
        raise ValidationError("Não há registros para enviar. Adicione matrículas e períodos "
                              "ou importe uma planilha.")
    vistos: set[tuple[str, int, int]] = set()
    validos: list[Registro] = []
    for numero, reg in enumerate(itens, start=1):
        try:
            matricula = normalize_matricula(reg.matricula)
            inicio, fim = parse_period(reg.inicio, reg.fim)
        except ValidationError as exc:
            raise ValidationError(f"Registro {numero} inválido: {exc}") from exc
        novo = Registro(matricula, inicio, fim)
        if novo.chave not in vistos:
            vistos.add(novo.chave)
            validos.append(novo)
    return tuple(validos)

@dataclass(frozen=True)
class Servidor:
    """Servidor da aba Férias: matrícula opcional ('' = sem matrícula) + nome."""
    matricula: str
    nome: str
    origem: str = "Manual"

    @property
    def chave(self) -> tuple[str, str]:
        return (self.matricula, name_key(self.nome))


def editar_servidor(s: Servidor, coluna: int, texto: str) -> Servidor:
    if coluna == 0:
        return Servidor(normalize_matricula(texto) if texto.strip() else "", s.nome, s.origem)
    return Servidor(s.matricula, parse_name(texto), s.origem)

@dataclass(frozen=True)
class MesclaImportacao:
    registros: list[Registro]
    adicionados: int = 0
    removidos: int = 0
    ignorados: int = 0  # linhas da planilha que o usuário já editou/removeu: não são readicionadas


def mesclar_importacao(
    atuais: Iterable[Registro],
    importacao_anterior: Collection[Registro],
    nova: Iterable[Registro],
) -> MesclaImportacao:
    """Combina uma (nova) importação com a tabela "Registros que serão enviados".

    * linhas manuais e linhas editadas pelo usuário nunca são alteradas;
    * linhas da importação anterior que continuam intactas e não estão na nova são retiradas
      (substituição da planilha); as que estão nas duas permanecem;
    * linhas da nova planilha que vieram da importação anterior e já não estão na tabela
      (o usuário as editou ou removeu) não voltam silenciosamente: contam em ``ignorados``;
    * a identidade é sempre ``(matrícula, início, fim)``; nada é fundido nem duplicado.
    """
    atuais = list(atuais)
    atuais_chaves = {r.chave for r in atuais}
    anteriores = {r.chave for r in importacao_anterior}
    ausentes = anteriores - atuais_chaves
    novos: dict[tuple[str, int, int], Registro] = {}
    for reg in nova:
        novos.setdefault(reg.chave, reg)

    mantidos = [r for r in atuais if r.chave not in anteriores or r.chave in novos]
    mantidos_chaves = {r.chave for r in mantidos}
    adicionar: list[Registro] = []
    ignorados = 0
    for chave, reg in novos.items():
        if chave in mantidos_chaves:
            continue
        if chave in ausentes:
            ignorados += 1
            continue
        adicionar.append(reg)
    return MesclaImportacao(mantidos + adicionar, len(adicionar), len(atuais) - len(mantidos), ignorados)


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
