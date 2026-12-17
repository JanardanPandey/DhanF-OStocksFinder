import os
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/momentum_db")

# Attempt connection with fallback to SQLite
try:
    if DATABASE_URL.startswith("postgresql"):
        # Test connection quickly using a short timeout (connect_timeout is in seconds for psycopg2)
        test_engine = create_engine(DATABASE_URL, connect_args={"connect_timeout": 3})
        conn = test_engine.connect()
        conn.close()
        test_engine.dispose()
        print("[DATABASE] Successfully connected to PostgreSQL.")
        engine = create_engine(DATABASE_URL, pool_pre_ping=True)
    else:
        connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
        engine = create_engine(DATABASE_URL, pool_pre_ping=True, connect_args=connect_args)
except Exception as e:
    print(f"[DATABASE WARNING] PostgreSQL connection failed: {e}")
    # Fallback database URL
    FALLBACK_URL = "sqlite:///./momentum_db.db"
    print(f"[DATABASE] Falling back to local SQLite: {FALLBACK_URL}")
    engine = create_engine(FALLBACK_URL, connect_args={"check_same_thread": False})

# Session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models
Base = declarative_base()

def get_db():
    """FastAPI dependency for request-scoped database sessions"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def get_db_session():
    """Helper to get a standalone session for background threads"""
    return SessionLocal()
