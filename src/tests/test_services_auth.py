"""AuthService: cadastro, login e placa."""

from __future__ import annotations

import logging

import pytest

from app.core.models import DadosInvalidos, NaoEncontrado, Role


class TestCadastrar:
    def test_cria_motorista_com_hash_e_email_normalizado(self, amb):
        usuario = amb.auth.cadastrar(" Ana ", "  ANA@X.com ", "12345678")
        assert (usuario.nome, usuario.email, usuario.papel) == ("Ana", "ana@x.com", Role.MOTORISTA)
        assert usuario.senha_hash == "hash:12345678"
        assert amb.usuarios.buscar_por_email("ana@x.com").id == usuario.id

    def test_papel_e_placa(self, amb):
        usuario = amb.auth.cadastrar("Ana", "a@x.com", "12345678", Role.ADMIN, "abc-1d23")
        assert usuario.papel == Role.ADMIN
        assert usuario.placa == "ABC1D23"

    @pytest.mark.parametrize(
        ("email", "senha", "mensagem"),
        [
            ("sem-arroba", "12345678", "E-mail inválido"),
            ("", "12345678", "E-mail inválido"),
            ("a@x.com", "1234567", "ao menos 8"),
            ("a@x.com", "", "ao menos 8"),
        ],
    )
    def test_dados_invalidos(self, amb, email, senha, mensagem):
        with pytest.raises(DadosInvalidos, match=mensagem):
            amb.auth.cadastrar("Ana", email, senha)

    def test_nome_vazio(self, amb):
        with pytest.raises(DadosInvalidos, match="Nome"):
            amb.auth.cadastrar("  ", "a@x.com", "12345678")

    def test_email_repetido(self, amb):
        amb.auth.cadastrar("Ana", "a@x.com", "12345678")
        with pytest.raises(DadosInvalidos, match="já cadastrado"):
            amb.auth.cadastrar("Outra", "A@X.COM", "12345678")

    def test_placa_invalida_nao_cria_a_conta(self, amb):
        with pytest.raises(DadosInvalidos, match="Placa inválida"):
            amb.auth.cadastrar("Ana", "a@x.com", "12345678", placa="12ABC")
        assert amb.usuarios.buscar_por_email("a@x.com") is None


class TestAutenticar:
    def test_credenciais_corretas(self, amb):
        usuario = amb.auth.cadastrar("Ana", "a@x.com", "12345678")
        assert amb.auth.autenticar(" A@X.COM ", "12345678").id == usuario.id

    def test_recusas_sao_genericas_e_registradas_no_log(self, amb, caplog):
        amb.auth.cadastrar("Ana", "a@x.com", "12345678")
        caplog.set_level(logging.INFO, logger="app.core.services")
        assert amb.auth.autenticar("a@x.com", "errada00") is None
        assert amb.auth.autenticar("b@x.com", "12345678") is None
        assert "senha incorreta" in caplog.text
        assert "não cadastrado" in caplog.text

    def test_obter(self, amb):
        usuario = amb.auth.cadastrar("Ana", "a@x.com", "12345678")
        assert amb.auth.obter(usuario.id).email == "a@x.com"
        assert amb.auth.obter("fantasma") is None


class TestPlaca:
    @pytest.mark.parametrize(
        ("entrada", "esperado"),
        [("abc1234", "ABC1234"), ("ABC-1D23", "ABC1D23"), (" abc 1d23 ", "ABC1D23"), ("", None), (None, None)],
    )
    def test_normaliza(self, amb, entrada, esperado):
        usuario = amb.auth.cadastrar("Ana", "a@x.com", "12345678", placa="AAA0000")
        assert amb.auth.atualizar_placa(usuario.id, entrada).placa == esperado
        assert amb.usuarios.buscar(usuario.id).placa == esperado

    @pytest.mark.parametrize("placa", ["AB1234", "ABCD123", "1BC1234", "ABC12345", "ABC1DD3"])
    def test_formatos_invalidos(self, amb, placa):
        usuario = amb.auth.cadastrar("Ana", "a@x.com", "12345678")
        with pytest.raises(DadosInvalidos):
            amb.auth.atualizar_placa(usuario.id, placa)

    def test_usuario_inexistente(self, amb):
        with pytest.raises(NaoEncontrado):
            amb.auth.atualizar_placa("fantasma", "ABC1234")
