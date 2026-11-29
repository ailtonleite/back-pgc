"""Dublês (fakes) e construtores de dados compartilhados pelos testes."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

import numpy as np
from fastapi.testclient import TestClient

from app.adapters.database import (
    InMemoryCameraRepository,
    InMemoryHistoryRepository,
    InMemoryParkingLotRepository,
    InMemorySessionRepository,
    InMemorySpotRepository,
    InMemoryUserRepository,
)
from app.adapters.occupancy import IntersectionOccupancyStrategy
from app.core.models import (
    Camera,
    Detection,
    ParkingLot,
    ParkingSpot,
    Point,
    Role,
    SpotChange,
    SpotStatus,
    User,
)
from app.core.ports import EventPublisher, FrameSource, PasswordHasher, VehicleDetector
from app.core.services import (
    AuthService,
    CameraManager,
    FrameProcessor,
    HistoryService,
    OccupancyService,
    ParkingLotService,
    ParkingSessionService,
    SpotCalibrationService,
)

ADMIN_EMAIL = "admin@ufabc.br"  # admin inicial (seed) do Container dos testes de API
SENHA = "senha-segura"

# --- Dados ---


def quadrado(x: float = 0, y: float = 0, lado: float = 10) -> list[Point]:
    """Polígono quadrado com o canto superior esquerdo em (x, y)."""
    return [Point(x, y), Point(x + lado, y), Point(x + lado, y + lado), Point(x, y + lado)]


def quadrado_json(x: float = 0, y: float = 0, lado: float = 10) -> list[dict]:
    return [{"x": p.x, "y": p.y} for p in quadrado(x, y, lado)]


def frame(valor: int = 0, altura: int = 24, largura: int = 32) -> np.ndarray:
    """Imagem BGR de uma cor só."""
    return np.full((altura, largura, 3), valor, dtype=np.uint8)


async def esperar(condicao: Callable[[], bool], timeout: float = 3.0) -> None:
    """Aguarda a condição ficar verdadeira (laços de captura rodam em segundo plano)."""
    limite = time.monotonic() + timeout
    while not condicao():
        if time.monotonic() > limite:
            raise AssertionError("Condição não satisfeita dentro do tempo limite.")
        await asyncio.sleep(0.01)


def esperar_sync(condicao: Callable[[], bool], timeout: float = 3.0) -> None:
    """``esperar`` para testes síncronos (o laço roda na thread do TestClient)."""
    limite = time.monotonic() + timeout
    while not condicao():
        if time.monotonic() > limite:
            raise AssertionError("Condição não satisfeita dentro do tempo limite.")
        time.sleep(0.01)


# --- API ---


def entrar(cliente: TestClient, email: str = ADMIN_EMAIL, senha: str = SENHA) -> dict:
    """Troca o usuário logado no cliente."""
    cliente.cookies.clear()
    resposta = cliente.post("/auth/login", json={"email": email, "senha": senha})
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def cadastrar_motorista(
    cliente: TestClient, email: str = "bia@x.com", placa: str | None = None
) -> dict:
    resposta = cliente.post(
        "/auth/cadastro", json={"nome": "Bia", "email": email, "senha": SENHA, "placa": placa}
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


# --- Dublês das portas ---


class HasherFalso(PasswordHasher):
    """Hash reversível e instantâneo (o bcrypt real é testado à parte)."""

    def gerar_hash(self, senha: str) -> str:
        return f"hash:{senha}"

    def verificar(self, senha: str, senha_hash: str) -> bool:
        return senha_hash == f"hash:{senha}"


class DetectorFalso(VehicleDetector):
    def __init__(self, deteccoes: list[Detection] | None = None) -> None:
        self.deteccoes = deteccoes or []
        self.chamadas = 0

    def detectar(self, frame: np.ndarray) -> list[Detection]:
        self.chamadas += 1
        return list(self.deteccoes)


class PublicadorFalso(EventPublisher):
    def __init__(self) -> None:
        self.eventos: list[SpotChange] = []

    def publicar(self, mudanca: SpotChange) -> None:
        self.eventos.append(mudanca)

    async def inscrever(self, estacionamento_id: str):
        for evento in self.eventos:
            yield evento


class FonteFalsa(FrameSource):
    """Fonte de vídeo controlada pelo teste.

    Sem ``frames``, entrega frames indefinidamente; com uma lista, entrega cada
    um uma vez e depois ``None`` (como uma câmera que caiu).
    """

    def __init__(
        self,
        frames: list[np.ndarray] | None = None,
        erro_ao_abrir: Exception | None = None,
        aberta: bool = True,
        camera: Camera | None = None,
    ) -> None:
        self.frames = list(frames) if frames is not None else None
        self.erro_ao_abrir = erro_ao_abrir
        self.aberta = aberta
        self.camera = camera
        self.abriu = False
        self.fechou = False

    def abrir(self) -> None:
        if self.erro_ao_abrir is not None:
            raise self.erro_ao_abrir
        self.abriu = True

    def ler_frame(self) -> np.ndarray | None:
        if self.frames is None:
            return frame(100)
        return self.frames.pop(0) if self.frames else None

    def fechar(self) -> None:
        self.fechou = True

    def esta_aberta(self) -> bool:
        return self.aberta


# --- Sistema montado com repositórios em memória ---


class Ambiente:
    """Serviços ligados a repositórios em memória e dublês, como o ``Container``."""

    def __init__(self) -> None:
        self.estacionamentos = InMemoryParkingLotRepository()
        self.cameras = InMemoryCameraRepository()
        self.vagas = InMemorySpotRepository()
        self.historico = InMemoryHistoryRepository()
        self.sessoes = InMemorySessionRepository()
        self.usuarios = InMemoryUserRepository()
        self.eventos = PublicadorFalso()
        self.detector = DetectorFalso()
        self.hasher = HasherFalso()

        # Fábrica de fontes: o teste troca ``criar_fonte`` para mudar o comportamento.
        self.criar_fonte: Callable[[Camera], FonteFalsa] = lambda camera: FonteFalsa(camera=camera)
        self.fontes: list[FonteFalsa] = []

        self.estacionamento_service = ParkingLotService(
            self.estacionamentos, self.usuarios, self.cameras
        )
        self.sessao_service = ParkingSessionService(self.sessoes, self.vagas)
        self.processador = FrameProcessor(
            self.detector,
            IntersectionOccupancyStrategy(0.4),
            self.vagas,
            self.eventos,
            self.sessao_service,
        )
        self.camera_manager = CameraManager(
            self.cameras, self.vagas, self.processador, self._fabrica, 0.01, self.sessao_service
        )
        self.calibracao = SpotCalibrationService(self.vagas, self.cameras, self.sessao_service)
        self.ocupacao = OccupancyService(self.vagas, self.estacionamentos, self.cameras)
        self.historico_service = HistoryService(self.vagas, self.estacionamentos, self.historico)
        self.auth = AuthService(self.usuarios, self.hasher)
        self._contador = 0

    def _fabrica(self, camera: Camera) -> FonteFalsa:
        fonte = self.criar_fonte(camera)
        self.fontes.append(fonte)
        return fonte

    def usuario(
        self, papel: Role = Role.ADMIN, nome: str | None = None, estacionamentos: list[str] | None = None
    ) -> User:
        self._contador += 1
        nome = nome or f"Usuário {self._contador}"
        usuario = User(
            id=f"u{self._contador}",
            nome=nome,
            email=f"u{self._contador}@x.com",
            senha_hash=self.hasher.gerar_hash("12345678"),
            papel=papel,
            estacionamentos=list(estacionamentos or []),
        )
        self.usuarios.salvar(usuario)
        return usuario

    def admin(self, **kwargs) -> User:
        return self.usuario(Role.ADMIN, **kwargs)

    def motorista(self, **kwargs) -> User:
        return self.usuario(Role.MOTORISTA, **kwargs)

    def estacionamento(self, admin: User, ativo: bool = True, nome: str = "UFABC") -> ParkingLot:
        estacionamento = self.estacionamento_service.criar(admin, nome)
        if ativo:
            estacionamento = self.estacionamento_service.editar(admin, estacionamento.id, ativo=True)
        return estacionamento

    def camera(self, admin: User, estacionamento_id: str, nome: str = "Entrada") -> Camera:
        return self.camera_manager.cadastrar(admin, estacionamento_id, nome, "video.mp4", "arquivo")

    def vaga(
        self,
        camera: Camera,
        rotulo: str,
        x: float = 0,
        status: SpotStatus = SpotStatus.DESCONHECIDA,
        preferencial: bool = False,
    ) -> ParkingSpot:
        vaga = ParkingSpot(
            id=f"vaga-{rotulo}",
            estacionamento_id=camera.estacionamento_id,
            camera_id=camera.id,
            rotulo=rotulo,
            poligono=quadrado(x),
            status=status,
            preferencial=preferencial,
        )
        self.vagas.salvar(vaga)
        return vaga
