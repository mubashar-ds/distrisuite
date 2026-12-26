<%!
from json import dumps

def identifier(value):
    return dumps(value) if isinstance(value, str) else repr(value)
%>\
"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision or "None" | comma,n}
Create Date: ${create_date}
"""

from collections.abc import Sequence
<% operations = (upgrades or "") + (downgrades or "") %>\

% if "sa." in operations:
import sqlalchemy as sa
% endif
% if "op." in operations:
from alembic import op
% endif
% if imports:
${imports}
% endif
% if upgrades or downgrades or imports:

% endif
revision: str = ${identifier(up_revision)}
down_revision: str | Sequence[str] | None = ${identifier(down_revision)}
branch_labels: str | Sequence[str] | None = ${identifier(branch_labels)}
depends_on: str | Sequence[str] | None = ${identifier(depends_on)}


def upgrade() -> None:
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
