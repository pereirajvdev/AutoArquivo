"""Página compartilhada por Ficha e Faltas (matrícula + anos).

Os dois módulos usam a mesma estrutura; só mudam o ``ModuleSpec`` (título, texto do botão
e script de destino).

Barra superior: cabeçalho, status (``StatusLabel``) e, na Ficha, o campo "Pasta específica"
(``--pasta``) junto do botão "Gerar Excel das Fichas". Escolher/digitar uma pasta válida
libera o botão na hora, usando exatamente essa pasta; sem pasta ou com pasta inválida o
botão fica bloqueado e o motivo aparece no status.

Quando ``spec.export_excel`` é verdadeiro (Ficha), o AutoFicha recebe ``--retorno <json>``
e informa em quais pastas salvou fichas; ao terminar com sucesso, essas pastas passam a ser
as usadas pelo botão. O FichaPDFToExcel roda UMA VEZ POR PASTA, em fila, no mesmo painel de
execução; a falha de uma pasta não interrompe as demais.

Na Ficha, os registros são divididos por ano (``routing.py``): 2009 em diante vai ao
AutoFicha e 2008 e anteriores ao JMSFicha, em sequência (JMSFicha primeiro). Se qualquer
etapa falhar, a geração NÃO é concluída e o botão do Excel permanece bloqueado.

As tabelas (matrículas, períodos e registros da planilha) são editáveis direto nas células;
as operações usam sempre os valores atuais dos modelos.
"""

from __future__ import annotations

import logging
import os
from collections import deque
from pathlib import Path

from PySide6.QtCore import QRegularExpression, Qt, QTimer
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..commands import build_ficha_excel_args, build_registros_args
from ..config import FICHA_EXCEL_KEY, ModuleSpec
from ..ficha_flow import EXCEL_ENABLED_STATES, ExcelBatch, FichaState, FichaStep
from ..ficha_result import (
    FichaResult,
    FichaResultError,
    discard,
    new_return_file,
    read_ficha_result,
)
from ..launch import Launch, resolve_launch
from ..models import (
    Periodo,
    Registro,
    combinar_registros,
    editar_matricula,
    editar_periodo,
    editar_registro,
)
from ..routing import ANO_CORTE, dividir_por_ano
from ..runner import RunResult
from ..spreadsheet import SpreadsheetError, read_registros
from ..table_model import ItemTableModel
from ..validators import (
    ValidationError,
    parse_matriculas,
    parse_period,
    validate_directory,
)
from .base_page import AppContext, ModulePage, column_layout, guarded, scroll_column
from .dialogs import confirm
from .run_panel import RunPanel
from .widgets import (
    Card,
    DataTable,
    ManagedTable,
    PathSelector,
    make_button,
    plural,
    set_prop,
)

log = logging.getLogger(__name__)

_REG_HEADERS = ["Matrícula", "Ano inicial", "Ano final"]

_TASK_FICHA = "ficha"
_TASK_EXCEL = "excel"
_EXCEL_TASK_NAME = "Gerar Excel das Fichas"

_NOME_ATUAL = "AutoFicha"   # anos >= ANO_CORTE
_NOME_LEGADO = "JMSFicha"   # anos < ANO_CORTE

_ORIGEM_CAMPO = "campo"      # pastas vêm do campo "Pasta específica"
_ORIGEM_RETORNO = "retorno"  # pastas vêm do retorno do AutoFicha/JMSFicha


def _reg_row(r: Registro) -> tuple:
    return (r.matricula, r.inicio, r.fim)


class RegistrosPage(ModulePage):
    def __init__(self, spec: ModuleSpec, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(spec, ctx, parent)
        self._planilha_atual = ""

        # --- estado da etapa "Gerar Excel das Fichas" (só usado quando spec.export_excel)
        self.btn_excel: QPushButton | None = None
        self.lbl_estado: QLabel | None = None
        self._task = ""                        # etapa em execução: _TASK_FICHA | _TASK_EXCEL | ""
        self._busy = False                     # há um processo em andamento neste módulo
        self._closing = False                  # painel sendo fechado: ignora retornos tardios
        self._state = FichaState.AGUARDANDO
        self._state_detail = ""
        self._pipeline: deque[FichaStep] | None = None
        self._step: FichaStep | None = None
        self._steps_total = 0
        self._acc_pastas: list[Path] = []      # pastas retornadas pelas etapas já concluídas
        self._pastas: list[Path] = []          # pastas usadas pelo botão do Excel
        self._pastas_origem = ""               # _ORIGEM_CAMPO | _ORIGEM_RETORNO | ""
        self._batch: ExcelBatch | None = None
        self._excel_launch: Launch | None = None

        # --- dados (editáveis na própria tabela; cada uma impede duplicatas pelo seu critério)
        self.m_matriculas = ItemTableModel(["Matrícula"], lambda m: (m,),
                                           editable_columns=(0,), setter=editar_matricula)
        self.m_periodos = ItemTableModel(["Ano inicial", "Ano final"], lambda p: (p.inicio, p.fim),
                                         editable_columns=(0, 1), setter=editar_periodo)
        self.m_importados = ItemTableModel(_REG_HEADERS, _reg_row, key=lambda r: r.chave,
                                           editable_columns=(0, 1, 2), setter=editar_registro)
        self.m_consolidado = ItemTableModel(_REG_HEADERS, _reg_row, key=lambda r: r.chave)

        self._build_ui()

        for model in (self.m_matriculas, self.m_periodos, self.m_importados):
            model.changed.connect(self._refresh_consolidado)
        self.run_panel.startRequested.connect(self._on_start)
        self.run_panel.runningChanged.connect(self._on_running_changed)
        self.run_panel.finished.connect(self._on_run_finished)
        self.run_panel.statusMessage.connect(self.show_status)
        if self.btn_excel is not None:
            # Digitar ou escolher uma pasta atualiza o botão imediatamente (sem confirmação extra).
            self.sel_pasta.edit.textChanged.connect(lambda _t: self._sync_pasta(report=False))
            self.sel_pasta.pathChanged.connect(lambda _p: self._sync_pasta(report=True))
        self._refresh_consolidado()
        self._sync_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.sel_pasta = PathSelector(
            self.ctx.settings, f"{self.spec.key}_pasta", "dir",
            "Nenhuma pasta selecionada" if not self.spec.export_excel
            else f"Selecione a pasta (--pasta) para liberar '{_EXCEL_TASK_NAME}'",
            "Selecionar pasta", clearable=True)

        self.inputs = QWidget()
        col = column_layout(self.inputs)
        col.addWidget(self._card_entrada())
        col.addWidget(self._card_planilha())
        if not self.spec.export_excel:
            col.addWidget(self._card_pasta())
        col.addStretch(1)

        right = QWidget()
        right.setObjectName("pageBody")
        right_col = QVBoxLayout(right)
        right_col.setContentsMargins(8, 0, 0, 0)
        right_col.setSpacing(14)
        right_col.addWidget(self._card_consolidado(), 2)
        self.run_panel = RunPanel(self.spec.action_text)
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
        """Barra superior. Na Ficha: estado + botão do Excel e o campo da pasta (--pasta)."""
        actions: list[QWidget] = []
        extra: list[QHBoxLayout] = []
        if self.spec.export_excel:
            self.lbl_estado = QLabel()
            self.lbl_estado.setObjectName("chip")
            self.btn_excel = make_button(_EXCEL_TASK_NAME, "sheet")
            self.btn_excel.setEnabled(False)  # habilitado só com uma pasta válida
            self.btn_excel.clicked.connect(self._on_excel)
            actions = [self.lbl_estado, self.btn_excel]

            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            label = QLabel("PASTA ESPECÍFICA")
            label.setObjectName("sectionLabel")
            label.setToolTip("Enviada ao script em --pasta. O botão do Excel usa exatamente esta pasta.")
            row.addWidget(label)
            row.addWidget(self.sel_pasta, 1)
            extra.append(row)
        return self.make_toolbar(actions, extra)

    @staticmethod
    def _section_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionLabel")
        return label

    def _card_entrada(self) -> Card:
        card = Card("Matrícula e período",
                    "Opcional. Matrícula aceita 1234 ou 1.234 (várias separadas por vírgula). "
                    "Ano final em branco = ano único. Os registros enviados são matrículas × períodos. "
                    "Dê dois cliques numa célula (ou F2) para editar.", "plus")
        digits = QRegularExpressionValidator(QRegularExpression(r"\d{0,4}"))
        self.ed_matricula = QLineEdit()
        self.ed_matricula.setPlaceholderText("1234 ou 1.234")
        self.ed_inicio = QLineEdit()
        self.ed_inicio.setPlaceholderText("2019")
        self.ed_fim = QLineEdit()
        self.ed_fim.setPlaceholderText("opcional")
        for edit in (self.ed_inicio, self.ed_fim):
            edit.setValidator(digits)
            edit.setMaxLength(4)

        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(4)
        campos = (("Matrícula", self.ed_matricula, 3), ("Ano inicial", self.ed_inicio, 2),
                  ("Ano final", self.ed_fim, 2))
        for col, (texto, edit, peso) in enumerate(campos):
            rotulo = QLabel(texto)
            rotulo.setObjectName("muted")
            grid.addWidget(rotulo, 0, col)
            grid.addWidget(edit, 1, col)
            grid.setColumnStretch(col, peso)
        card.add(grid)

        btn = make_button("Adicionar", "plus", "primary")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(btn)
        card.add(row)

        self.t_matriculas = ManagedTable(
            self.m_matriculas, ("matrícula", "matrículas"), "Nenhuma matrícula adicionada.")
        self.t_periodos = ManagedTable(
            self.m_periodos, ("período", "períodos"), "Nenhum período adicionado.")
        for tabela in (self.t_matriculas, self.t_periodos):
            tabela.messageRaised.connect(self.show_status)
        card.add(self._section_label("MATRÍCULAS ADICIONADAS"))
        card.add(self.t_matriculas)
        card.add(self._section_label("PERÍODOS ADICIONADOS"))
        card.add(self.t_periodos)

        btn.clicked.connect(self._add_entrada)
        for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
            edit.returnPressed.connect(self._add_entrada)
            edit.textChanged.connect(lambda _t, e=edit: set_prop(e, "invalid", False))
        return card

    def _card_planilha(self) -> Card:
        card = Card("Planilha Excel",
                    "Colunas lidas: Matrícula, Data inicial e Data final. Os registros carregados "
                    "podem ser editados direto na tabela (dois cliques ou F2).",
                    "sheet")
        self.sel_planilha = PathSelector(
            self.ctx.settings, f"{self.spec.key}_planilha", "file",
            "Nenhuma planilha selecionada", "Selecionar planilha Excel",
            "Planilhas Excel (*.xlsx *.xlsm);;Todos os arquivos (*)",
            editable=False, button_text="Selecionar planilha")
        card.add(self.sel_planilha)
        self.lbl_planilha = QLabel("")
        self.lbl_planilha.setObjectName("muted")
        self.lbl_planilha.setWordWrap(True)
        card.add(self.lbl_planilha)
        self.t_importados = ManagedTable(
            self.m_importados, ("registro", "registros"), "Os registros da planilha aparecerão aqui.")
        self.t_importados.messageRaised.connect(self.show_status)
        card.add(self.t_importados)
        self.sel_planilha.pathChanged.connect(self._on_planilha)
        return card

    def _card_pasta(self) -> Card:
        card = Card("Pasta específica", "Opcional. Enviada ao script no argumento --pasta.", "folder")
        card.add(self.sel_pasta)
        return card

    def _card_consolidado(self) -> Card:
        card = Card("Registros que serão enviados",
                    "Entrada manual (matrículas × períodos) somada à planilha, sem duplicatas.",
                    "file")
        self.t_consolidado = DataTable("Adicione matrículas e anos, ou importe uma planilha.")
        self.t_consolidado.setModel(self.m_consolidado)
        self.t_consolidado.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        card.add(self.t_consolidado, 1)
        self.lbl_consolidado = QLabel("")
        self.lbl_consolidado.setObjectName("muted")
        self.lbl_consolidado.setWordWrap(True)
        card.add(self.lbl_consolidado)
        return card

    # ------------------------------------------------------- entrada manual
    @guarded
    def _add_entrada(self) -> None:
        """Adiciona matrícula(s) e/ou período dos três campos (tudo é validado antes de adicionar)."""
        for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
            set_prop(edit, "invalid", False)
        texto_mat = self.ed_matricula.text().strip()
        ini, fim = self.ed_inicio.text().strip(), self.ed_fim.text().strip()
        if not (texto_mat or ini or fim):
            set_prop(self.ed_matricula, "invalid", True)
            raise ValidationError("Informe uma matrícula e/ou um período (ano inicial e final).")

        matriculas: list[str] = []
        periodo: Periodo | None = None
        if texto_mat:
            try:
                matriculas = parse_matriculas(texto_mat)
            except ValidationError:
                set_prop(self.ed_matricula, "invalid", True)
                raise
        if ini or fim:
            try:
                periodo = Periodo(*parse_period(ini, fim))
            except ValidationError:
                set_prop(self.ed_inicio if not ini else self.ed_fim, "invalid", True)
                raise

        partes: list[str] = []
        adicionou = False
        if matriculas:
            novos, repetidos = self.m_matriculas.add_many(matriculas)
            if novos:
                adicionou = True
                partes.append(f"{plural(novos, 'matrícula adicionada', 'matrículas adicionadas')}.")
            if repetidos:
                partes.append(f"{repetidos} matrícula(s) já existente(s) ignorada(s).")
        if periodo is not None:
            rotulo = str(periodo.inicio) if periodo.inicio == periodo.fim else f"{periodo.inicio} a {periodo.fim}"
            if self.m_periodos.add(periodo):
                adicionou = True
                partes.append(f"Período {rotulo} adicionado.")
            else:
                partes.append(f"Período {rotulo} já adicionado.")

        if not adicionou:
            for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
                if edit.text().strip():
                    set_prop(edit, "invalid", True)
            raise ValidationError("Nada foi adicionado. " + " ".join(partes))
        self.show_status("ok", " ".join(partes))
        for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
            edit.clear()
        self.ed_matricula.setFocus()

    # --------------------------------------------------------------- planilha
    def _on_planilha(self, path: str) -> None:
        if not path:
            return
        previous = self._planilha_atual
        self.show_status("running", "Carregando planilha…")
        try:
            result = read_registros(path)
        except SpreadsheetError as exc:
            self.show_status("error", f"Não foi possível ler a planilha: {exc}", str(exc))
            self.sel_planilha.set_path(previous)
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("Falha ao interpretar a planilha %s", path)
            self.show_status("error", f"Falha ao interpretar a planilha: {exc}", "Consulte o log para os detalhes.")
            self.sel_planilha.set_path(previous)
            return

        if len(self.m_importados) and not confirm(
                self, "Substituir registros importados",
                f"A tabela da planilha já possui {len(self.m_importados)} registro(s).\n"
                "Deseja substituí-los pelos da nova planilha? Edições feitas serão perdidas.",
                "Substituir"):
            self.sel_planilha.set_path(previous)
            self.show_status("warn", "Importação cancelada: os registros atuais (e suas edições) foram mantidos.")
            return

        self._planilha_atual = path
        self.m_importados.set_items(result.registros)
        info = f"{plural(len(result.registros), 'registro carregado', 'registros carregados')} da aba '{result.planilha}'."
        if result.duplicados:
            info += f" {plural(result.duplicados, 'duplicado ignorado', 'duplicados ignorados')}."
        self.lbl_planilha.setText(info)
        self.ctx.notify(f"Planilha importada: {Path(path).name}")
        if result.avisos:
            for aviso in result.avisos:
                self.run_panel.log.append("info", f"Aviso: {aviso}")
            self.show_status(
                "warn",
                f"Planilha carregada com sucesso. {info} "
                f"{plural(len(result.avisos), 'linha foi ignorada', 'linhas foram ignoradas')} "
                "por dados inválidos (detalhes no log).", "\n".join(result.avisos))
        else:
            self.show_status("ok", f"Planilha carregada com sucesso. {info}")

    # ------------------------------------------------------------ consolidação
    def consolidado(self) -> list[Registro]:
        """Valores ATUAIS dos modelos (inclui edições feitas na tabela)."""
        return combinar_registros(
            self.m_matriculas.items(), self.m_periodos.items(), self.m_importados.items())

    def _refresh_consolidado(self) -> None:
        registros = self.consolidado()
        self.m_consolidado.set_items(registros)
        if registros:
            self.lbl_consolidado.setText(f"{plural(len(registros), 'registro será enviado', 'registros serão enviados')} ao script.")
        elif len(self.m_matriculas) or len(self.m_periodos):
            self.lbl_consolidado.setText(
                "Para gerar registros é preciso ao menos uma matrícula e um período de anos.")
        else:
            self.lbl_consolidado.setText("")

    # ----------------------------------------------------------------- ciclo de vida
    def _locked(self) -> bool:
        return self._busy or self._batch is not None or self._pipeline is not None

    @property
    def is_running(self) -> bool:
        # Também vale entre duas pastas da fila, quando nenhum processo está ativo.
        return super().is_running or self._batch is not None or self._pipeline is not None

    def shutdown(self) -> None:
        self._closing = True
        self._batch = None
        self._pipeline = None
        if self._step is not None:
            discard(self._step.retorno)
            self._step = None
        super().shutdown()

    # ------------------------------------------------- pasta específica (--pasta)
    def _sync_pasta(self, report: bool = True) -> str:
        """Sincroniza o botão do Excel com o campo da pasta. Devolve ``""`` ou a mensagem de erro.

        Campo preenchido é a fonte da verdade: pasta válida libera o botão com exatamente essa
        pasta; inválida bloqueia. Campo vazio só descarta o que veio do próprio campo (o retorno
        de uma execução do AutoFicha continua valendo).
        """
        if self.btn_excel is None or self._locked():
            return ""
        texto = self.sel_pasta.path()
        if not texto:
            if self._pastas_origem == _ORIGEM_CAMPO:
                self._pastas, self._pastas_origem = [], ""
                self._set_state(FichaState.AGUARDANDO)
            return ""
        try:
            pasta = validate_directory(texto, "Pasta específica").resolve()
        except ValidationError as exc:
            self._pastas, self._pastas_origem = [], ""
            self._set_state(FichaState.AGUARDANDO)
            if report:
                self.show_status("error", f"{exc} '{_EXCEL_TASK_NAME}' bloqueado.", str(exc))
            return str(exc)
        self._pastas, self._pastas_origem = [pasta], _ORIGEM_CAMPO
        self._set_state(FichaState.PRONTO, f"Pasta selecionada:\n{pasta}")
        if report:
            self.show_status("ok", f"Pasta válida: {pasta}. '{_EXCEL_TASK_NAME}' liberado.")
        return ""

    def apply_pasta_inicial(self, raw: str) -> str:
        """Aplica ``--pasta`` na inicialização: preenche o campo e libera o Excel (sem executar o AutoFicha).

        Devolve ``""`` se deu certo ou a mensagem de erro (o campo fica preenchido e destacado e o
        botão bloqueado). Só a Ficha tem a etapa do Excel.
        """
        if self.btn_excel is None:
            return ""
        texto = str(raw).strip()
        if not texto:
            return "O valor de --pasta está vazio."
        self.sel_pasta.set_path(texto)
        erro = self._sync_pasta(report=False)
        if erro:
            return erro
        self.run_panel.log.append(
            "info", f"Pasta recebida em --pasta: {self._pastas[0]}. '{_EXCEL_TASK_NAME}' liberado para esta pasta.")
        return ""

    # ----------------------------------------------------------------- execução
    @guarded
    def _on_start(self) -> None:
        if self._locked():
            raise ValidationError("Há uma execução em andamento neste módulo. Aguarde o término.")
        servidores = validate_directory(self.ctx.get_servidores(), "Diretório padrão (Servidores)")
        registros = self.consolidado()
        if not registros:
            raise ValidationError(
                "Informe ao menos uma matrícula e um ano válido (manualmente ou por planilha) "
                "antes de executar.")
        pasta_txt = self.sel_pasta.path()
        pasta = validate_directory(pasta_txt, "Pasta específica") if pasta_txt else None

        if self.btn_excel is None:  # Faltas: fluxo inalterado
            launch = resolve_launch(self.ctx.settings, self.spec.key)
            args = build_registros_args(servidores, registros, pasta)
            self._task = _TASK_FICHA
            self.run_panel.log.append("info", f"Iniciando '{self.spec.title}' com {len(registros)} registro(s).")
            self.run_panel.execute(launch, args)
            return

        # Ficha: valida todos os scripts necessários ANTES de iniciar qualquer um.
        steps = self._planejar_fichas(registros, servidores, pasta)
        # Nova execução descarta o resultado anterior e bloqueia o botão até um novo retorno válido.
        self._pastas, self._pastas_origem = [], ""
        self._acc_pastas = []
        self._steps_total = len(steps)
        self._pipeline = deque(steps)
        self.run_panel.log.append(
            "info", f"Iniciando '{self.spec.title}' com {len(registros)} registro(s) em "
                    f"{plural(len(steps), 'etapa', 'etapas')}.")
        self._start_next_step()

    def _planejar_fichas(self, registros: list[Registro], servidores: Path,
                         pasta: Path | None) -> list[FichaStep]:
        """Divide os registros por ano e monta as etapas (só as que têm registros), JMSFicha primeiro."""
        chave_legado = self.spec.legacy_script_key
        if chave_legado is None:
            divididos = None
            partes = [(_NOME_ATUAL, self.spec.key, registros)]
        else:
            divididos = dividir_por_ano(registros)
            partes = [(_NOME_LEGADO, chave_legado, list(divididos.legado)),
                      (_NOME_ATUAL, self.spec.key, list(divididos.atual))]

        steps: list[FichaStep] = []
        for nome, chave, regs in partes:
            if not regs:
                continue
            try:
                launch = resolve_launch(self.ctx.settings, chave)
            except ValidationError as exc:
                raise ValidationError(f"{nome}: {exc}") from exc
            steps.append(FichaStep(nome, chave, regs, launch, servidores, pasta))

        if divididos is not None:
            self.run_panel.log.append(
                "info", f"Divisão por ano (corte em {ANO_CORTE}): "
                        f"{_NOME_LEGADO} ({ANO_CORTE - 1} e anteriores) = {len(divididos.legado)} registro(s); "
                        f"{_NOME_ATUAL} ({ANO_CORTE} em diante) = {len(divididos.atual)} registro(s).")
        return steps

    def _start_next_step(self) -> None:
        """Inicia a próxima etapa da fila; nunca deixa uma exceção travar a interface."""
        pipeline = self._pipeline
        if pipeline is None or self._closing or not pipeline:
            return
        try:
            self._launch_step(pipeline.popleft())
        except Exception as exc:  # noqa: BLE001
            log.exception("Erro inesperado ao iniciar a etapa de fichas")
            self.run_panel.log.append("err", f"Erro inesperado: {exc}")
            self._finish_ficha(FichaState.ERRO, f"Erro inesperado ao iniciar a geração das fichas: {exc}")

    def _launch_step(self, step: FichaStep) -> None:
        self._step = step
        posicao = self._steps_total - len(self._pipeline or ())
        try:
            step.retorno = new_return_file()
        except OSError as exc:
            self._step = None
            self._finish_ficha(
                FichaState.ERRO,
                f"{step.nome}: não foi possível criar o arquivo temporário de retorno:\n{exc}")
            return

        args = build_registros_args(step.servidores, step.registros, step.pasta, retorno=step.retorno)
        self._task = _TASK_FICHA
        self._set_state(FichaState.PROCESSANDO, f"Etapa {posicao}/{self._steps_total}: {step.nome}")
        self.run_panel.log.append(
            "info", f"[{posicao}/{self._steps_total}] {step.nome}: {len(step.registros)} registro(s) "
                    f"({self._resumo_anos(step.registros)}).")
        # quiet: o resultado final depende do conteúdo do retorno, então é publicado por esta página.
        self.run_panel.execute(step.launch, args, task=step.nome, quiet=True)

        if self._step is step and not self.run_panel.is_running:
            # O processo não iniciou e nenhum "finished" foi emitido (o RunPanel já informou o erro).
            discard(step.retorno)
            step.retorno = None
            self._task = ""
            self._finish_ficha(FichaState.ERRO, f"Não foi possível iniciar o {step.nome}.", notify=False)
        elif self.run_panel.is_running:
            self.show_status("running", f"Etapa {posicao}/{self._steps_total}: {step.nome} em execução…")

    @staticmethod
    def _resumo_anos(registros: list[Registro], limite: int = 8) -> str:
        itens = [f"{r.matricula}: {r.inicio}" if r.inicio == r.fim else f"{r.matricula}: {r.inicio}-{r.fim}"
                 for r in registros[:limite]]
        if len(registros) > limite:
            itens.append(f"… +{len(registros) - limite}")
        return "; ".join(itens)

    def _on_running_changed(self, running: bool) -> None:
        self._busy = running
        self._sync_ui()

    def _on_run_finished(self, result: RunResult) -> None:
        task, self._task = self._task, ""
        if self._closing:
            return
        if task == _TASK_FICHA and self.btn_excel is not None:
            self._on_ficha_step_finished(result)
        elif task == _TASK_EXCEL:
            self._on_excel_item_finished(result)

    # ----------------------------------- etapa 1: retorno do AutoFicha / JMSFicha
    def _on_ficha_step_finished(self, result: RunResult) -> None:
        step, self._step = self._step, None
        nome = step.nome if step is not None else _NOME_ATUAL
        retorno = step.retorno if step is not None else None
        try:
            state, detail, pastas = self._avaliar_ficha(result, retorno, nome)
        finally:
            discard(retorno)  # o arquivo temporário não sobrevive ao processamento, nem a exceções
            if step is not None:
                step.retorno = None

        if state is FichaState.ERRO:
            # Falhou ou foi cancelada: as etapas seguintes não rodam e nada fica "concluído".
            if self._acc_pastas:
                detail += ("\nEtapas anteriores já salvaram fichas, mas o processamento NÃO foi concluído "
                           "e o Excel não será liberado.")
            self._finish_ficha(state, f"{nome}: {detail}", cancelled=result.status == "cancelled")
            return

        for pasta in pastas:
            if all(os.path.normcase(str(pasta)) != os.path.normcase(str(p)) for p in self._acc_pastas):
                self._acc_pastas.append(pasta)
        if state is FichaState.SEM_FICHAS:
            self.run_panel.log.append("info", f"{nome}: nenhuma ficha foi salva nesta etapa.")

        if self._pipeline:  # restam etapas: segue fora do slot do QProcess (evita reentrância)
            QTimer.singleShot(0, self._start_next_step)
            return
        if self._acc_pastas:
            self._finish_ficha(FichaState.PRONTO, "")
        else:
            self._finish_ficha(FichaState.SEM_FICHAS, "Nenhum script salvou fichas.")

    def _finish_ficha(self, state: FichaState, detail: str, cancelled: bool = False,
                      notify: bool = True) -> None:
        """Encerra a geração das fichas: consolida as pastas, atualiza o estado e informa no status."""
        self._pipeline = None
        self._step = None
        pastas = list(self._acc_pastas) if state is FichaState.PRONTO else []
        self._acc_pastas = []
        self._pastas = pastas
        self._pastas_origem = _ORIGEM_RETORNO if pastas else ""
        self._set_state(state, detail)
        log_ = self.run_panel.log.append
        if state is FichaState.PRONTO:
            log_("info", f"{plural(len(pastas), 'pasta recebeu', 'pastas receberam')} fichas. "
                         f"'{_EXCEL_TASK_NAME}' está disponível no topo da página.")
        elif detail:
            log_("err" if state is FichaState.ERRO else "info", detail)

        if not notify:
            return
        QApplication.alert(self.window())
        if state is FichaState.PRONTO:
            self.show_status(
                "ok", f"Processamento concluído: {plural(len(pastas), 'pasta recebeu', 'pastas receberam')} "
                      f"fichas. Use '{_EXCEL_TASK_NAME}' para gerar o Excel.")
        elif state is FichaState.SEM_FICHAS:
            self.show_status("warn", f"Nenhuma ficha gerada. {detail}", detail)
        elif cancelled:
            self.show_status("warn", detail or "Execução cancelada.", detail)
        else:
            self.show_status("error", f"Falha na automação: {detail} Veja o log (stderr).", detail)

    def _avaliar_ficha(self, result: RunResult, retorno: Path | None,
                       nome: str = _NOME_ATUAL) -> tuple[FichaState, str, list[Path]]:
        """Decide o estado a partir do código de saída E do JSON. Só devolve PRONTO com retorno válido."""
        parsed: FichaResult | None = None
        read_error = "O arquivo de retorno não foi criado."
        if retorno is not None:
            try:
                parsed = read_ficha_result(retorno)
            except FichaResultError as exc:
                read_error = str(exc)

        if parsed is not None:
            for falha in parsed.falhas:
                self.run_panel.log.append("err", f"Falha informada pelo {nome}: {falha}")

        if result.status == "cancelled":
            return FichaState.ERRO, "Execução cancelada pelo usuário.", []
        if result.status != "success":
            detail = result.message
            if parsed is not None and parsed.erro:
                detail += f"\n{nome}: {parsed.erro}"
            return FichaState.ERRO, detail, []
        if parsed is None:
            return FichaState.ERRO, (
                f"O {nome} terminou, mas o retorno é inválido; "
                f"o botão '{_EXCEL_TASK_NAME}' permanece bloqueado.\n{read_error}"), []
        if not parsed.sucesso:
            return FichaState.ERRO, parsed.erro or f"O {nome} informou falha no retorno.", []
        if not parsed.pastas:
            return FichaState.SEM_FICHAS, f"O {nome} terminou, mas nenhuma ficha foi salva.", []
        return FichaState.PRONTO, "", list(parsed.pastas)

    # --------------------------------------------- etapa 2: Gerar Excel das Fichas
    @guarded
    def _on_excel(self) -> None:
        if self._locked():
            return  # nunca duas execuções simultâneas neste módulo
        if self._pastas_origem == _ORIGEM_CAMPO:
            erro = self._sync_pasta(report=False)  # a pasta pode ter sido removida desde a seleção
            if erro:
                raise ValidationError(erro)
        if self._state not in EXCEL_ENABLED_STATES or not self._pastas:
            raise ValidationError("Selecione uma pasta válida ou execute o AutoFicha com sucesso "
                                  "(ao menos uma ficha salva) antes de gerar o Excel das fichas.")
        self._excel_launch = resolve_launch(self.ctx.settings, FICHA_EXCEL_KEY)
        self._batch = ExcelBatch(list(self._pastas))
        self._set_state(FichaState.GERANDO)
        self.run_panel.log.append(
            "info", f"Iniciando '{_EXCEL_TASK_NAME}' em {plural(len(self._pastas), 'pasta', 'pastas')}.")
        self._run_next_excel()

    def _run_next_excel(self) -> None:
        batch = self._batch
        if batch is None or self._closing:
            return
        try:
            self._advance_excel(batch)
        except Exception as exc:  # noqa: BLE001 - a fila nunca pode travar a interface
            log.exception("Erro inesperado na fila do Excel")
            self.run_panel.log.append("err", f"Erro inesperado: {exc}")
            self._end_batch(batch, forced_error=str(exc))

    def _advance_excel(self, batch: ExcelBatch) -> None:
        """Inicia a próxima pasta; falhas de validação/início passam direto para a seguinte."""
        while True:
            if batch.current is not None:
                return
            pasta = batch.begin_next()
            if pasta is None:
                self._end_batch(batch)
                return
            prefix = f"[{batch.position}/{batch.total}]"
            try:
                validate_directory(pasta, "Pasta das fichas")
            except ValidationError as exc:
                motivo = " ".join(str(exc).split())
                batch.finish_current(False, motivo)
                self.run_panel.log.append("err", f"{prefix} {motivo}")
                continue

            self.run_panel.log.append("info", f"{prefix} Gerando Excel: {pasta}")
            self._task = _TASK_EXCEL
            self.run_panel.execute(self._excel_launch, build_ficha_excel_args(pasta),
                                   _EXCEL_TASK_NAME, quiet=True)
            if batch.current is None:
                return  # um "finished" síncrono já tratou e agendou a próxima
            if self.run_panel.is_running:
                self.show_status("running", f"{prefix} Gerando Excel: {pasta}…")
                return  # segue; o "finished" chamará _on_excel_item_finished
            self._task = ""
            batch.finish_current(False, "Não foi possível iniciar a automação.")
            self.run_panel.log.append("err", f"{prefix} Não foi possível iniciar a automação: {pasta}")

    def _on_excel_item_finished(self, result: RunResult) -> None:
        batch = self._batch
        if batch is None or batch.current is None:
            return
        pasta = batch.current
        prefix = f"[{batch.position}/{batch.total}]"
        if result.status == "success":
            batch.finish_current(True)
            self.run_panel.log.append("ok", f"{prefix} Excel gerado: {pasta}")
        else:
            motivo = result.message
            batch.finish_current(False, motivo)
            self.run_panel.log.append("err", f"{prefix} Falha: {pasta} — {motivo}")
            if result.status == "cancelled":
                batch.cancel()  # o usuário pediu para parar: as pastas restantes não são iniciadas
        # Adiado para fora do slot do QProcess: evita reentrância ao iniciar o próximo processo.
        QTimer.singleShot(0, self._run_next_excel)

    def _end_batch(self, batch: ExcelBatch, forced_error: str = "") -> None:
        self._batch = None
        self._excel_launch = None
        state = FichaState.ERRO if forced_error else batch.final_state()
        summary = batch.summary()
        if forced_error:
            summary += f"\nErro inesperado: {forced_error}"
        self._set_state(state, summary)
        self.run_panel.log.append("ok" if state is FichaState.CONCLUIDO else "err",
                                  "Resumo — " + summary.replace("\n", " | "))
        details = batch.failure_details()
        if details:
            self.run_panel.log.append("err", details)
        QApplication.alert(self.window())
        full = summary + (("\n" + details) if details else "")
        ok, falhas, total = len(batch.sucessos), len(batch.falhas), batch.total
        if state is FichaState.CONCLUIDO:
            self.show_status("ok", f"Excel das fichas gerado com sucesso ({plural(ok, 'pasta', 'pastas')}).", full)
        elif state is FichaState.PARCIAL:
            self.show_status(
                "warn", f"Concluído parcialmente: {ok} de {total} pasta(s) com sucesso; "
                        f"{falhas} falha(s). Veja o log.", full)
        else:
            extra = f" {forced_error}" if forced_error else ""
            self.show_status(
                "error", f"Falha ao gerar o Excel das fichas: {falhas} falha(s) em {total} pasta(s).{extra} "
                         "Veja o log.", full)

    # ---------------------------------------------------------------- estado/UI
    def _set_state(self, state: FichaState, detail: str = "") -> None:
        self._state = state
        self._state_detail = detail
        self._sync_ui()

    def _sync_ui(self) -> None:
        """Reflete estado + execução na interface (campos, chip e botão do Excel)."""
        locked = self._locked()
        self.inputs.setEnabled(not locked)
        self.sel_pasta.setEnabled(not locked)
        if self.btn_excel is None or self.lbl_estado is None:
            return
        self.lbl_estado.setText(self._state.label)
        set_prop(self.lbl_estado, "state", self._state.chip)
        self.lbl_estado.setToolTip(self._state_detail)
        self.btn_excel.setEnabled(not locked and self._state in EXCEL_ENABLED_STATES and bool(self._pastas))
        if locked:
            tip = "Aguarde o término da execução em andamento."
        elif self._pastas and self._state in EXCEL_ENABLED_STATES:
            tip = f"Gera o Excel em {plural(len(self._pastas), 'pasta', 'pastas')}."
        else:
            tip = "Selecione uma pasta válida ou execute o AutoFicha com ao menos uma ficha salva."
        self.btn_excel.setToolTip(tip)
