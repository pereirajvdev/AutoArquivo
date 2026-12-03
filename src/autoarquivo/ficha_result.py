"""Retorno estruturado do AutoFicha e do JMSFicha (arquivo JSON), sem dependência de Qt.

Os scripts gravam, em ``--retorno``, quais pastas de servidores receberam ao menos um PDF.
O painel usa *somente* essa lista (nunca varre diretórios). Há dois contratos:

* AutoFicha: ``{"status": "sucesso", "sucesso": true, "pastas_processadas": [...],
  "total_pastas": 2, "total_fichas_salvas": 5, "falhas": [], "erro": ""}``
* JMSFicha: ``status`` = ``sucesso_total`` | ``sucesso_parcial`` | ``falha`` (``sucesso`` pode
  ser ``false`` mesmo com PDFs salvos: é sucesso parcial) e o mesmo conjunto de campos.

Os dois são normalizados em ``FichaResult.status`` (``STATUS_*``). A leitura NÃO depende do
código de saída do processo: o JSON é lido e validado em qualquer caso.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


STATUS_TOTAL = "sucesso_total"
STATUS_PARCIAL = "sucesso_parcial"
STATUS_FALHA = "falha"

_STATUS_ALIASES = {
    "sucesso_total": STATUS_TOTAL, "sucesso": STATUS_TOTAL, "ok": STATUS_TOTAL,
    "sucesso_parcial": STATUS_PARCIAL, "parcial": STATUS_PARCIAL,
    "falha": STATUS_FALHA, "erro": STATUS_FALHA, "falhou": STATUS_FALHA,
}


class FichaResultError(Exception):
    """Retorno ausente, ilegível ou inconsistente (mensagem pronta para o log/usuário)."""


@dataclass(frozen=True)
class FichaResult:
    status: str                      # STATUS_TOTAL | STATUS_PARCIAL | STATUS_FALHA
    pastas: tuple[Path, ...] = ()
    total_fichas: int = 0
    falhas: tuple[object, ...] = field(default_factory=tuple)  # dict ou texto, como enviado
    erro: str = ""
    sucesso: bool | None = None      # campo "sucesso" bruto (None se ausente); NÃO prova ausência de PDFs


def new_return_file() -> Path:
    """Cria um arquivo temporário vazio para o retorno (pasta temporária do sistema)."""
    fd, name = tempfile.mkstemp(prefix="autoficha_retorno_", suffix=".json")
    os.close(fd)  # o Windows não deixa o outro processo substituir um arquivo aberto
    return Path(name)


def discard(path: Path | None) -> None:
    """Remove o arquivo (e o ``.tmp`` de gravação atômica). Nunca lança exceção."""
    if path is None:
        return
    for candidate in (path, path.with_name(path.name + ".tmp")):
        try:
            candidate.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Não foi possível remover o arquivo temporário %s: %s", candidate, exc)


def _as_int(value: Any, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default


def read_ficha_result(path: Path, nome: str = "AutoFicha", exigir_status: bool = True) -> FichaResult:
    """Lê e valida o JSON. Qualquer problema vira :class:`FichaResultError`.

    ``exigir_status=False`` aceita retornos só com ``pastas_processadas`` (status derivado das pastas).
    """
    try:
        text = path.read_text(encoding="utf-8-sig")  # tolera BOM
    except FileNotFoundError as exc:
        raise FichaResultError(f"O {nome} não gerou o arquivo de retorno:\n{path}") from exc
    except OSError as exc:
        raise FichaResultError(f"Não foi possível ler o retorno do {nome}:\n{path}\n{exc}") from exc

    if not text.strip():
        raise FichaResultError(f"O retorno do {nome} está vazio.")
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise FichaResultError(f"O retorno do {nome} não é um JSON válido: {exc}") from exc
    if not isinstance(data, dict):
        raise FichaResultError(f"O retorno do {nome} tem formato inesperado (esperado um objeto JSON).")

    sucesso = data.get("sucesso")
    if sucesso is not None and not isinstance(sucesso, bool):
        raise FichaResultError("Retorno inválido: o campo 'sucesso' deve ser verdadeiro ou falso.")
    bruto = data.get("status")
    if bruto is not None and not isinstance(bruto, str):
        raise FichaResultError("Retorno inválido: o campo 'status' deve ser um texto.")
    status_norm = _STATUS_ALIASES.get(bruto.strip().casefold()) if isinstance(bruto, str) else None
    if bruto is None and sucesso is None and exigir_status:
        raise FichaResultError("Retorno inválido: faltam os campos 'status' e 'sucesso'.")
    if exigir_status and isinstance(bruto, str) and status_norm is None and sucesso is None:
        raise FichaResultError(f"Retorno inválido: status desconhecido ({bruto!r}).")

    raw = data.get("pastas_processadas")
    if not isinstance(raw, list):
        raise FichaResultError("Retorno inválido: o campo 'pastas_processadas' não existe ou não é uma lista.")

    pastas: list[Path] = []
    vistas: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise FichaResultError(f"Retorno inválido: caminho de pasta inválido ({item!r}).")
        pasta = Path(item.strip())
        if not pasta.is_absolute():
            # O script roda em outra pasta de trabalho: um caminho relativo seria ambíguo.
            raise FichaResultError(f"Retorno inválido: o caminho não é absoluto ({item!r}).")
        key = os.path.normcase(str(pasta))
        if key in vistas:
            continue
        vistas.add(key)
        pastas.append(pasta)

    if status_norm is None and sucesso is None:  # modo tolerante: o retorno só traz as pastas
        status_norm = STATUS_TOTAL
    if status_norm is None:  # só o booleano: sucesso com pastas = total; false com pastas = parcial
        status_norm = STATUS_TOTAL if sucesso else (STATUS_PARCIAL if pastas else STATUS_FALHA)

    falhas = data.get("falhas")
    erro = data.get("erro")
    return FichaResult(
        status=status_norm,
        pastas=tuple(pastas),
        total_fichas=_as_int(data.get("total_fichas_salvas")),
        falhas=tuple(f for f in falhas if isinstance(f, (dict, str)) and f) if isinstance(falhas, list) else (),
        erro=erro if isinstance(erro, str) else "",
        sucesso=sucesso,
    )
