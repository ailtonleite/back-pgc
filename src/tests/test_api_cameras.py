"""API: câmeras, imagem (frame), monitoramento e demarcação de vagas."""

from __future__ import annotations

import pytest

from app.api import routes
from app.core.models import Detection, Role
from auxiliares import SENHA, FonteFalsa, entrar, esperar_sync, quadrado, quadrado_json

DADOS_CAMERA = {"nome": "Entrada", "stream_url": "rtsp://segredo@camera", "tipo_fonte": "rtsp"}


@pytest.fixture
def estacionamento(cliente) -> dict:
    entrar(cliente)
    return cliente.post("/estacionamentos", json={"nome": "UFABC", "ativo": True}).json()


@pytest.fixture
def camera(cliente, estacionamento) -> dict:
    resposta = cliente.post(f"/estacionamentos/{estacionamento['id']}/cameras", json=DADOS_CAMERA)
    assert resposta.status_code == 201
    return resposta.json()


class TestCadastro:
    def test_cadastrar_nao_expoe_o_endereco_da_transmissao(self, camera, estacionamento):
        assert camera == {
            "id": camera["id"],
            "estacionamento_id": estacionamento["id"],
            "nome": "Entrada",
            "tipo_fonte": "rtsp",
            "ativa": False,
        }

    def test_tipo_de_fonte_invalido(self, cliente, estacionamento):
        resposta = cliente.post(
            f"/estacionamentos/{estacionamento['id']}/cameras", json={**DADOS_CAMERA, "tipo_fonte": "ftp"}
        )
        assert resposta.status_code == 422

    def test_listar_obter_editar_e_remover(self, cliente, estacionamento, camera, container):
        assert [c["id"] for c in cliente.get(f"/estacionamentos/{estacionamento['id']}/cameras").json()] == [camera["id"]]
        assert cliente.get(f"/cameras/{camera['id']}").json() == camera

        editada = cliente.put(f"/cameras/{camera['id']}", json={**DADOS_CAMERA, "nome": "Saída", "tipo_fonte": "arquivo"})
        assert (editada.json()["nome"], editada.json()["tipo_fonte"]) == ("Saída", "arquivo")

        assert cliente.delete(f"/cameras/{camera['id']}").status_code == 204
        assert cliente.get(f"/cameras/{camera['id']}").status_code == 404
        assert container.cameras.buscar(camera["id"]) is None

    def test_restrito_ao_admin_responsavel(self, cliente, container, camera):
        container.auth.cadastrar("Outro", "outro@ufabc.br", SENHA, Role.ADMIN)
        entrar(cliente, "outro@ufabc.br")
        assert cliente.get(f"/cameras/{camera['id']}").status_code == 403
        assert cliente.get(f"/cameras/{camera['id']}/frame").status_code == 403
        assert cliente.post(f"/cameras/{camera['id']}/iniciar").status_code == 403


class TestFrame:
    def test_devolve_jpeg(self, cliente, camera):
        resposta = cliente.get(f"/cameras/{camera['id']}/frame")
        assert resposta.status_code == 200
        assert resposta.headers["content-type"] == "image/jpeg"
        assert resposta.content[:2] == b"\xff\xd8"  # assinatura do JPEG

    def test_camera_indisponivel(self, cliente, container, camera):
        container.camera_manager.fabrica_fonte = lambda c: FonteFalsa(erro_ao_abrir=OSError("sem rota"))
        resposta = cliente.get(f"/cameras/{camera['id']}/frame")
        assert resposta.status_code == 503
        assert "sem rota" in resposta.json()["detail"]

    def test_falha_ao_codificar(self, cliente, camera, monkeypatch):
        monkeypatch.setattr(routes.cv2, "imencode", lambda extensao, imagem: (False, None))
        assert cliente.get(f"/cameras/{camera['id']}/frame").status_code == 503


def test_iniciar_e_parar_monitoramento(cliente, container, camera):
    (vaga,) = cliente.put(
        f"/cameras/{camera['id']}/vagas", json=[{"rotulo": "A1", "poligono": quadrado_json()}]
    ).json()
    container.detector.deteccoes = [Detection(quadrado(), 0.9)]

    assert cliente.post(f"/cameras/{camera['id']}/iniciar").status_code == 204
    assert cliente.get(f"/cameras/{camera['id']}").json()["ativa"] is True
    esperar_sync(lambda: container.vagas.buscar(vaga["id"]).status.value == "OCUPADA")
    assert cliente.get(f"/cameras/{camera['id']}/frame").status_code == 200  # último frame processado

    assert cliente.post(f"/cameras/{camera['id']}/parar").status_code == 204
    assert cliente.get(f"/cameras/{camera['id']}").json()["ativa"] is False
    assert cliente.get(f"/cameras/{camera['id']}/vagas").json()[0]["status"] == "DESCONHECIDA"


class TestVagas:
    def test_definir_e_listar(self, cliente, camera):
        resposta = cliente.put(
            f"/cameras/{camera['id']}/vagas",
            json=[
                {"rotulo": "A1", "poligono": quadrado_json(0), "preferencial": True},
                {"rotulo": "A2", "poligono": quadrado_json(20)},
            ],
        )
        assert resposta.status_code == 200
        vagas = {v["rotulo"]: v for v in cliente.get(f"/cameras/{camera['id']}/vagas").json()}
        assert set(vagas) == {"A1", "A2"}
        assert (vagas["A1"]["preferencial"], vagas["A2"]["preferencial"]) == (True, False)
        assert vagas["A1"]["camera_nome"] == "Entrada"
        assert vagas["A1"]["status"] == "DESCONHECIDA"

        # Reenviar A1 com id e omitir A2: A1 é atualizada e A2 removida.
        atualizadas = cliente.put(
            f"/cameras/{camera['id']}/vagas",
            json=[{"id": vagas["A1"]["id"], "rotulo": "B1", "poligono": quadrado_json(0)}],
        ).json()
        assert [(v["id"], v["rotulo"], v["preferencial"]) for v in atualizadas] == [(vagas["A1"]["id"], "B1", False)]

    @pytest.mark.parametrize(
        "poligono",
        [
            quadrado_json()[:3],  # 3 pontos: recusado pelo schema
            [{"x": 0, "y": 0}, {"x": 10, "y": 10}, {"x": 10, "y": 0}, {"x": 0, "y": 10}],  # lados cruzados
        ],
    )
    def test_poligono_invalido(self, cliente, camera, poligono):
        resposta = cliente.put(f"/cameras/{camera['id']}/vagas", json=[{"rotulo": "A1", "poligono": poligono}])
        assert resposta.status_code == 422

    def test_camera_inexistente(self, cliente, estacionamento):
        assert cliente.get("/cameras/fantasma/vagas").status_code == 404
        assert cliente.put("/cameras/fantasma/vagas", json=[]).status_code == 404
