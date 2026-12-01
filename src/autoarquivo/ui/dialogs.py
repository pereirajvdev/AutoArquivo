"""Diálogos de confirmação e mensagens.

A edição de registros acontece direto nas tabelas (ver ``ManagedTable``) e o feedback de
erro/conclusão vai para o ``StatusLabel``; aqui restam as confirmações de decisões do usuário.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QInputDialog, QMessageBox, QWidget


def confirm(parent: QWidget | None, title: str, text: str,
            confirm_text: str = "Confirmar", danger: bool = False) -> bool:
    """Pergunta de confirmação; o botão padrão é sempre 'Voltar' (mais seguro)."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning if danger else QMessageBox.Icon.Question)
    box.setWindowTitle(title)
    box.setText(text)
    yes = box.addButton(confirm_text, QMessageBox.ButtonRole.AcceptRole)
    no = box.addButton("Voltar", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.exec()
    return box.clickedButton() is yes


def show_error(parent: QWidget | None, title: str, text: str, details: str = "") -> None:
    box = QMessageBox(QMessageBox.Icon.Critical, title, text, QMessageBox.StandardButton.Ok, parent)
    if details:
        box.setDetailedText(details)
    box.exec()


def show_warning(parent: QWidget | None, title: str, text: str, details: str = "") -> None:
    box = QMessageBox(QMessageBox.Icon.Warning, title, text, QMessageBox.StandardButton.Ok, parent)
    if details:
        box.setDetailedText(details)
    box.exec()


def show_info(parent: QWidget | None, title: str, text: str) -> None:
    QMessageBox(QMessageBox.Icon.Information, title, text, QMessageBox.StandardButton.Ok, parent).exec()


def choose_folder(parent: QWidget | None, pastas: list[Path], title: str = "Pasta de destino",
                  text: str = "Escolha, entre as pastas retornadas, a que receberá os arquivos:") -> Path | None:
    """Escolha explícita de UMA das pastas dadas; ``None`` se o usuário cancelar."""
    rotulos = [str(p) for p in pastas]
    escolhido, ok = QInputDialog.getItem(parent, title, text, rotulos, 0, False)
    if not ok or escolhido not in rotulos:
        return None
    return pastas[rotulos.index(escolhido)]
