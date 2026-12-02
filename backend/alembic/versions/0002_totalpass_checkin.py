"""TotalPass: check-ins (validação pela recepção), ambiente das APIs e pré-cadastro de aluno.

Revision ID: 0002_totalpass_checkin
Revises: 0001_pilates_inicial
"""

import sqlalchemy as sa

import app.core.db  # noqa: F401  (UtcDateTime)
from alembic import op

revision = "0002_totalpass_checkin"
down_revision = "0001_pilates_inicial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("aluno") as b:
        b.add_column(sa.Column("pre_cadastro", sa.Boolean(), server_default=sa.false(), nullable=False))
    with op.batch_alter_table("totalpass_config") as b:
        b.add_column(sa.Column("ambiente", sa.String(length=12), server_default="producao", nullable=False))
    op.create_table(
        "totalpass_checkin",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("config_id", sa.Integer(), nullable=True),
        sa.Column("unidade_id", sa.Integer(), nullable=False),
        sa.Column("aluno_id", sa.Integer(), nullable=True),
        sa.Column("aluno_novo", sa.Boolean(), nullable=False),
        sa.Column("nome", sa.String(length=150), nullable=False),
        sa.Column("documento", sa.String(length=20), nullable=True),
        sa.Column("email", sa.String(length=200), nullable=True),
        sa.Column("telefone", sa.String(length=30), nullable=True),
        sa.Column("codigo_usuario", sa.String(length=60), nullable=True),
        sa.Column("plano", sa.String(length=60), nullable=True),
        sa.Column("iniciado_em", app.core.db.UtcDateTime(timezone=True), nullable=False),
        sa.Column("expira_em", app.core.db.UtcDateTime(timezone=True), nullable=True),
        sa.Column("endpoint_cifrado", sa.Text(), nullable=True),
        sa.Column("chave", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=12), nullable=False),
        sa.Column("recebido_em", app.core.db.UtcDateTime(timezone=True), nullable=False),
        sa.Column("validado_em", app.core.db.UtcDateTime(timezone=True), nullable=True),
        sa.Column("validado_por_id", sa.Integer(), nullable=True),
        sa.Column("erro", sa.String(length=300), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["config_id"], ["totalpass_config.id"], name=op.f("fk_totalpass_checkin_config_id_totalpass_config"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["unidade_id"], ["unidade.id"], name=op.f("fk_totalpass_checkin_unidade_id_unidade"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["aluno_id"], ["aluno.id"], name=op.f("fk_totalpass_checkin_aluno_id_aluno"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["validado_por_id"], ["usuario.id"], name=op.f("fk_totalpass_checkin_validado_por_id_usuario"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_totalpass_checkin")),
        sa.UniqueConstraint("chave", name=op.f("uq_totalpass_checkin_chave")),
    )
    op.create_index("ix_totalpass_checkin_iniciado_em", "totalpass_checkin", ["iniciado_em"])


def downgrade() -> None:
    op.drop_index("ix_totalpass_checkin_iniciado_em", table_name="totalpass_checkin")
    op.drop_table("totalpass_checkin")
    with op.batch_alter_table("totalpass_config") as b:
        b.drop_column("ambiente")
    with op.batch_alter_table("aluno") as b:
        b.drop_column("pre_cadastro")
