import sqlite3
import hashlib

DB_PATH = "canteen.db"  # Adjust path if needed

def show_users():
    with sqlite3.connect(DB_PATH) as conn:
        print("id | username | role")
        for row in conn.execute("SELECT id, username, role FROM users"):
            print(row)

def update_password(username, new_password):
    hashed_pw = hashlib.sha256(new_password.encode()).hexdigest()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE users SET password=? WHERE username=?", (hashed_pw, username))
        conn.commit()
        print(f"Password updated for {username}")

def delete_user(username):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("DELETE FROM users WHERE username=?", (username,))
        conn.commit()
        print(f"User {username} deleted")

def add_user(username, password, role):
    hashed_pw = hashlib.sha256(password.encode()).hexdigest()
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("INSERT INTO users (username, password, role) VALUES (?, ?, ?)", (username, hashed_pw, role))
        conn.commit()
        print(f"User {username} added as {role}")

if __name__ == "__main__":
    print("User Management Tool")
    print("1. Show users\n2. Add user\n3. Update password\n4. Delete user")
    choice = input("Enter choice: ")
    if choice == "1":
        show_users()
    elif choice == "2":
        u = input("Username: ")
        p = input("Password: ")
        r = input("Role (student/admin): ")
        add_user(u, p, r)
    elif choice == "3":
        u = input("Username: ")
        p = input("New Password: ")
        update_password(u, p)
    elif choice == "4":
        u = input("Username: ")
        delete_user(u)
    else:
        print("Invalid choice.")
