
# --- IMPORTS (must be at the very top) ---
from __future__ import annotations
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from flask import (
    Flask, render_template, request, redirect, url_for, session,
    jsonify, flash
)
from flask_socketio import SocketIO, emit, join_room, leave_room
import hashlib


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "canteen.db")
ADMIN_USERS = {
    "admin": "admin123",  # username: password
    # Add more admins as needed
}


# --- Flask App Setup ---
app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET", "super-secret-change-me")
socketio = SocketIO(app)

# --- SocketIO Events ---
# (Handlers should be defined after all imports and app/socketio setup)
@socketio.on('join')
def on_join(data):
    room = data.get('room', 'admin_room')
    join_room(room)
    username = session.get('username', 'Unknown')
    role = session.get('role')
    if role == 'student':
        join_room(f"user_{username}")  # private room for replies
        print(f"[DEBUG] Student '{username}' joined private room: user_{username}")
    print(f"[DEBUG] {username} joined room: {room} (role={role})")
    emit('status', {'msg': f"{username} has joined {room}."}, room=room)

@socketio.on('chat_message')
def handle_chat_message(data):
    user = session.get('username')
    role = session.get('role')
    msg = data.get('message')
    if not user or not msg or role != 'student':
        return
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('SELECT id FROM users WHERE username=?', (user,))
        student = c.fetchone()
        c.execute('SELECT id FROM users WHERE role="admin" LIMIT 1')
        admin = c.fetchone()
        if not student or not admin:
            return
        timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        c.execute(
            'INSERT INTO messages (sender_id, receiver_id, message, timestamp) VALUES (?, ?, ?, ?)',
            (student['id'], admin['id'], msg, timestamp)
        )
        conn.commit()
    emit('chat_message', {
        'message': msg,
        'sender': user,
        'timestamp': timestamp
    }, room='admin_room')

@socketio.on('admin_reply')
def handle_admin_reply(data):
    user = session.get('username')   # admin username
    role = session.get('role')
    msg = data.get('message')
    student_name = data.get('student')
    if role != 'admin' or not msg or not student_name:
        return
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    print(f"[DEBUG] Admin '{user}' sending reply to student '{student_name}' in room: user_{student_name}")
    # Save reply to DB
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute('SELECT id FROM users WHERE username=?', (user,))
        admin = c.fetchone()
        c.execute('SELECT id FROM users WHERE username=?', (student_name,))
        student = c.fetchone()
        if admin and student:
            c.execute(
                'INSERT INTO messages (sender_id, receiver_id, message, timestamp) VALUES (?, ?, ?, ?)',
                (admin['id'], student['id'], msg, timestamp)
            )
            conn.commit()
    emit('admin_reply', {
        'message': msg,
        'sender': user,
        'timestamp': timestamp
    }, room=f"user_{student_name}")
# Place these after app = Flask(...) and socketio = SocketIO(app)

@app.route('/my_orders')
def my_orders():
    if 'username' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))
    username = session['username']
    with get_db() as conn:
        orders = conn.execute("SELECT * FROM orders WHERE student_name = ? ORDER BY created_at DESC", (username,)).fetchall()
        orders_list = []
        for order in orders:
            order_dict = dict(order)
            items = conn.execute("SELECT oi.qty, i.name FROM order_items oi JOIN items i ON i.id = oi.item_id WHERE oi.order_id=?", (order['id'],)).fetchall()
            order_dict['items'] = items
            orders_list.append(order_dict)
    return render_template('my_orders.html', orders=orders_list)

# Student: Cancel Order
@app.route('/cancel_order/<int:order_id>', methods=['POST'])
def cancel_order(order_id):
    if 'username' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))
    username = session['username']
    with get_db() as conn:
        order = conn.execute("SELECT * FROM orders WHERE id=? AND student_name=?", (order_id, username)).fetchone()
        if not order:
            flash('Order not found.')
            return redirect(url_for('my_orders'))
        if order['status'] != 'Pending':
            flash('Only pending orders can be cancelled.')
            return redirect(url_for('my_orders'))
        # Restore stock
        items = conn.execute("SELECT item_id, qty FROM order_items WHERE order_id=?", (order_id,)).fetchall()
        for item in items:
            conn.execute("UPDATE items SET stock = stock + ? WHERE id = ?", (item['qty'], item['item_id']))
        # Update order status
        conn.execute("UPDATE orders SET status = 'Cancelled' WHERE id=?", (order_id,))
        conn.commit()
        flash('Order cancelled successfully.')
    return redirect(url_for('my_orders'))

# Student: Contact/Chat Page

# Student: Contact/Chat Page (with chat history)
@app.route('/contact')
def contact():
    if 'username' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))
    username = session['username']
    messages = []
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        # Get all messages between this student and any admin
        rows = conn.execute('''
            SELECT u.username as sender, m.message, m.timestamp
            FROM messages m
            JOIN users u ON m.sender_id = u.id
            WHERE (m.sender_id = (SELECT id FROM users WHERE username = ?)
                   AND m.receiver_id IN (SELECT id FROM users WHERE role = 'admin'))
               OR (m.sender_id IN (SELECT id FROM users WHERE role = 'admin')
                   AND m.receiver_id = (SELECT id FROM users WHERE username = ?))
            ORDER BY m.timestamp ASC
        ''', (username, username)).fetchall()
        for row in rows:
            messages.append({'sender': row['sender'], 'message': row['message'], 'timestamp': row['timestamp']})
    return render_template('contact.html', messages=messages)

# Admin: Chat Page

# Admin: Chat Page (with student messages)
@app.route('/admin_chat')
def admin_chat():
    if 'username' not in session or session.get('role') != 'admin':
        return redirect(url_for('admin_login'))
    messages = []
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        # Get latest messages from each student (group by student, latest only)
        rows = conn.execute('''
            SELECT u.username, m.message, m.timestamp
            FROM messages m
            JOIN users u ON m.sender_id = u.id
            WHERE m.sender_id IN (SELECT id FROM users WHERE role = 'student')
            AND m.receiver_id IN (SELECT id FROM users WHERE role = 'admin')
            ORDER BY m.timestamp DESC
        ''').fetchall()
        # Only show the latest message per student
        seen = set()
        for row in rows:
            if row['username'] not in seen:
                messages.append({'username': row['username'], 'message': row['message'], 'timestamp': row['timestamp']})
                seen.add(row['username'])
    return render_template('admin_chat.html', messages=messages)


def init_db():
    schema = """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        password TEXT NOT NULL,
        role TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        price_cents INTEGER NOT NULL,
        category TEXT,
        stock INTEGER DEFAULT 0,
        is_today INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_name TEXT NOT NULL,
        student_class TEXT,
        pickup_slot TEXT,
        status TEXT,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS order_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL,
        item_id INTEGER NOT NULL,
        qty INTEGER NOT NULL,
        price_cents INTEGER NOT NULL,
        FOREIGN KEY(order_id) REFERENCES orders(id),
        FOREIGN KEY(item_id) REFERENCES items(id)
    );
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        message TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        FOREIGN KEY(sender_id) REFERENCES users(id),
        FOREIGN KEY(receiver_id) REFERENCES users(id)
    );
    """
    with sqlite3.connect(DB_PATH) as conn:
        conn.executescript(schema)
        conn.commit()

# Student Registration Route
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        student_name = request.form.get('student_name', '').strip()
        student_class = request.form.get('student_class', '').strip()
        password = request.form.get('password', '').strip()
        if not student_name or not student_class or not password:
            flash('Please fill all fields.')
            return render_template('register.html')
        with get_db() as conn:
            exists = conn.execute('SELECT id FROM users WHERE username=? AND role=?', (student_name, 'student')).fetchone()
            if exists:
                flash('Student already registered. Please login.')
                return redirect(url_for('login'))
            hashed_pw = hashlib.sha256(password.encode()).hexdigest()
            conn.execute('INSERT INTO users (username, password, role) VALUES (?, ?, ?)', (student_name, hashed_pw, 'student'))
            conn.commit()
        flash('Registration successful. Please login.')
        return redirect(url_for('login'))
    return render_template('register.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        role = request.form.get('role')
        if role == 'admin':
            username = request.form.get('username', '').strip()
            password = request.form.get('password', '').strip()
            flash(f"DEBUG: admin username={username}, password={password}")
            if username in ADMIN_USERS and ADMIN_USERS[username] == password:
                session['username'] = username
                session['role'] = 'admin'
                session.permanent = False
                flash('Admin login successful.')
                return redirect(url_for('admin_dashboard'))
            else:
                flash('Invalid admin credentials.')
                return render_template('login.html')
        else:
            student_name = request.form.get('student_name', '').strip()
            password = request.form.get('password', '').strip()
            if not student_name or not password:
                flash('Please enter your name and password.')
                return render_template('login.html')
            with get_db() as conn:
                user = conn.execute('SELECT * FROM users WHERE username=? AND role=?', (student_name, 'student')).fetchone()
                if not user or user['password'] != hashlib.sha256(password.encode()).hexdigest():
                    flash('Invalid student credentials.')
                    return render_template('login.html')
                session['username'] = user['username']
                session['role'] = 'student'
                session.permanent = False
            flash('Student login successful.')
            return redirect(url_for('home'))
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    flash('You have been logged out.')
    return redirect(url_for('home'))

# Add messages table to the main schema string (where all CREATE TABLEs are defined)
# ...existing code...
    "CREATE TABLE IF NOT EXISTS messages (\n"
    "  id INTEGER PRIMARY KEY AUTOINCREMENT,\n"
    "  sender_id INTEGER NOT NULL,\n"
    "  receiver_id INTEGER NOT NULL,\n"
    "  message TEXT NOT NULL,\n"
    "  timestamp TEXT NOT NULL,\n"
    "  FOREIGN KEY(sender_id) REFERENCES users(id),\n"
    "  FOREIGN KEY(receiver_id) REFERENCES users(id)\n"
    ");\n"
# ...existing code...

# -----------------------------
# Utilities
# -----------------------------

def inr(cents: int) -> str:
    rupees = cents / 100.0
    return f"₹{rupees:,.2f}"

app.jinja_env.filters['inr'] = inr

def get_cart() -> dict:
    return session.setdefault('cart', {})  # {item_id: qty}

def cart_totals(conn) -> tuple[int, list[dict]]:
    cart = get_cart()
    if not cart:
        return 0, []
    ids = tuple(map(int, cart.keys()))
    placeholders = ",".join(["?"] * len(ids))
    rows = conn.execute(
        f"SELECT id, name, price_cents FROM items WHERE id IN ({placeholders})",
        ids,
    ).fetchall()
    details = []
    total = 0
    for r in rows:
        qty = int(cart[str(r['id'])])
        line_total = r['price_cents'] * qty
        total += line_total
        details.append({
            'id': r['id'], 'name': r['name'], 'price_cents': r['price_cents'],
            'qty': qty, 'line_total': line_total
        })
    return total, details


@app.route('/update_cart', methods=['POST'])
def update_cart():
    cart = {}
    for key, val in request.form.items():
        if key.startswith('qty_'):
            item_id = key.split('_', 1)[1]
            try:
                qty = int(val)
            except ValueError:
                qty = 0
            if qty > 0:
                cart[item_id] = qty
    session['cart'] = cart
    flash('Cart updated')
    return redirect(url_for('view_cart'))


@app.route('/checkout', methods=['POST'])
def checkout():

    # Debug: show received form data
    flash(f"DEBUG: student_name={request.form.get('student_name')}, student_class={request.form.get('student_class')}, pickup_slot={request.form.get('pickup_slot')}")


    # Always use logged-in username for student_name
    if 'username' not in session or session.get('role') != 'student':
        flash('You must be logged in as a student to checkout.')
        return redirect(url_for('login'))
    name = session['username']
    clas = request.form.get('student_class', '').strip()
    slot = request.form.get('pickup_slot', '').strip()

    if not (clas and slot):
        flash('Please fill all checkout fields.')
        return redirect(url_for('view_cart'))

    from datetime import date
    with get_db() as conn:
        total, details = cart_totals(conn)
        if total == 0:
            flash('Your cart is empty.')
            return redirect(url_for('menu'))

        # Check stock
        for d in details:
            r = conn.execute("SELECT stock FROM items WHERE id=?", (d['id'],)).fetchone()
            if r['stock'] < d['qty']:
                flash(f"Not enough stock for {d['name']}.")
                return redirect(url_for('view_cart'))

        # Check if student has already placed an order today (robust date check)
        today_str = date.today().isoformat()
        existing = conn.execute(
            "SELECT 1 FROM orders WHERE student_name=? AND strftime('%Y-%m-%d', created_at)=?",
            (name, today_str)
        ).fetchone()
        discount_applied = False
        if not existing:
            total = total // 2
            discount_applied = True

        # Create order
        cur = conn.execute(
            "INSERT INTO orders(student_name, student_class, pickup_slot, status, created_at) VALUES(?,?,?,?,?)",
            (name, clas, slot, 'Pending', datetime.now().isoformat()),
        )
        order_id = cur.lastrowid
        for d in details:
            price_cents = d['price_cents']
            if discount_applied:
                price_cents = price_cents // 2
            conn.execute(
                "INSERT INTO order_items(order_id, item_id, qty, price_cents) VALUES(?,?,?,?)",
                (order_id, d['id'], d['qty'], price_cents)
            )
            conn.execute(
                "UPDATE items SET stock = stock - ? WHERE id = ?",
                (d['qty'], d['id'])
            )
        conn.commit()

    session['cart'] = {}
    # Prepare details for display (with discount info)
    display_details = []
    for d in details:
        price_cents = d['price_cents']
        discounted = False
        if discount_applied:
            price_cents = price_cents // 2
            discounted = True
        display_details.append({
            'name': d['name'],
            'qty': d['qty'],
            'price_cents': price_cents,
            'discounted': discounted
        })
    if discount_applied:
        flash('🎉 50% OFF applied! This was your first order today.')
    return render_template('checkout_success.html', order_id=order_id, discount_applied=discount_applied, details=display_details)


@app.route('/orders/lookup')
def order_lookup():
    order_id = request.args.get('id')
    order = None
    items = []
    if order_id and order_id.isdigit():
        with get_db() as conn:
            order = conn.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
            if order:
                items = conn.execute(
                    "SELECT oi.qty, i.name FROM order_items oi JOIN items i ON i.id = oi.item_id WHERE oi.order_id=?",
                    (order_id,)
                ).fetchall()
    return render_template('order_lookup.html', order=order, items=items)


@app.route('/api/today')
def api_today():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, name, price_cents, category, stock FROM items WHERE is_today=1 AND stock>0 ORDER BY category, name"
        ).fetchall()
    data = [dict(r) for r in rows]
    return jsonify(data)

# -----------------------------
# Admin
# -----------------------------

def require_admin():
    if session.get('role') != 'admin':
        return redirect(url_for('admin_login'))

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        if username in ADMIN_USERS and ADMIN_USERS[username] == password:
            session['username'] = username
            session['role'] = 'admin'
            session.permanent = False
            flash('Admin login successful.')
            return redirect(url_for('admin_dashboard'))
        else:
            flash('Invalid admin credentials.')
    return render_template('admin_login.html')


@app.route('/admin/logout')
def admin_logout():
    session.clear()
    flash('Logged out successfully.')
    return redirect(url_for('home'))


@app.route('/admin')
def admin_dashboard():
    redir = require_admin()
    if redir: return redir
    with get_db() as conn:
        total_orders = conn.execute("SELECT COUNT(*) c FROM orders").fetchone()['c']
        pending = conn.execute("SELECT COUNT(*) c FROM orders WHERE status='Pending'").fetchone()['c']
        today_items = conn.execute("SELECT COUNT(*) c FROM items WHERE is_today=1").fetchone()['c']
    return render_template('admin_dashboard.html', total_orders=total_orders, pending=pending, today_items=today_items)


@app.route('/admin/menu', methods=['GET', 'POST'])
def admin_menu():
    redir = require_admin()
    if redir: return redir
    with get_db() as conn:
        if request.method == 'POST':
            action = request.form.get('action')
            if action == 'add_item':
                name = request.form['name'].strip()
                price = int(float(request.form['price']) * 100)
                # Prefer custom category if provided, else use radio
                cat = request.form.get('category_custom', '').strip() or request.form.get('category', '').strip() or 'Misc'
                stock = int(request.form.get('stock', 0) or 0)
                conn.execute(
                    "INSERT INTO items(name, price_cents, category, stock) VALUES(?,?,?,?)",
                    (name, price, cat, stock)
                )
                flash(f'Item added to {cat}')
            elif action == 'toggle_today':
                item_id = int(request.form.get('item_id'))
                conn.execute("UPDATE items SET is_today = CASE WHEN is_today = 1 THEN 0 ELSE 1 END WHERE id = ?", (item_id,))
                flash('Toggled today\'s dish status')
            elif action == 'update_stock':
                item_id = int(request.form.get('item_id'))
                new_stock = int(request.form.get('stock'))
                conn.execute("UPDATE items SET stock = ? WHERE id = ?", (new_stock, item_id))
                flash('Stock updated')
            elif action == 'update_status':
                order_id = int(request.form.get('order_id'))
                new_status = request.form.get('status')
                conn.execute("UPDATE orders SET status = ? WHERE id = ?", (new_status, order_id))
                flash('Order status updated')
            conn.commit()
            return redirect(url_for('admin_menu'))

        # GET request
        cur_items = conn.execute("SELECT * FROM items ORDER BY id DESC")
        items = cur_items.fetchall()
        cur_orders = conn.execute("SELECT * FROM orders ORDER BY created_at DESC")
        orders = cur_orders.fetchall()
        orders_with_items = []
        for order in orders:
            order_dict = dict(order)
            order_items = conn.execute(
                "SELECT oi.qty, i.name FROM order_items oi JOIN items i ON i.id = oi.item_id WHERE oi.order_id=?",
                (order['id'],)
            ).fetchall()
            order_dict['items'] = order_items
            orders_with_items.append(order_dict)
        return render_template('admin.html', items=items, orders=orders_with_items)

# Require login for home page
@app.route('/')
def home():
    if 'username' not in session:
        return render_template('landing.html')
    if session.get('role') == 'admin':
        return redirect(url_for('admin_dashboard'))
    conn = get_db()
    dishes = conn.execute("SELECT * FROM items WHERE is_today = 1").fetchall()
    conn.close()
    return render_template('index.html', dishes=dishes)


@app.route('/menu')
def menu():
    if 'username' not in session:
        return redirect(url_for('login'))
    conn = get_db()
    items = conn.execute("SELECT * FROM items").fetchall()
    conn.close()
    return render_template('menu.html', items=items)

@app.route('/add_to_cart/<int:item_id>')
def add_to_cart(item_id):
    if 'username' not in session:
        return redirect(url_for('login'))
    cart = session.get('cart', {})
    cart[str(item_id)] = cart.get(str(item_id), 0) + 1
    session['cart'] = cart
    flash('Item added to cart')
    return redirect(request.referrer or url_for('menu'))

@app.route('/cart')
def view_cart():
    if 'username' not in session:
        return redirect(url_for('login'))
    conn = get_db()
    cart = session.get('cart', {})
    items = []
    total = 0
    for item_id, qty in cart.items():
        item = conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if item:
            items.append({**dict(item), 'qty': qty})
            total += item['price_cents'] * qty
    conn.close()
    return render_template('cart.html', items=items, total=total)


@app.route('/track/<int:order_id>')
def track_order(order_id):
    if 'username' not in session:
        return redirect(url_for('login'))
    conn = get_db()
    order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    if not order:
        conn.close()
        return render_template('track.html', order=None, items=[])
    # Only allow owner or admin
    if session.get('role') != 'admin' and order['student_name'] != session['username']:
        conn.close()
        return render_template('track.html', order=None, items=[])
    items = conn.execute("SELECT oi.qty, it.name FROM order_items oi JOIN items it ON oi.item_id = it.id WHERE order_id = ?", (order_id,)).fetchall()
    conn.close()
    return render_template('track.html', order=order, items=items)

def get_db():
    conn = sqlite3.connect('canteen.db')
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    schema = """
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        password TEXT NOT NULL,
        role TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL,
        price_cents INTEGER NOT NULL,
        category TEXT,
        stock INTEGER DEFAULT 0,
        is_today INTEGER DEFAULT 0
    );
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        student_name TEXT NOT NULL,
        student_class TEXT,
        pickup_slot TEXT,
        status TEXT,
        created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS order_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL,
        item_id INTEGER NOT NULL,
        qty INTEGER NOT NULL,
        price_cents INTEGER NOT NULL,
        FOREIGN KEY(order_id) REFERENCES orders(id),
        FOREIGN KEY(item_id) REFERENCES items(id)
    );
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        sender_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        message TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        FOREIGN KEY(sender_id) REFERENCES users(id),
        FOREIGN KEY(receiver_id) REFERENCES users(id)
    );
    """
    with sqlite3.connect(DB_PATH) as conn:
        conn.executescript(schema)
        conn.commit()

if __name__ == '__main__':
    init_db()  # Ensure DB tables exist
    app.secret_key = 'dev_secret'
    socketio.run(app, debug=True)
