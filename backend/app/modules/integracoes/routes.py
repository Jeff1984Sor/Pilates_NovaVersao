"""Rotas de integrações.

- `router` (protegido, só quem tem `integracoes.*`: perfil Full): tokens de API, configuração e eventos do TotalPass.
- `router_publico` (autenticação própria): API de integração externa (`/api/integracao/*`, chave de API) e o
  webhook do TotalPass (`/api/webhooks/totalpass`, token no cabeçalho `X-Totalpass-Token` ou em `?token=`: o
  TotalPass não envia cabeçalho próprio, então a URL cadastrada lá leva o token).
- check-ins do TotalPass (`/integracoes/totalpass/checkins`): a recepção vê e valida (permissões de aulas).
"""

from __future__ import annotations

import hmac
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import ratelimit
from app.core.db import get_db
from app.core.deps import Ctx
from app.core.permissoes import adicionar_regras
from app.core.schemas import Mensagem
from app.modules.integracoes import api_externa, servico, totalpass
from app.modules.integracoes import schemas as sc
from app.modules.integracoes.models import TotalpassConfig

router = APIRouter(prefix="/integracoes", tags=["integracoes"])
router_publico = APIRouter()
router_publico.include_router(api_externa.router)

# check-ins: quem opera as aulas (Full e Secretária) vê e valida; o resto de /integracoes continua só com integracoes.*
adicionar_regras([
    ("GET", r"/integracoes/totalpass/checkins", "aulas.ver"),
    ("POST", r"/integracoes/totalpass/checkins/\d+/(validar|ignorar)$", "aulas.operar"),
])

# --------------------------------------------------------------------------------------------- tokens de API


@router.get("/tokens", response_model=list[sc.TokenOut])
def listar_tokens(ctx: Ctx):
    return servico.tokens_listar(ctx)


@router.post("/tokens", response_model=sc.TokenComValorOut, status_code=201)
def criar_token(dados: sc.TokenCriarIn, ctx: Ctx):
    """O valor completo vem SÓ nesta resposta. Guarde-o: depois só existe o hash."""
    return servico.tokens_criar(ctx, dados.nome)


@router.patch("/tokens/{token_id:int}", response_model=sc.TokenOut)
def editar_token(token_id: int, dados: sc.TokenEditarIn, ctx: Ctx):
    return servico.tokens_editar(ctx, token_id, dados)


@router.post("/tokens/{token_id:int}/regenerar", response_model=sc.TokenComValorOut)
def regenerar_token(token_id: int, ctx: Ctx):
    return servico.tokens_regenerar(ctx, token_id)


@router.delete("/tokens/{token_id:int}", response_model=Mensagem)
def excluir_token(token_id: int, ctx: Ctx):
    servico.tokens_excluir(ctx, token_id)
    return Mensagem(mensagem="Token excluído.")


# --------------------------------------------------------------------------------------------- TotalPass (tela)


@router.get("/totalpass", response_model=sc.TotalpassTelaOut)
def totalpass_tela(ctx: Ctx):
    return servico.totalpass_tela(ctx)


@router.put("/totalpass/{unidade_id:int}", response_model=sc.TotalpassConfigOut)
def totalpass_salvar(unidade_id: int, dados: sc.TotalpassConfigIn, ctx: Ctx):
    return servico.totalpass_salvar(ctx, unidade_id, dados)


@router.post("/totalpass/{unidade_id:int}/token-webhook", response_model=sc.WebhookTokenOut)
def totalpass_token_webhook(unidade_id: int, ctx: Ctx):
    """Gera um token novo para o webhook (o antigo deixa de valer). O valor aparece só nesta resposta."""
    return servico.totalpass_gerar_token_webhook(ctx, unidade_id)


@router.post("/totalpass/{unidade_id:int}/testar", response_model=Mensagem)
def totalpass_testar(unidade_id: int, ctx: Ctx):
    return Mensagem(mensagem=servico.totalpass_testar(ctx, unidade_id))


@router.post("/totalpass/{unidade_id:int}/sincronizar", response_model=sc.ResumoSyncOut)
def totalpass_sincronizar(unidade_id: int, dados: sc.SincronizarIn, ctx: Ctx):
    return servico.totalpass_sincronizar(ctx, unidade_id, dados)


@router.post("/totalpass/{unidade_id:int}/registrar-webhook", response_model=Mensagem)
def totalpass_registrar_webhook(unidade_id: int, ctx: Ctx):
    """Cadastra no TotalPass a URL deste sistema para receber check-ins (e reservas). Gera o token se faltar."""
    return Mensagem(mensagem=servico.totalpass_registrar_webhook(ctx, unidade_id))


@router.get("/totalpass/checkins", response_model=sc.ListaCheckinsOut)
def totalpass_checkins(ctx: Ctx, dia: date | None = None):
    return servico.checkins_listar(ctx, dia)


@router.post("/totalpass/checkins/{checkin_id:int}/validar", response_model=sc.CheckinOut)
def totalpass_checkin_validar(checkin_id: int, ctx: Ctx):
    return servico.checkin_validar(ctx, checkin_id)


@router.post("/totalpass/checkins/{checkin_id:int}/ignorar", response_model=sc.CheckinOut)
def totalpass_checkin_ignorar(checkin_id: int, ctx: Ctx):
    return servico.checkin_ignorar(ctx, checkin_id)


@router.get("/totalpass/eventos", response_model=sc.ListaEventosOut)
def totalpass_eventos(ctx: Ctx, resultado: str | None = Query(None, pattern="^(processado|cancelado|descartado|erro|pendente)$"),
                      pagina: int = Query(1, ge=1), por_pagina: int = Query(25, ge=1, le=100)):
    return servico.totalpass_eventos(ctx, resultado=resultado, pagina=pagina, por_pagina=por_pagina)


# --------------------------------------------------------------------------------------------- webhook do TotalPass
LIMITE_WEBHOOK_POR_IP = 120  # por minuto
LIMITE_FALHAS_WEBHOOK_POR_IP = 20  # por 5 minutos
TAMANHO_MAXIMO_WEBHOOK = 256 * 1024


def autenticar_webhook(
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    x_totalpass_token: Annotated[str | None, Header(alias="X-Totalpass-Token")] = None,
    token: Annotated[str | None, Query(max_length=200)] = None,
) -> list[int]:
    """Token OBRIGATÓRIO (comparado em tempo constante). Devolve os ids das configurações cujo token confere.

    Sem nenhum token configurado no sistema a rota RECUSA (o antigo aceitava qualquer POST nesse caso)."""
    ratelimit.verificar(request, "webhook-totalpass", LIMITE_WEBHOOK_POR_IP, 60, db=db)
    tamanho = request.headers.get("content-length")
    if tamanho and tamanho.isdigit() and int(tamanho) > TAMANHO_MAXIMO_WEBHOOK:
        raise HTTPException(413, "Payload grande demais.")
    configurados = [(c.id, totalpass.decifrar(c.webhook_token_cifrado)) for c in db.scalars(
        select(TotalpassConfig).where(TotalpassConfig.webhook_token_cifrado.is_not(None)))]
    configurados = [(i, t) for i, t in configurados if t]
    if not configurados:
        raise HTTPException(403, "Webhook do TotalPass não configurado: cadastre o token em Configurações > Integrações.")
    x_totalpass_token = x_totalpass_token or token
    if not x_totalpass_token:
        ratelimit.verificar(request, "webhook-totalpass-falha", LIMITE_FALHAS_WEBHOOK_POR_IP, 300, db=db)
        raise HTTPException(401, "Token ausente.")
    recebido = x_totalpass_token.encode()
    # percorre TODOS (sem curto-circuito) e compara em tempo constante
    conferem = [i for i, t in configurados if hmac.compare_digest(t.encode(), recebido)]
    if not conferem:
        ratelimit.verificar(request, "webhook-totalpass-falha", LIMITE_FALHAS_WEBHOOK_POR_IP, 300, db=db)
        raise HTTPException(403, "Token invalido.")
    return conferem


@router_publico.post("/webhooks/totalpass", tags=["integracoes (webhook)"])
def webhook_totalpass(
    db: Annotated[Session, Depends(get_db)],
    config_ids: Annotated[list[int], Depends(autenticar_webhook)],
    payload: Annotated[dict[str, Any], Body()],
    tarefas: BackgroundTasks,
):
    configs = list(db.scalars(select(TotalpassConfig).where(TotalpassConfig.id.in_(config_ids)).order_by(TotalpassConfig.id)))
    place = totalpass.place_do_payload(payload)
    cfg = next((c for c in configs if place and c.place_id == place), None)
    if cfg is None and len(configs) == 1:
        cfg = configs[0]
    if cfg is None:
        return JSONResponse({"detail": "Não foi possível identificar a unidade (place) do evento.",
                             "error": "Não foi possível identificar a unidade (place) do evento."}, status_code=400)
    if not cfg.ativo:
        return JSONResponse({"ok": True, "warning": "Integracao desativada."}, status_code=202)
    if payload.get("type") == totalpass.TIPO_CHECKIN:
        try:
            checkin, novo = totalpass.processar_checkin(db, cfg, payload)
        except totalpass.ErroTotalpass as exc:
            return JSONResponse({"detail": str(exc), "error": str(exc)}, status_code=400)
        if novo and cfg.validar_checkin_automatico:
            # confirma depois de responder: o TotalPass recebe o 200 do webhook primeiro
            tarefas.add_task(totalpass.validar_em_segundo_plano, checkin.id)
        return {"ok": True, "checkin_id": checkin.id, "duplicado": not novo}
    r = totalpass.processar_payload(db, cfg, payload, origem="webhook")
    if r.resultado in ("processado", "erro") and totalpass.url_confirmacao(payload):
        # o TotalPass espera a confirmação (ou recusa) da reserva em até 5 minutos
        tarefas.add_task(totalpass.confirmar_reserva_em_segundo_plano, r.evento_id)
    if r.resultado == "duplicado":
        return {"ok": True, "duplicado": True, "reserva_id": r.reserva_id}
    if r.resultado == "descartado":
        return JSONResponse({"ok": True, "descartado": r.mensagem}, status_code=202)
    if r.resultado == "erro":
        return JSONResponse({"detail": r.mensagem, "error": r.mensagem}, status_code=400)
    return {"ok": True, "reserva_id": r.reserva_id, "resultado": r.resultado}
