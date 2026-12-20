"""Configurações por unidade de WhatsApp e TotalPass, e eventos do webhook TotalPass.

Segredos ficam em colunas `*_cifrado` (Fernet com a MASTER_KEY; o ETL cifra na carga).
"""

import enum
from datetime import datetime, time
from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, Index, String, Text, Time
from sqlalchemy import true as sa_true
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, Timestamped, UtcDateTime
from app.modules.base import CodigoLegado, coluna_enum


class ProvedorWhatsapp(enum.StrEnum):
    wasender = "wasender"
    evolution = "evolution"


class WhatsappConfig(Base, Timestamped, CodigoLegado):
    """Uma por unidade. `instancia` preenchida = Evolution API; vazia = WasenderAPI (como no sistema antigo)."""

    __tablename__ = "whatsapp_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidade.id", ondelete="CASCADE"), unique=True)
    provedor: Mapped[ProvedorWhatsapp] = mapped_column(
        coluna_enum(ProvedorWhatsapp, 10), default=ProvedorWhatsapp.wasender
    )
    url_api: Mapped[str | None] = mapped_column(String(300))
    usuario_api: Mapped[str | None] = mapped_column(String(150))
    credencial_cifrado: Mapped[str | None] = mapped_column(Text)  # token Wasender / senha Evolution
    instancia: Mapped[str | None] = mapped_column(String(150))

    acompanhar_envios: Mapped[bool] = mapped_column(Boolean, default=False)
    numero_acompanhamento: Mapped[str | None] = mapped_column(String(20))

    avisar_aluno: Mapped[bool] = mapped_column(Boolean, default=True)
    horario_aviso_aluno: Mapped[time] = mapped_column(Time, default=time(19, 0))
    template_aviso_aluno: Mapped[str | None] = mapped_column(Text)
    avisar_professor: Mapped[bool] = mapped_column(Boolean, default=True)
    horario_aviso_professor: Mapped[time] = mapped_column(Time, default=time(18, 0))
    template_aviso_professor: Mapped[str | None] = mapped_column(Text)
    enviar_link_contrato: Mapped[bool] = mapped_column(Boolean, default=True)
    template_link_contrato: Mapped[str | None] = mapped_column(Text)
    avisar_renovacao: Mapped[bool] = mapped_column(Boolean, default=True)
    horario_aviso_renovacao: Mapped[time] = mapped_column(Time, default=time(10, 0))
    template_aviso_renovacao: Mapped[str | None] = mapped_column(Text)
    avisar_aniversario: Mapped[bool] = mapped_column(Boolean, default=False)
    horario_aviso_aniversario: Mapped[time] = mapped_column(Time, default=time(9, 0))
    template_aniversario: Mapped[str | None] = mapped_column(Text)
    avisar_vencimento: Mapped[bool] = mapped_column(Boolean, default=False)
    horario_aviso_vencimento: Mapped[time] = mapped_column(Time, default=time(10, 0))
    template_vencimento_proximo: Mapped[str | None] = mapped_column(Text)
    avisar_atraso: Mapped[bool] = mapped_column(Boolean, default=False)
    horario_aviso_atraso: Mapped[time] = mapped_column(Time, default=time(10, 0))
    template_mensalidade_atraso: Mapped[str | None] = mapped_column(Text)
    avisar_tres_meses: Mapped[bool] = mapped_column(Boolean, default=False)
    horario_aviso_tres_meses: Mapped[time] = mapped_column(Time, default=time(10, 0))
    template_tres_meses: Mapped[str | None] = mapped_column(Text)
    avisar_fim_contrato: Mapped[bool] = mapped_column(Boolean, default=True)
    template_fim_contrato: Mapped[str | None] = mapped_column(Text)
    variaveis_template: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class TotalpassConfig(Base, Timestamped, CodigoLegado):
    __tablename__ = "totalpass_config"

    id: Mapped[int] = mapped_column(primary_key=True)
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidade.id", ondelete="CASCADE"), unique=True)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    partner_api_key_cifrado: Mapped[str | None] = mapped_column(Text)
    place_api_key_cifrado: Mapped[str | None] = mapped_column(Text)
    webhook_token_cifrado: Mapped[str | None] = mapped_column(Text)
    place_id: Mapped[str | None] = mapped_column(String(120))
    criar_aluno_automatico: Mapped[bool] = mapped_column(Boolean, default=True)
    somente_dia: Mapped[bool] = mapped_column(Boolean, default=True)
    # --- aditivo (integracoes): serviço padrão quando o título do evento não casa com nenhum serviço, e sync agendado
    servico_padrao_id: Mapped[int | None] = mapped_column(ForeignKey("tipo_servico.id", ondelete="SET NULL"))
    sync_ativo: Mapped[bool] = mapped_column(Boolean, default=False)  # sincronização agendada (desligada por padrão)
    sync_ultimo_em: Mapped[datetime | None] = mapped_column(UtcDateTime())
    sync_ultimo_resumo: Mapped[str | None] = mapped_column(String(300))
    # --- aditivo (0002): ambiente das APIs do TotalPass (homologação = staging deles)
    ambiente: Mapped[str] = mapped_column(String(12), default="producao", server_default="producao")
    # --- aditivo (0003): confirmar no TotalPass assim que o check-in chega (o portal de homologação exige)
    validar_checkin_automatico: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa_true())


class TotalpassEvento(Base, CodigoLegado):
    """Auditoria de cada chamada do webhook TotalPass."""

    __tablename__ = "totalpass_evento"

    id: Mapped[int] = mapped_column(primary_key=True)
    event_id: Mapped[str | None] = mapped_column(String(100))
    slot_id: Mapped[str | None] = mapped_column(String(100))
    documento_usuario: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str | None] = mapped_column(String(30))
    payload: Mapped[Any] = mapped_column(JSON)
    recebido_em: Mapped[datetime] = mapped_column(UtcDateTime())
    processado_em: Mapped[datetime | None] = mapped_column(UtcDateTime())
    erro: Mapped[str | None] = mapped_column(Text)
    # --- aditivo (integracoes): desfecho do processamento e reserva afetada
    resultado: Mapped[str | None] = mapped_column(String(20))  # processado | cancelado | descartado | erro
    reserva_id: Mapped[int | None] = mapped_column(ForeignKey("reserva.id", ondelete="SET NULL"))
    origem: Mapped[str | None] = mapped_column(String(10))  # webhook | sync

    __table_args__ = (
        Index("ix_totalpass_evento_event_id", "event_id"),
        Index("ix_totalpass_evento_slot_id", "slot_id"),
        Index("ix_totalpass_evento_recebido_em", "recebido_em"),
    )


class TotalpassCheckin(Base):
    """Check-in feito pelo aluno no app do TotalPass (webhook `CHECK_IN_CREATED`), validado pela recepção.

    `endpoint_cifrado` é a URL de validação do TotalPass (carrega um token de uso único): fica cifrada.
    `status`: pendente | validado | expirado | ignorado | erro.
    """

    __tablename__ = "totalpass_checkin"

    id: Mapped[int] = mapped_column(primary_key=True)
    config_id: Mapped[int | None] = mapped_column(ForeignKey("totalpass_config.id", ondelete="SET NULL"))
    unidade_id: Mapped[int] = mapped_column(ForeignKey("unidade.id", ondelete="CASCADE"))
    aluno_id: Mapped[int | None] = mapped_column(ForeignKey("aluno.id", ondelete="SET NULL"))
    aluno_novo: Mapped[bool] = mapped_column(Boolean, default=False)  # pré-cadastro criado por este check-in
    nome: Mapped[str] = mapped_column(String(150))
    documento: Mapped[str | None] = mapped_column(String(20))
    email: Mapped[str | None] = mapped_column(String(200))
    telefone: Mapped[str | None] = mapped_column(String(30))
    codigo_usuario: Mapped[str | None] = mapped_column(String(60))
    plano: Mapped[str | None] = mapped_column(String(60))
    iniciado_em: Mapped[datetime] = mapped_column(UtcDateTime())
    expira_em: Mapped[datetime | None] = mapped_column(UtcDateTime())
    endpoint_cifrado: Mapped[str | None] = mapped_column(Text)
    chave: Mapped[str] = mapped_column(String(64), unique=True)  # sha256 do endpoint: idempotência
    status: Mapped[str] = mapped_column(String(12), default="pendente")
    recebido_em: Mapped[datetime] = mapped_column(UtcDateTime())
    validado_em: Mapped[datetime | None] = mapped_column(UtcDateTime())
    validado_por_id: Mapped[int | None] = mapped_column(ForeignKey("usuario.id", ondelete="SET NULL"))
    erro: Mapped[str | None] = mapped_column(String(300))
    payload: Mapped[Any] = mapped_column(JSON)

    __table_args__ = (Index("ix_totalpass_checkin_iniciado_em", "iniciado_em"),)
