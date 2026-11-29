"""CameraManager: cadastro de câmeras e laços de captura."""

from __future__ import annotations

import logging

import numpy as np
import pytest

from app.core.models import (
    AcessoNegado,
    DadosInvalidos,
    Detection,
    FonteIndisponivel,
    NaoEncontrado,
    SpotStatus,
)
from auxiliares import FonteFalsa, esperar, frame, quadrado


@pytest.fixture
def cenario(amb):
    """Admin, estacionamento ativo e uma câmera com duas vagas (A1 em x=0, A2 em x=20)."""
    admin = amb.admin()
    estacionamento = amb.estacionamento(admin)
    camera = amb.camera(admin, estacionamento.id)
    amb.vaga(camera, "A1", x=0)
    amb.vaga(camera, "A2", x=20)
    amb.detector.deteccoes = [Detection(quadrado(0), 0.9)]  # carro sobre A1
    return admin, camera


def _status(amb, camera_id):
    return {v.rotulo: v.status for v in amb.vagas.listar_por_camera(camera_id)}


class TestCadastro:
    def test_cadastrar_cria_inativa(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        camera = amb.camera_manager.cadastrar(admin, estacionamento.id, " Entrada ", " rtsp://x ", "rtsp")
        assert (camera.nome, camera.stream_url, camera.ativa) == ("Entrada", "rtsp://x", False)
        assert amb.camera_manager.listar(admin, estacionamento.id)[0].id == camera.id
        assert amb.camera_manager.obter(admin, camera.id).id == camera.id

    @pytest.mark.parametrize(
        ("nome", "url", "tipo", "mensagem"),
        [
            ("C", "x", "http", "tipo_fonte"),
            ("", "x", "arquivo", "Nome"),
            ("C", " ", "arquivo", "Endereço da transmissão"),
        ],
    )
    def test_cadastrar_dados_invalidos(self, amb, nome, url, tipo, mensagem):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(DadosInvalidos, match=mensagem):
            amb.camera_manager.cadastrar(admin, estacionamento.id, nome, url, tipo)

    def test_exige_gestao(self, amb, cenario):
        _, camera = cenario
        intruso = amb.admin()
        with pytest.raises(AcessoNegado):
            amb.camera_manager.obter(intruso, camera.id)
        with pytest.raises(AcessoNegado):
            amb.camera_manager.listar(intruso, camera.estacionamento_id)
        with pytest.raises(AcessoNegado):
            amb.camera_manager.cadastrar(intruso, camera.estacionamento_id, "C", "x", "arquivo")

    def test_camera_inexistente(self, amb):
        with pytest.raises(NaoEncontrado):
            amb.camera_manager.obter(amb.admin(), "fantasma")


@pytest.mark.anyio
class TestAtualizar:
    async def test_edita_campos_sem_monitoramento(self, amb, cenario):
        admin, camera = cenario
        editada = await amb.camera_manager.atualizar(
            admin, camera.id, nome=" Saída ", stream_url=" rtsp://y ", tipo_fonte="rtsp"
        )
        assert (editada.nome, editada.stream_url, editada.tipo_fonte) == ("Saída", "rtsp://y", "rtsp")
        assert amb.cameras.buscar(camera.id).nome == "Saída"
        assert amb.fontes == []  # nenhum laço foi iniciado

    @pytest.mark.parametrize(
        ("campos", "mensagem"),
        [
            ({"tipo_fonte": "ftp"}, "tipo_fonte"),
            ({"nome": ""}, "Nome"),
            ({"stream_url": ""}, "Endereço"),
            ({"ativa": True}, "Campos não editáveis"),
        ],
    )
    async def test_dados_invalidos(self, amb, cenario, campos, mensagem):
        admin, camera = cenario
        with pytest.raises(DadosInvalidos, match=mensagem):
            await amb.camera_manager.atualizar(admin, camera.id, **campos)

    async def test_trocar_a_fonte_reinicia_o_laco(self, amb, cenario):
        admin, camera = cenario
        gerente = amb.camera_manager
        await gerente.iniciar_monitoramento(admin, camera.id)
        primeira = gerente._tarefas[camera.id]

        await gerente.atualizar(admin, camera.id, stream_url="outro.mp4")

        assert gerente._tarefas[camera.id] is not primeira
        assert primeira.done()
        await esperar(lambda: len(amb.fontes) == 2)
        assert amb.fontes[0].fechou
        assert amb.fontes[1].camera.stream_url == "outro.mp4"
        await gerente.parar_todas()

    async def test_trocar_so_o_nome_nao_reinicia(self, amb, cenario):
        admin, camera = cenario
        gerente = amb.camera_manager
        await gerente.iniciar_monitoramento(admin, camera.id)
        tarefa = gerente._tarefas[camera.id]
        await gerente.atualizar(admin, camera.id, nome="Outro nome")
        assert gerente._tarefas[camera.id] is tarefa
        await gerente.parar_todas()


@pytest.mark.anyio
class TestMonitoramento:
    async def test_iniciar_processa_frames_e_parar_marca_desconhecidas(self, amb, cenario):
        admin, camera = cenario
        gerente = amb.camera_manager

        await gerente.iniciar_monitoramento(admin, camera.id)
        assert amb.cameras.buscar(camera.id).ativa
        await esperar(lambda: _status(amb, camera.id) == {"A1": SpotStatus.OCUPADA, "A2": SpotStatus.LIVRE})
        await esperar(lambda: camera.id in gerente._ultimos_frames)

        await gerente.parar_monitoramento(admin, camera.id)

        assert not amb.cameras.buscar(camera.id).ativa
        assert set(_status(amb, camera.id).values()) == {SpotStatus.DESCONHECIDA}
        assert camera.id not in gerente._tarefas
        assert camera.id not in gerente._sinais_parada
        assert camera.id not in gerente._ultimos_frames
        assert amb.fontes[0].abriu and amb.fontes[0].fechou

    async def test_iniciar_duas_vezes_mantem_um_laco(self, amb, cenario):
        admin, camera = cenario
        gerente = amb.camera_manager
        await gerente.iniciar_monitoramento(admin, camera.id)
        tarefa = gerente._tarefas[camera.id]
        await gerente.iniciar_monitoramento(admin, camera.id)
        assert gerente._tarefas[camera.id] is tarefa
        await gerente.parar_todas()
        assert len(amb.fontes) == 1

    async def test_queda_da_fonte_encerra_o_laco(self, amb, cenario, caplog):
        admin, camera = cenario
        amb.criar_fonte = lambda c: FonteFalsa([frame(1)], camera=c)  # um frame e cai
        await amb.camera_manager.iniciar_monitoramento(admin, camera.id)
        await esperar(lambda: camera.id not in amb.camera_manager._tarefas)
        assert "indisponível" in caplog.text
        assert set(_status(amb, camera.id).values()) == {SpotStatus.DESCONHECIDA}
        assert amb.fontes[0].fechou

    async def test_erro_no_laco_e_registrado_e_limpo(self, amb, cenario, caplog):
        admin, camera = cenario
        amb.criar_fonte = lambda c: FonteFalsa(erro_ao_abrir=RuntimeError("sem rede"))
        caplog.set_level(logging.ERROR)
        await amb.camera_manager.iniciar_monitoramento(admin, camera.id)
        await esperar(lambda: camera.id not in amb.camera_manager._tarefas)
        assert "Erro no laço de captura" in caplog.text
        assert amb.fontes[0].fechou

    async def test_iniciar_todas_e_parar_todas(self, amb, cenario):
        admin, camera = cenario
        inativa = amb.camera(admin, camera.estacionamento_id, nome="Inativa")
        ativa = amb.cameras.buscar(camera.id)
        ativa.ativar()
        amb.cameras.salvar(ativa)

        await amb.camera_manager.iniciar_todas()
        assert set(amb.camera_manager._tarefas) == {camera.id}
        assert inativa.id not in amb.camera_manager._tarefas

        await amb.camera_manager.parar_todas()
        assert amb.camera_manager._tarefas == {}
        assert amb.cameras.buscar(camera.id).ativa  # desligar a aplicação não desativa

    async def test_parar_sem_laco(self, amb, cenario):
        admin, camera = cenario
        await amb.camera_manager.parar_monitoramento(admin, camera.id)
        assert not amb.cameras.buscar(camera.id).ativa


class TestCapturarFrame:
    def test_camera_parada_abre_a_fonte(self, amb, cenario):
        admin, camera = cenario
        imagem = amb.camera_manager.capturar_frame(admin, camera.id)
        assert isinstance(imagem, np.ndarray)
        assert amb.fontes[0].abriu and amb.fontes[0].fechou

    def test_falha_ao_conectar(self, amb, cenario):
        admin, camera = cenario
        amb.criar_fonte = lambda c: FonteFalsa(erro_ao_abrir=OSError("timeout"))
        with pytest.raises(FonteIndisponivel, match="Falha ao conectar"):
            amb.camera_manager.capturar_frame(admin, camera.id)
        assert amb.fontes[0].fechou

    @pytest.mark.parametrize("fonte", [FonteFalsa(frames=[]), FonteFalsa(aberta=False)])
    def test_sem_frame(self, amb, cenario, fonte):
        admin, camera = cenario
        amb.criar_fonte = lambda c: fonte
        with pytest.raises(FonteIndisponivel, match="Não foi possível ler"):
            amb.camera_manager.capturar_frame(admin, camera.id)

    def test_exige_gestao(self, amb, cenario):
        _, camera = cenario
        with pytest.raises(AcessoNegado):
            amb.camera_manager.capturar_frame(amb.admin(), camera.id)

    @pytest.mark.anyio
    async def test_em_monitoramento_devolve_copia_do_ultimo_frame_processado(self, amb, cenario):
        admin, camera = cenario
        gerente = amb.camera_manager
        await gerente.iniciar_monitoramento(admin, camera.id)
        await esperar(lambda: camera.id in gerente._ultimos_frames)

        imagem = gerente.capturar_frame(admin, camera.id)

        assert len(amb.fontes) == 1  # não abriu outra conexão
        imagem[:] = 0
        assert gerente._ultimos_frames[camera.id].any()  # a cópia não altera o original
        await gerente.parar_todas()


@pytest.mark.anyio
async def test_remover_camera_para_o_laco_e_apaga_vagas_e_sessoes(amb, cenario):
    admin, camera = cenario
    motorista = amb.motorista()
    vaga = amb.vagas.buscar("vaga-A1")
    vaga.status = SpotStatus.OCUPADA
    amb.vagas.salvar(vaga)
    amb.sessao_service.registrar(motorista, vaga.id)
    await amb.camera_manager.iniciar_monitoramento(admin, camera.id)

    await amb.camera_manager.remover(admin, camera.id)

    assert amb.cameras.buscar(camera.id) is None
    assert amb.vagas.listar_por_camera(camera.id) == []
    assert amb.sessoes.sessao_ativa(motorista.id) is None
    assert amb.camera_manager._tarefas == {}


@pytest.mark.anyio
async def test_remover_camera_sem_servico_de_sessoes(amb, cenario):
    admin, camera = cenario
    amb.camera_manager.sessoes = None
    await amb.camera_manager.remover(admin, camera.id)
    assert amb.vagas.listar_por_camera(camera.id) == []
