"""Configurações centralizadas: módulos, caminhos dos scripts e persistência.

Nenhum caminho de usuário é fixado no código. Os scripts externos são
localizados por convenção como *pastas irmãs* do projeto::

    <pasta pai>/AutoArquivo/src/main.py      (este painel)
    <pasta pai>/AutoFicha/src/main.py
    <pasta pai>/AutoFaltas/src/main.py
    <pasta pai>/AutoFérias/src/main.py
    <pasta pai>/FichaPDFToExcel/src/main.py  (etapa posterior ao AutoFicha)
    <pasta pai>/JMSFicha/main.py             (fichas de 2008 e anteriores)

Qualquer caminho pode ser sobrescrito em "Configurações" e fica salvo em
``settings.json`` (``%APPDATA%\\AutoArquivo`` no Windows).
"""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

APP_NAME = "AutoArquivo"
APP_VERSION = "1.0.0"

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE_ROOT = PROJECT_ROOT.parent
SCRIPT_RELATIVE_PATH = Path("src") / "main.py"


FICHA_EXCEL_KEY = "ficha_excel"


@dataclass(frozen=True)
class FichaFlow:
    """Parâmetros do fluxo "gerar arquivos -> converter pastas em Excel" (Ficha e Faltas).

    Os valores padrão reproduzem exatamente o comportamento da Ficha.
    """

    producer: str = "AutoFicha"                  # nome do script que gera as pastas
    excel_task: str = "Gerar Excel das Fichas"   # texto do botão e nome da etapa
    excel_noun: str = "Excel das fichas"
    excel_key: str = FICHA_EXCEL_KEY             # chave do conversor em EXTRA_SCRIPTS
    summary_title: str = ""                      # se preenchido, usa o resumo "Total/Sucessos/Falhas"
    needs_servidores: bool = False               # o script do módulo recebe --servidores
    excel_cwd_root: bool = False                 # conversor roda na raiz do projeto (pasta acima de src)
    lenient_return: bool = False                 # retorno sem status/sucesso; descarta pastas inválidas
    pasta_libera_excel: bool = True              # "Pasta específica" válida já libera o botão do Excel
    item_pl: str = "fichas"
    sem_pastas: str = "Nenhum script salvou fichas."
    sem_status: str = "Nenhuma ficha gerada."


@dataclass(frozen=True)
class ModuleSpec:
    """Descrição declarativa de um módulo do painel."""

    key: str
    title: str
    subtitle: str
    icon: str
    action_text: str = "Executar"
    script_folder: str | None = None  # pasta irmã que contém src/main.py
    export_excel: bool = False  # exibe "Gerar Excel das Fichas" após o sucesso do módulo
    legacy_script_key: str | None = None  # script auxiliar dos anos anteriores a ANO_CORTE (ver routing.py)
    flow: FichaFlow = FichaFlow()  # só usado quando export_excel=True


# Chaves dos scripts auxiliares (ver EXTRA_SCRIPTS).
JMS_FICHA_KEY = "jms_ficha"
FALTAS_EXCEL_KEY = "faltas_excel"
LICENCAS_FERIAS_KEY = "licencas_ferias"
INTERPRETADOR_FERIAS_KEY = "interpretador_ferias"

FALTAS_FLOW = FichaFlow(
    producer="AutoFaltas",
    excel_task="Gerar Excel das Faltas",
    excel_noun="Excel das faltas",
    excel_key=FALTAS_EXCEL_KEY,
    summary_title="Conversão de faltas concluída.",
    needs_servidores=False,
    excel_cwd_root=True,
    lenient_return=True,
    pasta_libera_excel=True,
    item_pl="faltas",
    sem_pastas="O AutoFaltas não retornou pastas; não há pastas para converter.",
    sem_status="Nenhuma pasta para converter.",
)

# Para incluir um novo módulo: adicione um ModuleSpec aqui e registre a
# página correspondente em ``ui/main_window.py`` (PAGE_FACTORIES).
MODULES: tuple[ModuleSpec, ...] = (
    ModuleSpec("ficha", "Ficha", "Geração de fichas financeiras", "file",
               "Gerar fichas", "AutoFicha", export_excel=True, legacy_script_key=JMS_FICHA_KEY),
    ModuleSpec("faltas", "Faltas", "Levantamento de faltas por servidor", "calendar-x",
               "Processar faltas", "AutoFaltas", export_excel=True, flow=FALTAS_FLOW),
    ModuleSpec("licencas", "Licenças", "Automação de licenças", "clipboard",
               "Executar", None),
    ModuleSpec("ferias", "Férias", "Geração dos dados de férias", "sun",
               "Executar férias", "AutoFérias"),
)
MODULES_BY_KEY = {m.key: m for m in MODULES}

# Scripts auxiliares: não são módulos de navegação, mas também são executados
# pelo painel. ``chave -> (pasta irmã, rótulo em Configurações)``.
EXTRA_SCRIPTS: dict[str, tuple[str, str]] = {
    FICHA_EXCEL_KEY: ("FichaPDFToExcel", "Ficha → Excel"),
    JMS_FICHA_KEY: ("JMSFicha", "JMSFicha (2008 e anteriores)"),
    FALTAS_EXCEL_KEY: ("FaltasPDFToExcel", "Faltas → Excel"),
    LICENCAS_FERIAS_KEY: ("AutoLicenca", "AutoLicenca (Férias)"),
    INTERPRETADOR_FERIAS_KEY: ("InterpretadorFerias", "Interpretador Férias"),
}
# Caminho do script dentro da pasta irmã, quando difere de ``src/main.py``.
EXTRA_SCRIPT_RELATIVE: dict[str, Path] = {
    JMS_FICHA_KEY: Path("main.py"),
}


def _sibling_script(folder: str, relative: Path = SCRIPT_RELATIVE_PATH) -> Path:
    return WORKSPACE_ROOT / folder / relative


def default_script_path(spec: ModuleSpec) -> Path | None:
    """Caminho padrão do script de um módulo (pasta irmã do projeto)."""
    if not spec.script_folder:
        return None
    return _sibling_script(spec.script_folder)


def default_extra_script_path(key: str) -> Path | None:
    """Caminho padrão de um script auxiliar (ver ``EXTRA_SCRIPTS``)."""
    extra = EXTRA_SCRIPTS.get(key)
    if not extra:
        return None
    return _sibling_script(extra[0], EXTRA_SCRIPT_RELATIVE.get(key, SCRIPT_RELATIVE_PATH))


def settings_dir() -> Path:
    """Pasta onde as configurações e o log da aplicação são gravados."""
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / APP_NAME


class Settings:
    """Configurações persistentes (JSON). Tolerante a arquivo ausente/corrompido."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or settings_dir() / "settings.json"
        self.servidores_dir: str = ""
        self.python_interpreter: str = ""  # vazio = automático (ver launch.py)
        self.scripts: dict[str, str] = {}  # sobrescritas por módulo
        self.last_dirs: dict[str, str] = {}
        self.preferences: dict[str, Any] = {}
        self.load()

    # ------------------------------------------------------------ persistência
    def load(self) -> None:
        if not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("formato inesperado")
        except (OSError, ValueError) as exc:
            log.warning("Configurações ilegíveis (%s); usando padrões.", exc)
            try:
                self.path.replace(self.path.with_suffix(".json.bak"))
            except OSError:
                pass
            return
        self.servidores_dir = _as_str(data.get("servidores_dir"))
        self.python_interpreter = _as_str(data.get("python_interpreter"))
        self.scripts = _as_str_dict(data.get("scripts"))
        self.last_dirs = _as_str_dict(data.get("last_dirs"))
        prefs = data.get("preferences")
        self.preferences = prefs if isinstance(prefs, dict) else {}

    def save(self) -> None:
        payload = {
            "version": 1,
            "servidores_dir": self.servidores_dir,
            "python_interpreter": self.python_interpreter,
            "scripts": self.scripts,
            "last_dirs": self.last_dirs,
            "preferences": self.preferences,
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.path)
        except OSError as exc:  # nunca derruba a aplicação
            log.error("Não foi possível salvar as configurações: %s", exc)

    # --------------------------------------------------------------- consultas
    def script_path(self, key: str) -> Path | None:
        """Script de um módulo/auxiliar: sobrescrita do usuário ou padrão por convenção."""
        override = self.scripts.get(key, "").strip()
        if override:
            return Path(override)
        spec = MODULES_BY_KEY.get(key)
        if spec:
            return default_script_path(spec)
        return default_extra_script_path(key)

    def last_dir(self, key: str) -> str:
        return self.last_dirs.get(key, "")

    def remember_dir(self, key: str, directory: str | Path) -> None:
        self.last_dirs[key] = str(directory)
        self.save()


def _as_str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _as_str_dict(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(k): v for k, v in value.items() if isinstance(v, str)}
