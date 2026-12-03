"""Página compartilhada por Ficha e Faltas (matrícula + anos).

Os dois módulos usam a mesma estrutura; só mudam o ``ModuleSpec`` (título, texto do botão
e script de destino).

Barra superior: cabeçalho, status (``StatusLabel``) e, na Ficha, o campo "Pasta específica"
(``--pasta``) junto dos botões "Abrir pasta", "Consolidar pastas", "Gerar Excel das Fichas" e
"Abrir Excel", e do campo "Saída" (caminhos de onde os arquivos foram gravados). Escolher/digitar
uma pasta válida libera o botão do Excel na hora, usando exatamente essa pasta; sem pasta ou com
pasta inválida o botão fica bloqueado e o motivo aparece no status.

Quando ``spec.export_excel`` é verdadeiro (Ficha), o AutoFicha recebe ``--retorno <json>``
e informa em quais pastas salvou fichas; ao terminar com sucesso, essas pastas passam a ser
as usadas pelo botão. O FichaPDFToExcel roda UMA VEZ POR PASTA, em fila, no mesmo painel de
execução; a falha de uma pasta não interrompe as demais.

Na Ficha, os registros são divididos por ano (``routing.py``): 2009 em diante vai ao
AutoFicha e 2008 e anteriores ao JMSFicha, em sequência (JMSFicha primeiro). Se qualquer
etapa falhar, a geração NÃO é concluída e o botão do Excel permanece bloqueado.

A tabela "Registros que serão enviados" é a ÚNICA fonte dos registros: a entrada manual
(matrículas x período) e a planilha apenas ALIMENTAM essa tabela, que é editável nas células,
permite excluir linhas selecionadas e limpar tudo. A tabela da planilha é só de leitura.
Ao iniciar, uma cópia imutável e revalidada da tabela é enviada aos scripts.

Retornos (``--retorno``) do AutoFicha e do JMSFicha são lidos independentemente do código de
saída (ver ``ficha_flow.avaliar_execucao``): pastas válidas de execuções parciais são aproveitadas.
O botão "Consolidar pastas" reúne os arquivos das pastas retornadas em uma delas.

Saída (ver ``saida.py``):

* "Abrir Excel": habilitado só quando a geração do Excel terminou e o arquivo foi localizado
  (``.xlsx``/``.xlsm`` novo ou alterado na pasta, comparando com uma fotografia tirada antes de
  cada pasta). Nova execução (fichas ou Excel) descarta o resultado anterior; falha não libera;
  após consolidar, os caminhos acompanham os arquivos movidos.
* "Consolidar pastas": só com 2+ pastas válidas retornadas pela execução; desabilitado durante
  a consolidação e recalculado depois (pastas restantes).
* "Abrir pasta": 1 pasta abre no Explorer; 2+ abrem em janelas separadas, em colunas lado a lado
  (ctypes, sem dependências), em uma thread para não travar a interface. Pastas inválidas são
  informadas e as demais são abertas normalmente.
* A habilitação dos três botões vem de ``saida.estado_botoes`` e é recalculada em ``_sync_ui``.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import threading
from collections import deque
from pathlib import Path

from PySide6.QtCore import QRegularExpression, Qt, QTimer, Signal
from PySide6.QtGui import QRegularExpressionValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from .. import saida
from ..commands import build_autoficha_args, build_ficha_excel_args, build_registros_args
from ..consolidacao import ConsolidacaoError, consolidar
from ..config import ModuleSpec
from ..ficha_flow import (
    EXCEL_ENABLED_STATES,
    AvaliacaoFicha,
    ExcelBatch,
    FichaState,
    FichaStep,
    avaliar_execucao,
)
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
    editar_registro,
    gerar_registros,
    mesclar_importacao,
    validar_registros,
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
from .dialogs import choose_folder, confirm
from .run_panel import RunPanel
from .styles import PALETTE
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

_NOME_LEGADO = "JMSFicha"   # anos < ANO_CORTE

_ORIGEM_CAMPO = "campo"      # pastas vêm do campo "Pasta específica"
_ORIGEM_RETORNO = "retorno"  # pastas vêm do retorno do AutoFicha/JMSFicha

_VAZIO_INICIAL = "Nenhuma pasta de saída ainda. Os caminhos aparecem aqui ao final da execução."
_VAZIO_SEM_PASTAS = "Nenhuma pasta retornada pela execução."
_SAIDA_LINHAS_MAX = 4        # acima disso a caixa de saída rola


def _reg_row(r: Registro) -> tuple:
    return (r.matricula, r.inicio, r.fim)


class RegistrosPage(ModulePage):
    pastasAbertas = Signal(object)  # (ResultadoAbertura, pastas inválidas); emitido da thread de abertura

    def __init__(self, spec: ModuleSpec, ctx: AppContext, parent: QWidget | None = None) -> None:
        super().__init__(spec, ctx, parent)
        self._flow = spec.flow                 # textos/parâmetros do fluxo gerar -> Excel
        self._excel_name = self._flow.excel_task
        self._planilha_atual = ""

        # --- estado da etapa "Gerar Excel das Fichas" (só usado quando spec.export_excel)
        self.btn_excel: QPushButton | None = None
        self.btn_consolidar: QPushButton | None = None
        self.btn_abrir_excel: QPushButton | None = None
        self.btn_abrir_pasta: QPushButton | None = None
        self.txt_saida: QPlainTextEdit | None = None
        self.lbl_estado: QLabel | None = None
        self._consolidando = False             # movimentação de arquivos em curso
        self._abrindo_pastas = False           # abertura/organização das janelas do Explorer em curso
        self._parciais: list[str] = []         # avisos das etapas que terminaram parcialmente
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
        self._excels: list[Path] = []          # Excel gerado pela execução atual (e ainda disponível)
        self._excel_antes: dict[str, saida.ArquivoInfo] = {}  # fotografia da pasta em processamento
        self._saida_titulo = ""                # rótulo do feedback de saída
        self._saida_vazio = _VAZIO_INICIAL     # texto do feedback quando não há pastas

        # --- dados
        # m_registros ("Registros que serão enviados") é a fonte definitiva e é editável;
        # m_importados só espelha a última planilha (somente leitura).
        self.m_registros = ItemTableModel(_REG_HEADERS, _reg_row, key=lambda r: r.chave,
                                          editable_columns=(0, 1, 2), setter=editar_registro)
        self.m_importados = ItemTableModel(_REG_HEADERS, _reg_row, key=lambda r: r.chave)

        self._build_ui()

        self.m_registros.changed.connect(self._refresh_resumo)
        self.run_panel.startRequested.connect(self._on_start)
        self.run_panel.runningChanged.connect(self._on_running_changed)
        self.run_panel.finished.connect(self._on_run_finished)
        self.run_panel.statusMessage.connect(self.show_status)
        self.pastasAbertas.connect(self._on_pastas_abertas)
        if self.btn_excel is not None:
            # Digitar ou escolher uma pasta atualiza o botão imediatamente (sem confirmação extra).
            self.sel_pasta.edit.textChanged.connect(lambda _t: self._sync_pasta(report=False))
            self.sel_pasta.pathChanged.connect(lambda _p: self._sync_pasta(report=True))
        self._refresh_resumo()
        self._sync_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.sel_pasta = PathSelector(
            self.ctx.settings, f"{self.spec.key}_pasta", "dir",
            "Nenhuma pasta selecionada" if not self.spec.export_excel
            else (f"Selecione a pasta (--pasta) para liberar '{self._excel_name}'" if self._flow.pasta_libera_excel
                  else "Opcional: pasta específica (--pasta)"),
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
        right_col.addWidget(self._card_registros(), 2)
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
        """Barra superior. Na Ficha: estado, botões de pasta/Excel, campo da pasta (--pasta) e saída."""
        actions: list[QWidget] = []
        extra: list[QHBoxLayout] = []
        if self.spec.export_excel:
            self.lbl_estado = QLabel()
            self.lbl_estado.setObjectName("chip")
            self.btn_abrir_pasta = make_button("Abrir pasta", "folder")
            self.btn_abrir_pasta.setEnabled(False)
            self.btn_abrir_pasta.clicked.connect(self._on_abrir_pasta)
            self.btn_excel = make_button(self._excel_name, "sheet")
            self.btn_excel.setEnabled(False)  # habilitado só com uma pasta válida
            self.btn_excel.clicked.connect(self._on_excel)
            self.btn_abrir_excel = make_button("Abrir Excel", "file")
            self.btn_abrir_excel.setEnabled(False)  # habilitado só com um Excel gerado e disponível
            self.btn_abrir_excel.clicked.connect(self._on_abrir_excel)
            self.btn_consolidar = make_button(
                "Consolidar pastas", "folder",
                tooltip="Reúne em uma das pastas retornadas os arquivos das demais.")
            self.btn_consolidar.setEnabled(False)
            self.btn_consolidar.clicked.connect(self._on_consolidar)
            actions = [self.lbl_estado, self.btn_abrir_pasta, self.btn_consolidar,
                       self.btn_excel, self.btn_abrir_excel]

            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            label = QLabel("PASTA ESPECÍFICA")
            label.setObjectName("sectionLabel")
            label.setToolTip("Enviada ao script em --pasta. O botão do Excel usa exatamente esta pasta."
                             if self._flow.pasta_libera_excel else "Enviada ao script em --pasta (opcional).")
            row.addWidget(label)
            row.addWidget(self.sel_pasta, 1)
            extra.append(row)

            extra.append(self._saida_row())
        return self.make_toolbar(actions, extra)

    def _saida_row(self) -> QHBoxLayout:
        """Campo de feedback com os caminhos de saída (somente leitura, rola se for extenso)."""
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(10)
        label = QLabel("SAÍDA")
        label.setObjectName("sectionLabel")
        label.setToolTip("Onde os arquivos foram gravados ao final da execução.")
        label.setFixedWidth(label.sizeHint().width())
        self.txt_saida = QPlainTextEdit()
        self.txt_saida.setObjectName("saidaView")
        self.txt_saida.setReadOnly(True)
        self.txt_saida.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.txt_saida.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.txt_saida.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.txt_saida.setStyleSheet(
            "QPlainTextEdit#saidaView {"
            f" background: {PALETTE['row_alt']}; color: {PALETTE['text']};"
            f" border: 1px solid {PALETTE['border_strong']}; border-radius: 6px; padding: 2px 6px; }}")
        row.addWidget(label, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.txt_saida, 1)
        return row

    @staticmethod
    def _section_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionLabel")
        return label

    def _card_entrada(self) -> Card:
        card = Card("Matrícula e período",
                    "Matrícula aceita 1234 ou 1.234 (várias separadas por vírgula). Ano final em "
                    "branco = ano único. Cada matrícula × período vira uma linha em “Registros que "
                    "serão enviados”, onde tudo pode ser revisado e editado.", "plus")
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

        btn = make_button("Adicionar registros", "plus", "primary")
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(btn)
        card.add(row)

        btn.clicked.connect(self._add_entrada)
        for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
            edit.returnPressed.connect(self._add_entrada)
            edit.textChanged.connect(lambda _t, e=edit: set_prop(e, "invalid", False))
        return card

    def _card_planilha(self) -> Card:
        card = Card("Planilha Excel",
                    "Colunas lidas: Matrícula, Data inicial e Data final. Esta tabela é somente "
                    "leitura: os registros importados entram em “Registros que serão enviados”, "
                    "onde podem ser revisados e editados.",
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
        self.t_importados = DataTable("Os registros da planilha aparecerão aqui.")
        self.t_importados.setModel(self.m_importados)  # sem edição: modelo sem colunas editáveis
        self.t_importados.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        card.add(self.t_importados)
        self.sel_planilha.pathChanged.connect(self._on_planilha)
        return card

    def _card_pasta(self) -> Card:
        card = Card("Pasta específica", "Opcional. Enviada ao script no argumento --pasta.", "folder")
        card.add(self.sel_pasta)
        return card

    def _card_registros(self) -> Card:
        card = Card("Registros que serão enviados",
                    "Fonte definitiva do que os scripts recebem: matrículas × períodos digitados e "
                    "linhas da planilha, sem duplicatas. Dois cliques (ou F2) editam a célula; "
                    "selecione linhas para excluí-las.", "file")
        self.t_registros = ManagedTable(
            self.m_registros, ("registro", "registros"),
            "Adicione matrículas e anos, ou importe uma planilha.",
            remove_text="Excluir selecionadas", clear_text="Limpar tabela")
        self.t_registros.messageRaised.connect(self.show_status)
        card.add(self.t_registros, 1)
        self.lbl_consolidado = QLabel("")
        self.lbl_consolidado.setObjectName("muted")
        self.lbl_consolidado.setWordWrap(True)
        card.add(self.lbl_consolidado)
        return card

    # ------------------------------------------------------- entrada manual
    @guarded
    def _add_entrada(self) -> None:
        """Gera matrículas × período direto na tabela de registros (tudo é validado antes de adicionar)."""
        for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
            set_prop(edit, "invalid", False)
        texto_mat = self.ed_matricula.text().strip()
        ini, fim = self.ed_inicio.text().strip(), self.ed_fim.text().strip()
        if not texto_mat:
            set_prop(self.ed_matricula, "invalid", True)
            raise ValidationError("Informe ao menos uma matrícula.")
        try:
            matriculas = parse_matriculas(texto_mat)
        except ValidationError:
            set_prop(self.ed_matricula, "invalid", True)
            raise
        try:
            periodo = Periodo(*parse_period(ini, fim))
        except ValidationError:
            set_prop(self.ed_inicio if not ini or not fim else self.ed_fim, "invalid", True)
            raise

        novos, repetidos = self.m_registros.add_many(gerar_registros(matriculas, periodo))
        rotulo = str(periodo.inicio) if periodo.inicio == periodo.fim else f"{periodo.inicio} a {periodo.fim}"
        if novos == 0:
            for edit in (self.ed_matricula, self.ed_inicio, self.ed_fim):
                set_prop(edit, "invalid", True)
            raise ValidationError(f"Nada foi adicionado: o(s) registro(s) com o período {rotulo} já existe(m).")
        msg = f"{plural(novos, 'registro adicionado', 'registros adicionados')} (período {rotulo})."
        if repetidos:
            msg += f" {repetidos} já existente(s) ignorado(s)."
        self.show_status("ok", msg)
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
                "Deseja substituí-los pelos da nova planilha? Linhas importadas ainda intactas serão "
                "trocadas; linhas editadas ou digitadas manualmente em “Registros que serão enviados” "
                "são preservadas.",
                "Substituir"):
            self.sel_planilha.set_path(previous)
            self.show_status("warn", "Importação cancelada: os registros atuais (e suas edições) foram mantidos.")
            return

        self._planilha_atual = path
        # Mescla na tabela de envio sem tocar em linhas manuais/editadas e sem duplicar.
        mescla = mesclar_importacao(self.m_registros.items(), self.m_importados.items(), result.registros)
        self.m_importados.set_items(result.registros)
        self.m_registros.set_items(mescla.registros)
        info = (f"{plural(len(result.registros), 'registro carregado', 'registros carregados')} "
                f"da aba '{result.planilha}'; {mescla.adicionados} adicionado(s) a “Registros que serão enviados”.")
        if mescla.removidos:
            info += f" {mescla.removidos} da planilha anterior substituído(s)."
        if mescla.ignorados:
            info += (f" {mescla.ignorados} linha(s) já editada(s) ou excluída(s) antes não foi(ram) "
                     "readicionada(s).")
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

    # ------------------------------------------------------------ registros atuais
    def registros_atuais(self) -> tuple[Registro, ...]:
        """Cópia imutável e revalidada da tabela "Registros que serão enviados" (levanta ValidationError)."""
        return validar_registros(self.m_registros.items())

    def _refresh_resumo(self) -> None:
        total = len(self.m_registros)
        self.lbl_consolidado.setText(
            f"{plural(total, 'registro será enviado', 'registros serão enviados')} ao script." if total else "")

    # ----------------------------------------------------------------- ciclo de vida
    def _locked(self) -> bool:
        return (self._busy or self._consolidando or self._batch is not None
                or self._pipeline is not None)

    def _gerando_ficha(self) -> bool:
        """AutoFicha/JMSFicha em andamento (inclui o intervalo entre duas etapas)."""
        return (self._batch is None
                and (self._pipeline is not None or self._step is not None or self._task == _TASK_FICHA))

    @property
    def is_running(self) -> bool:
        # Também vale entre duas pastas da fila, quando nenhum processo está ativo.
        return super().is_running or self._batch is not None or self._pipeline is not None or self._consolidando

    def shutdown(self) -> None:
        self._closing = True
        self._batch = None
        self._pipeline = None
        if self._step is not None:
            discard(self._step.retorno)
            self._step = None
        super().shutdown()

    # ------------------------------------------------- pastas e feedback de saída
    def _definir_pastas(self, pastas: list[Path], origem: str, titulo: str = "",
                        vazio: str = _VAZIO_INICIAL) -> None:
        """Troca as pastas de saída. Se mudarem, o Excel anterior deixa de valer (era de outras pastas)."""
        antes = tuple(saida.chave(p) for p in self._pastas)
        depois = tuple(saida.chave(p) for p in pastas)
        if antes != depois:
            self._excels = []
        self._pastas = list(pastas)
        self._pastas_origem = origem
        self._saida_titulo = titulo
        self._saida_vazio = vazio

    def _refresh_saida(self) -> None:
        """Atualiza o campo "Saída" a partir do estado atual (nunca mostra caminhos de execuções antigas)."""
        if self.txt_saida is None:
            return
        if self._gerando_ficha():
            linhas = ["Processando as fichas… os caminhos aparecerão ao final da execução."]
        else:
            linhas = saida.formatar_saida(self._saida_titulo, self._pastas, self._excels, self._saida_vazio)
        texto = "\n".join(linhas)
        if self.txt_saida.toPlainText() != texto:
            self.txt_saida.setPlainText(texto)
        self.txt_saida.setToolTip(texto)
        altura = min(len(linhas), _SAIDA_LINHAS_MAX) * self.txt_saida.fontMetrics().lineSpacing() + 20
        self.txt_saida.setFixedHeight(altura)

    # ------------------------------------------------- pasta específica (--pasta)
    def _sync_pasta(self, report: bool = True) -> str:
        """Sincroniza o botão do Excel com o campo da pasta. Devolve ``""`` ou a mensagem de erro.

        Campo preenchido é a fonte da verdade: pasta válida libera o botão com exatamente essa
        pasta; inválida bloqueia. Campo vazio só descarta o que veio do próprio campo (o retorno
        de uma execução do AutoFicha continua valendo).
        """
        if self.btn_excel is None or self._locked() or not self._flow.pasta_libera_excel:
            return ""
        texto = self.sel_pasta.path()
        if not texto:
            if self._pastas_origem == _ORIGEM_CAMPO:
                self._definir_pastas([], "")
                self._set_state(FichaState.AGUARDANDO)
            return ""
        try:
            pasta = validate_directory(texto, "Pasta específica").resolve()
        except ValidationError as exc:
            self._definir_pastas([], "", vazio=f"Pasta específica inválida: {' '.join(str(exc).split())}")
            self._set_state(FichaState.AGUARDANDO)
            if report:
                self.show_status("error", f"{exc} '{self._excel_name}' bloqueado.", str(exc))
            return str(exc)
        self._definir_pastas([pasta], _ORIGEM_CAMPO, "Pasta selecionada")
        self._set_state(FichaState.PRONTO, f"Pasta selecionada:\n{pasta}")
        if report:
            self.show_status("ok", f"Pasta válida: {pasta}. '{self._excel_name}' liberado.")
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
            "info", f"Pasta recebida em --pasta: {self._pastas[0]}. '{self._excel_name}' liberado para esta pasta.")
        return ""

    # ----------------------------------------------------------------- execução
    @guarded
    def _on_start(self) -> None:
        if self._locked():
            raise ValidationError("Há uma execução em andamento neste módulo. Aguarde o término.")
        registros = list(self.registros_atuais())  # cópia validada, tirada AGORA da tabela
        pasta_txt = self.sel_pasta.path()
        pasta = validate_directory(pasta_txt, "Pasta específica") if pasta_txt else None

        # No modo direto, o AutoFaltas usa a pasta da planilha como destino quando
        # ela contém vários servidores. Como aqui enviamos os dados via --registros
        # (JSON), esse padrão precisa ser reproduzido explicitamente.
        if pasta is None and self.spec.key == "faltas" and self._planilha_atual:
            pasta = Path(self._planilha_atual).parent

        # Valida todos os scripts necessários ANTES de iniciar qualquer um.
        steps = self._planejar_fichas(registros, pasta)
        # Nova execução descarta o resultado anterior (pastas, Excel e caminhos) e bloqueia os
        # botões até um novo retorno válido.
        self._excels = []
        self._definir_pastas([], "")
        self._acc_pastas = []
        self._parciais = []
        self._steps_total = len(steps)
        self._pipeline = deque(steps)
        self.run_panel.log.append(
            "info", f"Iniciando '{self.spec.title}' com {len(registros)} registro(s) em "
                    f"{plural(len(steps), 'etapa', 'etapas')}.")
        self._start_next_step()

    def _planejar_fichas(self, registros: list[Registro], pasta: Path | None) -> list[FichaStep]:
        """Divide os registros por ano e monta as etapas (só as que têm registros), JMSFicha primeiro."""
        chave_legado = self.spec.legacy_script_key
        if chave_legado is None:
            divididos = None
            partes = [(self._flow.producer, self.spec.key, registros)]
        else:
            divididos = dividir_por_ano(registros)
            partes = [(_NOME_LEGADO, chave_legado, list(divididos.legado)),
                      (self._flow.producer, self.spec.key, list(divididos.atual))]

        steps: list[FichaStep] = []
        servidores: Path | None = None
        for nome, chave, regs in partes:
            if not regs:
                continue
            if chave == self.spec.legacy_script_key or (chave == self.spec.key and self._flow.needs_servidores):
                servidores = validate_directory(self.ctx.get_servidores(), "Diretório padrão (Servidores)")
            try:
                launch = resolve_launch(self.ctx.settings, chave)
            except ValidationError as exc:
                raise ValidationError(f"{nome}: {exc}") from exc
            steps.append(FichaStep(nome, chave, regs, launch, servidores, pasta))

        if divididos is not None:
            self.run_panel.log.append(
                "info", f"Divisão por ano (corte em {ANO_CORTE}): "
                        f"{_NOME_LEGADO} ({ANO_CORTE - 1} e anteriores) = {len(divididos.legado)} registro(s); "
                        f"{self._flow.producer} ({ANO_CORTE} em diante) = {len(divididos.atual)} registro(s).")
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

        if step.key == self.spec.key and not self._flow.needs_servidores:
            args = build_autoficha_args(step.registros, step.retorno, step.pasta)
        else:
            if step.servidores is None:
                raise ValidationError(f"Diretório padrão (Servidores) não definido para o {step.nome}.")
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
        if task == _TASK_FICHA:
            self._on_ficha_step_finished(result)
        elif task == _TASK_EXCEL:
            self._on_excel_item_finished(result)

    # ----------------------------------- etapa 1: retorno do AutoFicha / JMSFicha
    def _on_ficha_step_finished(self, result: RunResult) -> None:
        step, self._step = self._step, None
        nome = step.nome if step is not None else self._flow.producer
        retorno = step.retorno if step is not None else None
        try:
            ava = self._avaliar_ficha(result, retorno, nome)
        finally:
            discard(retorno)  # o arquivo temporário não sobrevive ao processamento, nem a exceções
            if step is not None:
                step.retorno = None

        if ava.state is FichaState.ERRO:
            # Falhou sem retorno aproveitável, ou foi cancelada: as etapas seguintes não rodam.
            detail = ava.detail
            if self._acc_pastas:
                detail += ("\nEtapas anteriores já salvaram fichas, mas o processamento NÃO foi concluído "
                           "e o Excel não será liberado.")
            self._finish_ficha(FichaState.ERRO, f"{nome}: {detail}", cancelled=result.status == "cancelled")
            return

        for pasta in ava.pastas:
            if all(os.path.normcase(str(pasta)) != os.path.normcase(str(p)) for p in self._acc_pastas):
                self._acc_pastas.append(pasta)
        if ava.state is FichaState.SEM_FICHAS:
            self.run_panel.log.append("info", f"{nome}: nenhuma ficha foi salva nesta etapa.")
        elif ava.parcial:
            self._parciais.append(f"{nome}: {ava.detail}")
            self.run_panel.log.append(
                "err", f"{nome}: resultado parcial; {plural(len(ava.pastas), 'pasta aproveitada', 'pastas aproveitadas')}. "
                       f"{ava.detail}")

        if self._pipeline:  # restam etapas: segue fora do slot do QProcess (evita reentrância)
            QTimer.singleShot(0, self._start_next_step)
            return
        if self._acc_pastas:
            if self._parciais:
                self._finish_ficha(FichaState.PARCIAL, "\n".join(self._parciais))
            else:
                self._finish_ficha(FichaState.PRONTO, "")
        else:
            self._finish_ficha(FichaState.SEM_FICHAS, self._flow.sem_pastas)

    def _finish_ficha(self, state: FichaState, detail: str, cancelled: bool = False,
                      notify: bool = True) -> None:
        """Encerra a geração das fichas: consolida as pastas, atualiza o estado e informa no status."""
        self._pipeline = None
        self._step = None
        if self._flow.lenient_return and state in (FichaState.PRONTO, FichaState.PARCIAL):
            validas, invalidas = saida.classificar_pastas(self._acc_pastas)
            for pasta_inv, motivo in invalidas:
                self.run_panel.log.append("err", f"Pasta ignorada: {pasta_inv} — {motivo}")
            self._acc_pastas = validas
            if not validas:
                state = FichaState.ERRO
                detail = ("Nenhuma das pastas retornadas existe ou está acessível; "
                          "não há pastas para converter.")
        pastas = list(self._acc_pastas) if state in (FichaState.PRONTO, FichaState.PARCIAL) else []
        self._acc_pastas = []
        self._parciais = []
        self._excels = []  # o Excel de uma execução anterior nunca vale para este resultado
        self._definir_pastas(pastas, _ORIGEM_RETORNO if pastas else "",
                             f"{self._flow.item_pl.capitalize()} salvas em", _VAZIO_SEM_PASTAS)
        self._set_state(state, detail)
        log_ = self.run_panel.log.append
        if state in (FichaState.PRONTO, FichaState.PARCIAL):
            log_("info", f"{plural(len(pastas), 'pasta recebeu', 'pastas receberam')} {self._flow.item_pl}. "
                         f"'Consolidar pastas' e '{self._excel_name}' estão disponíveis no topo da página.")
        elif detail:
            log_("err" if state is FichaState.ERRO else "info", detail)

        if not notify:
            return
        QApplication.alert(self.window())
        if state is FichaState.PARCIAL:
            self.show_status(
                "warn", f"Concluído parcialmente: {plural(len(pastas), 'pasta recebeu', 'pastas receberam')} "
                        f"{self._flow.item_pl}, com falhas. Veja o log. As pastas válidas foram aproveitadas.", detail)
        elif state is FichaState.PRONTO:
            self.show_status(
                "ok", f"Processamento concluído: {plural(len(pastas), 'pasta recebeu', 'pastas receberam')} "
                      f"{self._flow.item_pl}. Use '{self._excel_name}' para gerar o Excel.")
        elif state is FichaState.SEM_FICHAS:
            self.show_status("warn", f"{self._flow.sem_status} {detail}", detail)
        elif cancelled:
            self.show_status("warn", detail or "Execução cancelada.", detail)
        else:
            self.show_status("error", f"Falha na automação: {detail} Veja o log (stderr).", detail)

    def _avaliar_ficha(self, result: RunResult, retorno: Path | None,
                       nome: str = "AutoFicha") -> AvaliacaoFicha:
        """Lê o JSON (sempre, independente do código de saída) e delega a decisão a ``avaliar_execucao``."""
        parsed: FichaResult | None = None
        read_error = "O arquivo de retorno não foi criado."
        if retorno is not None:
            try:
                parsed = read_ficha_result(retorno, nome=nome, exigir_status=not self._flow.lenient_return)
            except FichaResultError as exc:
                read_error = str(exc)
        if parsed is not None:
            for falha in parsed.falhas:
                self.run_panel.log.append("err", f"Falha informada pelo {nome}: {falha}")
            if result.status == "cancelled" and parsed.pastas:
                self.run_panel.log.append(
                    "info", f"{nome}: pastas com fichas salvas antes do cancelamento: "
                            + "; ".join(str(p) for p in parsed.pastas))
        return avaliar_execucao(result.status, result.message, parsed, read_error, nome)

    # ------------------------------------------------ Consolidar pastas retornadas
    @guarded
    def _on_consolidar(self) -> None:
        if self._locked():
            return
        if self._pastas_origem != _ORIGEM_RETORNO or not self._pastas:
            raise ValidationError("Não há pastas retornadas por uma execução válida para consolidar.")
        pastas, invalidas = saida.classificar_pastas(self._pastas)  # só pastas válidas
        for pasta, motivo in invalidas:
            self.run_panel.log.append("err", f"Pasta ignorada na consolidação: {pasta} — {motivo}")
        if len(pastas) < 2:
            self._sync_ui()
            raise ValidationError("Consolidar exige duas ou mais pastas válidas retornadas pela execução.")
        destino = choose_folder(self, pastas)
        if destino is None:
            self.show_status("warn", "Consolidação cancelada. Nenhum arquivo foi alterado.")
            return
        outras = [p for p in pastas if os.path.normcase(str(p)) != os.path.normcase(str(destino))]
        if not confirm(
                self, "Consolidar arquivos",
                f"Pasta de destino escolhida:\n{destino}\n\n"
                + (f"Os arquivos de {plural(len(outras), 'outra pasta', 'outras pastas')} serão MOVIDOS para ela. "
                   "Nada será sobrescrito e nenhuma pasta será excluída."
                   if outras else "Só há uma pasta: nenhum arquivo será movido."),
                "Consolidar"):
            self.show_status("warn", "Consolidação cancelada. Nenhum arquivo foi alterado.")
            return

        self._consolidando = True
        self._sync_ui()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            resultado = consolidar(destino, pastas)
        except ConsolidacaoError as exc:
            raise ValidationError(f"Consolidação não realizada: {exc}") from exc
        finally:
            QApplication.restoreOverrideCursor()
            self._consolidando = False
            self._sync_ui()

        # Os caminhos passam a refletir a nova localização: o destino mais as origens que ainda têm
        # arquivos não movidos. O Excel já gerado acompanha os arquivos movidos.
        self._excels = saida.remapear_arquivos(
            self._excels, [(m.origem, m.destino) for m in resultado.movidos])
        self._pastas = saida.unicas([resultado.destino, *resultado.pastas_restantes])
        self._saida_titulo = "Após a consolidação, os arquivos estão em"
        self._sync_ui()
        resumo = resultado.resumo()
        self.run_panel.log.append("info", f"Consolidação em {destino}")
        for falha in resultado.falhas:
            self.run_panel.log.append("err", f"Não movido: {falha.arquivo} (origem: {falha.pasta_origem}) — {falha.motivo}")
        for pasta, motivo in resultado.pastas_inacessiveis:
            self.run_panel.log.append("err", f"Pasta não lida: {pasta} — {motivo}")
        for mov in resultado.renomeados:
            self.run_panel.log.append("info", f"Nome já existia no destino; movido como: {mov.destino.name} (origem: {mov.origem})")
        self.run_panel.log.append("ok" if not resultado.falhas and not resultado.pastas_inacessiveis else "err",
                                  "Resumo — " + resumo.replace("\n", " | "))
        QApplication.alert(self.window())
        completo = resumo + (("\n" + resultado.detalhes()) if resultado.detalhes() else "")
        if resultado.falhas or resultado.pastas_inacessiveis:
            self.show_status(
                "warn", f"Consolidação concluída com falhas: {len(resultado.movidos)} movido(s), "
                        f"{len(resultado.falhas)} não movido(s). Veja o log.", completo)
        else:
            self.show_status(
                "ok", f"Consolidação concluída: {len(resultado.movidos)} de {resultado.encontrados} "
                      f"arquivo(s) movido(s) para {destino}.", completo)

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
            raise ValidationError(f"Selecione uma pasta válida ou execute o {self._flow.producer} com sucesso "
                                  "(ao menos uma ficha salva) antes de gerar o Excel das fichas.")
        launch = resolve_launch(self.ctx.settings, self._flow.excel_key)
        if self._flow.excel_cwd_root:  # o conversor roda na raiz do projeto (pasta acima de src)
            raiz = launch.script.parent.parent if launch.script.parent.name.lower() == "src" else launch.script.parent
            launch = dataclasses.replace(launch, cwd=raiz)
        self._excel_launch = launch
        self._excels = []  # nova geração: o Excel anterior não pode ser aberto como se fosse o novo
        self._batch = ExcelBatch(list(self._pastas), origem=self._flow.producer, titulo=self._flow.summary_title)
        self._set_state(FichaState.GERANDO)
        self.run_panel.log.append(
            "info", f"Iniciando '{self._excel_name}' em {plural(len(self._pastas), 'pasta', 'pastas')}.")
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
            self._excel_antes = saida.snapshot_excels(pasta)  # para identificar o que será gerado
            self._task = _TASK_EXCEL
            self.run_panel.execute(self._excel_launch, build_ficha_excel_args(pasta),
                                   self._excel_name, quiet=True)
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
            gerados = saida.detectar_gerados(self._excel_antes, pasta)
            self._excels = saida.unicas([*self._excels, *gerados])
            for arquivo in gerados:
                self.run_panel.log.append("ok", f"{prefix} Arquivo: {arquivo}")
            if not gerados:
                self.run_panel.log.append(
                    "err", f"{prefix} Nenhum .xlsx/.xlsm novo ou alterado foi encontrado em {pasta}; "
                           "o script pode ter salvo em outro local.")
            self._sync_ui()
        else:
            motivo = result.message
            batch.finish_current(False, motivo)
            self.run_panel.log.append("err", f"{prefix} Falha: {pasta} — {motivo}")
            if result.status == "cancelled":
                batch.cancel()  # o usuário pediu para parar: as pastas restantes não são iniciadas
        self._excel_antes = {}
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
        aviso_excel = ""
        if ok and not self._excels:
            aviso_excel = " O arquivo Excel não foi localizado nas pastas; 'Abrir Excel' permanece desabilitado."
        if state is FichaState.CONCLUIDO:
            self.show_status("ok" if not aviso_excel else "warn",
                             f"{self._flow.excel_noun} gerado com sucesso ({plural(ok, 'pasta', 'pastas')}).{aviso_excel}",
                             full)
        elif state is FichaState.PARCIAL:
            self.show_status(
                "warn", f"Concluído parcialmente: {ok} de {total} pasta(s) com sucesso; "
                        f"{falhas} falha(s). Veja o log.{aviso_excel}", full)
        else:
            extra = f" {forced_error}" if forced_error else ""
            self.show_status(
                "error", f"Falha ao gerar o {self._flow.excel_noun}: {falhas} falha(s) em {total} pasta(s).{extra} "
                         "Veja o log.", full)

    # ------------------------------------------------------------ Abrir Excel
    @guarded
    def _on_abrir_excel(self) -> None:
        if self._batch is not None or self._gerando_ficha():
            raise ValidationError("Aguarde o término da geração em andamento.")
        existentes: list[Path] = []
        ausentes: list[Path] = []
        for arquivo in self._excels:
            try:
                (existentes if arquivo.is_file() else ausentes).append(arquivo)
            except OSError:
                ausentes.append(arquivo)
        self._excels = existentes  # arquivos movidos/excluídos deixam de contar
        self._sync_ui()
        if not existentes:
            lista = "\n".join(str(p) for p in ausentes)
            raise ValidationError(
                "O arquivo Excel gerado não foi encontrado (pode ter sido movido, renomeado ou excluído)."
                + (f"\n{lista}" if lista else ""))
        falhas: list[tuple[Path, str]] = []
        for arquivo in existentes:
            try:
                saida.abrir_arquivo(arquivo)
            except OSError as exc:
                falhas.append((arquivo, str(exc) or exc.__class__.__name__))
                self.run_panel.log.append("err", f"Não foi possível abrir {arquivo} — {exc}")
        abertos = len(existentes) - len(falhas)
        if falhas:
            nomes = "; ".join(str(p) for p, _ in falhas)
            self.show_status(
                "warn" if abertos else "error",
                f"Não foi possível abrir o Excel: {nomes}. Verifique se há um aplicativo padrão para "
                ".xlsx/.xlsm.", "\n".join(f"{p}\n    {m}" for p, m in falhas))
        elif ausentes:
            self.show_status("warn", f"{plural(abertos, 'arquivo aberto', 'arquivos abertos')}; "
                                     f"{plural(len(ausentes), 'não foi encontrado', 'não foram encontrados')}.",
                             "\n".join(str(p) for p in ausentes))
        else:
            self.show_status("ok", f"Abrindo {plural(abertos, 'arquivo Excel', 'arquivos Excel')}…")

    # ------------------------------------------------------------ Abrir pasta
    @guarded
    def _on_abrir_pasta(self) -> None:
        if self._consolidando or self._abrindo_pastas:
            return
        if self._gerando_ficha():
            raise ValidationError("Aguarde o término da geração das fichas.")
        validas, invalidas = saida.classificar_pastas(self._pastas)
        if not validas:
            self._sync_ui()
            motivos = "\n".join(f"{p}\n    {m}" for p, m in invalidas)
            raise ValidationError("Nenhuma pasta disponível para abrir." + (f"\n{motivos}" if motivos else ""))
        self._abrindo_pastas = True
        self._sync_ui()
        try:
            hwnd: int | None = int(self.window().winId())  # monitor onde o painel está
        except Exception:  # noqa: BLE001
            hwnd = None
        if len(validas) == 1:
            self._executar_abertura(validas, invalidas, hwnd)  # rápido: sem thread
        else:
            # Esperar as janelas do Explorer aparecerem leva segundos: fora da thread da interface.
            threading.Thread(target=self._executar_abertura, args=(validas, invalidas, hwnd),
                             daemon=True).start()

    def _executar_abertura(self, validas: list[Path], invalidas: list[tuple[Path, str]],
                           hwnd: int | None) -> None:
        try:
            resultado = saida.abrir_pastas(validas, saida.criar_explorador(), hwnd)
        except Exception as exc:  # noqa: BLE001
            log.exception("Erro inesperado ao abrir as pastas")
            resultado = saida.ResultadoAbertura(falhas=[(p, str(exc)) for p in validas])
        self.pastasAbertas.emit((resultado, invalidas))

    def _on_pastas_abertas(self, pacote: object) -> None:
        self._abrindo_pastas = False
        if self._closing:
            return
        self._sync_ui()
        resultado, invalidas = pacote  # type: ignore[misc]
        falhas = [*invalidas, *resultado.falhas]
        for pasta, motivo in falhas:
            self.run_panel.log.append("err", f"Pasta não aberta: {pasta} — {motivo}")
        abertas = len(resultado.abertas)
        if falhas:
            nomes = "; ".join(str(p) for p, _ in falhas)
            self.show_status(
                "warn" if abertas else "error",
                f"{plural(abertas, 'pasta aberta', 'pastas abertas')} de {abertas + len(falhas)}. "
                f"Não foi possível abrir: {nomes}", "\n".join(f"{p}\n    {m}" for p, m in falhas))
        elif resultado.nao_posicionadas:
            nomes = "; ".join(str(p) for p in resultado.nao_posicionadas)
            self.show_status(
                "warn", f"{plural(abertas, 'pasta aberta', 'pastas abertas')}, mas não foi possível "
                        f"organizar as janelas de: {nomes}")
        elif abertas > 1 and not resultado.posicionadas:
            self.show_status("warn", f"{abertas} pastas abertas (a organização lado a lado só está "
                                     "disponível no Windows).")
        elif abertas > 1:
            self.show_status("ok", f"{abertas} pastas abertas lado a lado.")
        elif abertas == 1:
            self.show_status("ok", f"Pasta aberta: {resultado.abertas[0]}")

    # ---------------------------------------------------------------- estado/UI
    def _set_state(self, state: FichaState, detail: str = "") -> None:
        self._state = state
        self._state_detail = detail
        self._sync_ui()

    def _sync_ui(self) -> None:
        """Reflete estado + execução na interface (campos, chip, botões e feedback de saída)."""
        locked = self._locked()
        self.inputs.setEnabled(not locked)
        self.t_registros.setEnabled(not locked)  # sem alterar os registros durante a execução
        self.sel_pasta.setEnabled(not locked)
        if self.btn_excel is None or self.lbl_estado is None:
            return
        self.lbl_estado.setText(self._state.label)
        set_prop(self.lbl_estado, "state", self._state.chip)
        self.lbl_estado.setToolTip(self._state_detail)

        validas = saida.pastas_validas(self._pastas)
        est = saida.estado_botoes(
            tem_excel=bool(self._excels), pastas_validas=len(validas),
            consolidando=self._consolidando, gerando_ficha=self._gerando_ficha(),
            gerando_excel=self._batch is not None,
            pastas_de_retorno=self._pastas_origem == _ORIGEM_RETORNO)

        if self.btn_consolidar is not None:
            self.btn_consolidar.setEnabled(est.consolidar)
            if est.consolidar:
                tip = "Escolha uma das pastas retornadas e reúna nela os arquivos das demais."
            elif len(validas) == 1 and self._pastas_origem == _ORIGEM_RETORNO:
                tip = "Há apenas uma pasta: não há o que consolidar."
            else:
                tip = "Disponível quando a execução retornar duas ou mais pastas válidas."
            self.btn_consolidar.setToolTip(tip)
        if self.btn_abrir_pasta is not None:
            self.btn_abrir_pasta.setEnabled(est.abrir_pasta and not self._abrindo_pastas)
            self.btn_abrir_pasta.setToolTip(
                f"Abre {plural(len(validas), 'pasta', 'pastas')} no Explorer"
                + (", lado a lado." if len(validas) > 1 else ".") if est.abrir_pasta
                else "Disponível quando houver ao menos uma pasta válida.")
        if self.btn_abrir_excel is not None:
            self.btn_abrir_excel.setEnabled(est.abrir_excel)
            self.btn_abrir_excel.setToolTip(
                "Abre no aplicativo padrão:\n" + "\n".join(str(p) for p in self._excels) if est.abrir_excel
                else "Disponível após gerar o Excel das fichas com sucesso.")

        self.btn_excel.setEnabled(not locked and self._state in EXCEL_ENABLED_STATES and bool(self._pastas))
        if locked:
            tip = "Aguarde o término da execução em andamento."
        elif self._pastas and self._state in EXCEL_ENABLED_STATES:
            tip = f"Gera o Excel em {plural(len(self._pastas), 'pasta', 'pastas')}."
        else:
            tip = ("Selecione uma pasta válida ou execute o AutoFicha com ao menos uma ficha salva."
                   if self._flow.pasta_libera_excel and self._flow.producer == "AutoFicha"
                   else f"Disponível após executar o {self._flow.producer} com ao menos uma pasta retornada.")
        self.btn_excel.setToolTip(tip)
        self._refresh_saida()
