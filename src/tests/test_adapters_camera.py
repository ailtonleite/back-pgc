"""Fontes de vídeo: arquivo/imagem, RTSP e Kinesis (sem rede nem câmera real)."""

from __future__ import annotations

import logging
import threading
import time
import types

import cv2
import numpy as np
import pytest

import app.adapters.camera as camera_mod
from app.adapters.camera import KinesisSource, RtspSource, VideoFileSource, criar_fonte
from app.core.models import Camera, FonteIndisponivel
from auxiliares import frame

FPS = 10
TOTAL_FRAMES = 10


def _brilho(imagem: np.ndarray) -> int:
    """Índice do frame gravado em ``video`` (cada frame i tem cor i * 20)."""
    return round(float(imagem.mean()) / 20)


@pytest.fixture
def video(tmp_path) -> str:
    """Vídeo de 1 s (10 frames a 10 fps); o frame i tem cor uniforme i * 20."""
    caminho = str(tmp_path / "video.avi")
    gravador = cv2.VideoWriter(caminho, cv2.VideoWriter_fourcc(*"MJPG"), FPS, (32, 24))
    assert gravador.isOpened()
    for i in range(TOTAL_FRAMES):
        gravador.write(frame(i * 20))
    gravador.release()
    return caminho


@pytest.fixture
def imagem(tmp_path) -> str:
    caminho = str(tmp_path / "foto.png")
    cv2.imwrite(caminho, frame(77))
    return caminho


@pytest.fixture
def relogio(monkeypatch):
    """Relógio controlado pelo teste para o modo ``tempo_real``."""
    agora = [0.0]
    monkeypatch.setattr(camera_mod, "time", types.SimpleNamespace(monotonic=lambda: agora[0]))
    return agora


class TestVideoFileSourceImagem:
    def test_repete_a_imagem(self, imagem):
        fonte = VideoFileSource(imagem)
        fonte.abrir()
        assert fonte.esta_aberta()
        primeira = fonte.ler_frame()
        primeira[:] = 0  # o chamador recebe uma cópia
        assert int(fonte.ler_frame().mean()) == 77
        fonte.fechar()
        assert not fonte.esta_aberta()
        assert fonte.ler_frame() is None

    def test_sem_repetir_entrega_uma_vez(self, imagem):
        fonte = VideoFileSource(imagem, repetir=False)
        fonte.abrir()
        assert fonte.ler_frame() is not None
        assert fonte.ler_frame() is None

    def test_imagem_inexistente(self, tmp_path):
        with pytest.raises(FonteIndisponivel, match="imagem"):
            VideoFileSource(str(tmp_path / "nao-existe.jpg")).abrir()


class TestVideoFileSourceVideo:
    def test_le_em_sequencia_e_repete(self, video):
        fonte = VideoFileSource(video, tempo_real=False)
        fonte.abrir()
        assert fonte.esta_aberta()
        assert [_brilho(fonte.ler_frame()) for _ in range(TOTAL_FRAMES)] == list(range(TOTAL_FRAMES))
        assert _brilho(fonte.ler_frame()) == 0  # recomeça
        fonte.fechar()
        assert not fonte.esta_aberta()

    def test_sem_repetir_termina(self, video):
        fonte = VideoFileSource(video, repetir=False, tempo_real=False)
        fonte.abrir()
        for _ in range(TOTAL_FRAMES):
            assert fonte.ler_frame() is not None
        assert fonte.ler_frame() is None

    def test_tempo_real_acompanha_o_relogio(self, video, relogio):
        fonte = VideoFileSource(video)
        fonte.abrir()
        assert _brilho(fonte.ler_frame()) == 0
        relogio[0] = 0.55  # 0,55 s depois: frame 5
        assert _brilho(fonte.ler_frame()) == 5
        relogio[0] = 0.56  # mesmo instante: segue para o próximo, sem voltar
        assert _brilho(fonte.ler_frame()) == 6
        relogio[0] = 5.0  # passou do fim: recomeça do início
        assert _brilho(fonte.ler_frame()) == 0
        relogio[0] = 5.35
        assert _brilho(fonte.ler_frame()) == 3

    def test_tempo_real_sem_repetir_termina_no_fim(self, video, relogio):
        fonte = VideoFileSource(video, repetir=False)
        fonte.abrir()
        relogio[0] = 2.0
        assert fonte.ler_frame() is None

    def test_reabrir_recomeca(self, video):
        fonte = VideoFileSource(video, tempo_real=False)
        fonte.abrir()
        fonte.ler_frame()
        fonte.ler_frame()
        fonte.abrir()
        assert _brilho(fonte.ler_frame()) == 0

    def test_video_inexistente(self, tmp_path):
        with pytest.raises(FonteIndisponivel, match="vídeo"):
            VideoFileSource(str(tmp_path / "nao-existe.mp4")).abrir()

    def test_ler_sem_abrir(self, video):
        assert VideoFileSource(video).ler_frame() is None


# --- Fontes de rede (RTSP/Kinesis) com o VideoCapture do OpenCV substituído ---


class CapturaFalsa:
    """Simula ``cv2.VideoCapture``: entrega ``leituras`` e depois falha."""

    def __init__(self, leituras=(), aberta=True):
        self.leituras = list(leituras)
        self.aberta = aberta
        self.liberada = False

    def isOpened(self):
        return self.aberta

    def read(self):
        if self.leituras:
            return True, self.leituras.pop(0)
        return False, None

    def release(self):
        self.liberada = True


class EventoRapido(threading.Event):
    """Evento de parada que não espera o intervalo de reconexão (2 s, 4 s...)."""

    def wait(self, timeout=None):
        return super().wait(0.001 if timeout else timeout)


@pytest.fixture
def capturas(monkeypatch):
    """Lista de ``CapturaFalsa`` (ou exceções) entregues a cada conexão, em ordem."""
    fila: list = []
    abertas: list = []

    def video_capture(endereco, api, parametros):
        assert api == cv2.CAP_FFMPEG
        assert cv2.CAP_PROP_OPEN_TIMEOUT_MSEC in parametros
        item = fila.pop(0)
        if isinstance(item, Exception):
            raise item
        item.endereco = endereco
        abertas.append(item)
        return item

    monkeypatch.setattr(camera_mod.cv2, "VideoCapture", video_capture)
    video_capture.fila = fila
    video_capture.abertas = abertas
    return video_capture


def _rtsp(tentativas=0, timeout_s=1.0) -> RtspSource:
    fonte = RtspSource("rtsp://camera", tentativas_reconexao=tentativas, timeout_s=timeout_s)
    fonte._parar = EventoRapido()
    return fonte


class TestLeitorContinuo:
    def test_entrega_o_frame_mais_recente_uma_vez(self, capturas):
        primeiro, ultimo = frame(1), frame(2)
        capturas.fila.append(CapturaFalsa([primeiro, ultimo]))
        fonte = _rtsp()
        fonte.abrir()
        fonte._thread.join(2)  # a leitura termina quando a captura falha

        assert capturas.abertas[0].endereco == "rtsp://camera"
        assert fonte.ler_frame() is ultimo  # o atrasado foi descartado
        assert fonte.ler_frame() is None  # nada novo e a fonte encerrou
        assert not fonte.esta_aberta()
        fonte.fechar()
        assert capturas.abertas[0].liberada

    def test_esta_aberta_enquanto_le(self, capturas):
        liberar = threading.Event()

        class CapturaLenta(CapturaFalsa):
            def read(self):
                liberar.wait(2)
                return False, None

        capturas.fila.append(CapturaLenta())
        fonte = _rtsp()
        fonte.abrir()
        assert fonte.esta_aberta()
        liberar.set()
        fonte.fechar()
        assert not fonte.esta_aberta()

    def test_reconecta_apos_falha(self, capturas, caplog):
        caplog.set_level(logging.WARNING, logger="app.adapters.camera")
        recuperado = frame(9)
        capturas.fila.extend(
            [CapturaFalsa([frame(1)]), CapturaFalsa([recuperado]), RuntimeError("DNS")]
        )
        fonte = _rtsp(tentativas=1)
        fonte.abrir()
        fonte._thread.join(2)

        assert fonte.ler_frame() is recuperado
        assert "reconectando" in caplog.text
        assert "Erro ao reconectar" in caplog.text
        assert "sem resposta" in caplog.text
        assert capturas.abertas[0].liberada  # substituída pela nova conexão
        fonte.fechar()

    def test_fechar_durante_a_espera_de_reconexao(self, capturas):
        capturas.fila.append(CapturaFalsa())  # falha na primeira leitura
        fonte = RtspSource("rtsp://camera", tentativas_reconexao=5)  # espera real de 2 s
        fonte.abrir()
        fonte.fechar()  # acorda a espera em vez de aguardar os 2 s
        assert fonte._thread is None
        assert len(capturas.abertas) == 1  # não tentou reconectar

    def test_fechar_durante_a_leitura(self, capturas):
        class CapturaContinua(CapturaFalsa):
            def read(self):
                time.sleep(0.005)
                return True, frame(5)

        capturas.fila.append(CapturaContinua())
        fonte = _rtsp()
        fonte.abrir()
        assert fonte.ler_frame() is not None
        fonte.fechar()
        assert not fonte.esta_aberta()
        assert capturas.abertas[0].liberada

    def test_falha_ao_conectar(self, capturas):
        capturas.fila.append(CapturaFalsa(aberta=False))
        with pytest.raises(FonteIndisponivel, match="Não foi possível conectar"):
            _rtsp().abrir()
        assert capturas.abertas[0].liberada

    def test_erro_ao_conectar(self, capturas):
        capturas.fila.append(OSError("recusado"))
        with pytest.raises(FonteIndisponivel, match="Falha ao conectar"):
            _rtsp().abrir()

    def test_ler_frame_expira_sem_frames_novos(self):
        fonte = RtspSource("rtsp://camera", timeout_s=0.05)
        fonte._encerrada = False  # como se estivesse conectada, mas sem receber nada
        assert fonte.ler_frame() is None

    def test_fechar_sem_abrir(self):
        fonte = RtspSource("rtsp://camera")
        fonte.fechar()
        assert not fonte.esta_aberta()


def test_kinesis_obtem_uma_url_hls_a_cada_conexao(monkeypatch, capturas):
    chamadas = []

    def cliente(servico, region_name=None, endpoint_url=None):
        chamadas.append((servico, region_name, endpoint_url))
        if servico == "kinesisvideo":
            return types.SimpleNamespace(get_data_endpoint=lambda **kw: {"DataEndpoint": "https://kvs"})
        return types.SimpleNamespace(
            get_hls_streaming_session_url=lambda **kw: {"HLSStreamingSessionURL": f"https://hls/{kw['StreamName']}/{kw['PlaybackMode']}"}
        )

    monkeypatch.setattr("boto3.client", cliente)
    capturas.fila.append(CapturaFalsa([frame(1)]))
    fonte = KinesisSource("estacionamento-1", regiao="us-east-1", tentativas_reconexao=0)
    fonte.abrir()
    fonte.fechar()

    assert capturas.abertas[0].endereco == "https://hls/estacionamento-1/LIVE"
    assert chamadas == [
        ("kinesisvideo", "us-east-1", None),
        ("kinesis-video-archived-media", "us-east-1", "https://kvs"),
    ]


@pytest.mark.parametrize(
    ("tipo", "classe"),
    [("arquivo", VideoFileSource), ("rtsp", RtspSource), ("kinesis", KinesisSource)],
)
def test_criar_fonte(tipo, classe):
    fonte = criar_fonte(Camera("C", "L", "Entrada", "endereco", tipo))
    assert isinstance(fonte, classe)


def test_criar_fonte_tipo_desconhecido():
    with pytest.raises(ValueError, match="desconhecido"):
        criar_fonte(Camera("C", "L", "Entrada", "endereco", "ftp"))
