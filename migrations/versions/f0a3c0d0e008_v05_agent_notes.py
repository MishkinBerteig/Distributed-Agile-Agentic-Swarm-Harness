"""DAASH 0.5 schema: agent notes (docs/DESIGN-0.5.md section 4.2)

One standing note per agent (last wins), the agent's way to tell its teammates what they
should know about the work, the tooling or its part of it. Visible in team_roster and in
the agent's own work prompts; no inbox, no read state.

Revision ID: f0a3c0d0e008
Revises: f0a3c0d0e007
"""
from typing import Sequence, Union

from alembic import op

revision: str = "f0a3c0d0e008"
down_revision: Union[str, None] = "f0a3c0d0e007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATEMENTS = [
    """CREATE TABLE agent_notes (
        agent_id text PRIMARY KEY REFERENCES agents(id) ON DELETE CASCADE,
        swarm_id text NOT NULL REFERENCES swarms(id) ON DELETE CASCADE,
        note text NOT NULL CHECK (char_length(note) <= 1000),
        updated_at timestamptz NOT NULL DEFAULT now()
    )""",
    "CREATE INDEX ix_agent_notes_swarm ON agent_notes (swarm_id)",
]


def upgrade() -> None:
    for stmt in STATEMENTS:
        op.execute(stmt)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS agent_notes CASCADE")