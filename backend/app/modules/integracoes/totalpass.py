"""TotalPass (R14): cliente HTTP, processamento dos eventos (webhook e sincronização) e teste de conexão.

Regras portadas de `views._process_totalpass_payload` (4305) e `totalpass_service.py`, com estas diferenças deliberadas:
- o webhook EXIGE token (o antigo aceitava qualquer POST se nenhum token estivesse configurado): ver `routes.py`;
- idempotência: o mesmo `(evento, slot, status, documento)` já processado não é processado de novo;
- CPF do payload precisa ser válido para criar aluno (o antigo criava aluno com CPF lixo);
- cancelamento NÃO cria aluno nem aula: se não houver reserva, não há o que cancelar;
- a aula nasce sem profissional e herda a capacidade da unidade (a capacidade é conferida pelo `ocupar_vaga` atômico).

O cliente HTTP é configurável: `definir_fabrica_cliente(fn)` troca a fábrica (os testes injetam um `httpx.MockTransport`;
nenhum teste chama a internet). A URL base vem de `TOTALPASS_BOOKING_BASE_URL` (não é segredo; padrão oficial).
Chaves e token do webhook ficam cifrados no banco e NUNCA aparecem em log, resposta ou auditoria.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import audit, segredos
from app.core.db import agora as agora_utc
from app.domain.documentos import so_digitos, validar_cpf
from app.domain.financeiro import hoje_de_negocio
from app.domain.telefone import normalizar_telefone_br
from app.modules.agenda import servico as agenda
from app.modules.agenda.models import AulaSessao, Reserva, StatusReserva
from app.modules.alunos.models import Aluno, AlunoTelefone, StatusAluno
from app.modules.cadastros.models import TipoServico, proximo_codigo
from app.modules.integracoes.models import TotalpassCheckin, TotalpassConfig, TotalpassEvento

log = logging.getLogger(__name__)

FUSO = ZoneInfo("America/Sao_Paulo")
URL_BASE_PADRAO = "https://booking-api.totalpass.com"
# (reservas, check-in) por ambiente. "homologacao" = staging do TotalPass (unidade de teste deles).
URLS = {
    "producao": ("https://booking-api.totalpass.com", "https://gym-service-api.totalpass.com"),
    "homologacao": ("https://booking-api.staging.totalpass.com", "https://gym-service-api.staging.totalpass.com"),
}
AMBIENTES = tuple(URLS)
TIPO_CHECKIN = "CHECK_IN_CREATED"
STATUS_CANCELAMENTO = {"canceled", "cancelled", "inactive"}
RESULTADOS_FINAIS = ("processado", "cancelado")  # não reprocessar


class ErroTotalpass(Exception):
    """Falha com mensagem pronta para o usuário (sem segredo)."""


class _Descartado(Exception):
    pass


# ------------------------------------------------------------------------------------------------ segredos
def cifrar(valor: str) -> str:
    return segredos.cifrar_texto(valor.strip()).decode()


def decifrar(valor: str | None) -> str | None:
    if not valor:
        return None
    try:
        return segredos.decifrar_texto(valor.encode())
    except segredos.SegredoInvalido:
        return None


def final_do_segredo(valor_cifrado: str | None) -> str | None:
    v = decifrar(valor_cifrado)
    return v[-4:] if v else None


# ------------------------------------------------------------------------------------------------ cliente HTTP
class ClienteTotalpass:
    def __init__(self, base_url: str | None = None, *, transport: httpx.BaseTransport | None = None, timeout: float = 20,
                 ambiente: str = "producao", gym_url: str | None = None):
        reservas, checkin = URLS.get(ambiente, URLS["producao"])
        if ambiente == "producao":
            reservas = os.environ.get("TOTALPASS_BOOKING_BASE_URL") or reservas
            checkin = os.environ.get("TOTALPASS_GYM_BASE_URL") or checkin
        self.base_url = (base_url or reservas).rstrip("/")
        # um `base_url` explícito (testes) vale para as duas APIs, salvo `gym_url`
        self.gym_url = (gym_url or base_url or checkin).rstrip("/")
        self._http = httpx.Client(transport=transport, timeout=timeout, follow_redirects=False)

    def fechar(self) -> None:
        self._http.close()

    def autenticar(self, partner_api_key: str, place_api_key: str, *, api: str = "reservas", base: str | None = None) -> str:
        """Token JWT (vale 24 h). `api`: "reservas" (booking-api) ou "checkin" (gym-service-api); `base` força o servidor."""
        base = (base or (self.gym_url if api == "checkin" else self.base_url)).rstrip("/")
        resp = self._http.post(f"{base}/partner/auth",
                               json={"partner_api_key": partner_api_key, "place_api_key": place_api_key})
        resp.raise_for_status()
        dados = resp.json() if resp.content else {}
        token = (dados.get("token") or dados.get("access_token") or dados.get("jwt") or "") if isinstance(dados, dict) else ""
        if not token:
            raise ErroTotalpass("O TotalPass respondeu sem token de acesso.")
        return token

    def listar_slots(self, token: str, de: str, ate: str) -> list[dict]:
        params = {"slotDateFrom": de, "slotDateTo": ate}
        resp = self._http.get(f"{self.base_url}/partner/slot", params=params,
                              headers={"Authorization": f"Bearer {token}", "accept": "application/json"})
        resp.raise_for_status()
        dados = resp.json() if resp.content else {}
        if isinstance(dados, list):
            return [x for x in dados if isinstance(x, dict)]
        if isinstance(dados, dict):
            itens = dados.get("items") or dados.get("data") or dados.get("slots") or []
            return [x for x in itens if isinstance(x, dict)]
        return []


    def _auth(self, token: str) -> dict:
        return {"Authorization": f"Bearer {token}", "accept": "application/json"}

    def registrar_webhook_checkin(self, token: str, url: str) -> str:
        """Cadastra (ou troca) a URL que recebe os check-ins. Devolve "criado" ou "atualizado"."""
        atual = self._http.get(f"{self.gym_url}/partner/webhook/get", headers=self._auth(token))
        existe = False
        if atual.status_code == 200 and atual.content:
            dados = atual.json()
            # a documentação diz {"webhooks": [...]}; a API real devolve a lista direto, com `webhookType`
            hooks = dados.get("webhooks") if isinstance(dados, dict) else dados
            existe = any(isinstance(h, dict) and (h.get("webhook_type") or h.get("webhookType")) == "CHECKIN"
                         for h in (hooks if isinstance(hooks, list) else []))
        corpo = {"webhook_url": url, "webhook_type": "CHECKIN"}
        if existe:
            self._http.put(f"{self.gym_url}/partner/webhook/update", json=corpo, headers=self._auth(token)).raise_for_status()
            return "atualizado"
        self._http.post(f"{self.gym_url}/partner/webhook/create", json=corpo, headers=self._auth(token)).raise_for_status()
        return "criado"

    def assinar_webhook_reservas(self, token: str, url: str) -> None:
        self._http.post(f"{self.base_url}/partner/webhook/subscribe", json={"webhook_url": url},
                        headers=self._auth(token)).raise_for_status()

    def confirmar_slot(self, token: str, url: str, estado: str, motivo: str | None = None) -> httpx.Response:
        """`PUT /partner/slot/confirmSlot/{slotId}` (URL vinda em `slot.confirmation_url`): confirmed | denied."""
        if not endpoint_valido(url):
            raise ErroTotalpass("Endereço de confirmação da reserva inválido.")
        corpo = {"state": estado, **({"reason": motivo} if motivo else {})}
        return self._http.put(url, json=corpo, headers=self._auth(token))

    def validar_checkin(self, endpoint: str) -> httpx.Response:
        """POST na URL de confirmação recebida no check-in (só domínios do TotalPass: ver `endpoint_valido`)."""
        if not endpoint_valido(endpoint):
            raise ErroTotalpass("Endereço de validação do check-in inválido.")
        return self._http.post(endpoint, headers={"accept": "application/json"})


def endpoint_valido(url: str) -> bool:
    """Só https em *.totalpass.com: o endereço vem no payload e não pode virar porta para outro servidor (SSRF)."""
    try:
        u = httpx.URL(url)
    except Exception:  # noqa: BLE001
        return False
    host = (u.host or "").lower()
    return u.scheme == "https" and (host == "totalpass.com" or host.endswith(".totalpass.com")) and u.port in (None, 443)


def eh_sandbox(url: str) -> bool:
    """Evento de teste do portal do TotalPass (ex.: developers-api.totalpass.com/sandbox/...): não mexe na agenda."""
    try:
        u = httpx.URL(url)
    except Exception:  # noqa: BLE001
        return False
    return endpoint_valido(url) and u.path.startswith("/sandbox/")


def servidor_do_link(url: str) -> str:
    """https://developers-api.totalpass.com/sandbox/partner/slot/... -> https://developers-api.totalpass.com/sandbox"""
    return url.split("/partner/", 1)[0]


def url_confirmacao(payload: dict) -> str:
    slot = payload.get("slot") if isinstance(payload.get("slot"), dict) else {}
    return _texto(slot.get("confirmation_url") or payload.get("confirmation_url"), 500)


_fabrica: Callable[[], ClienteTotalpass] = ClienteTotalpass


def definir_fabrica_cliente(fabrica: Callable[[], ClienteTotalpass] | None) -> None:
    """Troca a fábrica do cliente (testes). `None` volta ao cliente real."""
    global _fabrica
    _fabrica = fabrica or ClienteTotalpass


def novo_cliente(ambiente: str = "producao") -> ClienteTotalpass:
    return ClienteTotalpass(ambiente=ambiente) if _fabrica is ClienteTotalpass else _fabrica()


def _traduzir_http(exc: Exception) -> ErroTotalpass:
    if isinstance(exc, ErroTotalpass):
        return exc
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code in (400, 401, 403):
            return ErroTotalpass("O TotalPass recusou as chaves informadas. Confira a chave do parceiro e a da unidade.")
        return ErroTotalpass(f"O TotalPass respondeu com erro {exc.response.status_code}. Tente de novo mais tarde.")
    if isinstance(exc, httpx.HTTPError):
        return ErroTotalpass("Não foi possível falar com o TotalPass. Confira a conexão e tente de novo.")
    return ErroTotalpass("Falha inesperada ao falar com o TotalPass.")


def _chaves(cfg: TotalpassConfig) -> tuple[str, str]:
    pk, lk = decifrar(cfg.partner_api_key_cifrado), decifrar(cfg.place_api_key_cifrado)
    if not pk or not lk:
        raise ErroTotalpass("Cadastre a chave do parceiro e a chave da unidade do TotalPass.")
    return pk, lk


def testar_conexao(cfg: TotalpassConfig, cliente: ClienteTotalpass | None = None) -> None:
    """Autentica nas duas APIs do TotalPass (reservas e check-in). Levanta `ErroTotalpass` (mensagem sem segredo)."""
    pk, lk = _chaves(cfg)
    c = cliente or novo_cliente(cfg.ambiente)
    try:
        c.autenticar(pk, lk)
        c.autenticar(pk, lk, api="checkin")
    except Exception as exc:  # noqa: BLE001 - traduzido para mensagem segura
        raise _traduzir_http(exc) from None
    finally:
        c.fechar()


# ------------------------------------------------------------------------------------------------ payload
def montar_payload_do_slot(slot: dict) -> dict:
    """Port de `_build_totalpass_payload_from_slot`: aceita o slot do `/partner/slot` ou já no formato do webhook."""
    if not isinstance(slot, dict):
        return {}
    g = slot.get
    if g("event") or g("user"):
        payload = dict(slot)
        interno = g("slot") if isinstance(g("slot"), dict) else {}
        # formato real do GET /partner/slot: dados do slot no topo (`_id`, `status`, `slotDate`, `startTime`)
        payload["slot"] = interno or {"id": g("_id") or g("id") or "", "status": g("status") or "",
                                      "date": g("slotDate") or g("date") or "", "start_time": g("startTime") or g("start_time") or ""}
        place = g("place")
        if isinstance(place, dict) and not place.get("place") and place.get("id"):
            payload["place"] = {**place, "place": place["id"]}
        return payload
    return {
        "event": {"id": g("event_id") or g("eventId") or "", "title": g("event_title") or g("eventTitle") or g("title") or ""},
        "place": {"place": g("place_id") or g("placeId") or ""},
        "user": {
            "name": g("user_name") or g("userName") or "", "email": g("user_email") or g("userEmail") or "",
            "phone": g("phone") or g("userPhone") or "",
            "document_number": g("document_number") or g("documentNumber") or g("userDocument") or "",
            "document_type": "cpf",
        },
        "slot": {
            "id": g("slot_id") or g("id") or "", "status": g("status") or g("slot_status") or "",
            "date": g("date") or g("start_at") or g("startAt") or "",
            "start_time": g("start_time") or g("startTime") or g("time") or "",
        },
    }


def place_do_payload(payload: dict) -> str:
    place = payload.get("place") or {}
    if not isinstance(place, dict):
        return str(place)
    for chave in ("place", "id", "place_id", "uuid"):
        if place.get(chave):
            return str(place[chave])
    return ""


def _texto(v: Any, limite: int) -> str:
    return str(v or "").strip()[:limite]


def _data_e_hora(payload: dict) -> tuple[date, time]:
    slot = payload.get("slot") or {}
    data_bruta = _texto(slot.get("date") or slot.get("start_at") or slot.get("startAt"), 40)
    hora_bruta = _texto(slot.get("start_time") or slot.get("startTime") or slot.get("time"), 12)
    if not data_bruta:
        raise ErroTotalpass("Data não informada no payload.")
    try:
        if "T" in data_bruta and hora_bruta:
            base = datetime.strptime(data_bruta[:10], "%Y-%m-%d")  # o dia vale como veio; a hora é a do slot
        elif "T" in data_bruta:
            base = datetime.fromisoformat(data_bruta.replace("Z", "+00:00"))
            if base.tzinfo is not None:
                base = base.astimezone(FUSO).replace(tzinfo=None)
        else:
            base = datetime.strptime(data_bruta[:10], "%Y-%m-%d")
    except ValueError:
        raise ErroTotalpass("Data inválida no payload.") from None
    if hora_bruta:
        for formato in ("%H:%M", "%H:%M:%S"):
            try:
                h = datetime.strptime(hora_bruta, formato).time()
                break
            except ValueError:
                continue
        else:
            raise ErroTotalpass("Hora inválida no payload.")
        return base.date(), h.replace(second=0, microsecond=0)
    if base.time() == time.min:
        raise ErroTotalpass("Horário não informado no payload.")
    return base.date(), base.time().replace(second=0, microsecond=0)


# ------------------------------------------------------------------------------------------------ processamento
@dataclass
class Resultado:
    evento_id: int
    resultado: str  # processado | cancelado | descartado | erro | duplicado
    reserva_id: int | None = None
    mensagem: str | None = None

    @property
    def ok(self) -> bool:
        return self.resultado in ("processado", "cancelado", "duplicado")


def _resolver_servico(db: Session, cfg: TotalpassConfig, titulo: str) -> TipoServico:
    if titulo:
        base = select(TipoServico).where(TipoServico.ativo.is_(True))
        servico = db.scalars(base.where(func.lower(TipoServico.nome) == titulo.lower()).order_by(TipoServico.id)).first()
        if servico is None:
            like = "%" + titulo.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            servico = db.scalars(base.where(TipoServico.nome.ilike(like, escape="\\")).order_by(TipoServico.id)).first()
        if servico:
            return servico
    if cfg.servico_padrao_id:
        padrao = db.get(TipoServico, cfg.servico_padrao_id)
        if padrao:
            return padrao
    raise ErroTotalpass("Tipo de serviço não encontrado. Cadastre o serviço com o mesmo nome do evento ou defina o serviço padrão.")


def _achar_aluno(db: Session, cpf: str) -> Aluno | None:
    return db.scalar(select(Aluno).where(Aluno.cpf == cpf)) if cpf else None


def _criar_aluno(db: Session, cfg: TotalpassConfig, user: dict, cpf: str) -> Aluno:
    if not cpf:
        raise ErroTotalpass("CPF não informado no payload; aluno não criado.")
    if not validar_cpf(cpf):
        raise ErroTotalpass("CPF inválido no payload; aluno não criado.")
    email = _texto(user.get("email"), 200)
    aluno = Aluno(
        nome=_texto(user.get("name"), 150) or "Aluno TotalPass", cpf=cpf, sem_cpf=False,
        email=email if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) else None,
        unidade_id=cfg.unidade_id, status=StatusAluno.ATIVO, codigo_legado=proximo_codigo(db, "aluno"), pre_cadastro=True,
    )
    db.add(aluno)
    db.flush()
    bruto = _texto(user.get("phone"), 30)
    canonico = normalizar_telefone_br(bruto)
    if canonico:
        db.add(AlunoTelefone(aluno_id=aluno.id, ordem=1, numero=canonico, numero_original=bruto))
    audit.registrar(db, usuario=None, acao="totalpass.aluno_criar", entidade="aluno", entidade_id=aluno.id,
                    descricao=f"Pré-cadastro do aluno {aluno.nome} criado pelo TotalPass")
    return aluno


def _sessao_existente(db: Session, unidade_id: int, servico_id: int, dia: date, hora: time) -> AulaSessao | None:
    return db.scalars(select(AulaSessao).where(
        AulaSessao.unidade_id == unidade_id, AulaSessao.tipo_servico_id == servico_id,
        AulaSessao.profissional_id.is_(None), AulaSessao.data == dia, AulaSessao.hora_inicio == hora)).first()


def _executar(db: Session, cfg: TotalpassConfig, payload: dict, *, hoje: date, aplicar_somente_dia: bool) -> tuple[str, int | None]:
    dia, hora = _data_e_hora(payload)
    if aplicar_somente_dia and cfg.somente_dia and dia != hoje:
        raise _Descartado("Fora do dia atual.")
    unidade_id = cfg.unidade_id
    servico = _resolver_servico(db, cfg, _texto((payload.get("event") or {}).get("title"), 120))
    user = payload.get("user") or {}
    cpf = so_digitos(user.get("document_number"))[:20]
    cancelar = str((payload.get("slot") or {}).get("status") or "").lower() in STATUS_CANCELAMENTO

    if cancelar:
        aluno = _achar_aluno(db, cpf)
        sessao = _sessao_existente(db, unidade_id, servico.id, dia, hora)
        reserva = db.scalar(select(Reserva).where(Reserva.aluno_id == aluno.id, Reserva.aula_sessao_id == sessao.id)) \
            if aluno and sessao else None
        if reserva is None:
            return "cancelado", None
        agenda._trocar_status(db, reserva, StatusReserva.CANCELADA)  # libera a vaga; sem reposição (TotalPass)
        db.flush()
        audit.registrar(db, usuario=None, acao="totalpass.reserva_cancelar", entidade="reserva", entidade_id=reserva.id,
                        descricao=f"Reserva cancelada pelo TotalPass (aluno {reserva.aluno_id})")
        return "cancelado", reserva.id

    aluno = _achar_aluno(db, cpf)
    if aluno is None:
        if not cfg.criar_aluno_automatico:
            raise ErroTotalpass("Aluno não encontrado pelo CPF.")
        aluno = _criar_aluno(db, cfg, user, cpf)
    sessao, _ = agenda.obter_ou_criar_sessao(db, unidade_id=unidade_id, tipo_servico_id=servico.id, profissional_id=None,
                                             data=dia, hora_inicio=hora)
    reserva = db.scalar(select(Reserva).where(Reserva.aluno_id == aluno.id, Reserva.aula_sessao_id == sessao.id))
    if reserva is None:
        reserva = agenda.criar_reserva(db, aluno.id, sessao.id)
        acao = "totalpass.reserva_criar"
    elif StatusReserva(reserva.status) != StatusReserva.RESERVADA:
        agenda._trocar_status(db, reserva, StatusReserva.RESERVADA)  # pode falhar por lotação
        reserva.desmarcada_em = None
        reserva.reposicao_ate = None
        acao = "totalpass.reserva_reativar"
    else:
        return "processado", reserva.id
    db.flush()
    audit.registrar(db, usuario=None, acao=acao, entidade="reserva", entidade_id=reserva.id,
                    descricao=f"Reserva do aluno {aluno.id} na aula de {dia:%d/%m/%Y} {hora:%H:%M} (TotalPass)")
    return "processado", reserva.id


def processar_payload(
    db: Session, cfg: TotalpassConfig, payload: dict, *, origem: str = "webhook", hoje: date | None = None,
    aplicar_somente_dia: bool = True,
) -> Resultado:
    """Grava o evento e processa. Idempotente por (evento, slot, status, documento). Faz commit."""
    agora = agora_utc()
    hoje = hoje or hoje_de_negocio(agora)
    ev_info = payload.get("event") if isinstance(payload.get("event"), dict) else {}
    slot_info = payload.get("slot") if isinstance(payload.get("slot"), dict) else {}
    user_info = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    payload = {**payload, "event": ev_info, "slot": slot_info, "user": user_info}
    event_id = _texto(ev_info.get("id"), 100)
    slot_id = _texto(slot_info.get("id"), 100)
    status_slot = _texto(slot_info.get("status"), 30)
    documento = so_digitos(user_info.get("document_number"))[:20]

    existente = db.scalars(select(TotalpassEvento).where(
        TotalpassEvento.event_id == event_id, TotalpassEvento.slot_id == slot_id, TotalpassEvento.status == status_slot,
        TotalpassEvento.documento_usuario == documento).order_by(TotalpassEvento.id.desc())).first()
    if existente is not None and existente.resultado in RESULTADOS_FINAIS:
        return Resultado(existente.id, "duplicado", existente.reserva_id, "Evento já processado.")
    ev = existente or TotalpassEvento(event_id=event_id, slot_id=slot_id, status=status_slot,
                                      documento_usuario=documento, recebido_em=agora)
    ev.payload, ev.origem, ev.erro, ev.resultado, ev.processado_em, ev.reserva_id = payload, origem, None, None, None, None
    db.add(ev)
    db.flush()

    resultado, reserva_id, mensagem = "erro", None, None
    if eh_sandbox(url_confirmacao(payload)):
        ev.resultado, ev.erro, ev.processado_em = "processado", "Teste do portal TotalPass: confirmado sem mexer na agenda.", agora_utc()
        db.commit()
        return Resultado(ev.id, "processado", None, ev.erro)
    try:
        with agenda.savepoint(db):
            resultado, reserva_id = _executar(db, cfg, payload, hoje=hoje, aplicar_somente_dia=aplicar_somente_dia)
    except _Descartado as exc:
        resultado, mensagem = "descartado", str(exc)
    except (ErroTotalpass, agenda.ErroAgenda) as exc:
        resultado, mensagem = "erro", str(exc.mensagem if isinstance(exc, agenda.ErroAgenda) else exc)
    except Exception:  # noqa: BLE001 - o evento fica registrado com erro genérico (sem expor detalhe interno)
        log.exception("Falha inesperada ao processar evento do TotalPass (evento %s)", ev.id)
        resultado, mensagem = "erro", "Falha inesperada ao processar o evento."
    ev.resultado, ev.erro, ev.reserva_id = resultado, mensagem, reserva_id
    if resultado in RESULTADOS_FINAIS:
        ev.processado_em = agora_utc()
    db.commit()
    return Resultado(ev.id, resultado, reserva_id, mensagem)


# ------------------------------------------------------------------------------------------------ sincronização
def sincronizar_dia(db: Session, cfg: TotalpassConfig, dia: date, cliente: ClienteTotalpass | None = None) -> dict:
    """Consulta `/partner/slot` do dia e processa cada slot como um evento. Devolve o resumo (contagens)."""
    pk, lk = _chaves(cfg)
    c = cliente or novo_cliente(cfg.ambiente)
    try:
        token = c.autenticar(pk, lk)
        slots = c.listar_slots(token, dia.isoformat(), dia.isoformat())
    except Exception as exc:  # noqa: BLE001
        raise _traduzir_http(exc) from None
    finally:
        c.fechar()
    resumo = {"dia": dia.isoformat(), "recebidos": len(slots), "processados": 0, "cancelados": 0, "descartados": 0,
              "duplicados": 0, "erros": 0}
    chave = {"processado": "processados", "cancelado": "cancelados", "descartado": "descartados",
             "duplicado": "duplicados", "erro": "erros"}
    for slot in slots:
        payload = montar_payload_do_slot(slot)
        if not place_do_payload(payload) and cfg.place_id:
            payload["place"] = {"place": cfg.place_id}
        r = processar_payload(db, cfg, payload, origem="sync", aplicar_somente_dia=False)
        resumo[chave[r.resultado]] += 1
    return resumo


def resumo_texto(resumo: dict) -> str:
    return (f"{resumo['dia']}: {resumo['recebidos']} recebidos, {resumo['processados']} processados, "
            f"{resumo['cancelados']} cancelados, {resumo['descartados']} descartados, {resumo['duplicados']} repetidos, "
            f"{resumo['erros']} com erro")[:300]


def registrar_sync(db: Session, cfg: TotalpassConfig, texto: str) -> None:
    cfg.sync_ultimo_em = agora_utc()
    cfg.sync_ultimo_resumo = texto[:300]
    db.commit()


# ------------------------------------------------------------------------------------------------ check-in
def _instante(v: Any) -> datetime | None:
    texto = _texto(v, 40)
    if not texto:
        return None
    try:
        d = datetime.fromisoformat(texto.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=FUSO)


def chave_checkin(endpoint: str) -> str:
    return hashlib.sha256(endpoint.encode()).hexdigest()


def status_atual(c: TotalpassCheckin, agora: datetime | None = None) -> str:
    """Pendente cujo prazo passou aparece como expirado (o TotalPass também recusa)."""
    agora = agora or agora_utc()
    if c.status == "pendente" and c.expira_em and c.expira_em <= agora:
        return "expirado"
    return c.status


def processar_checkin(db: Session, cfg: TotalpassConfig, payload: dict) -> tuple[TotalpassCheckin, bool]:
    """Grava o check-in (`CHECK_IN_CREATED`) para a recepção validar. Aluno novo vira PRÉ-CADASTRO.

    Idempotente pela URL de validação (única por check-in). Devolve (check-in, novo?). Faz commit."""
    endpoint = _texto(payload.get("endpoint"), 500)
    if not endpoint_valido(endpoint):
        raise ErroTotalpass("Check-in sem endereço de validação do TotalPass.")
    chave = chave_checkin(endpoint)
    existente = db.scalar(select(TotalpassCheckin).where(TotalpassCheckin.chave == chave))
    if existente is not None:
        return existente, False
    user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
    info = payload.get("check_in") if isinstance(payload.get("check_in"), dict) else {}
    tipo_doc = _texto(user.get("document_type"), 10).lower()
    documento = so_digitos(user.get("document_number"))[:20]
    cpf = documento if tipo_doc in ("", "cpf") else ""
    agora = agora_utc()
    c = TotalpassCheckin(
        config_id=cfg.id, unidade_id=cfg.unidade_id, nome=_texto(user.get("name"), 150) or "Aluno TotalPass",
        documento=documento or None, email=_texto(user.get("email"), 200) or None,
        telefone=_texto(user.get("phone"), 30) or None, codigo_usuario=_texto(user.get("code"), 60) or None,
        plano=_texto(info.get("plan_code"), 60) or None, iniciado_em=_instante(info.get("started_at")) or agora,
        expira_em=_instante(info.get("expires_at")), endpoint_cifrado=cifrar(endpoint), chave=chave, status="pendente",
        recebido_em=agora, aluno_novo=False, payload={**payload, "endpoint": "(cifrado)"},
    )
    sandbox = eh_sandbox(endpoint)
    try:
        with agenda.savepoint(db):
            aluno = None if sandbox else _achar_aluno(db, cpf)
            if aluno is None and not sandbox and cpf and validar_cpf(cpf):
                aluno = _criar_aluno(db, cfg, user, cpf)
                c.aluno_novo = True
            c.aluno_id = aluno.id if aluno else None
    except Exception:  # noqa: BLE001 - o check-in fica registrado mesmo se o pré-cadastro falhar
        log.exception("Falha ao achar/criar o aluno do check-in do TotalPass")
        c.aluno_id, c.aluno_novo = None, False
    if sandbox:
        c.nome = f"{c.nome} (teste do portal TotalPass)"[:150]
    elif c.aluno_id is None:
        c.erro = "Aluno sem CPF válido: o pré-cadastro não foi criado."
    db.add(c)
    db.flush()
    audit.registrar(db, usuario=None, acao="totalpass.checkin_receber", entidade="totalpass_checkin", entidade_id=c.id,
                    descricao=f"Check-in TotalPass de {c.nome}" + (" (pré-cadastro criado)" if c.aluno_novo else ""))
    db.commit()
    return c, True


_ERROS_VALIDACAO = {
    "check_in_expired_alert": ("expirado", "Tempo do check-in expirou. O aluno precisa fazer um novo check-in no app."),
    "check_in_not_available": ("erro", "O TotalPass informou que este check-in não está disponível."),
}


def validar_checkin(c: TotalpassCheckin, cfg: TotalpassConfig | None, cliente: ClienteTotalpass | None = None) -> None:
    """Confirma o check-in no TotalPass e atualiza `status`/`erro` (sem commit). Levanta `ErroTotalpass` se recusado."""
    endpoint = decifrar(c.endpoint_cifrado)
    if not endpoint:
        raise ErroTotalpass("Endereço de validação indisponível. Peça ao aluno um novo check-in.")
    cli = cliente or novo_cliente(cfg.ambiente if cfg else "producao")
    try:
        resp = cli.validar_checkin(endpoint)
    except ErroTotalpass:
        raise
    except httpx.HTTPError:
        raise ErroTotalpass("Não foi possível falar com o TotalPass. Tente de novo.") from None
    finally:
        cli.fechar()
    if resp.status_code in (200, 201, 204):
        c.status, c.erro, c.validado_em = "validado", None, agora_utc()
        return
    status, mensagem = "erro", f"O TotalPass recusou a validação (erro {resp.status_code})."
    if resp.status_code == 404:
        mensagem = "O TotalPass não encontrou este check-in."
    elif resp.status_code == 422:
        try:
            erros = resp.json().get("errors") or []
            rotulo = str(((erros[0] or {}).get("source") or {}).get("label") or "")
        except Exception:  # noqa: BLE001
            rotulo = ""
        status, mensagem = _ERROS_VALIDACAO.get(rotulo, ("erro", "O TotalPass não aceitou validar este check-in."))
    c.status, c.erro = status, mensagem
    raise ErroTotalpass(mensagem)


def registrar_webhooks(cfg: TotalpassConfig, url: str, cliente: ClienteTotalpass | None = None) -> list[str]:
    """Cadastra no TotalPass a URL do webhook (check-in e reservas). Devolve frases do que foi feito."""
    pk, lk = _chaves(cfg)
    c = cliente or novo_cliente(cfg.ambiente)
    feito: list[str] = []
    try:
        token = c.autenticar(pk, lk, api="checkin")
        feito.append(f"Check-in: webhook {c.registrar_webhook_checkin(token, url)}.")
        try:
            c.assinar_webhook_reservas(c.autenticar(pk, lk), url)
            feito.append("Reservas: webhook assinado.")
        except Exception as exc:  # noqa: BLE001 - reservas é opcional (a sincronização cobre)
            feito.append(f"Reservas: não assinado ({_traduzir_http(exc)}).")
    except Exception as exc:  # noqa: BLE001
        raise _traduzir_http(exc) from None
    finally:
        c.fechar()
    return feito


def validar_em_segundo_plano(checkin_id: int) -> None:
    """Confirma no TotalPass, logo depois de responder o webhook, o check-in recém-chegado (validação automática).

    Falhou? O check-in fica pendente (ou com o erro do TotalPass) e a recepção pode validar pela home."""
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        c = db.get(TotalpassCheckin, checkin_id)
        if c is None or status_atual(c) != "pendente":
            return
        cfg = db.get(TotalpassConfig, c.config_id) if c.config_id else None
        try:
            validar_checkin(c, cfg)
            descricao = f"Check-in validado automaticamente: {c.nome}"
        except ErroTotalpass as exc:
            descricao = f"Validação automática recusada: {c.nome} ({exc})"
        except Exception:  # noqa: BLE001 - nunca derruba o processamento do webhook
            log.exception("Falha inesperada na validação automática do check-in %s", checkin_id)
            db.rollback()
            return
        audit.registrar(db, usuario=None, acao="totalpass.checkin_validar_auto", entidade="totalpass_checkin",
                        entidade_id=c.id, descricao=descricao)
        db.commit()


def _motivo_recusa(mensagem: str | None) -> str:
    m = (mensagem or "").lower()
    if "lota" in m or "vaga" in m or "capacidade" in m:
        return "class_overbooked"
    return "denied_by_gym"


def confirmar_reserva_em_segundo_plano(evento_id: int) -> None:
    """Responde ao TotalPass, logo depois do webhook, se a reserva foi aceita (`confirmed`) ou recusada (`denied`).

    O TotalPass exige a resposta em até 5 minutos. Cancelamentos, eventos descartados e repetidos não respondem."""
    from app.core.db import SessionLocal

    with SessionLocal() as db:
        ev = db.get(TotalpassEvento, evento_id)
        if ev is None or ev.resultado not in ("processado", "erro"):
            return
        url = url_confirmacao(ev.payload if isinstance(ev.payload, dict) else {})
        if not endpoint_valido(url):
            return
        cfg = db.scalars(select(TotalpassConfig).where(TotalpassConfig.ativo.is_(True)).order_by(TotalpassConfig.id)).first()
        if ev.reserva_id:
            sessao = db.get(Reserva, ev.reserva_id)
            un = db.get(AulaSessao, sessao.aula_sessao_id).unidade_id if sessao else None
            cfg = db.scalar(select(TotalpassConfig).where(TotalpassConfig.unidade_id == un)) or cfg
        if cfg is None:
            return
        estado = "confirmed" if ev.resultado == "processado" else "denied"
        motivo = None if estado == "confirmed" else _motivo_recusa(ev.erro)
        c = novo_cliente(cfg.ambiente)
        try:
            pk, lk = _chaves(cfg)
            # o token vem do MESMO servidor do link (o sandbox do portal só aceita token tirado nele)
            resp = c.confirmar_slot(c.autenticar(pk, lk, base=servidor_do_link(url)), url, estado, motivo)
            ok = resp.status_code == 200
            detalhe = f"TotalPass respondeu {resp.status_code}"
        except Exception as exc:  # noqa: BLE001 - nunca derruba o processamento do webhook
            ok, detalhe = False, str(_traduzir_http(exc))
        finally:
            c.fechar()
        texto = ("Reserva confirmada no TotalPass" if estado == "confirmed" else f"Reserva recusada no TotalPass ({motivo})")
        if not ok:
            texto = f"Falha ao responder a reserva ao TotalPass: {detalhe}"
            log.warning("TotalPass: resposta da reserva (evento %s) falhou: %s", evento_id, detalhe)
        audit.registrar(db, usuario=None, acao="totalpass.reserva_responder", entidade="totalpass_evento", entidade_id=ev.id,
                        descricao=texto[:300])
        db.commit()
