"""ParkingLotService: cadastro de estacionamentos e administradores responsáveis."""

from __future__ import annotations

import pytest

from app.core.models import AcessoNegado, DadosInvalidos, Endereco, NaoEncontrado

ENDERECO = Endereco(
    rua="  Av. dos Estados ",
    numero=" 5001 ",
    bairro="Bangu",
    cidade="Santo André",
    estado=" sp ",
    cep="09210-580",
    complemento="   ",
)


class TestCriar:
    def test_cria_e_torna_o_criador_responsavel(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento_service.criar(admin, "  UFABC  ")
        assert estacionamento.nome == "UFABC"
        assert estacionamento.ativo is False
        assert amb.estacionamentos.buscar(estacionamento.id) is not None
        assert estacionamento.id in admin.estacionamentos
        assert estacionamento.id in amb.usuarios.buscar(admin.id).estacionamentos

    def test_somente_admin(self, amb):
        with pytest.raises(AcessoNegado):
            amb.estacionamento_service.criar(amb.motorista(), "UFABC")

    def test_nome_vazio(self, amb):
        with pytest.raises(DadosInvalidos, match="Nome"):
            amb.estacionamento_service.criar(amb.admin(), "   ")

    def test_normaliza_endereco(self, amb):
        estacionamento = amb.estacionamento_service.criar(amb.admin(), "UFABC", ENDERECO)
        assert estacionamento.endereco == Endereco(
            rua="Av. dos Estados",
            numero="5001",
            bairro="Bangu",
            cidade="Santo André",
            estado="SP",
            cep="09210580",
            complemento=None,
        )

    def test_mantem_complemento_preenchido(self, amb):
        endereco = Endereco("Rua A", "s/n", "Centro", "SP", "SP", "01001.000", " Bloco A ")
        estacionamento = amb.estacionamento_service.criar(amb.admin(), "UFABC", endereco)
        assert estacionamento.endereco.complemento == "Bloco A"
        assert estacionamento.endereco.cep == "01001000"

    @pytest.mark.parametrize(
        ("campo", "valor", "mensagem"),
        [
            ("estado", "XX", "Estado inválido"),
            ("estado", "", "Estado inválido"),
            ("cep", "0921058", "CEP inválido"),
            ("cep", "ABCDE-FGH", "CEP inválido"),
            ("rua", "  ", "Rua"),
            ("numero", "", "Número"),
            ("bairro", " ", "Bairro"),
            ("cidade", "", "Cidade"),
        ],
    )
    def test_endereco_invalido(self, amb, campo, valor, mensagem):
        endereco = Endereco("Rua A", "1", "Centro", "SP", "SP", "01001000")
        setattr(endereco, campo, valor)
        with pytest.raises(DadosInvalidos, match=mensagem):
            amb.estacionamento_service.criar(amb.admin(), "UFABC", endereco)


class TestEditar:
    def test_edita_campos(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin, ativo=False)
        editado = amb.estacionamento_service.editar(
            admin, estacionamento.id, nome=" Novo ", ativo=True, endereco=ENDERECO
        )
        assert (editado.nome, editado.ativo, editado.endereco.estado) == ("Novo", True, "SP")
        assert amb.estacionamentos.buscar(estacionamento.id).nome == "Novo"

    def test_endereco_none_remove(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento_service.criar(admin, "UFABC", ENDERECO)
        editado = amb.estacionamento_service.editar(admin, estacionamento.id, endereco=None)
        assert editado.endereco is None

    def test_campo_nao_editavel(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(DadosInvalidos, match="Campos não editáveis: id"):
            amb.estacionamento_service.editar(admin, estacionamento.id, id="outro")

    def test_nome_vazio(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(DadosInvalidos):
            amb.estacionamento_service.editar(admin, estacionamento.id, nome="")

    def test_admin_de_outro_estacionamento(self, amb):
        estacionamento = amb.estacionamento(amb.admin())
        with pytest.raises(AcessoNegado):
            amb.estacionamento_service.editar(amb.admin(), estacionamento.id, nome="X")

    def test_inexistente(self, amb):
        admin = amb.admin(estacionamentos=["fantasma"])
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.editar(admin, "fantasma", nome="X")


class TestRemover:
    def test_remove_e_retira_a_responsabilidade_de_todos(self, amb):
        admin, outro = amb.admin(), amb.admin()
        estacionamento = amb.estacionamento(admin)
        amb.estacionamento_service.atribuir_admin(admin, estacionamento.id, admin_id=outro.id)

        amb.estacionamento_service.remover(admin, estacionamento.id)

        assert amb.estacionamentos.buscar(estacionamento.id) is None
        assert estacionamento.id not in admin.estacionamentos
        assert estacionamento.id not in amb.usuarios.buscar(admin.id).estacionamentos
        assert estacionamento.id not in amb.usuarios.buscar(outro.id).estacionamentos

    def test_recusa_com_cameras(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        amb.camera(admin, estacionamento.id)
        with pytest.raises(DadosInvalidos, match="câmeras"):
            amb.estacionamento_service.remover(admin, estacionamento.id)

    def test_inexistente(self, amb):
        admin = amb.admin(estacionamentos=["fantasma"])
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.remover(admin, "fantasma")


class TestConsultas:
    def test_listar_para_admin_mostra_os_seus(self, amb):
        admin = amb.admin()
        meu = amb.estacionamento(admin, ativo=False, nome="Meu")
        amb.estacionamento(amb.admin(), nome="Alheio")
        assert [e.id for e in amb.estacionamento_service.listar_para(admin)] == [meu.id]

    def test_listar_para_motorista_mostra_os_ativos(self, amb):
        admin = amb.admin()
        ativo = amb.estacionamento(admin, nome="Ativo")
        amb.estacionamento(admin, ativo=False, nome="Inativo")
        lista = amb.estacionamento_service.listar_para(amb.motorista())
        assert [e.id for e in lista] == [ativo.id]

    def test_obter_ativo(self, amb):
        estacionamento = amb.estacionamento(amb.admin())
        assert amb.estacionamento_service.obter(amb.motorista(), estacionamento.id).id == estacionamento.id

    def test_inativo_so_para_os_responsaveis(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin, ativo=False)
        assert amb.estacionamento_service.obter(admin, estacionamento.id).id == estacionamento.id
        for usuario in (amb.motorista(), amb.admin()):
            with pytest.raises(NaoEncontrado):
                amb.estacionamento_service.obter(usuario, estacionamento.id)

    def test_obter_inexistente(self, amb):
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.obter(amb.admin(), "fantasma")


class TestAdministradores:
    def test_listar_em_ordem_alfabetica(self, amb):
        admin = amb.admin(nome="carla")
        estacionamento = amb.estacionamento(admin)
        outro = amb.admin(nome="Bruno")
        amb.estacionamento_service.atribuir_admin(admin, estacionamento.id, admin_id=outro.id)
        nomes = [a.nome for a in amb.estacionamento_service.listar_admins(admin, estacionamento.id)]
        assert nomes == ["Bruno", "carla"]

    def test_listar_exige_gestao(self, amb):
        estacionamento = amb.estacionamento(amb.admin())
        with pytest.raises(AcessoNegado):
            amb.estacionamento_service.listar_admins(amb.admin(), estacionamento.id)

    def test_listar_inexistente(self, amb):
        admin = amb.admin(estacionamentos=["fantasma"])
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.listar_admins(admin, "fantasma")

    def test_atribuir_por_email(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        outro = amb.admin()
        atribuido = amb.estacionamento_service.atribuir_admin(
            admin, estacionamento.id, email=f"  {outro.email.upper()} "
        )
        assert atribuido.id == outro.id
        assert estacionamento.id in amb.usuarios.buscar(outro.id).estacionamentos

    def test_atribuir_e_idempotente(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        amb.estacionamento_service.atribuir_admin(admin, estacionamento.id, admin_id=admin.id)
        assert amb.usuarios.buscar(admin.id).estacionamentos == [estacionamento.id]

    def test_atribuir_sem_identificador(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(DadosInvalidos, match="id ou o e-mail"):
            amb.estacionamento_service.atribuir_admin(admin, estacionamento.id)

    def test_atribuir_usuario_inexistente(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.atribuir_admin(admin, estacionamento.id, admin_id="fantasma")

    def test_atribuir_motorista(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(DadosInvalidos, match="Somente administradores"):
            amb.estacionamento_service.atribuir_admin(
                admin, estacionamento.id, admin_id=amb.motorista().id
            )

    def test_atribuir_em_estacionamento_inexistente(self, amb):
        admin = amb.admin(estacionamentos=["fantasma"])
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.atribuir_admin(admin, "fantasma", admin_id=admin.id)

    def test_remover_outro_admin(self, amb):
        admin, outro = amb.admin(), amb.admin()
        estacionamento = amb.estacionamento(admin)
        amb.estacionamento_service.atribuir_admin(admin, estacionamento.id, admin_id=outro.id)
        amb.estacionamento_service.remover_admin(admin, estacionamento.id, outro.id)
        assert amb.usuarios.buscar(outro.id).estacionamentos == []
        assert admin.estacionamentos == [estacionamento.id]

    def test_remover_a_si_mesmo_atualiza_o_usuario(self, amb):
        admin, outro = amb.admin(), amb.admin()
        estacionamento = amb.estacionamento(admin)
        amb.estacionamento_service.atribuir_admin(admin, estacionamento.id, admin_id=outro.id)
        amb.estacionamento_service.remover_admin(admin, estacionamento.id, admin.id)
        assert admin.estacionamentos == []
        assert amb.usuarios.buscar(admin.id).estacionamentos == []

    def test_nao_remove_o_ultimo_responsavel(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(DadosInvalidos, match="último responsável"):
            amb.estacionamento_service.remover_admin(admin, estacionamento.id, admin.id)

    def test_remover_quem_nao_e_responsavel(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(NaoEncontrado):
            amb.estacionamento_service.remover_admin(admin, estacionamento.id, amb.admin().id)

    def test_remover_exige_gestao(self, amb):
        admin = amb.admin()
        estacionamento = amb.estacionamento(admin)
        with pytest.raises(AcessoNegado):
            amb.estacionamento_service.remover_admin(amb.admin(), estacionamento.id, admin.id)
