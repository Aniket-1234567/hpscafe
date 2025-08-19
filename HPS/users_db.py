import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
USERS_DB_PATH = str(BASE_DIR / "users.db")

def init_users_db():
    schema = """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL UNIQUE,
        password TEXT NOT NULL,
        role TEXT NOT NULL
    );
    """
    with sqlite3.connect(USERS_DB_PATH) as conn:
        conn.executescript(schema)
        conn.commit()

def add_user(username, password, role):
    with sqlite3.connect(USERS_DB_PATH) as conn:
        conn.execute(
            "INSERT INTO users (username, password, role) VALUES (?, ?, ?)",
            (username, password, role)
        )
        conn.commit()

def get_user(username, role):
    with sqlite3.connect(USERS_DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        user = conn.execute(
            "SELECT * FROM users WHERE username=? AND role=?",
            (username, role)
        ).fetchone()
        return user

def user_exists(username, role):
    with sqlite3.connect(USERS_DB_PATH) as conn:
        user = conn.execute(
            "SELECT id FROM users WHERE username=? AND role=?",
            (username, role)
        ).fetchone()
        return user is not None

# Call this once at startup
if __name__ == "__main__":
    print("Initializing users.db ...")
    init_users_db()
    print("users.db initialized.")
