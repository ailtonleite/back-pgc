"""Fixtures compartilhadas."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from app import main
from app.adapters.security import BcryptPasswordHasher
from auxiliares import ADMIN_EMAIL, SENHA, Ambiente, DetectorFalso, FonteFalsa


@pytest.fixture
def anyio_backend() -> str:
    """Testes ``@pytest.mark.anyio`` rodam no asyncio (o mesmo loop do uvicorn)."""
    return "asyncio"


@pytest.fixture(autouse=True)
def _ambiente_isolado(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Impede que variáveis ``APP_*`` ou um ``.env`` da máquina mudem as ``Settings``."""
    for nome in list(os.environ):
        if nome.upper().startswith("APP_"):
            monkeypatch.delenv(nome)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def aws_falsa(monkeypatch: pytest.MonkeyPatch) -> None:
    """Credenciais fictícias para o boto3 (as chamadas são interceptadas pelo moto)."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "teste")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "teste")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "teste")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture
def tabela_dynamo(aws_falsa):
    """Tabela ``vagas`` no DynamoDB simulado, com o esquema de ``DynamoSpotRepository``."""
    moto = pytest.importorskip("moto")
    import boto3

    with moto.mock_aws():
        boto3.client("dynamodb", region_name="us-east-1").create_table(
            TableName="vagas",
            KeySchema=[
                {"AttributeName": "estacionamento_id", "KeyType": "HASH"},
                {"AttributeName": "vaga_id", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": nome, "AttributeType": "S"}
                for nome in ("estacionamento_id", "vaga_id", "camera_id")
            ],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": indice,
                    "KeySchema": [{"AttributeName": chave, "KeyType": "HASH"}],
                    "Projection": {"ProjectionType": "ALL"},
                }
                for indice, chave in (("camera_id-index", "camera_id"), ("vaga_id-index", "vaga_id"))
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield "vagas"


@pytest.fixture
def amb() -> Ambiente:
    """Serviços com repositórios em memória e dublês do detector, eventos e fontes."""
    return Ambiente()


# --- API ---


@pytest.fixture
def bcrypt_rapido(monkeypatch: pytest.MonkeyPatch) -> None:
    """bcrypt com o custo mínimo: o padrão (12 rodadas) deixaria cada login lento."""
    monkeypatch.setattr(main, "BcryptPasswordHasher", lambda: BcryptPasswordHasher(rodadas=4))


@pytest.fixture
def container(bcrypt_rapido) -> main.Container:
    """``Container`` real (modo local) com o admin inicial; só detector e fontes são dublês."""
    config = main.Settings(admin_email=ADMIN_EMAIL, admin_senha=SENHA, intervalo_captura_s=0.01)
    container = main.Container(config, detector=DetectorFalso())
    container.camera_manager.fabrica_fonte = lambda camera: FonteFalsa(camera=camera)
    return container


@pytest.fixture
def cliente(container) -> TestClient:
    with TestClient(main.criar_app(container=container)) as cliente:
        yield cliente
