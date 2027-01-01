"""M07 initial schema. PostgreSQL 16 with pgvector."""

from pathlib import Path

from alembic import op

revision = "0001_policy"
down_revision = None


def upgrade():
    op.get_bind().exec_driver_sql(Path(__file__).with_suffix(".sql").read_text("utf8"))


def downgrade():
    op.execute("""DROP TABLE policy_release_item, policy_release, policy_embedding,
        policy_review, policy_change, policy_standard, policy_chunk_relation,
        policy_chunk_source, policy_chunk, policy_source_block, ingestion_job,
        ingestion_snapshot, policy_version, policy_document""")
