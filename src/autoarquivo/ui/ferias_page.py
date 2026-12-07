"""Módulo Férias: servidores (matrícula opcional + nome obrigatório) e pasta de trabalho.

Fluxo de "Executar férias":

1. valida os servidores e a pasta (campo "Pasta");
2. grava ``Servidores.xlsx`` nessa pasta (coluna A = matrícula, se houver; coluna B = nome;
   uma linha por servidor, sem cabeçalho);
3. executa o AutoFérias passando o caminho completo do arquivo como argumento posicional.

Barra superior (mesmo padrão da Ficha): "Abrir Excel" (Servidores.xlsx da execução atual),
"Gerar licenças" e "Gerar faltas" (reservados, ainda sem função) e "Abrir pasta".
"""

from __future__ import annotations

import dataclasses
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QGridLayout,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import saida
from ..commands import (build_autofaltas_args, build_ferias_args, build_levantamento_args,
                        build_licencas_ferias_args)
from ..config import FALTAS_EXCEL_KEY, LICENCAS_FERIAS_KEY, ModuleSpec
from ..launch import resolve_launch
from ..models import Servidor, editar_servidor
from ..runner import RunResult
from ..spreadsheet import SpreadsheetError, read_nomes, read_registros_ferias, write_servidores
from ..table_model import ItemTableModel
from ..validators import (
    ValidationError,
    parse_matricula_opcional,
    parse_name,
    validate_directory,
)
from .base_page import AppContext, ModulePage, column_layout, guarded, scroll_column
from .run_panel import RunPanel
from .widgets import Card, ManagedTable, PathSelector, make_button, plural, set_prop

SERVIDORES_XLSX = "Servidores.xlsx"
_HEADERS = ["Matrícula", "Nome", "Origem"]


def _row(s: Servidor) -> tuple:
    return (s.matricula, s.nome, s.origem)


class FeriasPage(ModulePage):
    def __init__(self, spec: ModuleSpec, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(spec, ctx, parent)
        self.m_servidores = ItemTableModel(_HEADERS, _row, key=lambda s: s.chave,
                                           editable_columns=(0, 1), setter=editar_servidor)
        self.btn_abrir_excel: QPushButton | None = None
        self.btn_licencas: QPushButton | None = None
        self.btn_faltas: QPushButton | None = None
        self.btn_faltas_excel: QPushButton | None = None
        self.btn_abrir_pasta: QPushButton | None = None
        self._excel_path: Path | None = None   # Servidores.xlsx da execução atual
        self._pasta_sugerida = ""              # última pasta preenchida automaticamente
        self._busy = False
        self._ferias_concluidas = False
        self._run_is_ferias = False
        self._faltas_excel_running = False
        self._faltas_excel_source: Path | None = None
        self._faltas_excel_destination: Path | None = None

        self._build_ui()
        self.m_servidores.changed.connect(self._refresh_resumo)
        self.sel_pasta.edit.textChanged.connect(lambda _t: self._sync_ui())
        self.run_panel.startRequested.connect(self._on_start)
        self.run_panel.runningChanged.connect(self._on_running_changed)
        self.run_panel.finished.connect(self._on_run_finished)
        self.run_panel.statusMessage.connect(self.show_status)
        self._refresh_resumo()
        self._sync_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.sel_pasta = PathSelector(
            self.ctx.settings, "ferias_pasta", "dir",
            f"Selecione a pasta onde {SERVIDORES_XLSX} será criado",
            "Selecionar pasta", clearable=True)

        self.inputs = QWidget()
        col = column_layout(self.inputs)
        col.addWidget(self._card_form())
        col.addWidget(self._card_planilha())
        col.addStretch(1)

        right = QWidget()
        right.setObjectName("pageBody")
        right_col = QVBoxLayout(right)
        right_col.setContentsMargins(8, 0, 0, 0)
        right_col.setSpacing(14)
        right_col.addWidget(self._card_servidores(), 2)
        self.run_panel = RunPanel(self.spec.action_text)
        self.chk_levantamento = QCheckBox("Levantamento")
        self.chk_matriculas = QCheckBox("Matrículas")
        self.ed_data_levantamento = QLineEdit()
        self.ed_data_levantamento.setPlaceholderText("dd/mm/aaaa (opcional)")
        self.ed_data_levantamento.setMaximumWidth(150)
        levantamento_row = QHBoxLayout()
        levantamento_row.addWidget(self.chk_levantamento)
        levantamento_row.addWidget(self.ed_data_levantamento)
        levantamento_row.addStretch(1)
        self.run_panel.body.insertLayout(0, levantamento_row)
        matriculas_row = QHBoxLayout()
        matriculas_row.addWidget(self.chk_matriculas)
        matriculas_row.addStretch(1)
        self.run_panel.body.insertLayout(1, matriculas_row)
        right_col.addWidget(self.run_panel, 3)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(scroll_column(self.inputs))
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 5)
        splitter.setStretchFactor(1, 6)
        splitter.setChildrenCollapsible(False)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(16)
        layout.addLayout(self._toolbar())
        layout.addWidget(splitter, 1)

    def _toolbar(self) -> QVBoxLayout:
        self.btn_abrir_excel = make_button("Abrir Excel", "file")
        self.btn_abrir_excel.clicked.connect(self._on_abrir_excel)
        self.btn_licencas = make_button("Gerar licenças", "clipboard",
                                        tooltip="Disponível depois de gerar a planilha de férias.")
        self.btn_licencas.clicked.connect(self._on_gerar_licencas)
        self.btn_faltas = make_button("Gerar faltas", "calendar-x",
                                      tooltip="Disponível após executar férias com sucesso.")
        self.btn_faltas.clicked.connect(self._on_gerar_faltas)
        self.btn_faltas_excel = make_button("Faltas PDF para Excel", "file")
        self.btn_faltas_excel.clicked.connect(self._on_faltas_pdf_excel)
        self.btn_abrir_pasta = make_button("Abrir pasta", "folder")
        self.btn_abrir_pasta.clicked.connect(self._on_abrir_pasta)
        actions = [self.btn_abrir_excel, self.btn_licencas, self.btn_faltas,
                   self.btn_faltas_excel, self.btn_abrir_pasta]

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        label = QLabel("PASTA")
        label.setObjectName("sectionLabel")
        label.setToolTip(f"Pasta onde {SERVIDORES_XLSX} é criado antes de executar o AutoFérias.")
        row.addWidget(label)
        row.addWidget(self.sel_pasta, 1)
        return self.make_toolbar(actions, [row])

    def _card_form(self) -> Card:
        card = Card("Servidor",
                    "Nome é obrigatório; matrícula é opcional (1234 ou 1.234). Para vários servidores, "
                    "adicione um de cada vez: cada um vira uma linha em “Servidores que serão "
                    "processados”.", "plus")
        self.ed_matricula = QLineEdit()
        self.ed_matricula.setPlaceholderText("opcional")
        self.ed_nome = QLineEdit()
        self.ed_nome.setPlaceholderText("Nome completo do servidor")

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        for col, (texto, edit, peso) in enumerate((("Matrícula", self.ed_matricula, 2),
                                                   ("Nome", self.ed_nome, 5))):
            rotulo = QLabel(texto)
            rotulo.setObjectName("muted")
            grid.addWidget(rotulo, 0, col)
            grid.addWidget(edit, 1, col)
            grid.setColumnStretch(col, peso)
        card.add(grid)

        btn = make_button("Adicionar servidor", "plus", "primary")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(btn)
        card.add(row)

        btn.clicked.connect(self._add_entrada)
        for edit in (self.ed_matricula, self.ed_nome):
            edit.returnPressed.connect(self._add_entrada)
            edit.textChanged.connect(lambda _t, e=edit: set_prop(e, "invalid", False))
        return card

    def _card_planilha(self) -> Card:
        card = Card("Importar nomes de planilha",
                    "Opcional. A coluna de nomes é identificada automaticamente (ex.: 'Nome'); "
                    "os nomes entram na lista sem matrícula. Ao importar, a pasta da planilha "
                    "preenche o campo Pasta (se estiver vazio).", "sheet")
        self.sel_planilha = PathSelector(
            self.ctx.settings, "ferias_planilha", "file", "Nenhuma planilha selecionada",
            "Selecionar planilha Excel", "Planilhas Excel (*.xlsx *.xlsm);;Todos os arquivos (*)",
            editable=False, button_text="Selecionar planilha")
        card.add(self.sel_planilha)
        self.lbl_planilha = QLabel("")
        self.lbl_planilha.setObjectName("muted")
        self.lbl_planilha.setWordWrap(True)
        card.add(self.lbl_planilha)
        self.sel_planilha.pathChanged.connect(self._on_planilha)
        return card

    def _card_servidores(self) -> Card:
        card = Card("Servidores que serão processados",
                    f"Ao executar, estes dados são gravados em {SERVIDORES_XLSX} (coluna A: matrícula; "
                    "coluna B: nome). Dois cliques (ou F2) editam a célula.", "file")
        self.t_servidores = ManagedTable(
            self.m_servidores, ("servidor", "servidores"),
            "Adicione um servidor ou importe uma planilha.",
            remove_text="Excluir selecionados", clear_text="Limpar tabela")
        self.t_servidores.messageRaised.connect(self.show_status)
        card.add(self.t_servidores, 1)
        self.lbl_resumo = QLabel("")
        self.lbl_resumo.setObjectName("muted")
        self.lbl_resumo.setWordWrap(True)
        card.add(self.lbl_resumo)
        return card

    # ------------------------------------------------------------ formulário
    def _ler_formulario(self) -> Servidor | None:
        """Servidor digitado no formulário; ``None`` se ambos os campos estão vazios.

        Nome é obrigatório (com ou sem matrícula); matrícula, se preenchida, precisa ser válida.
        """
        for edit in (self.ed_matricula, self.ed_nome):
            set_prop(edit, "invalid", False)
        mat_txt = self.ed_matricula.text().strip()
        nome_txt = self.ed_nome.text().strip()
        if not mat_txt and not nome_txt:
            return None
        try:
            nome = parse_name(nome_txt)
        except ValidationError:
            set_prop(self.ed_nome, "invalid", True)
            raise
        try:
            matricula = parse_matricula_opcional(mat_txt)
        except ValidationError:
            set_prop(self.ed_matricula, "invalid", True)
            raise
        return Servidor(matricula, nome, "Manual")

    def _limpar_formulario(self) -> None:
        self.ed_matricula.clear()
        self.ed_nome.clear()

    @guarded
    def _add_entrada(self) -> None:
        servidor = self._ler_formulario()
        if servidor is None:
            set_prop(self.ed_nome, "invalid", True)
            raise ValidationError("Informe o nome do servidor.")
        if not self.m_servidores.add(servidor):
            set_prop(self.ed_nome, "invalid", True)
            raise ValidationError("Este servidor já foi adicionado.")
        self.show_status("ok", f"'{servidor.nome}' adicionado.")
        self._limpar_formulario()
        self.ed_nome.setFocus()

    # --------------------------------------------------------------- planilha
    def _on_planilha(self, path: str) -> None:
        if not path:
            return
        self.show_status("running", "Carregando planilha…")
        try:
            result = read_nomes(path)
        except SpreadsheetError as exc:
            self.show_status("error", f"Não foi possível ler a planilha: {exc}", str(exc))
            self.sel_planilha.set_path("")
            return
        except Exception as exc:  # noqa: BLE001
            self.show_status("error", f"Falha ao interpretar a planilha: {exc}", "Consulte o log.")
            self.sel_planilha.set_path("")
            return
        servidores = (
            Servidor(result.matriculas[i] if i < len(result.matriculas) else "", nome, "Planilha")
            for i, nome in enumerate(result.nomes)
        )
        novos, ja_existentes = self.m_servidores.add_many(servidores)
        info = f"{plural(novos, 'nome adicionado', 'nomes adicionados')} da aba '{result.planilha}'."
        duplicados = ja_existentes + result.duplicados
        if duplicados:
            info += f" {plural(duplicados, 'duplicado ignorado', 'duplicados ignorados')}."
        if self._sugerir_pasta(Path(path)):
            info += " Pasta preenchida com a pasta da planilha."
        self.lbl_planilha.setText(info)
        self.ctx.notify(f"Planilha importada: {Path(path).name}")
        self.show_status("ok", f"Planilha carregada com sucesso. {info}")

    def _sugerir_pasta(self, planilha: Path) -> bool:
        """Preenche "Pasta" com a pasta da planilha, sem sobrescrever uma escolha manual."""
        atual = self.sel_pasta.path()
        if atual and os.path.normcase(atual) != os.path.normcase(self._pasta_sugerida):
            return False
        self.sel_pasta.set_path(str(planilha.parent))
        self._pasta_sugerida = self.sel_pasta.path()
        return True

    def _refresh_resumo(self) -> None:
        total = len(self.m_servidores)
        sem_mat = sum(1 for s in self.m_servidores.items() if not s.matricula)
        texto = ""
        if total:
            texto = f"{plural(total, 'servidor será enviado', 'servidores serão enviados')} ao script"
            if sem_mat:
                texto += f" ({sem_mat} sem matrícula)"
            texto += "."
        self.lbl_resumo.setText(texto)

    # --------------------------------------------------------------- execução
    @guarded
    def _on_start(self) -> None:
        if self.run_panel.is_running:
            raise ValidationError("Há uma execução em andamento neste módulo. Aguarde o término.")

        # O que está digitado no formulário e ainda não foi adicionado entra na lista.
        pendente = self._ler_formulario()
        if pendente is not None:
            self.m_servidores.add(pendente)  # se já existir, a lista já o contém
            self._limpar_formulario()
        servidores = self.m_servidores.items()
        if not servidores:
            raise ValidationError("Informe o nome de ao menos um servidor (a matrícula é opcional).")

        pasta = validate_directory(self.sel_pasta.path(), "Pasta")
        launch = resolve_launch(self.ctx.settings, self.spec.key)  # valida antes de gravar o arquivo

        destino = pasta / SERVIDORES_XLSX
        self._excel_path = None  # o arquivo da execução anterior deixa de valer
        self._ferias_concluidas = False
        self._sync_ui()
        try:
            write_servidores(destino, [(s.matricula, s.nome) for s in servidores])
        except SpreadsheetError as exc:
            raise ValidationError(str(exc)) from exc
        self._excel_path = destino.resolve()

        self.run_panel.log.append(
            "info", f"{SERVIDORES_XLSX} gravado com {plural(len(servidores), 'servidor', 'servidores')}: "
                    f"{self._excel_path}")
        if self.chk_levantamento.isChecked():
            raw_date = self.ed_data_levantamento.text().strip()
            date_arg = None
            if raw_date:
                try:
                    date_arg = datetime.strptime(raw_date, "%d/%m/%Y").strftime("%d/%m/%Y")
                except ValueError as exc:
                    set_prop(self.ed_data_levantamento, "invalid", True)
                    raise ValidationError("Informe a data do Levantamento no formato dd/mm/aaaa.") from exc
            args = build_levantamento_args(
                self._excel_path, date_arg, matriculas=self.chk_matriculas.isChecked())
        else:
            args = build_ferias_args(self._excel_path, matriculas=self.chk_matriculas.isChecked())
        set_prop(self.ed_data_levantamento, "invalid", False)
        self._run_is_ferias = True
        self.run_panel.execute(launch, args, task="Férias")
        self._sync_ui()

    def _on_running_changed(self, running: bool) -> None:
        self._busy = running
        self._sync_ui()

    def _on_run_finished(self, result: RunResult) -> None:
        if self._faltas_excel_running:
            self._faltas_excel_running = False
            origem = self._faltas_excel_source
            destino = self._faltas_excel_destination
            self._faltas_excel_source = None
            self._faltas_excel_destination = None
            if result.status == "success" and origem is not None and destino is not None:
                try:
                    if not origem.is_file():
                        raise FileNotFoundError(f"Arquivo gerado não encontrado: {origem}")
                    origem.replace(destino)
                    self.run_panel.log.append("info", f"Faltas.xlsx movido para a pasta do projeto: {destino}")
                except OSError as exc:
                    self.run_panel.log.append("err", f"Não foi possível mover Faltas.xlsx: {exc}")
        if self._run_is_ferias:
            self._ferias_concluidas = result.status == "success"
            self._run_is_ferias = False
        self._sync_ui()

    # ------------------------------------------------------------ Abrir Excel
    @guarded
    def _on_abrir_excel(self) -> None:
        if self._busy:
            raise ValidationError("Aguarde o término da execução em andamento.")
        arquivo = self._excel_path
        if arquivo is None or not arquivo.is_file():
            self._excel_path = None
            self._sync_ui()
            raise ValidationError(f"{SERVIDORES_XLSX} não encontrado (foi movido, renomeado ou excluído).")
        try:
            saida.abrir_arquivo(arquivo)
        except OSError as exc:
            raise ValidationError(
                f"Não foi possível abrir {arquivo}:\n{exc}\n"
                "Verifique se há um aplicativo padrão para .xlsx.") from exc
        self.show_status("ok", f"Abrindo {arquivo.name}…")

    @guarded
    def _on_gerar_licencas(self) -> None:
        if self._busy:
            raise ValidationError("Aguarde o término da execução em andamento.")
        arquivo = self._excel_path
        if arquivo is None or not arquivo.is_file():
            self._excel_path = None
            self._sync_ui()
            raise ValidationError(f"{SERVIDORES_XLSX} não encontrado. Execute férias para gerar a planilha.")
        launch = resolve_launch(self.ctx.settings, LICENCAS_FERIAS_KEY)
        self.run_panel.execute(launch, build_licencas_ferias_args(arquivo), task="Licenças")

    @guarded
    def _on_gerar_faltas(self) -> None:
        if self._busy:
            raise ValidationError("Aguarde o término da execução em andamento.")
        arquivo = self._excel_path
        if not self._ferias_concluidas or arquivo is None or not arquivo.is_file():
            raise ValidationError(f"Execute férias com sucesso para atualizar {SERVIDORES_XLSX} antes de gerar faltas.")
        pasta = validate_directory(self.sel_pasta.path(), "Pasta")
        try:
            importacao = read_registros_ferias(arquivo)
        except SpreadsheetError as exc:
            raise ValidationError(str(exc)) from exc
        faltas_pasta = pasta / "Faltas"
        launch = resolve_launch(self.ctx.settings, "faltas")
        args = build_autofaltas_args(importacao.registros, faltas_pasta)
        self.run_panel.execute(launch, args, task="Faltas")
        self.run_panel.log.append(
            "info", f"Enviados {plural(len(importacao.registros), 'vínculo', 'vínculos')} da planilha para o AutoFaltas."
        )
        self._sync_ui()

    @guarded
    def _on_faltas_pdf_excel(self) -> None:
        if self._busy:
            raise ValidationError("Aguarde o término da execução em andamento.")
        pasta = validate_directory(self.sel_pasta.path(), "Pasta") / "Faltas"
        if not pasta.is_dir():
            raise ValidationError(f"A pasta de faltas não foi encontrada: {pasta}")
        launch = resolve_launch(self.ctx.settings, FALTAS_EXCEL_KEY)
        # O conversor carrega data/Faltas.xlsx usando caminho relativo. O cwd
        # padrão do runner é src/, então use a raiz do projeto do conversor.
        launch = dataclasses.replace(launch, cwd=launch.script.parent.parent)
        self._faltas_excel_source = launch.cwd / "data" / "Faltas.xlsx"
        self._faltas_excel_destination = launch.cwd / "Faltas.xlsx"
        self._faltas_excel_running = True
        self.run_panel.execute(launch, [str(pasta)], task="Faltas PDF para Excel")
        self._sync_ui()

    # ------------------------------------------------------------ Abrir pasta
    @guarded
    def _on_abrir_pasta(self) -> None:
        pasta = validate_directory(self.sel_pasta.path(), "Pasta")
        try:
            saida.criar_explorador().abrir(pasta, False)
        except OSError as exc:
            raise ValidationError(f"Não foi possível abrir a pasta:\n{pasta}\n{exc}") from exc
        self.show_status("ok", f"Pasta aberta: {pasta}")

    # ---------------------------------------------------------------- estado/UI
    def _pasta_valida(self) -> bool:
        texto = self.sel_pasta.path()
        if not texto:
            return False
        try:
            return Path(texto).is_dir()
        except OSError:
            return False

    def _sync_ui(self) -> None:
        busy = self._busy
        self.inputs.setEnabled(not busy)
        self.chk_levantamento.setEnabled(not busy)
        self.chk_matriculas.setEnabled(not busy)
        self.ed_data_levantamento.setEnabled(not busy)
        self.t_servidores.setEnabled(not busy)
        self.sel_pasta.setEnabled(not busy)
        if self.btn_abrir_excel is None or self.btn_abrir_pasta is None:
            return
        try:
            excel_ok = self._excel_path is not None and self._excel_path.is_file()
        except OSError:
            excel_ok = False
        self.btn_abrir_excel.setEnabled(excel_ok and not busy)
        self.btn_abrir_excel.setToolTip(
            f"Abre {self._excel_path}" if excel_ok
            else f"Disponível depois de executar (gera {SERVIDORES_XLSX} na pasta selecionada).")
        if self.btn_licencas is not None:
            self.btn_licencas.setEnabled(excel_ok and not busy)
            self.btn_licencas.setToolTip(
                "Executa o AutoLicenca com a planilha de férias e a opção --matriculas."
                if excel_ok else f"Disponível depois de gerar {SERVIDORES_XLSX}.")
        if self.btn_faltas is not None:
            faltas_ok = excel_ok and self._ferias_concluidas
            self.btn_faltas.setEnabled(faltas_ok and not busy)
            self.btn_faltas.setToolTip(
                "Lê matrícula e período aquisitivo da planilha atualizada e executa o AutoFaltas."
                if faltas_ok else "Disponível após executar férias com sucesso.")
        if self.btn_faltas_excel is not None:
            faltas_pasta = Path(self.sel_pasta.path()) / "Faltas"
            faltas_pasta_ok = self._pasta_valida() and faltas_pasta.is_dir()
            self.btn_faltas_excel.setEnabled(faltas_pasta_ok and not busy)
            self.btn_faltas_excel.setToolTip(
                f"Executa o conversor na pasta {faltas_pasta}." if faltas_pasta_ok
                else "Disponível quando existir uma pasta Faltas dentro da pasta selecionada.")
        pasta_ok = self._pasta_valida()
        self.btn_abrir_pasta.setEnabled(pasta_ok)
        self.btn_abrir_pasta.setToolTip(
            "Abre a pasta selecionada no Explorer." if pasta_ok else "Selecione uma pasta válida.")

    def shutdown(self) -> None:
        super().shutdown()
