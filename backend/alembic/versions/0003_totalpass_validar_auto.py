"""TotalPass: confirmação automática do check-in (ligada por padrão; o portal de homologação exige).

Revision ID: 0003_totalpass_validar_auto
Revises: 0002_totalpass_checkin
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_totalpass_validar_auto"
down_revision = "0002_totalpass_checkin"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("totalpass_config") as b:
        b.add_column(sa.Column("validar_checkin_automatico", sa.Boolean(), server_default=sa.true(), nullable=False))


def downgrade() -> None:
    with op.batch_alter_table("totalpass_config") as b:
        b.drop_column("validar_checkin_automatico")
