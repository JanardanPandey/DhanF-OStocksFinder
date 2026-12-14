import sys
import os
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from database import engine, Base
import models  # loads the models to register with Base.metadata

def init_db():
    print(f"Connecting to database: {engine.url.render_as_string(hide_password=True)}")
    try:
        Base.metadata.create_all(bind=engine)
        print("[SUCCESS] Database schema initialized successfully.")
    except Exception as e:
        print(f"[ERROR] Error initializing database schema: {e}")
        print("\nMake sure your PostgreSQL server is running and the database specified in DATABASE_URL exists.")

if __name__ == "__main__":
    init_db()
