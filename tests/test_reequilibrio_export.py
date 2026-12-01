"""The exported spreadsheet: live formulas, surviving equation, right totals."""

import io
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

from app.services import contratos_repo, indices_repo, medicoes_repo, reequilibrio_export, xlsx_drawings
from app.services.delta_p import FAMILIA_CAP, FAMILIA_EMULSOES
from app.services.reequilibrio_export import (
    Calculo,
    ExportacaoImpossivel,
    Grupo,
    Linha,
    gerar_planilha,
    montar_grupos,
    regioes_efetivas,
    serializar,
)
from app.services.reequilibrio_layout import (
    ABA,
    COL_DESCRICAO,
    COL_INICIO,
    COL_MES,
    COL_REAJUSTAMENTO,
    COR_REGIAO_MANUAL,
    PRIMEIRA_LINHA,
    ROTULO_SUBTOTAL,
    ROTULO_TOTAL,
)

from .indices_factory import mes_igp, semana

TEMPLATE = Path("app/templates_xlsx/reequilibrio_template.xlsx")

HEADER = {
    "Contrato": "15 00716/2022 - HWN ENGENHARIA LTDA Índices I0 I1 K",
    "Data Base": "01/01/2022",
    "Período Líquido": "01/03/2023 - 31/03/2023",
    "Número do Processo": "50615.000404/2022-67",
}

CONTRATO = {
    "numero": "15 00716/2022",
    "edital": "000433/2022-15",
    "rodovia": "BR-316/MA",
    "trecho": "DIV PA/MA - ENTR MA-306/206",
    "subtrecho": "NOVA OLINDA DO MARANHÃO",
    "segmento": "KM 0,00 A KM 188,70",
    "extensao": Decimal("188.7"),
    "contratada": "HWN Engenharia LTDA",
    "numero_processo": "50615.000404/2022-67",
    "data_base": date(2022, 1, 1),
}


@pytest.fixture
def template() -> bytes:
    return TEMPLATE.read_bytes()


def _grupos():
    return [
        Grupo(
            descricao="AQUISIÇÃO DE CAP 50/70",
            familia=FAMILIA_CAP,
            linhas=[
                Linha(date(2023, 1, 1), Decimal("208133.17"), Decimal("-0.1839"), Decimal("-0.0758")),
                Linha(date(2023, 2, 1), Decimal("100000.00"), Decimal("-0.1839"), Decimal("-0.1828")),
            ],
        ),
        Grupo(
            descricao="AQUISIÇÃO DE EMULSÃO ASFÁLTICA RR-1C",
            familia=FAMILIA_EMULSOES,
            linhas=[
                Linha(date(2023, 1, 1), Decimal("25130.23"), Decimal("-0.1369"), Decimal("-0.0493")),
            ],
        ),
    ]


def _aba(conteudo: bytes):
    return openpyxl.load_workbook(io.BytesIO(conteudo))[ABA]


async def test_template_versionado_tem_o_layout_esperado(template):
    ws = _aba(template)
    assert ws["B3"].value == "Contrato: "
    assert ws["B14"].value == "MEDIÇÃO (MÊS)"
    assert ws["J16"].value == "f = e * (1-(5,11/100))"
    assert xlsx_drawings.contem_equacao(template, ABA) is True


async def test_colunas_calculadas_saem_como_formulas(template):
    """The whole point of the export: the user audits by clicking the cell."""
    ws = _aba(gerar_planilha(CONTRATO, _grupos(), template))
    linha = PRIMEIRA_LINHA + 1  # first data row, after the group header

    assert ws.cell(linha, 6).value == f"=TRUNC(E{linha}*D{linha},2)"
    assert ws.cell(linha, 8).value == f"=D{linha}*G{linha}"
    assert ws.cell(linha, 9).value == f"=H{linha}-F{linha}"
    assert ws.cell(linha, 10).value == f"=I{linha}*(1-0.0511)"


async def test_delta_p_e_o_unico_valor_literal(template):
    """ΔP is computed by the app; every other derived column is a formula.

    Read back as floats because that is how openpyxl parses a number cell; the
    exactness of what was *written* is the next test's subject.
    """
    ws = _aba(gerar_planilha(CONTRATO, _grupos(), template))
    linha = PRIMEIRA_LINHA + 1

    assert ws.cell(linha, 7).value == pytest.approx(-0.0758)
    assert ws.cell(linha, 4).value == pytest.approx(208133.17)  # do PDF
    assert ws.cell(linha, 5).value == pytest.approx(-0.1839)  # do PDF


async def test_valores_chegam_a_planilha_sem_perda(template):
    """The Decimal carried through the DB and ΔP reaches the cell unchanged.

    Compared as float64 because that is all an xlsx number cell can hold; the
    exactness guarantee belongs to the database and the arithmetic, not to the
    spreadsheet's storage.
    """
    grupos = [
        Grupo(
            descricao="AQUISIÇÃO DE CAP 50/70",
            familia=FAMILIA_CAP,
            linhas=[
                Linha(
                    date(2023, 1, 1),
                    Decimal("1872240.49"),
                    Decimal("-0.1839"),
                    Decimal("-0.0758"),
                )
            ],
        )
    ]
    ws = _aba(gerar_planilha(CONTRATO, grupos, template))
    assert ws.cell(18, 4).value == float(Decimal("1872240.49"))
    assert ws.cell(18, 7).value == float(Decimal("-0.0758"))


async def test_memoria_de_calculo_sobrevive_a_exportacao(template):
    """Guards the regression openpyxl causes on its own: text boxes vanish."""
    conteudo = gerar_planilha(CONTRATO, _grupos(), template)

    formas = xlsx_drawings.extrair_formas(conteudo, ABA)
    assert len(formas) == 1
    assert len(re.findall(r"<a:t>", formas.blocos[0])) >= 10
    assert xlsx_drawings.contem_equacao(conteudo, ABA) is True
    # The logo, which openpyxl does preserve, is not duplicated by reinjection.
    assert len(_aba(conteudo)._images) == 1


async def test_cabecalho_do_contrato_e_preenchido(template):
    ws = _aba(gerar_planilha(CONTRATO, _grupos(), template))
    assert ws["C3"].value == "15 00716/2022"
    assert ws["C5"].value == "BR-316/MA"
    assert ws["C9"].value == pytest.approx(188.7)
    assert ws["C12"].value == datetime(2022, 1, 1)  # openpyxl lê datas como datetime
    # Período stays a template formula over the months actually written.
    assert str(ws["C13"].value).startswith("=PROPER(")


async def test_agrupamento_subtotais_e_total(template):
    ws = _aba(gerar_planilha(CONTRATO, _grupos(), template))

    assert ws.cell(17, 2).value == "AQUISIÇÃO DE CAP 50/70"
    assert ws.cell(18, 3).value == "=B17"  # descrição aponta para o grupo
    assert ws.cell(20, 8).value == ROTULO_SUBTOTAL
    assert ws.cell(20, 10).value == "=SUM(J18:J19)"

    assert ws.cell(21, 2).value == "AQUISIÇÃO DE EMULSÃO ASFÁLTICA RR-1C"
    assert ws.cell(23, 10).value == "=SUM(J22:J22)"

    assert ws.cell(24, 8).value == ROTULO_TOTAL
    assert ws.cell(24, 10).value == "=J20+J23"


async def test_formatacao_das_linhas_modelo_e_reaproveitada(template):
    """Style comes from the template so the user can restyle without code."""
    modelo = _aba(template)
    ws = _aba(gerar_planilha(CONTRATO, _grupos(), template))

    assert ws.cell(18, 4).number_format == modelo.cell(18, 4).number_format
    assert ws.cell(18, 2).number_format == modelo.cell(18, 2).number_format
    assert ws.cell(18, 4).border.left.style == modelo.cell(18, 4).border.left.style
    assert ws.cell(17, 2).font.b == modelo.cell(17, 2).font.b


async def test_linhas_modelo_nao_vazam_para_a_planilha_final(template):
    ws = _aba(gerar_planilha(CONTRATO, [], template))
    assert ws.max_row == PRIMEIRA_LINHA  # only the total row
    assert ws.cell(PRIMEIRA_LINHA, 8).value == ROTULO_TOTAL


# --- montar_grupos ---------------------------------------------------------


def _item(descricao, familia, codigo, mes, valor, fator="-0.1839"):
    return {
        "descricao_export": descricao,
        "familia": familia,
        "codigo_servico": codigo,
        "mes_medicao": mes,
        "valor_pi": Decimal(valor),
        "fator": Decimal(fator),
    }


async def test_codigos_diferentes_do_mesmo_produto_somam_no_mes():
    """One row per month per product, as in the reference layout."""
    deltas = {(FAMILIA_CAP, date(2023, 1, 1), None): Decimal("-0.0758")}
    grupos, descartadas = montar_grupos(
        [
            _item("CAP", FAMILIA_CAP, "60112", date(2023, 1, 1), "100.00"),
            _item("CAP", FAMILIA_CAP, "92704", date(2023, 1, 1), "50.50"),
        ],
        deltas,
    )
    assert descartadas == 0
    assert len(grupos) == 1
    assert [l.valor_pi for l in grupos[0].linhas] == [Decimal("150.50")]


async def test_fatores_diferentes_nao_sao_misturados():
    """Blending different fatores would corrupt column F."""
    deltas = {(FAMILIA_CAP, date(2023, 1, 1), None): Decimal("-0.0758")}
    grupos, _ = montar_grupos(
        [
            _item("CAP", FAMILIA_CAP, "60112", date(2023, 1, 1), "100.00", "-0.1839"),
            _item("CAP", FAMILIA_CAP, "92704", date(2023, 1, 1), "50.00", "-0.2252"),
        ],
        deltas,
    )
    assert len(grupos[0].linhas) == 2
    assert {l.fator for l in grupos[0].linhas} == {Decimal("-0.1839"), Decimal("-0.2252")}


async def test_mesma_medicao_em_dois_arquivos_nao_dobra_o_total():
    """A PDF re-uploaded under another name must not double the value."""
    deltas = {(FAMILIA_CAP, date(2023, 1, 1), None): Decimal("-0.0758")}
    item = _item("CAP", FAMILIA_CAP, "60112", date(2023, 1, 1), "100.00")
    grupos, descartadas = montar_grupos([item, dict(item)], deltas)
    assert descartadas == 1
    assert [l.valor_pi for l in grupos[0].linhas] == [Decimal("100.00")]


async def test_regiao_manual_vira_linha_separada():
    mes = date(2023, 1, 1)
    deltas = {(FAMILIA_CAP, mes, "Nordeste"): Decimal("-0.07"),
              (FAMILIA_CAP, mes, "Sul"): Decimal("-0.19")}
    comum = {**_item("CAP", FAMILIA_CAP, "60112", mes, "100.00"), "regiao": "Nordeste"}
    fixado = {**_item("CAP", FAMILIA_CAP, "92704", mes, "50.00"), "regiao": "Sul",
              "regiao_manual": "Sul"}
    grupos, _ = montar_grupos([comum, fixado], deltas)
    linhas = grupos[0].linhas
    assert [(l.valor_pi, l.delta_p, l.regiao_manual) for l in linhas] == [
        (Decimal("100.00"), Decimal("-0.07"), None),
        (Decimal("50.00"), Decimal("-0.19"), "Sul"),
    ]


async def test_registro_manual_nao_e_descartado_como_repeticao():
    mes = date(2023, 1, 1)
    deltas = {(FAMILIA_CAP, mes, None): Decimal("-0.07")}
    do_pdf = {**_item("CAP", FAMILIA_CAP, "60112", mes, "100.00"), "id": 1, "origem": "pdf"}
    manual = {**_item("CAP", FAMILIA_CAP, "60112", mes, "5.00"), "id": 2, "origem": "manual"}
    grupos, descartadas = montar_grupos([do_pdf, manual], deltas)
    assert descartadas == 0
    assert [l.valor_pi for l in grupos[0].linhas] == [Decimal("105.00")]


# --- exportar (ponta a ponta com o banco) ----------------------------------


async def _contrato_com_medicoes():
    contrato_id = contratos_repo.registrar_do_pdf(HEADER)
    contratos_repo.definir_regiao("15 00716/2022", FAMILIA_CAP, "Nordeste")
    contratos_repo.definir_regiao("15 00716/2022", FAMILIA_EMULSOES, "Nordeste")
    medicoes_repo.gravar_itens(
        contrato_id,
        [
            {
                "Serviço": "8300980",
                "Descrição": "AQUISIÇÃO DE CIMENTO ASFÁLTICO CAP 50/70",
                "Valor a PI Líquido": 208133.17,
                "Fator": -0.1839,
                "Período Líquido": "01/02/2023 - 28/02/2023",
                "Source_File": "1ª MP.pdf",
            }
        ],
    )
    return contrato_id


async def test_exportar_sem_indices_explica_o_que_falta(template):
    await _contrato_com_medicoes()
    with pytest.raises(ExportacaoImpossivel) as erro:
        reequilibrio_export.exportar("15 00716/2022", template)
    assert "ΔP" in str(erro.value)


async def test_exportar_sem_regiao_pede_a_regiao(template):
    contrato_id = contratos_repo.registrar_do_pdf(HEADER)
    medicoes_repo.gravar_itens(
        contrato_id,
        [
            {
                "Serviço": "8300980",
                "Descrição": "CAP",
                "Valor a PI Líquido": 10.0,
                "Fator": -0.1,
                "Período Líquido": "01/02/2023 - 28/02/2023",
                "Source_File": "1ª MP.pdf",
            }
        ],
    )
    with pytest.raises(ExportacaoImpossivel) as erro:
        reequilibrio_export.exportar("15 00716/2022", template)
    assert "região" in str(erro.value).lower()


async def test_indice_faltante_e_relatado_uma_vez_por_motivo():
    """One missing value is one thing to fix, not one per measurement.

    The ΔP base month is shared by every line, so an absent base índice used to
    produce an identical bullet for each of the 52 items. Every measurement
    month's own ANP price is imported here, to isolate exactly that case —
    the base is the only thing missing.
    """
    contrato_id = await _contrato_com_medicoes()
    medicoes_repo.gravar_itens(
        contrato_id,
        [
            {
                "Serviço": "8300980",
                "Descrição": "AQUISIÇÃO DE CIMENTO ASFÁLTICO CAP 50/70",
                "Valor a PI Líquido": 10.0,
                "Fator": -0.1839,
                "Período Líquido": f"01/0{m}/2023 - 28/0{m}/2023",
                "Source_File": f"{m}ª MP.pdf",
            }
            for m in range(3, 8)
        ],
    )
    # O preço ANP do mês corrente de cada medição está disponível; só a base
    # (jan/2022) falta.
    indices_repo.gravar_precos_anp(
        [semana(date(2023, mes, 13), "4.0", regiao="Nordeste") for mes in range(2, 8)]
    )
    contrato = contratos_repo.buscar("15 00716/2022")
    itens = medicoes_repo.itens_para_export(contrato_id)

    _, faltando = reequilibrio_export.calcular_deltas(contrato, itens)

    assert len(itens) > len(faltando)
    assert len(faltando) == len(set(faltando))
    assert len(faltando) == 1
    assert "01/2022" in faltando[0]


async def test_todos_os_indices_ausentes_aparecem_em_faltando():
    """A fix must surface every missing value, not just the first found.

    ``delta_p_cap`` looks up the base price before the current price, and the
    emulsion formula's IGP-DI component only runs after the CAP component —
    so a naive "catch the first ``IndiceIndisponivel``" hides everything past
    the first check. Here the base ANP price, the current ANP price and one of
    the two IGP-DI months are all missing at once; only the other IGP-DI month
    is imported.
    """
    contrato_id = contratos_repo.registrar_do_pdf(HEADER)  # Data Base 01/01/2022
    contratos_repo.definir_regiao("15 00716/2022", FAMILIA_EMULSOES, "Nordeste")
    medicoes_repo.gravar_itens(
        contrato_id,
        [
            {
                "Serviço": "29083",
                "Descrição": "AQUISIÇÃO DE EMULSÃO ASFÁLTICA RR-1C",
                "Valor a PI Líquido": 100.0,
                "Fator": -0.1,
                "Período Líquido": "01/03/2023 - 31/03/2023",
                "Source_File": "1.pdf",
            }
        ],
    )
    # Só o IGP-DI do mês da medição (03/2023) está importado.
    indices_repo.gravar_indices_mensais([mes_igp(date(2023, 3, 1), "1000")])

    contrato = contratos_repo.buscar("15 00716/2022")
    itens = medicoes_repo.itens_para_export(contrato_id)
    _, faltando = reequilibrio_export.calcular_deltas(contrato, itens)

    assert len(faltando) == 3
    assert any("01/2022" in f and "ANP" in f and "data base" in f for f in faltando)  # ANP base
    assert any("03/2023" in f and "ANP" in f and "mês da medição" in f for f in faltando)  # ANP do mês
    assert any("01/2022" in f and "data base" in f for f in faltando)  # IGP-DI base
    assert not any("03/2023" in f and "IGP" in f for f in faltando)  # esse já foi importado


async def test_override_duas_regioes_invalidas_lista_ambas():
    """Every bad override família is reported, not just the first."""
    with pytest.raises(ExportacaoImpossivel) as erro:
        regioes_efetivas({"regioes": {}}, {"CAP": "Marte", "EMULSOES": "Netuno"})
    assert set(erro.value.faltando) == {"regiao_cap", "regiao_emulsoes"}
    for token in erro.value.faltando:
        assert token in erro.value.mensagem


async def test_exportar_contrato_inexistente(template):
    with pytest.raises(ExportacaoImpossivel):
        reequilibrio_export.exportar("99 99999/9999", template)


async def test_exportar_sem_codigos_associados(template):
    contratos_repo.registrar_do_pdf(HEADER)
    with pytest.raises(ExportacaoImpossivel) as erro:
        reequilibrio_export.exportar("15 00716/2022", template)
    assert "associado" in str(erro.value)


def _indices_para_fevereiro():
    """Base jan/2022 e fev/2023 (ANP do próprio mês) em Nordeste e Sul."""
    for regiao, base, fevereiro in (("Nordeste", "4.02073", "3.28568"), ("Sul", "4.29019", "3.45")):
        indices_repo.gravar_precos_anp(
            [semana(date(2022, 1, 10), base, regiao=regiao),
             semana(date(2023, 2, 13), fevereiro, regiao=regiao)]
        )
    indices_repo.gravar_indices_mensais(
        [mes_igp(date(2022, 1, 1), "1110.398"), mes_igp(date(2023, 2, 1), "1144.271")]
    )


def _d(calculo) -> Decimal:
    return calculo.grupos[0].linhas[0].delta_p


async def test_simulacao_troca_a_regiao_so_nesta_geracao(template):
    await _contrato_com_medicoes()
    _indices_para_fevereiro()
    contrato = contratos_repo.buscar("15 00716/2022")

    padrao = reequilibrio_export.calcular(contrato)
    assert padrao.simuladas == {}
    assert abs(_d(padrao) - (Decimal("3.28568") / Decimal("4.02073") - 1)) < Decimal("1e-20")

    simulado = reequilibrio_export.calcular(contrato, {"CAP": "sul"})
    assert simulado.regioes[FAMILIA_CAP] == "Sul"
    assert simulado.simuladas == {FAMILIA_CAP: "Sul"}
    assert abs(_d(simulado) - (Decimal("3.45") / Decimal("4.29019") - 1)) < Decimal("1e-20")
    assert "Simulação: CAP calculado com a região Sul (cadastro: Nordeste)." in simulado.avisos
    for aviso in simulado.avisos:
        aviso.encode("latin-1")  # vai para o cabeçalho X-Avisos
    assert contratos_repo.buscar("15 00716/2022")["regioes"][FAMILIA_CAP] == "Nordeste"

    resultado = reequilibrio_export.exportar("15 00716/2022", template, {"CAP": "Sul"})
    assert resultado.avisos == simulado.avisos


async def test_override_igual_ao_cadastro_nao_e_simulacao():
    _indices_para_fevereiro()
    contrato = {"regioes": {FAMILIA_CAP: "Nordeste"}}
    efetivas, simuladas = regioes_efetivas(contrato, {"CAP": "NORDESTE", "EMULSOES": None})
    assert efetivas == {FAMILIA_CAP: "Nordeste"} and simuladas == {}


async def test_override_com_regiao_sem_preco_e_recusado():
    _indices_para_fevereiro()
    with pytest.raises(ExportacaoImpossivel) as erro:
        regioes_efetivas({"regioes": {}}, {"EMULSOES": "Centro-Oeste"})
    assert erro.value.faltando == ["regiao_emulsoes"]


async def test_sem_data_base_informa_o_campo():
    contrato_id = contratos_repo.registrar_do_pdf({**HEADER, "Data Base": ""})
    with pytest.raises(ExportacaoImpossivel) as erro:
        reequilibrio_export.calcular(contratos_repo.buscar_por_id(contrato_id))
    assert erro.value.faltando == ["data_base"]


async def test_indices_ausentes_vem_na_lista_faltando():
    await _contrato_com_medicoes()
    with pytest.raises(ExportacaoImpossivel) as erro:
        reequilibrio_export.calcular(contratos_repo.buscar("15 00716/2022"))
    assert erro.value.faltando
    assert all(f in erro.value.mensagem for f in erro.value.faltando)


def test_serializar_aplica_as_formulas_do_art_16():
    a, fator, d = Decimal("208133.17"), Decimal("-0.1839"), Decimal("-0.0758")
    calculo = Calculo(
        contrato={"id": 7, "numero": "15 00716/2022", "data_base": date(2022, 1, 1)},
        regioes={FAMILIA_CAP: "Nordeste"},
        simuladas={},
        grupos=[Grupo("AQUISIÇÃO DE CAP 50/70", FAMILIA_CAP, [Linha(date(2023, 1, 1), a, fator, d)])],
        descartadas=0,
        avisos=[],
    )
    dados = serializar(calculo)
    (familia,) = dados["familias"]
    assert familia["rotulo"] == "Aquisição de CAP"
    (linha,) = familia["produtos"][0]["linhas"]
    assert linha["b"] == Decimal("-38275.68")  # TRUNC(-38275.689963, 2)
    assert linha["c"] == a * d
    assert linha["e"] == a * d - Decimal("-38275.68")
    assert linha["f"] == linha["e"] * (1 - Decimal("0.0511"))
    assert familia["produtos"][0]["subtotal"] == familia["subtotal"] == dados["total"] == linha["f"]
    assert dados["parametros"] == {
        "data_base": date(2022, 1, 1), "regioes": {FAMILIA_CAP: "Nordeste"},
        "simulacao": False, "lucro": Decimal("0.0511"),
    }
    assert dados["contrato"] == {"id": 7, "numero": "15 00716/2022"}


def _fixar_regiao(regiao):
    contrato = contratos_repo.buscar("15 00716/2022")
    [item] = medicoes_repo.listar_itens(contrato["id"])
    medicoes_repo.atualizar_item(contrato["id"], item["id"], {"regiao_cap": regiao})
    return contrato


async def test_regiao_do_item_prevalece_sobre_cadastro_e_simulacao():
    await _contrato_com_medicoes()
    _indices_para_fevereiro()
    contrato = _fixar_regiao("Sul")  # cadastro: Nordeste
    sul = Decimal("3.45") / Decimal("4.29019") - 1

    for override in (None, {"CAP": "Nordeste"}):
        calculo = reequilibrio_export.calcular(contrato, override)
        [linha] = calculo.grupos[0].linhas
        assert linha.regiao_manual == "Sul"
        assert abs(linha.delta_p - sul) < Decimal("1e-20")
    assert any("região própria" in a for a in calculo.avisos)
    assert reequilibrio_export.serializar(calculo)["familias"][0]["produtos"][0][
        "linhas"][0]["regiao_manual"] == "Sul"


async def test_regiao_manual_sem_indice_aparece_em_faltando():
    await _contrato_com_medicoes()
    _indices_para_fevereiro()
    indices_repo.gravar_precos_anp([semana(date(2023, 2, 13), "3.1", regiao="Norte")])
    contrato = _fixar_regiao("Norte")  # Norte não tem a semana-base de jan/2022
    with pytest.raises(ExportacaoImpossivel) as erro:
        reequilibrio_export.calcular(contrato)
    assert any("Norte" in f for f in erro.value.faltando)


async def test_linha_com_regiao_manual_e_marcada_na_planilha(template):
    grupos = [
        Grupo("Aquisição de CAP 50/70", FAMILIA_CAP, [
            Linha(date(2023, 2, 1), Decimal("100"), Decimal("-0.18"), Decimal("-0.07")),
            Linha(date(2023, 2, 1), Decimal("50"), Decimal("-0.18"), Decimal("-0.19"), "Sul"),
        ])
    ]
    contrato = {"numero": "15 00716/2022", "data_base": date(2022, 1, 1)}
    ws = _aba(gerar_planilha(contrato, grupos, template))

    comum, marcada = PRIMEIRA_LINHA + 1, PRIMEIRA_LINHA + 2
    assert ws.cell(comum, COL_DESCRICAO).value == f"=B{PRIMEIRA_LINHA}"
    assert ws.cell(marcada, COL_DESCRICAO).value == f'=B{PRIMEIRA_LINHA}&" *"'
    assert ws.cell(marcada, COL_MES).fill.fgColor.rgb.endswith(COR_REGIAO_MANUAL)
    assert not ws.cell(comum, COL_MES).fill.fgColor.rgb.endswith(COR_REGIAO_MANUAL)
    assert ws.cell(marcada, COL_REAJUSTAMENTO).value == f"=TRUNC(E{marcada}*D{marcada},2)"

    textos = [ws.cell(r, COL_INICIO).value for r in range(marcada, ws.max_row + 1)]
    assert "* Região ANP definida no registro: Aquisição de CAP — Sul" in textos


async def test_sem_regiao_manual_nao_ha_nota(template):
    ws = _aba(gerar_planilha({"numero": "x", "data_base": date(2022, 1, 1)}, _grupos(), template))
    textos = [str(ws.cell(r, COL_INICIO).value or "") for r in range(PRIMEIRA_LINHA, ws.max_row + 1)]
    assert not any(t.startswith("*") for t in textos)


async def test_centro_oeste_sem_preco_usa_brasil_e_avisa_na_planilha(template):
    await _contrato_com_medicoes()
    _indices_para_fevereiro()
    # O CAP do contrato passa a ser Centro-Oeste, só com preços de Brasil.
    for linha in indices_repo.listar_precos_anp(regiao="Nordeste"):
        indices_repo.gravar_precos_anp([{**linha, "regiao": "Brasil"}])
    # Uma semana fora dos meses do cálculo, para Centro-Oeste ser uma região válida.
    indices_repo.gravar_precos_anp([semana(date(2020, 1, 6), "3.5", regiao="Centro-Oeste")])
    contrato = contratos_repo.buscar("15 00716/2022")

    calculo = reequilibrio_export.calcular(contrato, {"CAP": "Centro-Oeste"})
    assert any(
        a.startswith("Preço ANP de Centro-Oeste indisponível em") and a.endswith("usado o preço de Brasil.")
        for a in calculo.avisos
    )
    for aviso in calculo.avisos:
        aviso.encode("latin-1")

    resultado = reequilibrio_export.gerar(calculo, template)
    ws = _aba(resultado.conteudo)
    textos = [str(ws.cell(r, COL_INICIO).value or "") for r in range(PRIMEIRA_LINHA, ws.max_row + 1)]
    assert any(t.startswith("Preço ANP de Centro-Oeste indisponível") for t in textos)
