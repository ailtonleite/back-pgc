"""OccupancyService, HistoryService e ParkingSessionService."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core.models import (
    AcessoNegado,
    DadosInvalidos,
    NaoEncontrado,
    OccupancySnapshot,
    SpotStatus,
)
from app.core.services import FUSO_PADRAO

UTC = timezone.utc
SEGUNDA = datetime(2026, 11, 16, tzinfo=UTC)  # 16/11/2026 é segunda-feira


@pytest.fixture
def cenario(amb):
    """Estacionamento ativo com A1 ocupada (preferencial), A2 livre e A3 desconhecida."""
    admin = amb.admin()
    estacionamento = amb.estacionamento(admin)
    camera = amb.camera(admin, estacionamento.id, nome="Entrada")
    amb.vaga(camera, "A1", 0, SpotStatus.OCUPADA, preferencial=True)
    amb.vaga(camera, "A2", 20, SpotStatus.LIVRE)
    amb.vaga(camera, "A3", 40)
    return admin, estacionamento, camera


class TestOccupancyService:
    def test_estado_atual_e_nomes_das_cameras(self, amb, cenario):
        _, estacionamento, camera = cenario
        motorista = amb.motorista()
        assert len(amb.ocupacao.estado_atual(estacionamento.id, motorista)) == 3
        assert amb.ocupacao.nomes_cameras(estacionamento.id, motorista) == {camera.id: "Entrada"}

    def test_totais(self, amb, cenario):
        _, estacionamento, _ = cenario
        totais = amb.ocupacao.totais(estacionamento.id)
        assert (totais.total, totais.livres, totais.ocupadas) == (3, 1, 1)

    def test_totais_com_preferenciais(self, amb, cenario):
        _, estacionamento, _ = cenario
        geral, preferenciais = amb.ocupacao.totais_com_preferenciais(estacionamento.id)
        assert (geral.total, geral.livres, geral.ocupadas) == (3, 1, 1)
        assert (preferenciais.total, preferenciais.livres, preferenciais.ocupadas) == (1, 0, 1)

    def test_inativo_so_para_os_responsaveis(self, amb, cenario):
        admin, estacionamento, _ = cenario
        amb.estacionamento_service.editar(admin, estacionamento.id, ativo=False)
        assert len(amb.ocupacao.estado_atual(estacionamento.id, admin)) == 3
        for usuario in (None, amb.motorista()):
            with pytest.raises(NaoEncontrado):
                amb.ocupacao.estado_atual(estacionamento.id, usuario)

    def test_inexistente(self, amb):
        with pytest.raises(NaoEncontrado):
            amb.ocupacao.nomes_cameras("fantasma")


def _snapshot(estacionamento_id, momento, ocupadas, total=10):
    return OccupancySnapshot(momento, estacionamento_id, total, total - ocupadas, ocupadas)


class TestHistoryService:
    def test_registrar_snapshots_so_dos_ativos(self, amb, cenario):
        admin, estacionamento, _ = cenario
        amb.estacionamento(admin, ativo=False, nome="Inativo")
        (snapshot,) = amb.historico_service.registrar_snapshots()
        assert (snapshot.estacionamento_id, snapshot.total, snapshot.ocupadas) == (estacionamento.id, 3, 1)
        consultados = amb.historico.consultar_snapshots(
            estacionamento.id, snapshot.timestamp - timedelta(seconds=1), snapshot.timestamp
        )
        assert len(consultados) == 1

    @pytest.mark.parametrize(
        ("granularidade", "esperado"),
        [
            # 13:10Z e 13:40Z caem em 10:10 e 10:40 em Brasília; 02:00Z do dia 17 é 23:00 do dia 16.
            ("minuto", ["2026-11-16T10:10:00-03:00", "2026-11-16T10:40:00-03:00", "2026-11-16T23:00:00-03:00", "2026-11-18T12:00:00-03:00"]),
            ("hora", ["2026-11-16T10:00:00-03:00", "2026-11-16T23:00:00-03:00", "2026-11-18T12:00:00-03:00"]),
            ("dia", ["2026-11-16T00:00:00-03:00", "2026-11-18T00:00:00-03:00"]),
            ("semana", ["2026-11-16T00:00:00-03:00"]),
        ],
    )
    def test_consultar_agrupa_no_fuso_de_brasilia(self, amb, cenario, granularidade, esperado):
        admin, estacionamento, _ = cenario
        for momento, ocupadas in [
            (SEGUNDA.replace(hour=13, minute=10, second=30), 2),
            (SEGUNDA.replace(hour=13, minute=40), 4),
            (SEGUNDA + timedelta(days=1, hours=2), 6),
            (SEGUNDA + timedelta(days=2, hours=15), 8),  # quarta-feira
        ]:
            amb.historico.salvar_snapshot(_snapshot(estacionamento.id, momento, ocupadas))

        agregados = amb.historico_service.consultar(
            admin, estacionamento.id, SEGUNDA, SEGUNDA + timedelta(days=7), granularidade
        )

        assert [a.timestamp.isoformat() for a in agregados] == esperado
        assert all(a.timestamp.utcoffset() == timedelta(hours=-3) for a in agregados)

    def test_consultar_calcula_a_media_do_periodo(self, amb, cenario):
        admin, estacionamento, _ = cenario
        for minuto, ocupadas in [(0, 2), (20, 4), (40, 9)]:
            amb.historico.salvar_snapshot(
                _snapshot(estacionamento.id, SEGUNDA.replace(hour=13, minute=minuto), ocupadas)
            )
        (hora,) = amb.historico_service.consultar(
            admin, estacionamento.id, SEGUNDA, SEGUNDA + timedelta(days=1), "hora"
        )
        assert (hora.total, hora.ocupadas, hora.livres) == (10, 5, 5)
        assert hora.estacionamento_id == estacionamento.id

    def test_consultar_ignora_outros_estacionamentos_e_fora_do_intervalo(self, amb, cenario):
        admin, estacionamento, _ = cenario
        amb.historico.salvar_snapshot(_snapshot("outro", SEGUNDA.replace(hour=12), 1))
        amb.historico.salvar_snapshot(_snapshot(estacionamento.id, SEGUNDA - timedelta(hours=1), 1))
        assert amb.historico_service.consultar(
            admin, estacionamento.id, SEGUNDA, SEGUNDA + timedelta(days=1), "hora"
        ) == []

    def test_consultar_validacoes(self, amb, cenario):
        admin, estacionamento, _ = cenario
        with pytest.raises(DadosInvalidos, match="Granularidade"):
            amb.historico_service.consultar(admin, estacionamento.id, SEGUNDA, SEGUNDA + timedelta(1), "mes")
        with pytest.raises(DadosInvalidos, match="anterior ao fim"):
            amb.historico_service.consultar(admin, estacionamento.id, SEGUNDA, SEGUNDA, "hora")
        with pytest.raises(AcessoNegado):
            amb.historico_service.consultar(amb.admin(), estacionamento.id, SEGUNDA, SEGUNDA + timedelta(1), "hora")

    def test_relatorio(self, amb, cenario):
        admin, estacionamento, _ = cenario
        amb.historico.salvar_snapshot(_snapshot(estacionamento.id, SEGUNDA.replace(hour=12), 2))
        amb.historico.salvar_snapshot(_snapshot(estacionamento.id, SEGUNDA.replace(hour=18), 6))
        fim = SEGUNDA + timedelta(days=1)

        relatorio = amb.historico_service.gerar_relatorio(admin, estacionamento.id, SEGUNDA, fim)

        assert relatorio["inicio"] == SEGUNDA and relatorio["fim"] == fim
        assert relatorio["media"] == pytest.approx(0.4)
        assert relatorio["pico"] == pytest.approx(0.6)
        assert relatorio["horario_pico"] == SEGUNDA.replace(hour=18)
        assert relatorio["horario_pico"].tzinfo == FUSO_PADRAO

    def test_relatorio_sem_dados(self, amb, cenario):
        admin, estacionamento, _ = cenario
        relatorio = amb.historico_service.gerar_relatorio(
            admin, estacionamento.id, SEGUNDA, SEGUNDA + timedelta(days=1)
        )
        assert (relatorio["media"], relatorio["pico"], relatorio["horario_pico"]) == (None, None, None)

    def test_relatorio_validacoes(self, amb, cenario):
        admin, estacionamento, _ = cenario
        with pytest.raises(DadosInvalidos):
            amb.historico_service.gerar_relatorio(admin, estacionamento.id, SEGUNDA, SEGUNDA - timedelta(1))
        with pytest.raises(AcessoNegado):
            amb.historico_service.gerar_relatorio(amb.motorista(), estacionamento.id, SEGUNDA, SEGUNDA + timedelta(1))


class TestParkingSessionService:
    def test_registrar_em_vaga_ocupada(self, amb, cenario):
        _, estacionamento, _ = cenario
        motorista = amb.motorista()
        sessao = amb.sessao_service.registrar(motorista, "vaga-A1")
        assert (sessao.vaga_id, sessao.estacionamento_id, sessao.ativa) == ("vaga-A1", estacionamento.id, True)
        sessao_atual, vaga = amb.sessao_service.atual(motorista)
        assert sessao_atual.id == sessao.id and vaga.rotulo == "A1"

    @pytest.mark.parametrize("vaga_id", ["vaga-A2", "vaga-A3"])
    def test_recusa_vaga_que_nao_esta_ocupada(self, amb, cenario, vaga_id):
        with pytest.raises(DadosInvalidos, match="não está ocupada"):
            amb.sessao_service.registrar(amb.motorista(), vaga_id)

    def test_vaga_inexistente(self, amb):
        with pytest.raises(NaoEncontrado):
            amb.sessao_service.registrar(amb.motorista(), "fantasma")

    def test_registrar_de_novo_na_mesma_vaga_mantem_a_sessao(self, amb, cenario):
        motorista = amb.motorista()
        primeira = amb.sessao_service.registrar(motorista, "vaga-A1")
        assert amb.sessao_service.registrar(motorista, "vaga-A1").id == primeira.id

    def test_registrar_em_outra_vaga_encerra_a_anterior(self, amb, cenario):
        _, _, camera = cenario
        amb.vaga(camera, "A4", 60, SpotStatus.OCUPADA)
        motorista = amb.motorista()
        primeira = amb.sessao_service.registrar(motorista, "vaga-A1")
        segunda = amb.sessao_service.registrar(motorista, "vaga-A4")
        assert amb.sessoes.sessao_ativa(motorista.id).id == segunda.id
        assert amb.sessoes.sessoes_ativas_na_vaga("vaga-A1") == []
        assert primeira.id != segunda.id

    def test_atual_sem_sessao(self, amb):
        assert amb.sessao_service.atual(amb.motorista()) is None

    def test_atual_com_vaga_removida_encerra_a_sessao(self, amb, cenario):
        motorista = amb.motorista()
        amb.sessao_service.registrar(motorista, "vaga-A1")
        amb.vagas.remover("vaga-A1")
        assert amb.sessao_service.atual(motorista) is None
        assert amb.sessoes.sessao_ativa(motorista.id) is None

    def test_encerrar(self, amb, cenario):
        motorista = amb.motorista()
        amb.sessao_service.registrar(motorista, "vaga-A1")
        amb.sessao_service.encerrar(motorista)
        assert amb.sessao_service.atual(motorista) is None
        with pytest.raises(NaoEncontrado):
            amb.sessao_service.encerrar(motorista)

    def test_vaga_removida(self, amb, cenario):
        motoristas = [amb.motorista(), amb.motorista()]
        for motorista in motoristas:
            amb.sessao_service.registrar(motorista, "vaga-A1")
        amb.sessao_service.vaga_removida("vaga-A1")
        assert all(amb.sessoes.sessao_ativa(m.id) is None for m in motoristas)
