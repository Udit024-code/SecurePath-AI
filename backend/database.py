import os
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from dotenv import load_dotenv

load_dotenv()

# Render's local filesystem is ephemeral. Only use the SQLite fallback in development.
DATABASE_URL = os.getenv("DATABASE_URL") or "sqlite:///./sql_app.db"
db_url = make_url(DATABASE_URL)
# Use the driver installed by requirements.txt regardless of SQLAlchemy's default.
if db_url.drivername in ("postgres", "postgresql"):
    db_url = db_url.set(drivername="postgresql+psycopg2")

backend = db_url.get_backend_name()
if os.getenv("RENDER") == "true" and backend != "postgresql":
    raise RuntimeError("Set DATABASE_URL to a persistent PostgreSQL database on Render.")

if backend == "sqlite":
    engine = create_engine(db_url, connect_args={"check_same_thread": False})
else:
    engine = create_engine(db_url)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()

def initialize_schema():
    """Create fresh tables and upgrade pre-existing URL tables without rewriting links."""
    with engine.begin() as connection:
        Base.metadata.create_all(bind=connection)
        # create_all does not add columns to an existing table.
        columns = inspect(connection).get_columns("urls")
        if not any(column["name"] == "hidden" for column in columns):
            # Multiple PostgreSQL workers may discover the old schema at startup.
            guard = "IF NOT EXISTS " if backend == "postgresql" else ""
            connection.exec_driver_sql(
                f"ALTER TABLE urls ADD COLUMN {guard}hidden BOOLEAN NOT NULL DEFAULT FALSE"
            )


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()