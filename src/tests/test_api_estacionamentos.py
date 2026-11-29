"""API: estacionamentos, administradores, ocupação, SSE, histórico e relatórios."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from fastapi.responses import StreamingResponse

from app.adapters.events import InMemoryEventPublisher
from app.api import routes
from app.api.schemas import TotaisOut
from app.core.models import OccupancySnapshot, Role, SpotChange, SpotStatus
from auxiliares import SENHA, cadastrar_motorista, entrar, esperar, quadrado_json

ENDERECO = {
    "rua": "Av. dos Estados",
    "numero": "5001",
    "bairro": "Bangu",
    "cidade": "Santo André",
    "estado": "sp",
    "cep": "09210-580",
}


def _criar(cliente, **dados) -> dict:
    resposta = cliente.post("/estacionamentos", json={"nome": "UFABC", **dados})
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def _outro_admin(container, email="outro@ufabc.br"):
    return container.auth.cadastrar("Outro", email, SENHA, Role.ADMIN)


class TestCadastro:
    def test_criar_com_endereco_e_ativo(self, cliente):
        entrar(cliente)
        estacionamento = _criar(cliente, endereco={**ENDERECO, "complemento": "Bloco A"}, ativo=True)
        assert estacionamento["ativo"] is True
        assert estacionamento["endereco"] == {
            **ENDERECO,
            "estado": "SP",
            "cep": "09210580",
            "complemento": "Bloco A",
        }

    def test_criar_sem_endereco_fica_inativo(self, cliente):
        entrar(cliente)
        estacionamento = _criar(cliente)
        assert (estacionamento["endereco"], estacionamento["ativo"]) == (None, False)

    @pytest.mark.parametrize(
        "endereco",
        [
            "Av. dos Estados, 5001",  # formato antigo (texto)
            {k: v for k, v in ENDERECO.items() if k != "bairro"},
            {**ENDERECO, "estado": "XX"},
            {**ENDERECO, "cep": "123"},
        ],
    )
    def test_endereco_invalido(self, cliente, endereco):
        entrar(cliente)
        assert cliente.post("/estacionamentos", json={"nome": "X", "endereco": endereco}).status_code == 422

    def test_motorista_nao_cria(self, cliente):
        entrar(cliente, cadastrar_motorista(cliente)["email"])
        assert cliente.post("/estacionamentos", json={"nome": "X"}).status_code == 403

    def test_listar_e_obter_por_perfil(self, cliente):
        entrar(cliente)
        ativo = _criar(cliente, ativo=True)
        inativo = _criar(cliente)
        assert {e["id"] for e in cliente.get("/estacionamentos").json()} == {ativo["id"], inativo["id"]}
        assert cliente.get(f"/estacionamentos/{inativo['id']}").status_code == 200

        entrar(cliente, cadastrar_motorista(cliente)["email"])
        assert [e["id"] for e in cliente.get("/estacionamentos").json()] == [ativo["id"]]
        assert cliente.get(f"/estacionamentos/{ativo['id']}").status_code == 200
        assert cliente.get(f"/estacionamentos/{inativo['id']}").status_code == 404

    def test_listar_exige_login(self, cliente):
        assert cliente.get("/estacionamentos").status_code == 401


class TestEdicao:
    @pytest.fixture
    def estacionamento(self, cliente):
        entrar(cliente)
        return _criar(cliente, endereco=ENDERECO)

    def _editar(self, cliente, estacionamento, **dados):
        return cliente.put(f"/estacionamentos/{estacionamento['id']}", json=dados)

    def test_so_os_campos_enviados_mudam(self, cliente, estacionamento):
        editado = self._editar(cliente, estacionamento, ativo=True).json()
        assert editado == {**estacionamento, "ativo": True}

    def test_null_em_nome_ou_ativo_e_ignorado(self, cliente, estacionamento):
        editado = self._editar(cliente, estacionamento, nome=None, ativo=None).json()
        assert editado == estacionamento

    def test_endereco_substituido_e_removido(self, cliente, estacionamento):
        novo = {**ENDERECO, "numero": "100", "complemento": "Portão 2"}
        assert self._editar(cliente, estacionamento, endereco=novo).json()["endereco"]["complemento"] == "Portão 2"
        assert self._editar(cliente, estacionamento, endereco=None).json()["endereco"] is None

    def test_endereco_incompleto(self, cliente, estacionamento):
        assert self._editar(cliente, estacionamento, endereco={"rua": "Só a rua"}).status_code == 422

    def test_nome_vazio(self, cliente, estacionamento):
        assert self._editar(cliente, estacionamento, nome="  ").status_code == 422

    def test_admin_de_outro_estacionamento(self, cliente, container, estacionamento):
        _outro_admin(container)
        entrar(cliente, "outro@ufabc.br")
        assert self._editar(cliente, estacionamento, nome="X").status_code == 403
        assert cliente.delete(f"/estacionamentos/{estacionamento['id']}").status_code == 403

    def test_remover(self, cliente, estacionamento):
        assert cliente.delete(f"/estacionamentos/{estacionamento['id']}").status_code == 204
        assert cliente.get(f"/estacionamentos/{estacionamento['id']}").status_code == 404

    def test_remover_com_cameras(self, cliente, estacionamento):
        cliente.post(
            f"/estacionamentos/{estacionamento['id']}/cameras",
            json={"nome": "C", "stream_url": "v.mp4", "tipo_fonte": "arquivo"},
        )
        resposta = cliente.delete(f"/estacionamentos/{estacionamento['id']}")
        assert resposta.status_code == 422
        assert "câmeras" in resposta.json()["detail"]


class TestAdministradores:
    def test_atribuir_listar_e_remover(self, cliente, container):
        entrar(cliente)
        estacionamento = _criar(cliente)
        url = f"/estacionamentos/{estacionamento['id']}/admins"
        outro = _outro_admin(container)
        terceiro = _outro_admin(container, "terceiro@ufabc.br")

        assert cliente.post(url, json={"email": "OUTRO@ufabc.br"}).status_code == 204
        assert cliente.post(url, json={"usuario_id": terceiro.id}).status_code == 204
        admins = cliente.get(url).json()
        assert {a["email"] for a in admins} == {"admin@ufabc.br", "outro@ufabc.br", "terceiro@ufabc.br"}
        assert set(admins[0]) == {"id", "nome", "email"}

        assert cliente.delete(f"{url}/{outro.id}").status_code == 204
        assert len(cliente.get(url).json()) == 2

    @pytest.mark.parametrize("dados", [{}, {"usuario_id": "a", "email": "b@x.com"}, {"email": ""}])
    def test_exatamente_um_identificador(self, cliente, dados):
        entrar(cliente)
        estacionamento = _criar(cliente)
        assert cliente.post(f"/estacionamentos/{estacionamento['id']}/admins", json=dados).status_code == 422

    def test_motorista_nao_pode_ser_responsavel(self, cliente):
        motorista = cadastrar_motorista(cliente)
        entrar(cliente)
        estacionamento = _criar(cliente)
        resposta = cliente.post(f"/estacionamentos/{estacionamento['id']}/admins", json={"usuario_id": motorista["id"]})
        assert resposta.status_code == 422

    def test_nao_remove_o_ultimo(self, cliente):
        admin = entrar(cliente)
        estacionamento = _criar(cliente)
        resposta = cliente.delete(f"/estacionamentos/{estacionamento['id']}/admins/{admin['id']}")
        assert resposta.status_code == 422


class TestOcupacao:
    @pytest.fixture
    def estacionamento(self, cliente, container):
        """Ativo, com câmera "Entrada" e vagas A1 (preferencial, ocupada) e A2 (livre)."""
        entrar(cliente)
        estacionamento = _criar(cliente, ativo=True)
        camera = cliente.post(
            f"/estacionamentos/{estacionamento['id']}/cameras",
            json={"nome": "Entrada", "stream_url": "v.mp4", "tipo_fonte": "arquivo"},
        ).json()
        cliente.put(
            f"/cameras/{camera['id']}/vagas",
            json=[
                {"rotulo": "A1", "poligono": quadrado_json(0), "preferencial": True},
                {"rotulo": "A2", "poligono": quadrado_json(20)},
            ],
        )
        for vaga in container.vagas.listar_por_estacionamento(estacionamento["id"]):
            vaga.status = SpotStatus.OCUPADA if vaga.rotulo == "A1" else SpotStatus.LIVRE
            container.vagas.salvar(vaga)
        return estacionamento

    def test_estado_atual_para_motorista(self, cliente, estacionamento):
        entrar(cliente, cadastrar_motorista(cliente)["email"])
        vagas = {v["rotulo"]: v for v in cliente.get(f"/estacionamentos/{estacionamento['id']}/vagas").json()}
        assert vagas["A1"]["camera_nome"] == "Entrada"
        assert (vagas["A1"]["status"], vagas["A1"]["preferencial"]) == ("OCUPADA", True)
        assert (vagas["A2"]["status"], vagas["A2"]["preferencial"]) == ("LIVRE", False)
        assert vagas["A1"]["poligono"][0] == {"x": 0.0, "y": 0.0}

    def test_totais(self, cliente, estacionamento):
        assert cliente.get(f"/estacionamentos/{estacionamento['id']}/totais").json() == {
            "total": 2,
            "livres": 1,
            "ocupadas": 1,
            "taxa_ocupacao": 0.5,
            "preferenciais_total": 1,
            "preferenciais_livres": 0,
            "preferenciais_ocupadas": 1,
        }

    def test_inexistente(self, cliente):
        entrar(cliente)
        for recurso in ("vagas", "totais", "eventos"):
            assert cliente.get(f"/estacionamentos/fantasma/{recurso}").status_code == 404

    def test_rota_de_eventos_abre_o_fluxo_sse(self, container, estacionamento):
        admin = container.usuarios.buscar_por_email("admin@ufabc.br")
        resposta = routes.eventos_sse(estacionamento["id"], admin, container.ocupacao, container.eventos)
        assert isinstance(resposta, StreamingResponse)
        assert resposta.media_type == "text/event-stream"
        assert resposta.headers["cache-control"] == "no-cache"
        assert resposta.headers["x-accel-buffering"] == "no"


def test_totais_sem_preferenciais_informados():
    snapshot = OccupancySnapshot(datetime(2026, 11, 16, tzinfo=timezone.utc), "L1", 4, 1, 3)
    totais = TotaisOut.de_entidade(snapshot)
    assert (totais.total, totais.taxa_ocupacao, totais.preferenciais_total) == (4, 0.75, 0)


def test_evento_sse_formatado():
    momento = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
    texto = routes._evento_sse(SpotChange("v1", "L1", SpotStatus.LIVRE, SpotStatus.OCUPADA, momento))
    assert texto == (
        "event: vaga\n"
        'data: {"vaga_id": "v1", "estacionamento_id": "L1", "status_anterior": "LIVRE", '
        '"status_novo": "OCUPADA", "timestamp": "2026-11-16T12:00:00+00:00"}\n\n'
    )


@pytest.mark.anyio
async def test_fluxo_sse_envia_ping_e_eventos(monkeypatch):
    monkeypatch.setattr(routes, "INTERVALO_PING_SSE_S", 0.02)
    publicador = InMemoryEventPublisher()
    fluxo = routes._fluxo_sse(publicador, "L1")

    assert await fluxo.__anext__() == ": conectado\n\n"
    assert await fluxo.__anext__() == ": ping\n\n"  # nada aconteceu no intervalo

    publicador.publicar(SpotChange("v1", "L1", SpotStatus.LIVRE, SpotStatus.OCUPADA))
    mensagem = await fluxo.__anext__()
    while mensagem == ": ping\n\n":
        mensagem = await fluxo.__anext__()
    assert mensagem.startswith("event: vaga\n")
    assert '"vaga_id": "v1"' in mensagem

    await fluxo.aclose()  # cliente desconectou
    await esperar(lambda: publicador._inscritos == {})  # a inscrição é cancelada


class TestHistorico:
    @pytest.fixture
    def estacionamento(self, cliente, container):
        entrar(cliente)
        estacionamento = _criar(cliente, ativo=True)
        # 13:05Z e 13:35Z = 10:05 e 10:35 em Brasília
        for minuto, ocupadas in ((5, 2), (35, 4)):
            container.historico.salvar_snapshot(
                OccupancySnapshot(
                    datetime(2026, 11, 16, 13, minuto, tzinfo=timezone.utc), estacionamento["id"], 10, 10 - ocupadas, ocupadas
                )
            )
        return estacionamento

    def _get(self, cliente, estacionamento, recurso, **parametros):
        return cliente.get(f"/estacionamentos/{estacionamento['id']}/{recurso}", params=parametros)

    def test_datas_sem_fuso_sao_de_brasilia(self, cliente, estacionamento):
        # 10:00 a 10:30 em Brasília pega só o snapshot das 10:05.
        resposta = self._get(cliente, estacionamento, "historico", inicio="2026-11-16T10:00:00", fim="2026-11-16T10:30:00", granularidade="minuto")
        assert resposta.json() == [
            {"timestamp": "2026-11-16T10:05:00-03:00", "livres": 8, "ocupadas": 2, "taxa_ocupacao": 0.2}
        ]

    def test_granularidade_padrao_e_hora(self, cliente, estacionamento):
        resposta = self._get(cliente, estacionamento, "historico", inicio="2026-11-16T00:00:00", fim="2026-11-17T00:00:00Z")
        assert resposta.json() == [
            {"timestamp": "2026-11-16T10:00:00-03:00", "livres": 7, "ocupadas": 3, "taxa_ocupacao": 0.3}
        ]

    def test_parametros_invalidos(self, cliente, estacionamento):
        dia_16, dia_17 = "2026-11-16T00:00:00", "2026-11-17T00:00:00"
        assert self._get(cliente, estacionamento, "historico", inicio=dia_16, fim=dia_17, granularidade="mes").status_code == 422
        assert self._get(cliente, estacionamento, "historico", inicio=dia_17, fim=dia_16).status_code == 422
        assert self._get(cliente, estacionamento, "historico", inicio="ontem", fim=dia_16).status_code == 422

    def test_relatorio(self, cliente, estacionamento):
        resposta = self._get(cliente, estacionamento, "relatorios", inicio="2026-11-16T00:00:00", fim="2026-11-17T00:00:00")
        assert resposta.json() == {
            "inicio": "2026-11-16T00:00:00-03:00",
            "fim": "2026-11-17T00:00:00-03:00",
            "media": pytest.approx(0.3),
            "pico": 0.4,
            "horario_pico": "2026-11-16T10:35:00-03:00",
        }

    def test_relatorio_vazio(self, cliente, estacionamento):
        resposta = self._get(cliente, estacionamento, "relatorios", inicio="2020-01-01T00:00:00", fim="2020-01-02T00:00:00")
        assert resposta.json()["media"] is None

    def test_restrito_aos_admins_responsaveis(self, cliente, container, estacionamento):
        parametros = {"inicio": "2026-11-16T00:00:00", "fim": "2026-11-17T00:00:00"}
        entrar(cliente, cadastrar_motorista(cliente)["email"])
        assert self._get(cliente, estacionamento, "historico", **parametros).status_code == 403
        _outro_admin(container)
        entrar(cliente, "outro@ufabc.br")
        assert self._get(cliente, estacionamento, "relatorios", **parametros).status_code == 403
