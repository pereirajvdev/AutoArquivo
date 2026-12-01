"""Testes de ``autoarquivo.saida`` (lógica pura, sem Qt)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from autoarquivo import saida  # noqa: E402


# ----------------------------------------------------------------- tile_rects
def test_tile_rects_tres_colunas():
    assert saida.tile_rects((0, 0, 1920, 1040), 3) == [
        (0, 0, 640, 1040), (640, 0, 1280, 1040), (1280, 0, 1920, 1040)]


def test_tile_rects_sem_lacunas_nem_sobreposicao_com_largura_impar():
    area = (100, 20, 2021, 1000)
    rects = saida.tile_rects(area, 4)
    assert rects[0][0] == 100 and rects[-1][2] == 2021
    for a, b in zip(rects, rects[1:]):
        assert a[2] == b[0]
    assert all(r[1] == 20 and r[3] == 1000 for r in rects)


def test_tile_rects_zero():
    assert saida.tile_rects((0, 0, 100, 100), 0) == []


# ------------------------------------------------------------- estado_botoes
@pytest.mark.parametrize("kw, esperado", [
    (dict(tem_excel=False, pastas_validas=0), (False, False, False)),
    (dict(tem_excel=True, pastas_validas=0), (True, False, False)),
    (dict(tem_excel=True, pastas_validas=1), (True, False, True)),
    (dict(tem_excel=True, pastas_validas=2), (True, True, True)),
    (dict(tem_excel=False, pastas_validas=3), (False, True, True)),
    (dict(tem_excel=True, pastas_validas=2, gerando_ficha=True), (False, False, False)),
    (dict(tem_excel=True, pastas_validas=2, gerando_excel=True), (False, False, True)),
    (dict(tem_excel=True, pastas_validas=2, consolidando=True), (True, False, False)),
    (dict(tem_excel=False, pastas_validas=2, consolidando=True), (False, False, False)),
    (dict(tem_excel=False, pastas_validas=2, pastas_de_retorno=False), (False, False, True)),
])
def test_estado_botoes(kw, esperado):
    base = dict(consolidando=False, gerando_ficha=False, gerando_excel=False)
    base.update(kw)
    est = saida.estado_botoes(**base)
    assert (est.abrir_excel, est.consolidar, est.abrir_pasta) == esperado


# ------------------------------------------------------------- Excel gerado
def _bump(path: Path) -> None:
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


def test_detectar_gerados_novo_alterado_e_ignorados(tmp_path):
    antigo = tmp_path / "antigo.xlsx"
    antigo.write_bytes(b"a")
    mudado = tmp_path / "mudado.xlsm"
    mudado.write_bytes(b"b")
    antes = saida.snapshot_excels(tmp_path)

    (tmp_path / "novo.xlsx").write_bytes(b"n")
    mudado.write_bytes(b"bb")
    _bump(mudado)
    (tmp_path / "~$lock.xlsx").write_bytes(b"x")
    (tmp_path / "nota.txt").write_text("x")

    nomes = [p.name for p in saida.detectar_gerados(antes, tmp_path)]
    assert nomes == ["mudado.xlsm", "novo.xlsx"]


def test_detectar_gerados_pasta_inexistente(tmp_path):
    assert saida.snapshot_excels(tmp_path / "nao_existe") == {}
    assert saida.detectar_gerados({}, tmp_path / "nao_existe") == []


# ------------------------------------------------------------------ pastas
def test_classificar_pastas(tmp_path):
    boa = tmp_path / "boa"
    boa.mkdir()
    arquivo = tmp_path / "a.txt"
    arquivo.write_text("x")
    validas, invalidas = saida.classificar_pastas([boa, boa, tmp_path / "x", arquivo])
    assert validas == [boa]
    assert [p.name for p, _ in invalidas] == ["x", "a.txt"]
    assert all(motivo for _, motivo in invalidas)


def test_remapear_arquivos_acompanha_movidos_e_descarta_ausentes(tmp_path):
    destino = tmp_path / "d"
    destino.mkdir()
    movido_novo = destino / "m.xlsx"
    movido_novo.write_bytes(b"1")
    parado = tmp_path / "p.xlsx"
    parado.write_bytes(b"2")
    sumido = tmp_path / "s.xlsx"
    r = saida.remapear_arquivos([tmp_path / "o" / "m.xlsx", parado, sumido],
                                [(tmp_path / "o" / "m.xlsx", movido_novo)])
    assert r == [movido_novo, parado]


# ---------------------------------------------------------------- feedback
def test_formatar_saida(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert saida.formatar_saida("T", [], [], "vazio") == ["vazio"]
    assert saida.formatar_saida("Fichas salvas em", [a], [], "v") == [f"Fichas salvas em: {a}"]
    linhas = saida.formatar_saida("Fichas salvas em", [a, b, a], [a / "x.xlsx"], "v")
    assert linhas == ["Fichas salvas em (2 pastas):", f"    {a}", f"    {b}", f"Excel: {a / 'x.xlsx'}"]


# ------------------------------------------------------------ abrir_pastas
class FakeExplorador:
    suporta_posicionamento = True

    def __init__(self, falha_em=(), sem_janela=(), area=(0, 0, 900, 600)):
        self.janelas: set[int] = set()
        self.aberturas: list[tuple[Path, bool]] = []
        self.posicoes: dict[int, tuple] = {}
        self.falha_em, self.sem_janela, self.area = set(falha_em), set(sem_janela), area
        self._prox = 100

    def listar(self):
        return set(self.janelas)

    def abrir(self, pasta, nova_janela):
        if pasta.name in self.falha_em:
            raise OSError("acesso negado")
        self.aberturas.append((pasta, nova_janela))
        if pasta.name not in self.sem_janela:
            self._prox += 1
            self.janelas.add(self._prox)

    def area_trabalho(self, referencia):
        return self.area

    def posicionar(self, janela, rect):
        self.posicoes[janela] = rect


def _relogio():
    t = [0.0]

    def agora():
        t[0] += 1.0
        return t[0]
    return agora


def test_abrir_uma_pasta_nao_posiciona(tmp_path):
    exp = FakeExplorador()
    r = saida.abrir_pastas([tmp_path], exp)
    assert r.abertas == [tmp_path] and not r.falhas
    assert exp.aberturas == [(tmp_path, False)] and exp.posicoes == {}


def test_abrir_varias_pastas_lado_a_lado(tmp_path):
    pastas = [tmp_path / n for n in "abc"]
    exp = FakeExplorador(area=(0, 0, 900, 600))
    r = saida.abrir_pastas(pastas, exp, relogio=_relogio(), dormir=lambda s: None)
    assert r.abertas == pastas and r.posicionadas == pastas and not r.nao_posicionadas
    assert [exp.posicoes[j] for j in sorted(exp.posicoes)] == [
        (0, 0, 300, 600), (300, 0, 600, 600), (600, 0, 900, 600)]
    assert all(nova for _, nova in exp.aberturas)


def test_falha_em_uma_pasta_nao_interrompe_as_demais(tmp_path):
    pastas = [tmp_path / n for n in "abc"]
    exp = FakeExplorador(falha_em={"b"})
    r = saida.abrir_pastas(pastas, exp, relogio=_relogio(), dormir=lambda s: None)
    assert [p.name for p in r.abertas] == ["a", "c"]
    assert [p.name for p, _ in r.falhas] == ["b"]
    # as duas que abriram dividem a tela em duas colunas
    assert sorted(exp.posicoes.values()) == [(0, 0, 450, 600), (450, 0, 900, 600)]


def test_janela_que_nao_aparece_e_informada(tmp_path):
    pastas = [tmp_path / n for n in "ab"]
    exp = FakeExplorador(sem_janela={"b"})
    r = saida.abrir_pastas(pastas, exp, timeout=3, relogio=_relogio(), dormir=lambda s: None)
    assert [p.name for p in r.abertas] == ["a", "b"]
    assert [p.name for p in r.nao_posicionadas] == ["b"]
    assert [p.name for p in r.posicionadas] == ["a"]


def test_sem_posicionamento_so_abre(tmp_path):
    exp = FakeExplorador()
    exp.suporta_posicionamento = False
    r = saida.abrir_pastas([tmp_path / "a", tmp_path / "b"], exp)
    assert len(r.abertas) == 2 and not r.posicionadas and not r.nao_posicionadas
