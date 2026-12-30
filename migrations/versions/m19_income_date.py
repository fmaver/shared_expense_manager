"""day a one-off income came in

Existing one-offs take the day they were entered (Buenos Aires time) when it falls in their own
month; the rest stay NULL and are shown as undated.

Revision ID: m19_income_date
Revises: m18_quick_capture
"""

import sqlalchemy as sa
from alembic import op

revision = "m19_income_date"
down_revision = "m18_quick_capture"
branch_labels = None
depends_on = None

BACKFILL = """
UPDATE income_instances AS i
SET income_date = d.day
FROM (
    SELECT id, (created_at AT TIME ZONE 'UTC' AT TIME ZONE 'America/Argentina/Buenos_Aires')::date AS day
    FROM income_instances
) AS d
WHERE d.id = i.id
  AND i.source = 'variable'
  AND i.income_date IS NULL
  AND EXTRACT(YEAR FROM d.day) = i.year
  AND EXTRACT(MONTH FROM d.day) = i.month
"""


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE income_instances ADD COLUMN IF NOT EXISTS income_date DATE"))
    op.execute(sa.text(BACKFILL))


def downgrade() -> None:
    op.drop_column("income_instances", "income_date")
