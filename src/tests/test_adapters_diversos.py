"""Estratégia de ocupação, hash de senhas, eventos (SSE) e detector YOLO."""

from __future__ import annotations

import asyncio
import logging
import sys
import types

import numpy as np
import pytest

from app.adapters.events import InMemoryEventPublisher
from app.adapters.occupancy import IntersectionOccupancyStrategy
from app.adapters.security import BcryptPasswordHasher
from app.core.models import Detection, ParkingSpot, Point, SpotChange, SpotStatus
from auxiliares import quadrado


# --- Ocupação por interseção ---


def _vagas():
    return [ParkingSpot(f"v{i}", "L", "C", f"A{i}", quadrado(i * 10)) for i in range(3)]


class TestIntersectionOccupancyStrategy:
    @pytest.mark.parametrize("limiar", [0, -0.1, 1.01])
    def test_limiar_fora_do_intervalo(self, limiar):
        with pytest.raises(ValueError):
            IntersectionOccupancyStrategy(limiar)

    def test_sem_deteccoes_todas_livres(self):
        assert IntersectionOccupancyStrategy().classificar(_vagas(), []) == {
            "v0": SpotStatus.LIVRE,
            "v1": SpotStatus.LIVRE,
            "v2": SpotStatus.LIVRE,
        }

    def test_sem_vagas(self):
        assert IntersectionOccupancyStrategy().classificar([], [Detection(quadrado(), 0.9)]) == {}

    def test_deteccao_ocupa_so_a_vaga_mais_coberta(self):
        # Cobre 70% de v1 e 30% de v2: um carro que invade a vaga vizinha ocupa só uma.
        resultado = IntersectionOccupancyStrategy(0.25).classificar(_vagas(), [Detection(quadrado(13), 0.9)])
        assert resultado == {"v0": SpotStatus.LIVRE, "v1": SpotStatus.OCUPADA, "v2": SpotStatus.LIVRE}

    def test_abaixo_do_limiar_fica_livre(self):
        deteccao = [Detection(quadrado(7), 0.9)]  # 30% de v0 e 70% de v1
        assert IntersectionOccupancyStrategy(0.4).classificar(_vagas(), deteccao)["v1"] == SpotStatus.OCUPADA
        assert set(IntersectionOccupancyStrategy(0.8).classificar(_vagas(), deteccao).values()) == {
            SpotStatus.LIVRE
        }

    def test_no_limiar_exato_ocupa(self):
        resultado = IntersectionOccupancyStrategy(0.5).classificar(_vagas(), [Detection(quadrado(5), 0.9)])
        assert SpotStatus.OCUPADA in resultado.values()

    def test_varias_deteccoes_na_mesma_vaga(self):
        deteccoes = [Detection(quadrado(2), 0.5), Detection(quadrado(0), 0.9), Detection(quadrado(4), 0.7)]
        estrategia = IntersectionOccupancyStrategy()
        assert estrategia._atribuir(_vagas(), deteccoes)["v0"] is deteccoes[1]  # a de maior cobertura
        assert estrategia.classificar(_vagas(), deteccoes)["v0"] == SpotStatus.OCUPADA


# --- Hash de senhas ---


class TestBcryptPasswordHasher:
    @pytest.fixture
    def hasher(self):
        return BcryptPasswordHasher(rodadas=4)  # rápido: só nos testes

    def test_gera_e_verifica(self, hasher):
        senha_hash = hasher.gerar_hash("minha senha")
        assert senha_hash.startswith("$2") and "minha senha" not in senha_hash
        assert hasher.verificar("minha senha", senha_hash)
        assert not hasher.verificar("outra senha", senha_hash)

    def test_sal_diferente_a_cada_hash(self, hasher):
        assert hasher.gerar_hash("abc") != hasher.gerar_hash("abc")

    def test_senha_longa_nao_e_truncada(self, hasher):
        """Sem o SHA-256 prévio, o bcrypt ignoraria tudo após o 72º byte."""
        base = "a" * 80
        senha_hash = hasher.gerar_hash(base + "1")
        assert hasher.verificar(base + "1", senha_hash)
        assert not hasher.verificar(base + "2", senha_hash)

    def test_hash_malformado(self, hasher):
        assert hasher.verificar("x", "não é um hash") is False

    def test_rodadas_padrao(self):
        assert BcryptPasswordHasher().rodadas == 12


# --- Eventos em tempo real ---


def _mudanca(estacionamento_id="L1", vaga_id="v1"):
    return SpotChange(vaga_id, estacionamento_id, SpotStatus.LIVRE, SpotStatus.OCUPADA)


@pytest.mark.anyio
class TestInMemoryEventPublisher:
    async def test_publicar_sem_inscritos_e_ignorado(self):
        InMemoryEventPublisher().publicar(_mudanca())  # sem loop ainda: não falha

    async def test_entrega_so_ao_estacionamento_inscrito(self):
        publicador = InMemoryEventPublisher()
        fluxo = publicador.inscrever("L1")
        proximo = asyncio.ensure_future(fluxo.__anext__())
        await asyncio.sleep(0)  # deixa a inscrição acontecer

        publicador.publicar(_mudanca("L2"))
        esperado = _mudanca("L1")
        publicador.publicar(esperado)

        assert await asyncio.wait_for(proximo, 1) is esperado
        await fluxo.aclose()
        assert publicador._inscritos == {}

    async def test_publicar_de_outra_thread(self):
        publicador = InMemoryEventPublisher()
        fluxo = publicador.inscrever("L1")
        proximo = asyncio.ensure_future(fluxo.__anext__())
        await asyncio.sleep(0)
        mudanca = _mudanca()
        await asyncio.to_thread(publicador.publicar, mudanca)  # como as threads de captura
        assert await asyncio.wait_for(proximo, 1) is mudanca
        await fluxo.aclose()

    async def test_dois_inscritos_recebem(self):
        publicador = InMemoryEventPublisher()
        fluxos = [publicador.inscrever("L1"), publicador.inscrever("L1")]
        proximos = [asyncio.ensure_future(f.__anext__()) for f in fluxos]
        await asyncio.sleep(0)
        mudanca = _mudanca()
        publicador.publicar(mudanca)
        assert await asyncio.wait_for(asyncio.gather(*proximos), 1) == [mudanca, mudanca]
        await fluxos[0].aclose()
        assert len(publicador._inscritos["L1"]) == 1
        await fluxos[1].aclose()

    async def test_cliente_lento_descarta_eventos(self, caplog):
        publicador = InMemoryEventPublisher(tamanho_fila=1)
        fluxo = publicador.inscrever("L1")
        proximo = asyncio.ensure_future(fluxo.__anext__())
        await asyncio.sleep(0)
        publicador._entregar(_mudanca(vaga_id="v1"))
        publicador._entregar(_mudanca(vaga_id="v2"))  # fila cheia
        assert "Cliente SSE lento" in caplog.text
        assert (await asyncio.wait_for(proximo, 1)).vaga_id == "v1"
        await fluxo.aclose()


def test_publicar_com_loop_encerrado_nao_falha():
    loop = asyncio.new_event_loop()
    loop.close()
    InMemoryEventPublisher(loop=loop).publicar(_mudanca())


# --- Detector YOLO (modelo substituído por um dublê) ---


class _Tensor:
    def __init__(self, valores):
        self._valores = np.asarray(valores)

    def cpu(self):
        return self

    def numpy(self):
        return self._valores


class _Obb:
    def __init__(self, cantos, confiancas, classes):
        self.xyxyxyxy = _Tensor(cantos)
        self.conf = _Tensor(confiancas)
        self.cls = _Tensor(classes)

    def __len__(self):
        return len(self.conf.numpy())


@pytest.fixture
def yolo(monkeypatch):
    """Módulo ``app.adapters.yolo`` com a classe ``YOLO`` do Ultralytics substituída."""
    pytest.importorskip("ultralytics")
    import app.adapters.yolo as modulo

    class ModeloFalso:
        def __init__(self, caminho, task):
            self.caminho, self.task = caminho, task
            self.resultado = None
            self.chamadas = []

        def predict(self, frame, **parametros):
            self.chamadas.append(parametros)
            return [self.resultado]

    monkeypatch.setattr(modulo, "YOLO", ModeloFalso)
    return modulo


class TestYoloObbDetector:
    def test_carrega_o_modelo_obb(self, yolo):
        detector = yolo.YoloObbDetector("pesos.pt", conf=0.5, imgsz=640, device="cpu")
        assert (detector._modelo.caminho, detector._modelo.task) == ("pesos.pt", "obb")

    def test_converte_as_caixas(self, yolo):
        detector = yolo.YoloObbDetector("pesos.pt", conf=0.5, imgsz=640, device="cpu")
        cantos = [[[0, 0], [10, 0], [10, 5], [0, 5]], [[1, 1], [2, 1], [2, 2], [1, 2]]]
        detector._modelo.resultado = types.SimpleNamespace(
            obb=_Obb(cantos, [0.9, 0.6], [0.0, 1.0]), names={0: "car", 1: "van"}
        )

        deteccoes = detector.detectar(np.zeros((4, 4, 3), np.uint8))

        assert [(d.classe, d.confianca) for d in deteccoes] == [("car", pytest.approx(0.9)), ("van", pytest.approx(0.6))]
        assert deteccoes[0].poligono == [Point(0, 0), Point(10, 0), Point(10, 5), Point(0, 5)]
        assert all(isinstance(p.x, float) for p in deteccoes[0].poligono)
        assert detector._modelo.chamadas == [{"conf": 0.5, "imgsz": 640, "device": "cpu", "verbose": False}]

    @pytest.mark.parametrize("obb", [None, _Obb(np.zeros((0, 4, 2)), [], [])])
    def test_sem_deteccoes(self, yolo, obb):
        detector = yolo.YoloObbDetector("pesos.pt")
        detector._modelo.resultado = types.SimpleNamespace(obb=obb, names={})
        assert detector.detectar(np.zeros((4, 4, 3), np.uint8)) == []
