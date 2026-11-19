"""Módulo Férias: nomes ou matrículas (manual ou planilha) + diretório de saída.

* "Executar férias": fluxo original (``--nomes`` / ``--saida``).
* "Levantamento": roda o AutoFérias em modo ``--sec`` sobre a planilha selecionada,
  enviando a lista da tabela (nomes e matrículas) em ``--registros`` (JSON temporário)
  e, se preenchido, o diretório de saída em ``--saida``. A planilha é obrigatória; a
  saída é opcional e vem preenchida com a pasta da planilha (editável).
"""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QSplitter, QVBoxLayout, QWidget

from ..commands import build_ferias_args, build_levantamento_args, write_registros_file
from ..config import ModuleSpec
from ..ficha_result import discard
from ..launch import resolve_launch
from ..models import Nome
from ..runner import RunResult
from ..spreadsheet import SpreadsheetError, read_nomes
from ..table_model import ItemTableModel
from ..validators import (
    ValidationError,
    parse_identificadores,
    validate_directory,
    validate_file,
)
from .base_page import AppContext, ModulePage, column_layout, guarded, scroll_column
from .dialogs import confirm, edit_identificador, show_error
from .run_panel import RunPanel
from .widgets import Card, FeedbackLabel, ManagedTable, PathSelector, make_button, plural, set_prop


class FeriasPage(ModulePage):
    def __init__(self, spec: ModuleSpec, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(spec, ctx, parent)
        self.m_nomes = ItemTableModel(["Nome ou matrícula", "Tipo", "Origem"],
                                      lambda n: (n.texto, n.tipo, n.origem), key=lambda n: n.chave)
        self.btn_levantamento: QPushButton | None = None
        self._registros_tmp: Path | None = None   # JSON temporário do Levantamento em curso
        self._saida_sugerida = ""                 # última pasta preenchida automaticamente em "Saída"
        self._build_ui()
        self.m_nomes.changed.connect(self._refresh_resumo)
        self.run_panel.startRequested.connect(self._on_start)
        self.run_panel.runningChanged.connect(self._on_running_changed)
        self.run_panel.finished.connect(self._on_run_finished)
        self._refresh_resumo()

    def _build_ui(self) -> None:
        self.inputs = QWidget()
        col = column_layout(self.inputs)

        # --- nomes
        nomes = Card("Nomes e matrículas",
                     "Adicione manualmente (várias matrículas separadas por vírgula) ou importe de uma "
                     "planilha. Duplicatas são ignoradas.", "plus")
        self.ed_nome = QLineEdit()
        self.ed_nome.setPlaceholderText("Nome completo ou matrícula (ex.: 1234 ou 1.234)")
        btn = make_button("Adicionar", "plus", "primary")
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.ed_nome, 1)
        row.addWidget(btn)
        nomes.add(row)
        self.fb_nome = FeedbackLabel()
        nomes.add(self.fb_nome)
        self.t_nomes = ManagedTable(self.m_nomes, ("registro", "registros"), edit_identificador,
                                    "Nenhum nome ou matrícula adicionado.")
        nomes.add(self.t_nomes)
        btn.clicked.connect(self._add_nome)
        self.ed_nome.returnPressed.connect(self._add_nome)
        self.ed_nome.textChanged.connect(lambda _t: set_prop(self.ed_nome, "invalid", False))
        col.addWidget(nomes, 1)

        # --- planilha
        planilha = Card("Planilha Excel",
                        "A coluna de nomes é identificada automaticamente (ex.: 'Nome'). "
                        "O Levantamento processa esta planilha.", "sheet")
        self.sel_planilha = PathSelector(
            self.ctx.settings, "ferias_planilha", "file", "Nenhuma planilha selecionada",
            "Selecionar planilha Excel", "Planilhas Excel (*.xlsx *.xlsm);;Todos os arquivos (*)",
            editable=False, button_text="Selecionar planilha")
        planilha.add(self.sel_planilha)
        self.lbl_planilha = QLabel("")
        self.lbl_planilha.setObjectName("muted")
        self.lbl_planilha.setWordWrap(True)
        planilha.add(self.lbl_planilha)
        self.sel_planilha.pathChanged.connect(self._on_planilha)
        col.addWidget(planilha)

        # --- saída
        saida = Card("Diretório de saída",
                     "Onde os dados gerados serão salvos (--saida). Ao importar uma planilha, vem preenchido "
                     "com a pasta dela; altere se quiser salvar em outro lugar.", "folder")
        self.sel_saida = PathSelector(
            self.ctx.settings, "ferias_saida", "dir", "Nenhum diretório selecionado",
            "Selecionar diretório de saída")
        saida.add(self.sel_saida)
        col.addWidget(saida)

        right = QWidget()
        right.setObjectName("pageBody")
        right_col = QVBoxLayout(right)
        right_col.setContentsMargins(8, 0, 0, 0)
        right_col.setSpacing(14)
        resumo = Card("Resumo", "Dados que serão enviados ao script.", "file")
        self.lbl_resumo = QLabel("")
        self.lbl_resumo.setWordWrap(True)
        resumo.add(self.lbl_resumo)
        right_col.addWidget(resumo)
        self.run_panel = RunPanel(self.spec.action_text)
        right_col.addWidget(self.run_panel, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(scroll_column(self.inputs))
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 6)
        splitter.setChildrenCollapsible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(16)
        layout.addLayout(self._header_row())
        layout.addWidget(splitter, 1)

    def _header_row(self) -> QHBoxLayout:
        """Cabeçalho padrão com o botão "Levantamento" à direita (como o "Gerar Excel" da Ficha)."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self.make_header(), 1)
        self.btn_levantamento = make_button(
            "Levantamento", "clipboard",
            tooltip="Executa o AutoFérias em modo --sec (levantamento por secretaria) na planilha selecionada.")
        self.btn_levantamento.clicked.connect(self._on_levantamento)
        row.addWidget(self.btn_levantamento, 0, Qt.AlignmentFlag.AlignVCenter)
        return row

    # ------------------------------------------------------------------ nomes
    @guarded
    def _add_nome(self) -> None:
        try:
            entradas = parse_identificadores(self.ed_nome.text())
        except ValidationError as exc:
            set_prop(self.ed_nome, "invalid", True)
            self.fb_nome.show_message(str(exc), "error")
            return
        novos, repetidos = self.m_nomes.add_many(Nome(texto, "Manual", tipo) for tipo, texto in entradas)
        if novos == 0:
            set_prop(self.ed_nome, "invalid", True)
            self.fb_nome.show_message(
                "Este item já foi adicionado." if len(entradas) == 1 else "Todas as matrículas já foram adicionadas.",
                "error")
            return
        if len(entradas) == 1:
            msg = f"'{entradas[0][1]}' adicionado."
        else:
            msg = f"{plural(novos, 'matrícula adicionada', 'matrículas adicionadas')}."
            if repetidos:
                msg += f" {repetidos} já existente(s) ignorada(s)."
        self.fb_nome.show_message(msg, "ok")
        self.ed_nome.clear()
        self.ed_nome.setFocus()

    def _on_planilha(self, path: str) -> None:
        if not path:
            return
        try:
            result = read_nomes(path)
        except SpreadsheetError as exc:
            show_error(self, "Não foi possível ler a planilha", str(exc))
            self.sel_planilha.set_path("")
            return
        except Exception as exc:  # noqa: BLE001
            show_error(self, "Erro inesperado", f"Falha ao interpretar a planilha:\n{exc}")
            self.sel_planilha.set_path("")
            return
        novos, ja_existentes = self.m_nomes.add_many(Nome(n, "Planilha") for n in result.nomes)
        info = f"{plural(novos, 'nome adicionado', 'nomes adicionados')} da aba '{result.planilha}'."
        duplicados = ja_existentes + result.duplicados
        if duplicados:
            info += f" {plural(duplicados, 'duplicado ignorado', 'duplicados ignorados')}."
        if self._sugerir_saida(Path(path)):
            info += " Saída preenchida com a pasta da planilha."
        self.lbl_planilha.setText(info)
        self.ctx.notify(f"Planilha importada: {Path(path).name}")

    def _sugerir_saida(self, planilha: Path) -> bool:
        """Preenche "Diretório de saída" com a pasta da planilha, sem sobrescrever uma escolha manual.

        Só altera o campo se estiver vazio ou ainda com o valor sugerido antes (outra planilha).
        """
        atual = self.sel_saida.path()
        if atual and os.path.normcase(atual) != os.path.normcase(self._saida_sugerida):
            return False
        self.sel_saida.set_path(str(planilha.parent))
        self._saida_sugerida = self.sel_saida.path()
        return True

    def _refresh_resumo(self) -> None:
        total = len(self.m_nomes)
        self.lbl_resumo.setText(
            f"{plural(total, 'registro (nome ou matrícula) será enviado', 'registros (nomes ou matrículas) serão enviados')} ao script."
            if total else "Nenhum nome ou matrícula informado ainda.")

    # --------------------------------------------------------------- execução
    @guarded
    def _on_start(self) -> None:
        nomes = [n.texto for n in self.m_nomes.items()]
        if not nomes:
            raise ValidationError("Adicione ao menos um nome (manualmente ou por planilha) antes de executar.")
        saida = validate_directory(self.sel_saida.path(), "Diretório de saída")
        launch = resolve_launch(self.ctx.settings, self.spec.key)

        args = build_ferias_args(nomes, saida)
        self.run_panel.log.append("info", f"Iniciando '{self.spec.title}' com {len(nomes)} nome(s).")
        self.run_panel.execute(launch, args)

    # ------------------------------------------------------------ Levantamento
    @guarded
    def _on_levantamento(self) -> None:
        """AutoFérias em modo --sec: planilha + (opcional) --saida + (se houver lista) --registros."""
        if self.run_panel.is_running:
            raise ValidationError("Há uma execução em andamento neste módulo. Aguarde o término.")
        if not self.sel_planilha.path():
            raise ValidationError("Selecione a planilha Excel que será processada pelo Levantamento.")
        planilha = validate_file(self.sel_planilha.path(), "Planilha")
        saida = self._saida_levantamento()
        itens = self.m_nomes.items()
        if not itens and not confirm(
                self, "Levantamento sem lista",
                "Nenhum nome ou matrícula foi informado.\n\n"
                "O Levantamento processará TODAS as linhas da planilha. Deseja continuar?",
                "Processar tudo"):
            return
        launch = resolve_launch(self.ctx.settings, self.spec.key)  # valida antes de criar o temporário

        registros: Path | None = None
        if itens:
            try:
                registros = write_registros_file(item.texto for item in itens)
            except OSError as exc:
                raise ValidationError(f"Não foi possível criar o arquivo temporário de registros:\n{exc}") from exc
        self._registros_tmp = registros

        args = build_levantamento_args(planilha.resolve(), saida, registros)
        resumo = plural(len(itens), "registro", "registros") if itens else "todas as linhas"
        self.run_panel.log.append("info", f"Iniciando 'Levantamento' (--sec) em '{planilha.name}': {resumo}.")
        if saida is not None:
            self.run_panel.log.append("info", f"Saída: {saida}")
        self.run_panel.execute(launch, args, task="Levantamento")
        if not self.run_panel.is_running:   # não iniciou: o temporário não será mais usado
            self._descartar_registros()

    def _saida_levantamento(self) -> Path | None:
        """Pasta de saída (opcional). Não precisa existir: o AutoFérias a cria; precisa ser uma pasta se existir."""
        texto = self.sel_saida.path()
        if not texto:
            return None
        try:
            destino = Path(texto)
            if destino.exists() and not destino.is_dir():
                raise ValidationError(f"O diretório de saída não é uma pasta:\n{destino}")
            return destino.resolve()
        except OSError as exc:
            raise ValidationError(f"Diretório de saída inacessível:\n{texto}\n{exc}") from exc

    def _descartar_registros(self) -> None:
        tmp, self._registros_tmp = self._registros_tmp, None
        discard(tmp)

    def _on_running_changed(self, running: bool) -> None:
        self.inputs.setEnabled(not running)
        if self.btn_levantamento is not None:
            self.btn_levantamento.setEnabled(not running)

    def _on_run_finished(self, _result: RunResult) -> None:
        self._descartar_registros()

    def shutdown(self) -> None:
        super().shutdown()
        self._descartar_registros()
