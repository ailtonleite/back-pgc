"""Entidades de domínio (core/models.py)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.core.models import (
    Camera,
    DadosInvalidos,
    OccupancySnapshot,
    ParkingLot,
    ParkingSession,
    ParkingSpot,
    Point,
    Role,
    SpotStatus,
    User,
    diagnosticar_poligono,
)
from auxiliares import quadrado

T0 = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)


def _vaga(poligono=None, status=SpotStatus.DESCONHECIDA) -> ParkingSpot:
    return ParkingSpot("v1", "L", "C", "A1", poligono or quadrado(0, 0, 10), status)


class TestDiagnosticarPoligono:
    def test_quadrado_valido(self):
        assert diagnosticar_poligono(quadrado()) is None

    def test_pontos_repetidos(self):
        pontos = [Point(0, 0), Point(10, 0), Point(10, 0), Point(0, 10)]
        assert "repetidos" in diagnosticar_poligono(pontos)

    def test_pontos_alinhados_tem_area_zero(self):
        pontos = [Point(0, 0), Point(1, 0), Point(2, 0), Point(3, 0)]
        assert "área positiva" in diagnosticar_poligono(pontos)

    def test_lados_cruzados(self):
        gravata = [Point(0, 0), Point(10, 10), Point(10, 0), Point(0, 10)]
        assert "não podem se cruzar" in diagnosticar_poligono(gravata)


class TestParkingSpot:
    def test_area(self):
        assert _vaga().area() == pytest.approx(100)

    @pytest.mark.parametrize(
        ("deteccao", "esperado"),
        [
            (quadrado(0, 0, 10), 1.0),  # cobre a vaga inteira
            (quadrado(-5, -5, 30), 1.0),  # maior que a vaga: limitado a 1
            (quadrado(5, 0, 10), 0.5),  # metade
            (quadrado(50, 50, 10), 0.0),  # sem interseção
        ],
    )
    def test_fracao_coberta(self, deteccao, esperado):
        assert _vaga().fracao_coberta(deteccao) == pytest.approx(esperado)

    def test_fracao_coberta_corrige_deteccao_com_lados_cruzados(self):
        gravata = [Point(0, 0), Point(10, 10), Point(10, 0), Point(0, 10)]
        assert 0 < _vaga().fracao_coberta(gravata) <= 1

    def test_fracao_coberta_de_vaga_sem_area_e_zero(self):
        degenerada = _vaga([Point(0, 0), Point(1, 0), Point(2, 0), Point(3, 0)])
        assert degenerada.fracao_coberta(quadrado()) == 0.0

    def test_atualizar_status_so_informa_mudanca_real(self):
        vaga = _vaga()
        antes = vaga.atualizado_em
        assert vaga.atualizar_status(SpotStatus.OCUPADA) is True
        assert vaga.status == SpotStatus.OCUPADA
        assert vaga.atualizado_em >= antes
        marcado = vaga.atualizado_em
        assert vaga.atualizar_status(SpotStatus.OCUPADA) is False
        assert vaga.atualizado_em == marcado

    def test_vaga_comum_por_padrao(self):
        assert _vaga().preferencial is False


def test_ativar_e_desativar_estacionamento_e_camera():
    estacionamento = ParkingLot("L", "UFABC")
    camera = Camera("C", "L", "Entrada", "x.mp4", "arquivo")
    assert not estacionamento.ativo and not camera.ativa
    estacionamento.ativar()
    camera.ativar()
    assert estacionamento.ativo and camera.ativa
    estacionamento.desativar()
    camera.desativar()
    assert not estacionamento.ativo and not camera.ativa


class TestOccupancySnapshot:
    def test_taxa_sem_vagas_e_zero(self):
        assert OccupancySnapshot(T0, "L", 0, 0, 0).taxa_ocupacao == 0.0

    def test_taxa(self):
        assert OccupancySnapshot(T0, "L", 4, 1, 3).taxa_ocupacao == 0.75

    def test_de_vagas_conta_por_status(self):
        vagas = [
            _vaga(status=SpotStatus.LIVRE),
            _vaga(status=SpotStatus.OCUPADA),
            _vaga(status=SpotStatus.OCUPADA),
            _vaga(status=SpotStatus.DESCONHECIDA),
        ]
        snapshot = OccupancySnapshot.de_vagas("L", iter(vagas))
        assert (snapshot.total, snapshot.livres, snapshot.ocupadas) == (4, 1, 2)
        assert snapshot.estacionamento_id == "L"
        assert snapshot.timestamp.tzinfo is not None


class TestUser:
    def test_admin_gerencia_apenas_os_seus(self):
        admin = User("u", "Ana", "a@x.com", "h", Role.ADMIN, estacionamentos=["L1"])
        assert admin.e_admin()
        assert admin.pode_gerenciar("L1")
        assert not admin.pode_gerenciar("L2")

    def test_motorista_nunca_gerencia(self):
        motorista = User("u", "Bia", "b@x.com", "h", Role.MOTORISTA, estacionamentos=["L1"])
        assert not motorista.e_admin()
        assert not motorista.pode_gerenciar("L1")


class TestParkingSession:
    def test_encerrar(self):
        sessao = ParkingSession("s", "u", "v", "L", inicio=T0)
        assert sessao.ativa
        sessao.encerrar(T0 + timedelta(minutes=30))
        assert not sessao.ativa
        assert sessao.duracao() == timedelta(minutes=30)

    def test_encerrar_sem_momento_usa_agora(self):
        sessao = ParkingSession("s", "u", "v", "L")
        sessao.encerrar()
        assert sessao.fim is not None

    def test_nao_encerra_duas_vezes(self):
        sessao = ParkingSession("s", "u", "v", "L")
        sessao.encerrar()
        with pytest.raises(DadosInvalidos):
            sessao.encerrar()

    def test_duracao_de_sessao_ativa(self):
        sessao = ParkingSession("s", "u", "v", "L", inicio=T0)
        assert sessao.duracao(T0 + timedelta(hours=2)) == timedelta(hours=2)
        assert sessao.duracao() > timedelta(0)
