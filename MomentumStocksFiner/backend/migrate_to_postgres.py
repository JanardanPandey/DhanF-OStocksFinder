import os
import sys
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT
import re
from datetime import datetime

# Adjust path to import database/models/importer
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

def ensure_postgres_db():
    print("[MIGRATOR] Checking if 'momentum_db' database exists in PostgreSQL...")
    try:
        # Connect to default 'postgres' database first to check/create 'momentum_db'
        conn = psycopg2.connect(
            host="127.0.0.1",
            user="postgres",
            password="postgres",
            port=5432,
            database="postgres"
        )
        conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        cursor = conn.cursor()
        
        cursor.execute("SELECT 1 FROM pg_catalog.pg_database WHERE datname = 'momentum_db';")
        exists = cursor.fetchone()
        
        if not exists:
            print("[MIGRATOR] 'momentum_db' database does not exist. Creating it now...")
            cursor.execute("CREATE DATABASE momentum_db;")
            print("[MIGRATOR] 'momentum_db' database created successfully.")
        else:
            print("[MIGRATOR] 'momentum_db' database already exists.")
            
        cursor.close()
        conn.close()
    except Exception as e:
        print(f"[MIGRATOR] Error checking/creating database: {e}")
        sys.exit(1)

def migrate():
    ensure_postgres_db()
    
    # Import here after ensuring database exists so that database.py connects to PostgreSQL and doesn't fall back to SQLite
    from database import engine, Base
    from import_today_data import import_real_data
    
    print("[MIGRATOR] Initializing PostgreSQL database tables...")
    try:
        Base.metadata.create_all(bind=engine)
        print("[MIGRATOR] Database tables created/verified successfully.")
    except Exception as e:
        print(f"[MIGRATOR] Error creating database tables: {e}")
        sys.exit(1)
        
    # Discover all past date folders
    base_folder = "C:\\Users\\jp\\Desktop\\MomentumStocksFiner"
    date_pattern = re.compile(r"^\d{4}-\d{2}-\d{2}$")
    
    date_folders = []
    for item in os.listdir(base_folder):
        item_path = os.path.join(base_folder, item)
        if os.path.isdir(item_path) and date_pattern.match(item):
            # Exclude today's folder because the market is live and we only want to seed historical data
            # Today's live run will write to it and the app auto-imports today on startup.
            today_str = datetime.now().strftime("%Y-%m-%d")
            if item == today_str:
                continue
            date_folders.append(item)
            
    date_folders.sort() # Chronological sorting
    
    print(f"[MIGRATOR] Found {len(date_folders)} historical date folders to import: {date_folders}")
    
    for folder in date_folders:
        print(f"\n[MIGRATOR] --- Importing data for date: {folder} ---")
        try:
            import_real_data(folder)
            print(f"[MIGRATOR] Completed import for {folder}.")
        except Exception as err:
            print(f"[MIGRATOR] Error importing data for {folder}: {err}")
            
    print("\n[MIGRATOR] Migration and historical seeding completed successfully!")

if __name__ == "__main__":
    migrate()
