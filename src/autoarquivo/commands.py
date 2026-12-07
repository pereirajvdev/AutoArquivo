"""Convenção de argumentos enviados aos scripts externos.

JMSFicha::

    python main.py --servidores "<dir>" --registros "<json>" [--pasta "<dir>"]

AutoFicha e AutoFaltas::

    python main.py --registros "<json>" --retorno "<arquivo.json>" [--pasta "<dir>"]

AutoFicha e JMSFicha aceitam ``--retorno``: gravam ali as pastas que receberam PDFs
(ver ``ficha_result.py``; o JSON é lido mesmo quando o código de saída é diferente de zero,
como numa execução parcial do JMSFicha).

Férias::

    python main.py "<Servidores.xlsx>"

Férias - Levantamento (modo ``--sec`` do AutoFérias; a planilha vem SEMPRE primeiro,
pois ``--sec`` aceita uma data opcional e, antes dela, tentaria consumi-la)::

    python main.py "<planilha.xlsx>" --sec [--saida "<dir>"] [--registros "<arquivo.json>"]

``--registros`` é o caminho de um JSON ``{"registros": ["Nome", "12345"]}`` (nomes ou
matrículas); ver ``write_registros_file``.

FichaPDFToExcel (executado depois do AutoFicha)::

    python main.py "<pasta dos PDFs>"

Os argumentos são passados como *lista* (nunca como uma string única de shell),
portanto aspas, acentos e espaços do JSON chegam intactos em ``sys.argv``.
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Iterable

from .models import Registro

ARG_SERVIDORES = "--servidores"
ARG_REGISTROS = "--registros"
ARG_PASTA = "--pasta"
ARG_RETORNO = "--retorno"
ARG_NOMES = "--nomes"
ARG_SAIDA = "--saida"
ARG_SEC = "--sec"


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def registros_to_json(registros: Iterable[Registro]) -> str:
    """``[{"matricula":"1234","inicio":2017,"fim":2019}, ...]``"""
    return _json([r.as_dict() for r in registros])


def nomes_to_json(nomes: Iterable[str]) -> str:
    """``["João Silva","Maria Souza"]``"""
    return _json(list(nomes))


def build_registros_args(
    servidores: Path,
    registros: Iterable[Registro],
    pasta: Path | None = None,
    retorno: Path | None = None,
) -> list[str]:
    """Argumentos de JMSFicha e Faltas. ``--pasta`` e ``--retorno`` são opcionais."""
    args = [ARG_SERVIDORES, str(servidores), ARG_REGISTROS, registros_to_json(registros)]
    if pasta is not None:
        args += [ARG_PASTA, str(pasta)]
    if retorno is not None:
        args += [ARG_RETORNO, str(retorno)]
    return args


def build_autoficha_args(
    registros: Iterable[Registro],
    retorno: Path,
    pasta: Path | None = None,
) -> list[str]:
    """Argumentos do AutoFicha: registros JSON e retorno, sem diretório de servidores."""
    args = [ARG_REGISTROS, registros_to_json(registros)]
    if pasta is not None:
        args += [ARG_PASTA, str(pasta)]
    args += [ARG_RETORNO, str(retorno)]
    return args


def build_autofaltas_args(registros: Iterable[Registro], pasta: Path) -> list[str]:
    """AutoFaltas recebe vínculos em JSON e a pasta selecionada no painel."""
    return [ARG_REGISTROS, registros_to_json(registros), ARG_PASTA, str(pasta)]


def build_ferias_args(planilha: Path, matriculas: bool = False) -> list[str]:
    """AutoFérias: caminho completo de Servidores.xlsx como único argumento posicional."""
    args = [str(planilha)]
    if matriculas:
        args.append("--matriculas")
    return args


def build_licencas_ferias_args(planilha: Path) -> list[str]:
    """AutoLicenca recebe a planilha de férias e processa por matrículas."""
    return [str(planilha), "--matriculas"]

def registros_ferias_to_json(itens: Iterable[str]) -> str:
    """``{"registros":["João Silva","12345"]}`` (nomes e matrículas na mesma lista)."""
    return _json({"registros": list(itens)})


def write_registros_file(itens: Iterable[str]) -> Path:
    """Grava os registros num JSON temporário (UTF-8) e devolve o caminho.

    Quem chama remove o arquivo ao terminar (ver ``ficha_result.discard``).
    """
    fd, name = tempfile.mkstemp(prefix="autoferias_registros_", suffix=".json")
    path = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(registros_ferias_to_json(itens))
    except OSError:
        path.unlink(missing_ok=True)
        raise
    return path


def build_levantamento_args(
    planilha: Path,
    data: str | None = None,
    saida: Path | None = None,
    registros: Path | None = None,
    matriculas: bool = False,
) -> list[str]:
    """Argumentos do Levantamento (``--sec``). ``--saida`` e ``--registros`` são omitidos quando não informados."""
    args = [str(planilha), ARG_SEC]
    if matriculas:
        args.append("--matriculas")
    if data:
        args.append(data)
    if saida is not None:
        args += [ARG_SAIDA, str(saida)]
    if registros is not None:
        args += [ARG_REGISTROS, str(registros)]
    return args


def resolve_pdf_dir(pasta: str | Path | None, planilha: str | Path | None) -> Path | None:
    """Pasta dos PDFs gerados pelo AutoFicha (regra única, usada por todo o painel).

    1. pasta informada explicitamente (campo "Pasta específica") tem prioridade;
    2. senão, a pasta onde está a planilha de entrada;
    3. senão, ``None`` — nenhuma pasta é inventada.

    Não verifica se o caminho existe; use ``validate_directory`` antes de executar.
    """
    explicit = str(pasta or "").strip()
    if explicit:
        return Path(explicit)
    sheet = str(planilha or "").strip()
    if sheet:
        return Path(sheet).parent
    return None


def build_ficha_excel_args(pasta_pdfs: Path) -> list[str]:
    """Argumento posicional único: a pasta com os PDFs das fichas."""
    return [str(pasta_pdfs)]


def format_command(python: str, script: Path, args: list[str], max_arg: int = 400) -> str:
    """Linha de comando legível para o log (argumentos muito longos são abreviados)."""
    short = [
        a if len(a) <= max_arg else f"{a[:max_arg]}…(+{len(a) - max_arg} caracteres)"
        for a in args
    ]
    return subprocess.list2cmdline([python, str(script), *short])
