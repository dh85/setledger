"""Alembic's environment: run the migrations on the connection SetLedger opened the archive with."""

from alembic import context

from setledger.storage.models import Base

context.configure(connection=context.config.attributes["connection"], target_metadata=Base.metadata)
with context.begin_transaction():
    context.run_migrations()
