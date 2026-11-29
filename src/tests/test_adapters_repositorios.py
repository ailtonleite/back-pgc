"""Repositórios: o mesmo contrato verificado em todas as implementações.

- estacionamentos, câmeras, histórico, sessões e usuários: memória e SQL (SQLite);
- vagas: memória e DynamoDB (simulado pelo moto).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from app.adapters.database import (
    DynamoSpotRepository,
    InMemoryCameraRepository,
    InMemoryHistoryRepository,
    InMemoryParkingLotRepository,
    InMemorySessionRepository,
    InMemorySpotRepository,
    InMemoryUserRepository,
    PostgresCameraRepository,
    PostgresHistoryRepository,
    PostgresParkingLotRepository,
    PostgresSessionRepository,
    PostgresUserRepository,
    _utc,
    criar_tabelas,
)
from app.core.models import (
    Camera,
    Endereco,
    OccupancySnapshot,
    ParkingLot,
    ParkingSession,
    ParkingSpot,
    Point,
    Role,
    SpotStatus,
    User,
)

T0 = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
ENDERECO = Endereco("Av. dos Estados", "5001", "Bangu", "Santo André", "SP", "09210580", "Bloco A")


@pytest.fixture
def engine():
    engine = sa.create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    criar_tabelas(engine)
    yield engine
    engine.dispose()


_IMPLEMENTACOES = {
    "estacionamentos": (InMemoryParkingLotRepository, PostgresParkingLotRepository),
    "cameras": (InMemoryCameraRepository, PostgresCameraRepository),
    "historico": (InMemoryHistoryRepository, PostgresHistoryRepository),
    "sessoes": (InMemorySessionRepository, PostgresSessionRepository),
    "usuarios": (InMemoryUserRepository, PostgresUserRepository),
}


@pytest.fixture(params=["memoria", "sql"])
def repo(request, engine):
    """Fábrica: ``repo("cameras")`` devolve a implementação do parâmetro atual."""

    def criar(nome):
        memoria, sql = _IMPLEMENTACOES[nome]
        return memoria() if request.param == "memoria" else sql(engine)

    criar.tipo = request.param
    return criar


# --- Estacionamentos ---


class TestEstacionamentos:
    def test_salvar_buscar_e_atualizar(self, repo):
        r = repo("estacionamentos")
        r.salvar(ParkingLot("L1", "UFABC", ENDERECO, ativo=True, criado_em=T0))
        r.salvar(ParkingLot("L2", "Sem endereço"))

        l1 = r.buscar("L1")
        assert (l1.nome, l1.endereco, l1.ativo, l1.criado_em) == ("UFABC", ENDERECO, True, T0)
        assert r.buscar("L2").endereco is None
        assert r.buscar("fantasma") is None

        l1.nome, l1.endereco = "Renomeado", None
        r.salvar(l1)
        assert (r.buscar("L1").nome, r.buscar("L1").endereco) == ("Renomeado", None)

    def test_listar(self, repo):
        r = repo("estacionamentos")
        r.salvar(ParkingLot("L1", "B", ativo=True))
        r.salvar(ParkingLot("L2", "A", ativo=False))
        assert {e.id for e in r.listar()} == {"L1", "L2"}
        assert [e.id for e in r.listar(apenas_ativos=True)] == ["L1"]
        assert {e.id for e in r.listar_por_ids(["L2", "fantasma"])} == {"L2"}
        assert r.listar_por_ids([]) == []

    def test_remover(self, repo):
        r = repo("estacionamentos")
        r.salvar(ParkingLot("L1", "UFABC"))
        r.remover("L1")
        r.remover("fantasma")
        assert r.buscar("L1") is None


def test_sql_lista_estacionamentos_em_ordem_de_nome(engine):
    r = PostgresParkingLotRepository(engine)
    for id_, nome in (("1", "Ciência"), ("2", "Alfa"), ("3", "Beta")):
        r.salvar(ParkingLot(id_, nome, ativo=True))
    assert [e.nome for e in r.listar()] == ["Alfa", "Beta", "Ciência"]
    assert [e.nome for e in r.listar_por_ids(["1", "3"])] == ["Beta", "Ciência"]


def test_sql_remover_estacionamento_apaga_as_responsabilidades(engine):
    estacionamentos, usuarios = PostgresParkingLotRepository(engine), PostgresUserRepository(engine)
    estacionamentos.salvar(ParkingLot("L1", "UFABC"))
    usuarios.salvar(User("u", "Ana", "a@x.com", "h", Role.ADMIN, estacionamentos=["L1"]))
    estacionamentos.remover("L1")
    assert usuarios.buscar("u").estacionamentos == []


# --- Câmeras ---


class TestCameras:
    def test_contrato(self, repo):
        r = repo("cameras")
        r.salvar(Camera("C1", "L1", "Entrada", "rtsp://a", "rtsp", ativa=True, criada_em=T0))
        r.salvar(Camera("C2", "L1", "Saída", "b.mp4", "arquivo"))
        r.salvar(Camera("C3", "L2", "Outra", "c", "kinesis"))

        c1 = r.buscar("C1")
        assert (c1.nome, c1.stream_url, c1.tipo_fonte, c1.ativa, c1.criada_em) == (
            "Entrada", "rtsp://a", "rtsp", True, T0
        )
        assert r.buscar("fantasma") is None
        assert {c.id for c in r.listar_por_estacionamento("L1")} == {"C1", "C2"}
        assert [c.id for c in r.listar_ativas()] == ["C1"]

        c1.desativar()
        r.salvar(c1)
        assert r.listar_ativas() == []

        r.remover("C2")
        assert {c.id for c in r.listar_por_estacionamento("L1")} == {"C1"}


# --- Histórico ---


class TestHistorico:
    def test_consultar_no_intervalo_em_ordem(self, repo):
        r = repo("historico")
        for minutos, estacionamento in ((30, "L1"), (0, "L1"), (60, "L1"), (10, "L2"), (90, "L1")):
            r.salvar_snapshot(OccupancySnapshot(T0 + timedelta(minutes=minutos), estacionamento, 10, 7, 3))

        consultados = r.consultar_snapshots("L1", T0, T0 + timedelta(hours=1))

        assert [s.timestamp for s in consultados] == [T0 + timedelta(minutes=m) for m in (0, 30, 60)]
        assert (consultados[0].total, consultados[0].livres, consultados[0].ocupadas) == (10, 7, 3)
        assert consultados[0].timestamp.tzinfo is not None

    def test_expurgar(self, repo):
        r = repo("historico")
        for horas in (0, 1, 2):
            r.salvar_snapshot(OccupancySnapshot(T0 + timedelta(hours=horas), "L1", 1, 1, 0))
        assert r.expurgar_anteriores_a(T0 + timedelta(hours=1)) == 1
        assert len(r.consultar_snapshots("L1", T0, T0 + timedelta(days=1))) == 2


# --- Sessões ---


class TestSessoes:
    def test_sessao_ativa_e_a_mais_recente(self, repo):
        r = repo("sessoes")
        r.salvar(ParkingSession("s1", "u1", "v1", "L1", inicio=T0))
        r.salvar(ParkingSession("s2", "u1", "v2", "L1", inicio=T0 + timedelta(hours=1)))
        r.salvar(ParkingSession("s3", "u1", "v3", "L1", inicio=T0 + timedelta(hours=2), fim=T0 + timedelta(hours=3)))
        assert r.sessao_ativa("u1").id == "s2"
        assert r.sessao_ativa("u2") is None

    def test_encerrar_e_sessoes_ativas_na_vaga(self, repo):
        r = repo("sessoes")
        r.salvar(ParkingSession("s1", "u1", "v1", "L1", inicio=T0))
        r.salvar(ParkingSession("s2", "u2", "v1", "L1", inicio=T0))
        assert {s.id for s in r.sessoes_ativas_na_vaga("v1")} == {"s1", "s2"}

        sessao = r.sessao_ativa("u1")
        sessao.encerrar(T0 + timedelta(minutes=5))
        r.salvar(sessao)

        assert [s.id for s in r.sessoes_ativas_na_vaga("v1")] == ["s2"]
        assert r.sessao_ativa("u1") is None

    def test_expurgar_so_as_encerradas_antigas(self, repo):
        r = repo("sessoes")
        r.salvar(ParkingSession("antiga", "u1", "v1", "L1", inicio=T0, fim=T0 + timedelta(hours=1)))
        r.salvar(ParkingSession("recente", "u2", "v1", "L1", inicio=T0, fim=T0 + timedelta(days=3)))
        r.salvar(ParkingSession("ativa", "u3", "v1", "L1", inicio=T0 - timedelta(days=10)))
        assert r.expurgar_anteriores_a(T0 + timedelta(days=1)) == 1
        assert r.sessao_ativa("u3").id == "ativa"


# --- Usuários ---


class TestUsuarios:
    def test_contrato(self, repo):
        r = repo("usuarios")
        ana = User("u1", "Ana", "ana@x.com", "h1", Role.ADMIN, estacionamentos=["L1", "L2"])
        r.salvar(ana)
        r.salvar(User("u2", "Bia", "bia@x.com", "h2", Role.MOTORISTA, placa="ABC1D23"))
        r.salvar(User("u3", "Caio", "caio@x.com", "h3", Role.ADMIN, estacionamentos=["L2"]))

        assert r.buscar("u1") == ana
        assert r.buscar("fantasma") is None
        assert r.buscar_por_email("bia@x.com").placa == "ABC1D23"
        assert r.buscar_por_email("ninguem@x.com") is None
        assert {u.id for u in r.listar_por_estacionamento("L2")} == {"u1", "u3"}
        assert r.listar_por_estacionamento("L9") == []

        ana.estacionamentos = ["L2"]
        ana.nome = "Ana Maria"
        r.salvar(ana)
        assert r.buscar("u1").nome == "Ana Maria"
        assert [u.id for u in r.listar_por_estacionamento("L1")] == []

        ana.estacionamentos = []
        r.salvar(ana)
        assert r.buscar("u1").estacionamentos == []


def test_sql_ignora_estacionamento_repetido_no_usuario(engine):
    r = PostgresUserRepository(engine)
    r.salvar(User("u", "Ana", "a@x.com", "h", Role.ADMIN, estacionamentos=["L1", "L1"]))
    assert r.buscar("u").estacionamentos == ["L1"]


def test_entidade_devolvida_e_uma_copia(repo):
    """Alterar a entidade devolvida só tem efeito depois de salvar (como em um banco)."""
    r = repo("estacionamentos")
    r.salvar(ParkingLot("L1", "UFABC"))
    copia = r.buscar("L1")
    copia.nome = "Alterado"
    assert r.buscar("L1").nome == "UFABC"


def test_utc_completa_datas_sem_fuso():
    assert _utc(datetime(2026, 1, 1)) == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert _utc(T0) is T0
    assert _utc(None) is None


# --- Vagas ---


@pytest.fixture(params=["memoria", "dynamo"])
def repo_vagas(request):
    if request.param == "memoria":
        return InMemorySpotRepository()
    pytest.importorskip("moto")
    request.getfixturevalue("tabela_dynamo")
    return DynamoSpotRepository("vagas", "us-east-1")


def _vaga(id_, camera="C1", estacionamento="L1", **campos):
    return ParkingSpot(
        id_,
        estacionamento,
        camera,
        f"R{id_}",
        [Point(0.5, 0), Point(10.25, 0), Point(10, 10), Point(0, 10)],
        atualizado_em=T0,
        **campos,
    )


class TestVagas:
    def test_salvar_e_buscar_preserva_todos_os_campos(self, repo_vagas):
        vaga = _vaga("v1", status=SpotStatus.OCUPADA, preferencial=True)
        repo_vagas.salvar(vaga)
        assert repo_vagas.buscar("v1") == vaga
        assert repo_vagas.buscar("fantasma") is None

    def test_listar(self, repo_vagas):
        repo_vagas.salvar_varias([_vaga("v1"), _vaga("v2"), _vaga("v3", camera="C2")])
        repo_vagas.salvar(_vaga("v4", camera="C3", estacionamento="L2"))
        assert {v.id for v in repo_vagas.listar_por_camera("C1")} == {"v1", "v2"}
        assert {v.id for v in repo_vagas.listar_por_estacionamento("L1")} == {"v1", "v2", "v3"}
        assert repo_vagas.listar_por_camera("C9") == []

    def test_atualizar_status(self, repo_vagas):
        vaga = _vaga("v1")
        repo_vagas.salvar(vaga)
        vaga.atualizar_status(SpotStatus.LIVRE)
        repo_vagas.salvar(vaga)
        assert repo_vagas.buscar("v1").status == SpotStatus.LIVRE
        assert len(repo_vagas.listar_por_camera("C1")) == 1

    def test_remover(self, repo_vagas):
        repo_vagas.salvar_varias([_vaga("v1"), _vaga("v2"), _vaga("v3", camera="C2")])
        repo_vagas.remover("v1")
        repo_vagas.remover("fantasma")
        assert {v.id for v in repo_vagas.listar_por_estacionamento("L1")} == {"v2", "v3"}
        repo_vagas.remover_por_camera("C2")
        assert {v.id for v in repo_vagas.listar_por_estacionamento("L1")} == {"v2"}


def test_dynamo_le_itens_antigos_sem_preferencial(tabela_dynamo):
    import boto3

    boto3.resource("dynamodb", region_name="us-east-1").Table("vagas").put_item(
        Item={
            "estacionamento_id": "L1",
            "vaga_id": "v1",
            "camera_id": "C1",
            "rotulo": "A1",
            "poligono": [{"x": 0, "y": 0}] * 4,
            "status": "LIVRE",
            "atualizado_em": T0.isoformat(),
        }
    )
    assert DynamoSpotRepository("vagas", "us-east-1").buscar("v1").preferencial is False


def test_dynamo_percorre_todas_as_paginas(tabela_dynamo):
    """O DynamoDB devolve no máximo 1 MB por consulta; as demais páginas vêm por ``LastEvaluatedKey``."""
    repo = DynamoSpotRepository("vagas", "us-east-1")
    paginas = [
        {"Items": [DynamoSpotRepository._para_item(_vaga("v1"))], "LastEvaluatedKey": {"k": "1"}},
        {"Items": [DynamoSpotRepository._para_item(_vaga("v2"))]},
    ]
    chamadas = []

    class TabelaPaginada:
        def query(self, **parametros):
            chamadas.append(dict(parametros))
            return paginas[len(chamadas) - 1]

    repo._tabela = TabelaPaginada()
    assert [v.id for v in repo.listar_por_estacionamento("L1")] == ["v1", "v2"]
    assert "ExclusiveStartKey" not in chamadas[0]
    assert chamadas[1]["ExclusiveStartKey"] == {"k": "1"}
