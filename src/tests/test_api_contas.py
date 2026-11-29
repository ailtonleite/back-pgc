"""API: cadastro, login, cookie de sessão, placa e "onde estacionei"."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import jwt

from app.core.models import ErroDominio, SpotStatus
from auxiliares import ADMIN_EMAIL, SENHA, cadastrar_motorista, entrar, quadrado_json


class TestCadastroELogin:
    def test_cadastro_publico_sempre_cria_motorista(self, cliente):
        resposta = cliente.post(
            "/auth/cadastro",
            json={"nome": "Bia", "email": "BIA@x.com", "senha": SENHA, "placa": "abc-1d23", "papel": "ADMIN"},
        )
        assert resposta.status_code == 201
        assert resposta.json() == {
            "id": resposta.json()["id"],
            "nome": "Bia",
            "email": "bia@x.com",
            "papel": "MOTORISTA",
            "placa": "ABC1D23",
        }

    def test_cadastro_invalido(self, cliente):
        cadastrar_motorista(cliente)
        repetido = cliente.post("/auth/cadastro", json={"nome": "B", "email": "bia@x.com", "senha": SENHA})
        assert repetido.status_code == 422
        assert repetido.json()["detail"] == "E-mail já cadastrado."
        assert cliente.post("/auth/cadastro", json={"nome": "B"}).status_code == 422

    def test_login_grava_cookie_httponly(self, cliente):
        resposta = cliente.post("/auth/login", json={"email": ADMIN_EMAIL, "senha": SENHA})
        assert resposta.status_code == 200
        assert resposta.json()["papel"] == "ADMIN"
        cookie = resposta.headers["set-cookie"]
        for atributo in ("access_token=", "HttpOnly", "SameSite=lax", "Max-Age=28800"):
            assert atributo in cookie
        assert "Secure" not in cookie

    def test_login_recusado_sem_dizer_o_motivo(self, cliente):
        for email, senha in ((ADMIN_EMAIL, "errada!!"), ("ninguem@x.com", SENHA)):
            resposta = cliente.post("/auth/login", json={"email": email, "senha": senha})
            assert resposta.status_code == 401
            assert resposta.json()["detail"] == "E-mail ou senha inválidos."

    def test_me(self, cliente):
        entrar(cliente)
        assert cliente.get("/me").json()["email"] == ADMIN_EMAIL


class TestToken:
    def _token(self, container, **dados):
        return jwt.encode(dados, container.config.jwt_segredo, algorithm="HS256")

    def test_sem_cookie(self, cliente):
        assert cliente.get("/me").status_code == 401

    def test_token_invalido(self, cliente):
        cliente.cookies.set("access_token", "nao-e-um-jwt")
        assert cliente.get("/me").status_code == 401

    def test_token_expirado(self, cliente, container):
        usuario = container.usuarios.buscar_por_email(ADMIN_EMAIL)
        passado = datetime.now(timezone.utc) - timedelta(minutes=1)
        cliente.cookies.set("access_token", self._token(container, sub=usuario.id, exp=passado))
        assert cliente.get("/me").status_code == 401

    def test_token_assinado_com_outro_segredo(self, cliente, container):
        usuario = container.usuarios.buscar_por_email(ADMIN_EMAIL)
        outro_segredo = "x" * 32
        cliente.cookies.set("access_token", jwt.encode({"sub": usuario.id}, outro_segredo, algorithm="HS256"))
        assert cliente.get("/me").status_code == 401

    def test_usuario_inexistente_ou_sem_sub(self, cliente, container):
        for dados in ({"sub": "fantasma"}, {}):
            cliente.cookies.set("access_token", self._token(container, **dados))
            assert cliente.get("/me").status_code == 401

    def test_logout_apaga_o_cookie(self, cliente, caplog):
        caplog.set_level(logging.INFO, logger="app.api.routes")
        entrar(cliente)
        resposta = cliente.post("/auth/logout")
        assert resposta.status_code == 204
        assert 'access_token=""' in resposta.headers["set-cookie"]
        assert "Max-Age=0" in resposta.headers["set-cookie"]
        assert "access_token" not in cliente.cookies
        assert cliente.get("/me").status_code == 401
        assert "Logout" in caplog.text

    def test_logout_exige_login(self, cliente):
        assert cliente.post("/auth/logout").status_code == 401


class TestPlaca:
    def test_motorista_atualiza_e_remove(self, cliente):
        motorista = cadastrar_motorista(cliente)
        entrar(cliente, motorista["email"])
        assert cliente.put("/me/placa", json={"placa": "abc1234"}).json()["placa"] == "ABC1234"
        assert cliente.put("/me/placa", json={"placa": None}).json()["placa"] is None

    def test_placa_invalida(self, cliente):
        entrar(cliente, cadastrar_motorista(cliente)["email"])
        assert cliente.put("/me/placa", json={"placa": "123"}).status_code == 422

    def test_admin_nao_tem_placa(self, cliente, caplog):
        entrar(cliente)
        resposta = cliente.put("/me/placa", json={"placa": "ABC1234"})
        assert resposta.status_code == 403
        assert "403 em PUT /me/placa" in caplog.text


class TestSessao:
    def _vaga_ocupada(self, cliente, container):
        """Estacionamento ativo com uma vaga ocupada; devolve (estacionamento_id, vaga_id)."""
        entrar(cliente)
        estacionamento = cliente.post("/estacionamentos", json={"nome": "UFABC", "ativo": True}).json()
        camera = cliente.post(
            f"/estacionamentos/{estacionamento['id']}/cameras",
            json={"nome": "Entrada", "stream_url": "v.mp4", "tipo_fonte": "arquivo"},
        ).json()
        (vaga,) = cliente.put(
            f"/cameras/{camera['id']}/vagas", json=[{"rotulo": "A1", "poligono": quadrado_json()}]
        ).json()
        entidade = container.vagas.buscar(vaga["id"])
        entidade.status = SpotStatus.OCUPADA
        container.vagas.salvar(entidade)
        return estacionamento["id"], vaga["id"]

    def test_ciclo_completo(self, cliente, container):
        estacionamento_id, vaga_id = self._vaga_ocupada(cliente, container)
        entrar(cliente, cadastrar_motorista(cliente)["email"])

        assert cliente.get("/me/sessao").json() is None
        criada = cliente.post("/me/sessao", json={"vaga_id": vaga_id})
        assert criada.status_code == 201
        assert criada.json() | {"inicio": None} == {
            "vaga_id": vaga_id,
            "vaga_rotulo": "A1",
            "estacionamento_id": estacionamento_id,
            "estacionamento_nome": "UFABC",
            "inicio": None,
            "tempo_estacionado_min": 0,
        }
        assert cliente.get("/me/sessao").json()["vaga_id"] == vaga_id

        assert cliente.delete("/me/sessao").status_code == 204
        assert cliente.get("/me/sessao").json() is None
        assert cliente.delete("/me/sessao").status_code == 404

    def test_estacionamento_desativado_depois_do_registro(self, cliente, container):
        estacionamento_id, vaga_id = self._vaga_ocupada(cliente, container)
        motorista = cadastrar_motorista(cliente)
        entrar(cliente, motorista["email"])
        cliente.post("/me/sessao", json={"vaga_id": vaga_id})

        entrar(cliente)
        cliente.put(f"/estacionamentos/{estacionamento_id}", json={"ativo": False})

        entrar(cliente, motorista["email"])
        assert cliente.get("/me/sessao").json()["estacionamento_nome"] is None

    def test_vaga_livre_ou_inexistente(self, cliente, container):
        _, vaga_id = self._vaga_ocupada(cliente, container)
        entidade = container.vagas.buscar(vaga_id)
        entidade.status = SpotStatus.LIVRE
        container.vagas.salvar(entidade)
        entrar(cliente, cadastrar_motorista(cliente)["email"])
        assert cliente.post("/me/sessao", json={"vaga_id": vaga_id}).status_code == 422
        assert cliente.post("/me/sessao", json={"vaga_id": "fantasma"}).status_code == 404

    def test_restrita_a_motoristas(self, cliente):
        entrar(cliente)
        assert cliente.get("/me/sessao").status_code == 403
        assert cliente.post("/me/sessao", json={"vaga_id": "x"}).status_code == 403
        assert cliente.delete("/me/sessao").status_code == 403


def test_erro_de_dominio_sem_codigo_proprio_vira_400(cliente):
    class OutroErro(ErroDominio):
        pass

    def falhar():
        raise OutroErro("Algo deu errado.")

    cliente.app.add_api_route("/teste/erro", falhar)
    resposta = cliente.get("/teste/erro")
    assert (resposta.status_code, resposta.json()) == (400, {"detail": "Algo deu errado."})


def test_saude(cliente):
    assert cliente.get("/saude").json() == {"status": "ok"}
