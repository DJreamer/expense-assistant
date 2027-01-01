from alembic import context

from knowledge_ingestion.db import engine

with engine().begin() as conn:
    context.configure(connection=conn, version_table="m07_alembic_version")
    context.run_migrations()
