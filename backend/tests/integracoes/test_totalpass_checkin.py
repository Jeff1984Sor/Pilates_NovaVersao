"""Check-in do TotalPass: webhook `CHECK_IN_CREATED`, pré-cadastro de aluno novo, validação pela recepção e registro
do webhook. Payloads sintéticos no formato da documentação (dev.totalpass.com); nenhum teste chama a internet.
"""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core import segredos
from app.core.db import agora
from app.modules.alunos.models import Aluno
from app.modules.integracoes import totalpass
from app.modules.integracoes.models import TotalpassCheckin, TotalpassConfig
from tests.integracoes.conftest import cpf_valido, novo_aluno
from tests.integracoes.test_totalpass_config_sync import BASE, CHAVE_PARCEIRO, CHAVE_UNIDADE
from tests.integracoes.test_totalpass_webhook import URL, total

CPF1, CPF2 = cpf_valido(500000001), cpf_valido(500000002)
CONFIRMA = "https://admin.staging.totalpass.com/api/v1/webhook_confirmations/"
LISTA = "/api/integracoes/totalpass/checkins"


def checkin(cpf=CPF1, *, token="TOK-1", nome="Joana Sintetica", inicio=None, minutos=90, endpoint=None):
    inicio = inicio or agora()
    return {
        "type": "CHECK_IN_CREATED",
        "endpoint": CONFIRMA + token if endpoint is None else endpoint,
        "check_in": {"started_at": inicio.isoformat(), "plan_code": "TP3",
                     "expires_at": (inicio + timedelta(minutes=minutos)).isoformat()},
        "place": {"place": "uuid-place-sintetico", "name": "Studio", "code": "DVP-TESTE"},
        "user": {"name": nome, "email": "joana@exemplo.invalid", "phone": "(15) 99999-0000",
                 "document_number": cpf, "document_type": "cpf", "code": "U-1"},
    }


class Servidor:
    """TotalPass falso: auth nas duas APIs, webhooks e confirmação do check-in."""

    def __init__(self, confirma_status=200, confirma_json=None, webhook_existe=False):
        self.confirma_status, self.confirma_json, self.webhook_existe = confirma_status, confirma_json, webhook_existe
        self.chamadas: list[httpx.Request] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        self.chamadas.append(r)
        if r.url.path.endswith("/partner/auth"):
            ok = json.loads(r.content) == {"partner_api_key": CHAVE_PARCEIRO, "place_api_key": CHAVE_UNIDADE}
            return httpx.Response(201, json={"token": "jwt-sintetico"}) if ok else httpx.Response(401, json={})
        if r.url.path.startswith("/api/v1/webhook_confirmations/"):
            return httpx.Response(self.confirma_status, json=self.confirma_json if self.confirma_json is not None else "1")
        if r.headers.get("authorization") != "Bearer jwt-sintetico":
            return httpx.Response(401, json={})
        if r.url.path == "/partner/webhook/get":
            hooks = [{"webhook_url": "https://antigo", "webhook_type": "CHECKIN"}] if self.webhook_existe else []
            return httpx.Response(200, json={"webhooks": hooks})
        if r.url.path in ("/partner/webhook/create", "/partner/webhook/subscribe"):
            return httpx.Response(201, json={"status": "success", "code": 201})
        if r.url.path == "/partner/webhook/update":
            return httpx.Response(200, json={"status": "success", "code": 200})
        return httpx.Response(404)


def instalar(s: Servidor) -> Servidor:
    totalpass.definir_fabrica_cliente(lambda: totalpass.ClienteTotalpass(BASE, transport=httpx.MockTransport(s)))
    return s


@pytest.fixture
def tp(client, db, base, full):
    r = client.put(f"/api/integracoes/totalpass/{base.unidade.id}", headers=full, json={
        "ativo": True, "place_id": "PLACE-1", "criar_aluno_automatico": False, "somente_dia": True, "ambiente": "homologacao",
        "validar_checkin_automatico": False, "partner_api_key": CHAVE_PARCEIRO, "place_api_key": CHAVE_UNIDADE})
    assert r.status_code == 200 and r.json()["ambiente"] == "homologacao", r.text
    tok = client.post(f"/api/integracoes/totalpass/{base.unidade.id}/token-webhook", headers=full).json()["valor"]
    return type("TP", (), {"unidade": base.unidade, "token": tok, "full": full})


def receber(client, tp, corpo, *, na_url=True):
    """Como o TotalPass não manda cabeçalho, o token vai na URL cadastrada lá."""
    if na_url:
        return client.post(URL, params={"token": tp.token}, json=corpo)
    return client.post(URL, json=corpo, headers={"X-Totalpass-Token": tp.token})


# ------------------------------------------------------------------------------------------------ recebimento
def test_checkin_de_aluno_novo_cria_pre_cadastro(client, db, tp, secretaria):
    r = receber(client, tp, checkin())
    assert r.status_code == 200, r.text
    db.expire_all()
    aluno = db.scalar(select(Aluno).where(Aluno.cpf == CPF1))
    assert aluno is not None and aluno.pre_cadastro is True and aluno.nome == "Joana Sintetica"
    c = db.scalar(select(TotalpassCheckin))
    assert c.aluno_id == aluno.id and c.aluno_novo and c.status == "pendente" and c.plano == "TP3"
    # a URL de confirmação (token de uso único) fica cifrada e não é devolvida
    assert CONFIRMA not in json.dumps(c.payload) and segredos.decifrar_texto(c.endpoint_cifrado.encode()) == CONFIRMA + "TOK-1"
    lista = client.get(LISTA, headers=secretaria).json()
    assert lista["configurado"] and lista["pendentes"] == 1
    item = lista["itens"][0]
    assert item["pre_cadastro"] and item["aluno_novo"] and item["status"] == "pendente" and "TOK-1" not in json.dumps(lista)
    # a ficha mostra o pré-cadastro até a equipe salvar o cadastro completo
    assert client.get(f"/api/alunos/{aluno.id}", headers=secretaria).json()["pre_cadastro"] is True


def test_pre_cadastro_mesmo_com_criacao_automatica_de_reserva_desligada(client, db, tp):
    assert db.get(TotalpassConfig, 1).criar_aluno_automatico is False
    assert receber(client, tp, checkin()).status_code == 200
    assert total(db, Aluno) == 1


def test_aluno_existente_nao_vira_pre_cadastro(client, db, tp, base):
    a = novo_aluno(db, base.unidade.id, "Antiga", 7)
    db.commit()
    assert receber(client, tp, checkin(a.cpf), na_url=False).status_code == 200
    db.expire_all()
    c = db.scalar(select(TotalpassCheckin))
    assert c.aluno_id == a.id and not c.aluno_novo and db.get(Aluno, a.id).pre_cadastro is False
    assert total(db, Aluno) == 1


def test_cpf_invalido_registra_checkin_sem_aluno(client, db, tp):
    assert receber(client, tp, checkin("12345678900")).status_code == 200
    c = db.scalar(select(TotalpassCheckin))
    assert c.aluno_id is None and "CPF" in c.erro and total(db, Aluno) == 0


def test_mesmo_checkin_duas_vezes_e_idempotente(client, db, tp):
    assert receber(client, tp, checkin()).json()["duplicado"] is False
    assert receber(client, tp, checkin()).json()["duplicado"] is True
    assert total(db, TotalpassCheckin) == 1 and total(db, Aluno) == 1


@pytest.mark.parametrize("endpoint", [
    "http://admin.staging.totalpass.com/api/v1/webhook_confirmations/x",  # sem https
    "https://totalpass.com.atacante.example/x",
    "https://169.254.169.254/latest/meta-data",
    "",
])
def test_endpoint_fora_do_totalpass_e_recusado(client, db, tp, endpoint):
    r = receber(client, tp, checkin(endpoint=endpoint))
    assert r.status_code == 400 and total(db, TotalpassCheckin) == 0


def test_token_na_url_errado_e_recusado(client, db, tp):
    assert client.post(URL, params={"token": tp.token + "x"}, json=checkin()).status_code == 403
    assert client.post(URL, json=checkin()).status_code == 401
    assert total(db, TotalpassCheckin) == 0


# ------------------------------------------------------------------------------------------------ validação
def test_validar_confirma_no_totalpass(client, db, tp, secretaria):
    s = instalar(Servidor())
    receber(client, tp, checkin())
    cid = db.scalar(select(TotalpassCheckin.id))
    r = client.post(f"{LISTA}/{cid}/validar", headers=secretaria)
    assert r.status_code == 200 and r.json()["status"] == "validado" and r.json()["validado_por"]
    confirmacao = [c for c in s.chamadas if "webhook_confirmations" in c.url.path]
    assert len(confirmacao) == 1 and confirmacao[0].method == "POST" and str(confirmacao[0].url) == CONFIRMA + "TOK-1"
    # validar de novo não chama o TotalPass outra vez
    assert client.post(f"{LISTA}/{cid}/validar", headers=secretaria).status_code == 200
    assert len([c for c in s.chamadas if "webhook_confirmations" in c.url.path]) == 1


def test_validar_expirado_pelo_totalpass(client, db, tp, secretaria):
    instalar(Servidor(422, {"errors": [{"status": "422", "title": "Validation Error",
                                         "source": {"message": "Tempo expirado", "label": "check_in_expired_alert"}}]}))
    receber(client, tp, checkin())
    cid = db.scalar(select(TotalpassCheckin.id))
    r = client.post(f"{LISTA}/{cid}/validar", headers=secretaria)
    assert r.status_code == 409 and "novo check-in" in r.json()["detail"]
    db.expire_all()
    assert db.get(TotalpassCheckin, cid).status == "expirado"


def test_prazo_vencido_nem_chama_o_totalpass(client, db, tp, secretaria):
    s = instalar(Servidor())
    receber(client, tp, checkin(inicio=agora() - timedelta(hours=3)))
    cid = db.scalar(select(TotalpassCheckin.id))
    assert client.get(LISTA, headers=secretaria).json()["itens"][0]["status"] == "expirado"
    assert client.post(f"{LISTA}/{cid}/validar", headers=secretaria).status_code == 409
    assert not [c for c in s.chamadas if "webhook_confirmations" in c.url.path]


def test_ignorar(client, db, tp, secretaria):
    receber(client, tp, checkin())
    cid = db.scalar(select(TotalpassCheckin.id))
    assert client.post(f"{LISTA}/{cid}/ignorar", headers=secretaria).json()["status"] == "ignorado"


def test_professor_nao_ve_checkins(client, tp, professor):
    assert client.get(LISTA, headers=professor).status_code == 403


def test_lista_sem_totalpass_configurado(client, base, secretaria):
    r = client.get(LISTA, headers=secretaria).json()
    assert r["configurado"] is False and r["itens"] == []


# ------------------------------------------------------------------------------------------------ pré-cadastro
def test_salvar_a_ficha_completa_tira_o_pre_cadastro(client, db, tp, full):
    receber(client, tp, checkin())
    aluno = db.scalar(select(Aluno))
    ficha = client.get(f"/api/alunos/{aluno.id}", headers=full).json()
    corpo = {"nome": ficha["nome"], "telefones": [{"numero": "15999990000", "principal": True}],
             "endereco": {"cep": "18035000", "logradouro": "Rua Sintetica", "numero": "1", "bairro": "Centro", "cidade": "Sorocaba"}}
    r = client.put(f"/api/alunos/{aluno.id}", headers=full, json=corpo)
    assert r.status_code == 200, r.text
    assert r.json()["pre_cadastro"] is False


# ------------------------------------------------------------------------------------------------ registrar webhook
def test_registrar_webhook_cria_com_token_na_url(client, db, tp, full):
    s = instalar(Servidor())
    r = client.post(f"/api/integracoes/totalpass/{tp.unidade.id}/registrar-webhook", headers=full)
    assert r.status_code == 200 and "criado" in r.json()["mensagem"], r.text
    create = next(c for c in s.chamadas if c.url.path == "/partner/webhook/create")
    corpo = json.loads(create.content)
    assert corpo["webhook_type"] == "CHECKIN" and corpo["webhook_url"].endswith("/api/webhooks/totalpass?token=" + tp.token)
    assert any(c.url.path == "/partner/webhook/subscribe" for c in s.chamadas)
    assert tp.token not in r.text


def test_registrar_webhook_atualiza_quando_ja_existe(client, tp, full):
    s = instalar(Servidor(webhook_existe=True))
    r = client.post(f"/api/integracoes/totalpass/{tp.unidade.id}/registrar-webhook", headers=full)
    assert r.status_code == 200 and "atualizado" in r.json()["mensagem"]
    assert any(c.url.path == "/partner/webhook/update" for c in s.chamadas)


def test_secretaria_nao_registra_webhook(client, tp, secretaria):
    assert client.post(f"/api/integracoes/totalpass/{tp.unidade.id}/registrar-webhook", headers=secretaria).status_code == 403


def test_ambiente_escolhe_as_urls():
    c = totalpass.ClienteTotalpass(ambiente="homologacao")
    assert c.base_url == "https://booking-api.staging.totalpass.com" and c.gym_url == "https://gym-service-api.staging.totalpass.com"
    c.fechar()
    c = totalpass.ClienteTotalpass(ambiente="producao")
    assert c.gym_url == "https://gym-service-api.totalpass.com"
    c.fechar()


# ------------------------------------------------------------------------------------------------ reservas (formato real)
def test_slot_no_formato_real_da_api():
    real = {"_id": "abc", "userId": "u1", "status": "active", "user": {"name": "X", "document_number": CPF2},
            "eventId": "e1", "startTime": "07:30", "slotDate": "2026-12-03T00:00:00.000Z",
            "event": {"id": "e1", "title": "Pilates"}, "place": {"id": "p1", "identifier": "DVP"}}
    p = totalpass.montar_payload_do_slot(real)
    assert p["slot"] == {"id": "abc", "status": "active", "date": "2026-12-03T00:00:00.000Z", "start_time": "07:30"}
    assert totalpass.place_do_payload(p) == "p1"
    from datetime import date, time
    assert totalpass._data_e_hora(p) == (date(2026, 12, 3), time(7, 30))  # sem virar o dia anterior pelo fuso


# ------------------------------------------------------------------------------------------------ validação automática
def test_validacao_automatica_confirma_assim_que_chega(client, db, tp, full, secretaria):
    s = instalar(Servidor())
    r = client.put(f"/api/integracoes/totalpass/{tp.unidade.id}", headers=full, json={
        "ativo": True, "place_id": "PLACE-1", "ambiente": "homologacao", "validar_checkin_automatico": True})
    assert r.status_code == 200 and r.json()["validar_checkin_automatico"] is True
    assert receber(client, tp, checkin()).status_code == 200
    confirmacoes = [c for c in s.chamadas if "webhook_confirmations" in c.url.path]
    assert len(confirmacoes) == 1 and confirmacoes[0].method == "POST"
    item = client.get(LISTA, headers=secretaria).json()["itens"][0]
    assert item["status"] == "validado" and item["validado_por"] is None  # foi o sistema
    # o mesmo check-in de novo não confirma outra vez
    receber(client, tp, checkin())
    assert len([c for c in s.chamadas if "webhook_confirmations" in c.url.path]) == 1


def test_validacao_automatica_recusada_fica_para_a_recepcao(client, db, tp, full, secretaria):
    instalar(Servidor(404, {"message": "not found"}))
    client.put(f"/api/integracoes/totalpass/{tp.unidade.id}", headers=full, json={
        "ativo": True, "place_id": "PLACE-1", "ambiente": "homologacao", "validar_checkin_automatico": True})
    assert receber(client, tp, checkin()).status_code == 200  # o webhook responde OK mesmo assim
    item = client.get(LISTA, headers=secretaria).json()["itens"][0]
    assert item["status"] == "erro" and "não encontrou" in item["erro"]


def test_sem_validacao_automatica_nao_chama_o_totalpass(client, db, tp):
    s = instalar(Servidor())
    receber(client, tp, checkin())
    assert not s.chamadas and db.scalar(select(TotalpassCheckin.status)) == "pendente"


def test_endpoint_do_sandbox_do_portal_e_aceito():
    assert totalpass.endpoint_valido("https://developers-api.totalpass.com/sandbox/webhook-confirmations/abc")


def test_registrar_webhook_entende_a_lista_real_da_api(client, tp, full):
    class ListaReal(Servidor):
        def __call__(self, r):
            if r.url.path == "/partner/webhook/get":
                self.chamadas.append(r)
                return httpx.Response(200, json=[{"id": 1, "url": "https://antigo", "webhookType": "CHECKIN"}])
            return super().__call__(r)
    s = instalar(ListaReal())
    r = client.post(f"/api/integracoes/totalpass/{tp.unidade.id}/registrar-webhook", headers=full)
    assert r.status_code == 200 and "atualizado" in r.json()["mensagem"]
    assert not any(c.url.path == "/partner/webhook/create" for c in s.chamadas)


# ------------------------------------------------------------------------------------------------ reserva: confirmar no TotalPass
SANDBOX = "https://developers-api.totalpass.com/sandbox"


class ServidorReserva(Servidor):
    def __call__(self, r):
        if "/partner/slot/confirmSlot/" in r.url.path:
            self.chamadas.append(r)
            if r.headers.get("authorization") != "Bearer jwt-sintetico":
                return httpx.Response(401, json={})
            return httpx.Response(200, json={"status": json.loads(r.content)["state"]})
        return super().__call__(r)


def reserva(cpf=CPF1, *, url=None, titulo="Pilates", slot="slot-r1"):
    from tests.integracoes.test_totalpass_webhook import payload
    p = payload(cpf, titulo=titulo, slot=slot, place="PLACE-1")
    p["slot"]["confirmation_url"] = url if url is not None else f"https://booking-api.totalpass.com/partner/slot/confirmSlot/{slot}"
    return p


def confirmacoes(s):
    return [json.loads(c.content) for c in s.chamadas if "confirmSlot" in c.url.path]


def test_reserva_aceita_e_confirmada_no_totalpass(client, db, tp, full):
    s = instalar(ServidorReserva())
    client.put(f"/api/integracoes/totalpass/{tp.unidade.id}", headers=full, json={
        "ativo": True, "place_id": "PLACE-1", "criar_aluno_automatico": True, "ambiente": "homologacao"})
    r = receber(client, tp, reserva())
    assert r.status_code == 200, r.text
    assert confirmacoes(s) == [{"state": "confirmed"}]


def test_reserva_recusada_avisa_o_totalpass(client, db, tp):
    s = instalar(ServidorReserva())
    r = receber(client, tp, reserva(titulo="Servico Inexistente"))  # sem serviço padrão: o sistema recusa
    assert r.status_code == 400
    assert confirmacoes(s) == [{"state": "denied", "reason": "denied_by_gym"}]


def test_reserva_do_teste_do_portal_confirma_sem_mexer_na_agenda(client, db, tp):
    from app.modules.agenda.models import AulaSessao, Reserva
    s = instalar(ServidorReserva())
    p = reserva(titulo="Yoga", url=f"{SANDBOX}/partner/slot/confirmSlot/b3ab13712a84d662f1c02b73")
    p["slot"]["date"] = "2099-01-01T21:00:00.000Z"  # nem o "somente hoje" impede: é teste
    assert receber(client, tp, p).status_code == 200
    assert confirmacoes(s) == [{"state": "confirmed"}]
    assert total(db, AulaSessao) == 0 and total(db, Reserva) == 0 and total(db, Aluno) == 0


def test_checkin_do_teste_do_portal_nao_cria_pre_cadastro(client, db, tp):
    receber(client, tp, checkin(endpoint=f"{SANDBOX}/webhook-confirmations/abc"))
    c = db.scalar(select(TotalpassCheckin))
    assert c.aluno_id is None and c.erro is None and "teste do portal" in c.nome and total(db, Aluno) == 0


def test_cancelamento_nao_responde_ao_totalpass(client, db, tp):
    s = instalar(ServidorReserva())
    p = reserva()
    p["slot"]["status"] = "canceled"
    receber(client, tp, p)
    assert confirmacoes(s) == []


def test_token_da_confirmacao_vem_do_mesmo_servidor_do_link(client, db, tp):
    """Caso real (portal, 20/12/2026): o sandbox recusou (401) o token tirado no booking-api."""
    s = instalar(ServidorReserva())
    p = reserva(titulo="Yoga", url=f"{SANDBOX}/partner/slot/confirmSlot/3da34a1581187909ab1c6d88")
    receber(client, tp, p)
    auth = [str(c.url) for c in s.chamadas if c.url.path.endswith("/partner/auth")]
    assert auth == [f"{SANDBOX}/partner/auth"] and confirmacoes(s) == [{"state": "confirmed"}]
    assert totalpass.servidor_do_link("https://booking-api.totalpass.com/partner/slot/confirmSlot/x") == "https://booking-api.totalpass.com"
