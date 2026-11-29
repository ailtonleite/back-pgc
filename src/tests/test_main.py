"""main.py: Settings, Container (modos local e aws), admin inicial, agendador e criar_app."""

from __future__ import annotations

import asyncio
import logging
import sys
import types

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main
from app.adapters.database import (
    DynamoSpotRepository,
    InMemoryUserRepository,
    PostgresCameraRepository,
    PostgresHistoryRepository,
    PostgresParkingLotRepository,
    PostgresSessionRepository,
    PostgresUserRepository,
)
from app.core.models import Camera, Role
from auxiliares import ADMIN_EMAIL, SENHA, DetectorFalso, FonteFalsa


class TestSettings:
    def test_padroes_do_modo_local(self):
        config = main.Settings()
        assert (config.modo, config.intervalo_snapshot_min, config.cookie_samesite) == ("local", 1.0, "lax")
        assert config.caminho_pesos.endswith("car_only_pklot_carpk_acpds.pt")
        assert len(config.jwt_segredo) >= 32  # gerado quando ausente

    def test_segredo_gerado_muda_a_cada_execucao(self):
        assert main.Settings().jwt_segredo != main.Settings().jwt_segredo

    def test_le_variaveis_de_ambiente_e_env(self, monkeypatch, tmp_path):
        (tmp_path / ".env").write_text("APP_ADMIN_NOME=Do arquivo\nAPP_JWT_SEGREDO=do-arquivo\n", encoding="utf-8")
        monkeypatch.setenv("APP_JWT_SEGREDO", "do-ambiente")
        monkeypatch.setenv("APP_CORS_ORIGENS", '["http://localhost:5173/"]')
        config = main.Settings()
        assert config.jwt_segredo == "do-ambiente"  # o ambiente tem prioridade sobre o .env
        assert config.admin_nome == "Do arquivo"
        assert config.cors_origens == ["http://localhost:5173"]  # barra final removida

    @pytest.mark.parametrize(
        ("parametros", "mensagem"),
        [
            ({"modo": "aws"}, "APP_DATABASE_URL, APP_JWT_SEGREDO"),
            ({"modo": "aws", "database_url": "sqlite://"}, "APP_JWT_SEGREDO"),
            ({"cors_origens": ["*"]}, "não pode conter"),
            ({"cookie_samesite": "none"}, "exige APP_COOKIE_SEGURO"),
        ],
    )
    def test_configuracoes_invalidas(self, parametros, mensagem):
        with pytest.raises(ValidationError, match=mensagem):
            main.Settings(**parametros)

    def test_samesite_none_com_https(self):
        assert main.Settings(cookie_samesite="none", cookie_seguro=True).cookie_samesite == "none"


class TestAdminInicial:
    def _container(self, **config):
        return main.Container(main.Settings(**config), detector=DetectorFalso())

    def test_cria_o_admin_sem_registrar_a_senha(self, bcrypt_rapido, caplog):
        caplog.set_level(logging.INFO, logger="app.main")
        container = self._container(admin_email=" Admin@UFABC.br ", admin_senha=SENHA, admin_nome="Coordenação")
        admin = container.usuarios.buscar_por_email(ADMIN_EMAIL)
        assert (admin.nome, admin.papel) == ("Coordenação", Role.ADMIN)
        assert container.auth.autenticar(ADMIN_EMAIL, SENHA) is not None
        assert f"senha={len(SENHA)} caracteres" in caplog.text
        assert SENHA not in caplog.text

    def test_sem_variaveis_nao_cria(self, caplog):
        container = self._container(admin_email=ADMIN_EMAIL)
        assert container.usuarios.buscar_por_email(ADMIN_EMAIL) is None
        assert "APP_ADMIN_SENHA" in caplog.text

    def test_senha_curta_nao_cria(self, caplog):
        container = self._container(admin_email=ADMIN_EMAIL, admin_senha="123")
        assert container.usuarios.buscar_por_email(ADMIN_EMAIL) is None
        assert "Admin inicial não criado" in caplog.text

    def test_nao_recria_se_ja_existe(self, bcrypt_rapido, monkeypatch, caplog):
        caplog.set_level(logging.INFO, logger="app.main")
        repositorio = InMemoryUserRepository()  # compartilhado, como um banco persistente

        def repositorios_compartilhados(self):
            original(self)
            self.usuarios = repositorio

        original = main.Container._criar_repositorios
        monkeypatch.setattr(main.Container, "_criar_repositorios", repositorios_compartilhados)
        primeiro = self._container(admin_email=ADMIN_EMAIL, admin_senha=SENHA)
        self._container(admin_email=ADMIN_EMAIL, admin_senha="outra-senha")

        assert "Admin inicial já existe" in caplog.text
        assert primeiro.auth.autenticar(ADMIN_EMAIL, SENHA) is not None  # senha original mantida


def test_container_cria_o_detector_yolo_com_as_configuracoes(monkeypatch):
    criados = []

    class YoloFalso:
        def __init__(self, *args):
            criados.append(args)

    monkeypatch.setitem(sys.modules, "app.adapters.yolo", types.SimpleNamespace(YoloObbDetector=YoloFalso))
    container = main.Container(main.Settings(caminho_pesos="pesos.pt", conf=0.5, imgsz=640, device="cpu"))
    assert isinstance(container.detector, YoloFalso)
    assert criados == [("pesos.pt", 0.5, 640, "cpu")]


def test_container_no_modo_aws(tmp_path, bcrypt_rapido, tabela_dynamo):
    config = main.Settings(
        modo="aws",
        database_url=f"sqlite:///{tmp_path / 'banco.sqlite'}",
        jwt_segredo="segredo",
        aws_regiao="us-east-1",
        admin_email=ADMIN_EMAIL,
        admin_senha=SENHA,
    )
    container = main.Container(config, detector=DetectorFalso())

    assert isinstance(container.estacionamentos, PostgresParkingLotRepository)
    assert isinstance(container.cameras, PostgresCameraRepository)
    assert isinstance(container.historico, PostgresHistoryRepository)
    assert isinstance(container.sessoes, PostgresSessionRepository)
    assert isinstance(container.usuarios, PostgresUserRepository)
    assert isinstance(container.vagas, DynamoSpotRepository)
    assert container.usuarios.buscar_por_email(ADMIN_EMAIL).papel == Role.ADMIN
    container.usuarios._engine.dispose()  # fecha a conexão com o arquivo SQLite


class TestAgendarSnapshots:
    def test_alinha_ao_relogio_e_continua_apos_erro(self, monkeypatch, caplog):
        esperas = []

        async def dormir(segundos):
            esperas.append(segundos)
            if len(esperas) == 3:
                raise asyncio.CancelledError  # encerra o laço infinito

        monkeypatch.setattr(main, "asyncio", types.SimpleNamespace(sleep=dormir, to_thread=asyncio.to_thread))
        monkeypatch.setattr(main, "time", types.SimpleNamespace(time=lambda: 125.0))  # 2 min e 5 s

        chamadas = []

        class Historico:
            def registrar_snapshots(self):
                chamadas.append(1)
                if len(chamadas) == 1:
                    raise RuntimeError("banco fora do ar")

        with pytest.raises(asyncio.CancelledError):
            asyncio.run(main._agendar_snapshots(Historico(), 1.0))

        assert esperas == [55.5, 55.5, 55.5]  # até o próximo minuto cheio, mais 0,5 s
        assert len(chamadas) == 2
        assert "Falha ao registrar snapshots" in caplog.text

    def test_intervalo_de_cinco_minutos(self, monkeypatch):
        esperas = []

        async def dormir(segundos):
            esperas.append(segundos)
            raise asyncio.CancelledError

        monkeypatch.setattr(main, "asyncio", types.SimpleNamespace(sleep=dormir, to_thread=asyncio.to_thread))
        monkeypatch.setattr(main, "time", types.SimpleNamespace(time=lambda: 3 * 60.0))
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(main._agendar_snapshots(object(), 5.0))
        assert esperas == [120.5]


class TestCriarApp:
    def test_ciclo_de_vida_inicia_e_para_as_cameras_ativas(self, container):
        estacionamento_id = "L1"
        ativa = Camera("C1", estacionamento_id, "Entrada", "v.mp4", "arquivo", ativa=True)
        container.cameras.salvar(ativa)
        container.cameras.salvar(Camera("C2", estacionamento_id, "Parada", "v.mp4", "arquivo"))
        gerente = container.camera_manager

        with TestClient(main.criar_app(container=container)):
            assert set(gerente._tarefas) == {"C1"}

        assert gerente._tarefas == {}
        assert container.cameras.buscar("C1").ativa  # continua ativa para a próxima subida

    def test_cors_com_credenciais(self, bcrypt_rapido):
        config = main.Settings(cors_origens=["http://localhost:5173"])
        app = main.criar_app(container=main.Container(config, detector=DetectorFalso()))
        with TestClient(app) as cliente:
            resposta = cliente.options(
                "/auth/login",
                headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
            )
        assert resposta.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert resposta.headers["access-control-allow-credentials"] == "true"

    def test_sem_cors_por_padrao(self, container):
        with TestClient(main.criar_app(container=container)) as cliente:
            resposta = cliente.get("/saude", headers={"Origin": "http://localhost:5173"})
        assert "access-control-allow-origin" not in resposta.headers

    def test_cria_o_container_a_partir_da_configuracao(self, monkeypatch):
        criados = []

        class ContainerFalso:
            def __init__(self, config):
                criados.append(config)
                self.config = config

        monkeypatch.setattr(main, "Container", ContainerFalso)
        config = main.Settings()
        app = main.criar_app(config)
        assert app.state.container.config is config
        assert criados == [config]

    def test_configura_o_log_quando_ninguem_configurou(self, monkeypatch, container):
        raiz = logging.getLogger()
        monkeypatch.setattr(raiz, "handlers", [])
        main.criar_app(container=container)
        assert raiz.handlers  # basicConfig adicionou um handler
