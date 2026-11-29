"""SpotCalibrationService (demarcação) e FrameProcessor (atualização do status)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.core.models import (
    AcessoNegado,
    DadosInvalidos,
    Demarcacao,
    Detection,
    NaoEncontrado,
    Point,
    SpotStatus,
)
from app.core.services import SpotCalibrationService
from auxiliares import frame, quadrado


@pytest.fixture
def cenario(amb):
    admin = amb.admin()
    estacionamento = amb.estacionamento(admin)
    camera = amb.camera(admin, estacionamento.id)
    return admin, camera


def _ocupar(amb, vaga_id):
    vaga = amb.vagas.buscar(vaga_id)
    vaga.status = SpotStatus.OCUPADA
    amb.vagas.salvar(vaga)


class TestDefinirVagas:
    def test_cria_vagas(self, amb, cenario):
        admin, camera = cenario
        vagas = amb.calibracao.definir_vagas(
            admin,
            camera.id,
            [Demarcacao(" A1 ", quadrado(0)), Demarcacao("A2", quadrado(20), preferencial=True)],
        )
        assert [(v.rotulo, v.preferencial, v.status) for v in vagas] == [
            ("A1", False, SpotStatus.DESCONHECIDA),
            ("A2", True, SpotStatus.DESCONHECIDA),
        ]
        assert {v.estacionamento_id for v in vagas} == {camera.estacionamento_id}
        assert len(amb.calibracao.listar_vagas(admin, camera.id)) == 2

    def test_atualiza_mantendo_id_status_e_sessao_e_remove_as_ausentes(self, amb, cenario):
        admin, camera = cenario
        a1, a2 = amb.calibracao.definir_vagas(
            admin, camera.id, [Demarcacao("A1", quadrado(0)), Demarcacao("A2", quadrado(20))]
        )
        motorista_a1, motorista_a2 = amb.motorista(), amb.motorista()
        for vaga, motorista in ((a1, motorista_a1), (a2, motorista_a2)):
            _ocupar(amb, vaga.id)
            amb.sessao_service.registrar(motorista, vaga.id)

        vagas = amb.calibracao.definir_vagas(
            admin,
            camera.id,
            [Demarcacao("B1", quadrado(5), id=a1.id, preferencial=True), Demarcacao("A3", quadrado(40))],
        )

        atualizada = next(v for v in vagas if v.id == a1.id)
        assert (atualizada.rotulo, atualizada.poligono[0], atualizada.preferencial) == ("B1", Point(5, 0), True)
        assert atualizada.status == SpotStatus.OCUPADA
        assert amb.sessoes.sessao_ativa(motorista_a1.id) is not None
        assert amb.vagas.buscar(a2.id) is None
        assert amb.sessoes.sessao_ativa(motorista_a2.id) is None  # encerrada com a vaga
        assert {v.rotulo for v in amb.vagas.listar_por_camera(camera.id)} == {"B1", "A3"}

    def test_lista_vazia_remove_todas(self, amb, cenario):
        admin, camera = cenario
        amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        assert amb.calibracao.definir_vagas(admin, camera.id, []) == []
        assert amb.vagas.listar_por_camera(camera.id) == []

    def test_rotulo_pode_trocar_entre_vagas_da_mesma_camera(self, amb, cenario):
        admin, camera = cenario
        a1, a2 = amb.calibracao.definir_vagas(
            admin, camera.id, [Demarcacao("A1", quadrado(0)), Demarcacao("A2", quadrado(20))]
        )
        vagas = amb.calibracao.definir_vagas(
            admin,
            camera.id,
            [Demarcacao("A2", quadrado(0), id=a1.id), Demarcacao("A1", quadrado(20), id=a2.id)],
        )
        assert {v.id: v.rotulo for v in vagas} == {a1.id: "A2", a2.id: "A1"}

    @pytest.mark.parametrize(
        ("poligono", "mensagem"),
        [
            ([Point(0, 0), Point(1, 0), Point(1, 1)], "exatamente 4 pontos"),
            ([Point(0, 0), Point(10, 10), Point(10, 0), Point(0, 10)], "não podem se cruzar"),
            ([Point(0, 0), Point(0, 0), Point(1, 1), Point(0, 1)], "repetidos"),
        ],
    )
    def test_poligono_invalido(self, amb, cenario, poligono, mensagem):
        admin, camera = cenario
        with pytest.raises(DadosInvalidos, match=mensagem):
            amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", poligono)])

    def test_rotulo_vazio(self, amb, cenario):
        admin, camera = cenario
        with pytest.raises(DadosInvalidos, match="Rótulo"):
            amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao(" ", quadrado())])

    def test_rotulos_repetidos_na_lista(self, amb, cenario):
        admin, camera = cenario
        with pytest.raises(DadosInvalidos, match="Rótulos repetidos.*A1"):
            amb.calibracao.definir_vagas(
                admin, camera.id, [Demarcacao("A1", quadrado(0)), Demarcacao("A1", quadrado(20))]
            )

    def test_rotulo_usado_em_outra_camera_do_estacionamento(self, amb, cenario):
        admin, camera = cenario
        outra = amb.camera(admin, camera.estacionamento_id, nome="Outra")
        amb.calibracao.definir_vagas(admin, outra.id, [Demarcacao("A1", quadrado())])
        with pytest.raises(DadosInvalidos, match="Rótulos repetidos"):
            amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])

    def test_id_repetido(self, amb, cenario):
        admin, camera = cenario
        (a1,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        with pytest.raises(DadosInvalidos, match="mais de uma vez"):
            amb.calibracao.definir_vagas(
                admin,
                camera.id,
                [Demarcacao("A1", quadrado(0), id=a1.id), Demarcacao("A2", quadrado(20), id=a1.id)],
            )

    def test_id_de_outra_camera(self, amb, cenario):
        admin, camera = cenario
        outra = amb.camera(admin, camera.estacionamento_id, nome="Outra")
        (alheia,) = amb.calibracao.definir_vagas(admin, outra.id, [Demarcacao("Z1", quadrado())])
        with pytest.raises(DadosInvalidos, match="não pertencem a esta câmera"):
            amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("Z1", quadrado(), id=alheia.id)])

    def test_exige_gestao_e_camera_existente(self, amb, cenario):
        _, camera = cenario
        with pytest.raises(AcessoNegado):
            amb.calibracao.definir_vagas(amb.admin(), camera.id, [])
        with pytest.raises(NaoEncontrado):
            amb.calibracao.listar_vagas(amb.admin(), "fantasma")


class TestEditarERemoverVaga:
    def test_editar(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        editada = amb.calibracao.editar_vaga(
            admin, vaga.id, rotulo=" B1 ", poligono=quadrado(50), preferencial=True
        )
        assert (editada.rotulo, editada.poligono[0], editada.preferencial) == ("B1", Point(50, 0), True)
        assert amb.vagas.buscar(vaga.id).rotulo == "B1"

    def test_editar_sem_campos_mantem_a_vaga(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        assert amb.calibracao.editar_vaga(admin, vaga.id).rotulo == "A1"

    def test_editar_mantendo_o_proprio_rotulo(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        assert amb.calibracao.editar_vaga(admin, vaga.id, rotulo="A1").rotulo == "A1"

    def test_editar_com_rotulo_de_outra_vaga(self, amb, cenario):
        admin, camera = cenario
        a1, _ = amb.calibracao.definir_vagas(
            admin, camera.id, [Demarcacao("A1", quadrado(0)), Demarcacao("A2", quadrado(20))]
        )
        with pytest.raises(DadosInvalidos, match="Rótulos repetidos"):
            amb.calibracao.editar_vaga(admin, a1.id, rotulo="A2")

    def test_editar_poligono_invalido(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        with pytest.raises(DadosInvalidos):
            amb.calibracao.editar_vaga(admin, vaga.id, poligono=quadrado()[:3])

    def test_editar_exige_gestao_e_vaga_existente(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        with pytest.raises(AcessoNegado):
            amb.calibracao.editar_vaga(amb.admin(), vaga.id, rotulo="X")
        with pytest.raises(NaoEncontrado):
            amb.calibracao.editar_vaga(admin, "fantasma")

    def test_remover_encerra_a_sessao(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        motorista = amb.motorista()
        _ocupar(amb, vaga.id)
        amb.sessao_service.registrar(motorista, vaga.id)

        amb.calibracao.remover_vaga(admin, vaga.id)

        assert amb.vagas.buscar(vaga.id) is None
        assert amb.sessoes.sessao_ativa(motorista.id) is None

    def test_remover_sem_servico_de_sessoes(self, amb, cenario):
        admin, camera = cenario
        calibracao = SpotCalibrationService(amb.vagas, amb.cameras)
        (vaga,) = calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        calibracao.remover_vaga(admin, vaga.id)
        assert amb.vagas.buscar(vaga.id) is None

    def test_remover_exige_gestao_e_vaga_existente(self, amb, cenario):
        admin, camera = cenario
        (vaga,) = amb.calibracao.definir_vagas(admin, camera.id, [Demarcacao("A1", quadrado())])
        with pytest.raises(AcessoNegado):
            amb.calibracao.remover_vaga(amb.admin(), vaga.id)
        with pytest.raises(NaoEncontrado):
            amb.calibracao.remover_vaga(admin, "fantasma")


class TestFrameProcessor:
    @pytest.fixture
    def vagas(self, amb, cenario):
        _, camera = cenario
        return camera, amb.vaga(camera, "A1", x=0), amb.vaga(camera, "A2", x=20)

    def test_classifica_salva_e_publica_so_as_mudancas(self, amb, vagas):
        camera, a1, a2 = vagas
        amb.detector.deteccoes = [Detection(quadrado(0), 0.9)]

        mudancas = amb.processador.processar(camera, frame())

        assert {(m.vaga_id, m.status_anterior, m.status_novo) for m in mudancas} == {
            (a1.id, SpotStatus.DESCONHECIDA, SpotStatus.OCUPADA),
            (a2.id, SpotStatus.DESCONHECIDA, SpotStatus.LIVRE),
        }
        assert amb.eventos.eventos == mudancas
        assert amb.vagas.buscar(a1.id).status == SpotStatus.OCUPADA
        assert mudancas[0].timestamp == amb.vagas.buscar(mudancas[0].vaga_id).atualizado_em

        assert amb.processador.processar(camera, frame()) == []  # nada mudou
        assert len(amb.eventos.eventos) == 2

    def test_vaga_liberada_encerra_a_sessao(self, amb, vagas):
        camera, a1, _ = vagas
        amb.detector.deteccoes = [Detection(quadrado(0), 0.9)]
        amb.processador.processar(camera, frame())
        motorista = amb.motorista()
        amb.sessao_service.registrar(motorista, a1.id)

        amb.detector.deteccoes = []
        amb.processador.processar(camera, frame())

        sessao = amb.sessoes.sessoes_ativas_na_vaga(a1.id)
        assert sessao == []
        assert amb.sessoes.sessao_ativa(motorista.id) is None

    def test_marcar_desconhecidas(self, amb, vagas):
        camera, a1, _ = vagas
        amb.processador.processar(camera, frame())
        mudancas = amb.processador.marcar_desconhecidas(camera)
        assert len(mudancas) == 2
        assert {m.status_novo for m in mudancas} == {SpotStatus.DESCONHECIDA}
        assert amb.processador.marcar_desconhecidas(camera) == []

    def test_sem_servico_de_sessoes(self, amb, vagas):
        camera, *_ = vagas
        amb.processador.sessoes = None
        assert len(amb.processador.processar(camera, frame())) == 2

    def test_ignora_vagas_sem_status_calculado(self, amb, vagas):
        camera, a1, _ = vagas

        class EstrategiaParcial:
            def classificar(self, vagas, deteccoes):
                return {a1.id: SpotStatus.LIVRE}

        amb.processador.estrategia = EstrategiaParcial()
        mudancas = amb.processador.processar(camera, frame())
        assert [m.vaga_id for m in mudancas] == [a1.id]


def test_sessao_encerrada_no_momento_da_liberacao(amb, cenario):
    _, camera = cenario
    vaga = amb.vaga(camera, "A1", status=SpotStatus.OCUPADA)
    motorista = amb.motorista()
    amb.sessao_service.registrar(motorista, vaga.id)
    momento = datetime(2026, 11, 16, 15, 0, tzinfo=timezone.utc)
    amb.sessao_service.vaga_liberada(vaga.id, momento)
    (sessao,) = amb.sessoes._filtrar(lambda s: s.usuario_id == motorista.id)
    assert sessao.fim == momento
