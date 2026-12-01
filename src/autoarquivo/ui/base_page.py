"""Base comum das páginas de módulo."""

from __future__ import annotations

import functools
import logging
from dataclasses import dataclass
from typing import Callable, Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLayout, QScrollArea, QVBoxLayout, QWidget

from ..config import ModuleSpec, Settings
from ..validators import ValidationError
from .run_panel import RunPanel
from .widgets import PageHeader, StatusLabel

log = logging.getLogger(__name__)


@dataclass
class AppContext:
    """O que as páginas recebem da janela principal."""

    settings: Settings
    get_servidores: Callable[[], str]
    notify: Callable[[str], None]


def guarded(method: Callable[[QWidget], None]) -> Callable[..., None]:
    """Decorador para slots sem argumentos: nenhuma exceção derruba a aplicação.

    Limpa a mensagem anterior ao começar; erros de validação e erros inesperados são
    mostrados no ``StatusLabel`` da página (o traceback vai para o log).
    """

    @functools.wraps(method)
    def wrapper(self: "ModulePage", *_args) -> None:
        self.clear_status()
        try:
            method(self)
        except ValidationError as exc:
            self.show_status("error", str(exc))
        except Exception as exc:  # noqa: BLE001
            log.exception("Erro inesperado em %s", method.__name__)
            self.show_status("error", f"Erro inesperado: {exc}", "Consulte o log para os detalhes técnicos.")

    return wrapper


class ModulePage(QWidget):
    """Página de um módulo: barra superior, status e ciclo de vida da execução."""

    def __init__(self, spec: ModuleSpec, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.spec = spec
        self.ctx = ctx
        self.run_panel: RunPanel | None = None
        self.status = StatusLabel()

    def make_header(self) -> PageHeader:
        return PageHeader(self.spec)

    # ------------------------------------------------------------- status
    def show_status(self, kind: str, text: str, detail: str = "") -> None:
        """``kind``: running | ok | warn | error."""
        self.status.show_status(kind, text, detail)

    def clear_status(self) -> None:
        self.status.clear_status()

    def make_toolbar(self, actions: Iterable[QWidget] = (), extra_rows: Iterable[QLayout] = ()) -> QVBoxLayout:
        """Barra superior: cabeçalho + ações à direita, linhas extras (ex.: pasta) e o status."""
        bar = QVBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(10)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self.make_header(), 1)
        for widget in actions:
            row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        bar.addLayout(row)
        for extra in extra_rows:
            bar.addLayout(extra)
        bar.addWidget(self.status)
        return bar

    @property
    def is_running(self) -> bool:
        return self.run_panel is not None and self.run_panel.is_running

    def shutdown(self) -> None:
        if self.run_panel is not None:
            self.run_panel.shutdown()


def scroll_column(inner: QWidget) -> QScrollArea:
    """Envolve uma coluna de cards numa área rolável que acompanha a largura."""
    inner.setObjectName("pageBody")
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QScrollArea.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(inner)
    area.viewport().setAutoFillBackground(False)
    return area


def column_layout(widget: QWidget, spacing: int = 14) -> QVBoxLayout:
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(0, 0, 8, 0)
    layout.setSpacing(spacing)
    return layout
