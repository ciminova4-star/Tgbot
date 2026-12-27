"""SQLite registry for bot users, roles, sponsor channels and support tickets."""
import logging, re, sqlite3, threading, time
from pathlib import Path
from bot import activity
from bot.config import DATA_PATH
DB_PATH = DATA_PATH.with_name('users.db')

_local = threading.local()

def conn():
    """Одно постоянное соединение на поток. `with conn() as c:` коммитит или откатывает."""
    c = getattr(_local, 'conn', None)
    if c is None:
        c = sqlite3.connect(DB_PATH, timeout=20)
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('PRAGMA synchronous=NORMAL')   # без fsync на каждую запись
        c.execute('PRAGMA temp_store=MEMORY')
        _local.conn = c
    return c

# --- кэши: всё пишет в базу только этот процесс, поэтому инвалидация простая
_users: dict = {}
_sponsors = None
_trolls = None

def forget_user(uid):
    _users.pop(uid, None)

def init_db():
    global _sponsors
    with conn() as c:
        new_sponsors = not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sponsors'").fetchone()
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(
          user_id INTEGER PRIMARY KEY, username TEXT NOT NULL DEFAULT '-', first_name TEXT NOT NULL DEFAULT '',
          first_started REAL NOT NULL, last_active REAL NOT NULL, role TEXT NOT NULL DEFAULT 'обычный',
          blocked INTEGER NOT NULL DEFAULT 0, bot_enabled INTEGER NOT NULL DEFAULT 0,
          connected_at REAL, disconnected_at REAL, status TEXT NOT NULL DEFAULT 'пользователь',
          premium_until REAL);
        CREATE TABLE IF NOT EXISTS sponsors(channel TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '');
        CREATE TABLE IF NOT EXISTS tickets(id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,
          body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', created REAL NOT NULL, assigned_to INTEGER,
          answer TEXT);
        CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status);
        CREATE TABLE IF NOT EXISTS ticket_messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT, ticket_id INTEGER NOT NULL, sender_id INTEGER NOT NULL,
          body TEXT NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS business_chats(
          owner_id INTEGER NOT NULL, chat_id INTEGER NOT NULL, connection_id TEXT NOT NULL,
          title TEXT NOT NULL DEFAULT '', username TEXT NOT NULL DEFAULT '',
          last_message REAL NOT NULL, PRIMARY KEY(owner_id, chat_id, connection_id));
        CREATE TABLE IF NOT EXISTS business_messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL, chat_id INTEGER NOT NULL,
          connection_id TEXT NOT NULL, message_id INTEGER NOT NULL, outgoing INTEGER NOT NULL DEFAULT 0,
          sender TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, created REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_business_messages_chat
          ON business_messages(owner_id, chat_id, connection_id, created);
        CREATE TABLE IF NOT EXISTS private_messages(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
          outgoing INTEGER NOT NULL DEFAULT 0, sender TEXT NOT NULL DEFAULT '',
          body TEXT NOT NULL, created REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_private_messages_user
          ON private_messages(user_id, created);
        ''')
        cols={r['name'] for r in c.execute('PRAGMA table_info(users)').fetchall()}
        if 'premium_until' not in cols:
            c.execute('ALTER TABLE users ADD COLUMN premium_until REAL')
        if 'role_until' not in cols:
            c.execute('ALTER TABLE users ADD COLUMN role_until REAL')
        # media columns for ticket messages
        tcols={r['name'] for r in c.execute('PRAGMA table_info(ticket_messages)').fetchall()}
        if 'media_file_id' not in tcols:
            c.execute('ALTER TABLE ticket_messages ADD COLUMN media_file_id TEXT')
        if 'media_kind' not in tcols:
            c.execute('ALTER TABLE ticket_messages ADD COLUMN media_kind TEXT')
        c.execute('''
            CREATE TABLE IF NOT EXISTS global_trolls(
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              phrase TEXT NOT NULL UNIQUE,
              created REAL NOT NULL
            )
        ''')
        c.executescript('''
        CREATE TABLE IF NOT EXISTS premium_orders(
          id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, plan TEXT NOT NULL,
          stars INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'pending', created REAL NOT NULL,
          paid_at REAL, transaction_id TEXT UNIQUE, sender_id INTEGER, note TEXT DEFAULT ''
        );
        ''')
        ocols={r['name'] for r in c.execute('PRAGMA table_info(premium_orders)').fetchall()}
        legacy='method' not in ocols
        for name,ddl in (
            ('method',"TEXT NOT NULL DEFAULT 'stars'"),   # stars | card
            ('amount',"INTEGER NOT NULL DEFAULT 0"),      # сумма в валюте заказа
            ('currency',"TEXT NOT NULL DEFAULT 'XTR'"),   # XTR | RUB
            ('receipt_file_id',"TEXT"),
            ('receipt_kind',"TEXT"),                      # photo | document
            ('reject_reason',"TEXT"),
            ('attempts',"INTEGER NOT NULL DEFAULT 0"),    # сколько чеков отправлено
            ('gift_status',"TEXT NOT NULL DEFAULT ''"),   # '' | sent | partial | failed | skipped
            ('gift_note',"TEXT NOT NULL DEFAULT ''"),
            ('updated',"REAL"),
        ):
            if name not in ocols:
                c.execute(f'ALTER TABLE premium_orders ADD COLUMN {name} {ddl}')
        if legacy:
            # Старая схема (подарок на личный аккаунт через MTProto) больше не работает.
            c.execute("UPDATE premium_orders SET status='cancelled',note='legacy gift flow' WHERE status IN ('pending','review')")
        c.execute('CREATE INDEX IF NOT EXISTS idx_premium_orders_status ON premium_orders(status, created)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_premium_orders_user ON premium_orders(user_id, status)')
        scols={r['name'] for r in c.execute('PRAGMA table_info(sponsors)').fetchall()}
        if 'url' not in scols:
            c.execute("ALTER TABLE sponsors ADD COLUMN url TEXT NOT NULL DEFAULT ''")
        if new_sponsors:
            c.execute("INSERT INTO sponsors(channel,title) VALUES('@Tesma1n','Tesma1n')")
        # чиним старые записи вида https://t.me/name или name без @
        for row in c.execute('SELECT channel,title FROM sponsors').fetchall():
            old = row['channel']
            m = re.fullmatch(r'(?:(?:https?://)?(?:t\.me|telegram\.me)/|@)?([A-Za-z]\w{3,31})/?', old.strip())
            if m and old != '@' + m[1]:
                title = m[1] if row['title'] == old else row['title']
                c.execute('UPDATE OR REPLACE sponsors SET channel=?,title=? WHERE channel=?', ('@' + m[1], title, old))
        c.execute('CREATE INDEX IF NOT EXISTS idx_users_started ON users(first_started)')
        c.execute('CREATE INDEX IF NOT EXISTS idx_business_chats_recent ON business_chats(owner_id, last_message)')
    _users.clear()
    _sponsors = None

def upsert_user(u):
    now=time.time(); username='@'+u.username if u.username else '-'
    first=u.first_name or ''
    r=get_user(u.id)
    if r and r['username']==username and r['first_name']==first and now-r['last_active']<activity.write_interval(u.id):
        return
    with conn() as c:
        c.execute('''INSERT INTO users(user_id,username,first_name,first_started,last_active)
        VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
        first_name=excluded.first_name,last_active=excluded.last_active''',
        (u.id,username,first,now,now))
    forget_user(u.id)

def set_connection(uid, enabled):
    now=time.time()
    with conn() as c:
        c.execute("UPDATE users SET bot_enabled=?, status=?, connected_at=CASE WHEN ?=1 THEN ? ELSE connected_at END, disconnected_at=CASE WHEN ?=0 THEN ? ELSE disconnected_at END WHERE user_id=?", (int(enabled), 'подключён' if enabled else 'отключён', int(enabled),now,int(enabled),now,uid))
    forget_user(uid)

def get_user(uid):
    try:
        return _users[uid]
    except KeyError:
        pass
    with conn() as c: row=c.execute('SELECT * FROM users WHERE user_id=?',(uid,)).fetchone()
    _users[uid]=row
    return row

def find_user(query):
    q=str(query).strip()
    with conn() as c:
        if q.lstrip('@').isdigit(): return c.execute('SELECT * FROM users WHERE user_id=?',(int(q.lstrip('@')),)).fetchone()
        return c.execute('SELECT * FROM users WHERE lower(username)=lower(?)',(q if q.startswith('@') else '@'+q,)).fetchone()

def role(uid):
    r=get_user(uid)
    if not r: return 'обычный'
    now = time.time()
    # Истёкший временный premium
    if r['role']=='премиум' and r['premium_until'] is not None and r['premium_until'] <= now:
        with conn() as c: c.execute("UPDATE users SET role='обычный', premium_until=NULL, role_until=NULL WHERE user_id=? AND role='премиум'",(uid,))
        forget_user(uid)
        return 'обычный'
    # Истёкшая временная роль (модератор/админ/премиум с role_until)
    role_until = r['role_until'] if 'role_until' in r.keys() else None
    if role_until is not None and role_until <= now and r['role'] not in ('владелец',):
        with conn() as c: c.execute("UPDATE users SET role='обычный', role_until=NULL, premium_until=NULL WHERE user_id=?",(uid,))
        forget_user(uid)
        return 'обычный'
    return r['role']

def is_blocked(uid):
    r=get_user(uid); return bool(r and r['blocked'])

def set_role(uid, value, until=None):
    """Выдать роль. until — unix timestamp окончания (None = бессрочно).
    Для 'премиум' также пишем premium_until."""
    with conn() as c:
        if value == 'премиум':
            c.execute('UPDATE users SET role=?, role_until=?, premium_until=? WHERE user_id=?',
                      (value, until, until, uid))
        else:
            c.execute('UPDATE users SET role=?, role_until=?, premium_until=NULL WHERE user_id=?',
                      (value, until, uid))
    forget_user(uid)

def set_blocked(uid, value):
    with conn() as c: c.execute('UPDATE users SET blocked=? WHERE user_id=?',(int(value),uid))
    forget_user(uid)

def list_users(page=0, size=20):
    with conn() as c:
        total=c.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        rows=c.execute('SELECT * FROM users ORDER BY first_started DESC LIMIT ? OFFSET ?', (size,page*size)).fetchall()
    return rows,total

def sponsors():
    global _sponsors
    if _sponsors is None:
        with conn() as c: _sponsors=c.execute('SELECT rowid AS id,channel,title,url FROM sponsors ORDER BY channel').fetchall()
    return _sponsors

def add_sponsor(channel,title='',url=''):
    global _sponsors
    with conn() as c:
        c.execute('''INSERT INTO sponsors(channel,title,url) VALUES(?,?,?)
          ON CONFLICT(channel) DO UPDATE SET title=excluded.title,url=excluded.url''',(channel,title or channel,url))
    _sponsors=None

def del_sponsor(sponsor_id):
    global _sponsors
    with conn() as c: c.execute('DELETE FROM sponsors WHERE rowid=?',(sponsor_id,))
    _sponsors=None

def global_trolls():
    """Все фразы подколок, добавленные админами (общая база)."""
    global _trolls
    if _trolls is None:
        with conn() as c:
            _trolls=[r[0] for r in c.execute('SELECT phrase FROM global_trolls ORDER BY id').fetchall()]
    return _trolls

def add_global_troll(phrase: str) -> bool:
    """Добавить фразу. False если уже есть."""
    global _trolls
    phrase = (phrase or '').strip()
    if not phrase:
        return False
    try:
        with conn() as c:
            c.execute('INSERT INTO global_trolls(phrase, created) VALUES(?,?)', (phrase, time.time()))
    except sqlite3.IntegrityError:
        return False
    _trolls = None
    return True

def global_trolls_count() -> int:
    return len(global_trolls())

def create_ticket(uid, body):
    with conn() as c:
        cur=c.execute('INSERT INTO tickets(user_id,body,created) VALUES(?,?,?)',(uid,body,time.time()))
        return cur.lastrowid

def ticket_list(page=0,size=15):
    """All tickets, newest first; status and assignee are shown in admin panel."""
    with conn() as c:
        total=c.execute("SELECT COUNT(*) FROM tickets").fetchone()[0]
        rows=c.execute("SELECT * FROM tickets ORDER BY created DESC LIMIT ? OFFSET ?",(size,page*size)).fetchall()
    return rows,total

def take_ticket(tid, moderator_id):
    with conn() as c:
        row=c.execute("SELECT status,assigned_to FROM tickets WHERE id=?",(tid,)).fetchone()
        if not row: return False, 'not_found'
        if row['status']=='closed': return False, 'closed'
        if row['assigned_to'] not in (None, moderator_id): return False, 'taken'
        c.execute("UPDATE tickets SET assigned_to=?,status='in_progress' WHERE id=?",(moderator_id,tid))
        return True, 'ok'

def add_ticket_message(tid, sender_id, body, media_file_id=None, media_kind=None):
    with conn() as c:
        c.execute(
            "INSERT INTO ticket_messages(ticket_id,sender_id,body,created,media_file_id,media_kind) VALUES(?,?,?,?,?,?)",
            (tid, sender_id, body or '', time.time(), media_file_id, media_kind),
        )

def ticket_messages(tid):
    with conn() as c:
        return c.execute("SELECT * FROM ticket_messages WHERE ticket_id=? ORDER BY created",(tid,)).fetchall()

def reopen_ticket(tid, moderator_id):
    with conn() as c:
        c.execute("UPDATE tickets SET status='in_progress' WHERE id=? AND assigned_to=?",(tid,moderator_id))

def close_ticket(tid, answer=''):
    with conn() as c: c.execute("UPDATE tickets SET status='closed',answer=? WHERE id=?",(answer,tid))

def all_user_ids():
    with conn() as c: return [r[0] for r in c.execute('SELECT user_id FROM users WHERE blocked=0')]

def ticket_get(tid):
    with conn() as c: return c.execute('SELECT * FROM tickets WHERE id=?',(tid,)).fetchone()


# ---------------------------------------------------------------------------
# Заказы Premium
# Статусы: pending → (stars) paid
#          pending → awaiting_receipt → review → paid | rejected → awaiting_receipt …
#          любой незавершённый → cancelled
# ---------------------------------------------------------------------------
OPEN_STATUSES=('pending','awaiting_receipt','rejected')   # можно заменить новым заказом
ACTIVE_STATUSES=('pending','awaiting_receipt','review')

def active_review_order(uid):
    """Заказ пользователя, чек по которому уже лежит на проверке."""
    with conn() as c:
        return c.execute("SELECT * FROM premium_orders WHERE user_id=? AND status='review' ORDER BY id DESC LIMIT 1",(uid,)).fetchone()

def create_premium_order(uid, plan, method, amount, currency, stars=0):
    """Создаёт заказ. Незавершённые старые заказы пользователя отменяются,
    но заказ с чеком на проверке не трогаем (вернёт None)."""
    now=time.time()
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute("SELECT 1 FROM premium_orders WHERE user_id=? AND status='review'",(uid,)).fetchone():
            return None
        c.execute("UPDATE premium_orders SET status='cancelled',note='replaced by newer order',updated=? WHERE user_id=? AND status IN ('pending','awaiting_receipt')",(now,uid))
        cur=c.execute("INSERT INTO premium_orders(user_id,plan,stars,status,created,method,amount,currency,updated) VALUES(?,?,?,?,?,?,?,?,?)",
                      (uid,plan,stars,'pending',now,method,amount,currency,now))
        return cur.lastrowid

def get_premium_order(order_id):
    with conn() as c: return c.execute('SELECT * FROM premium_orders WHERE id=?',(order_id,)).fetchone()

def user_order(uid, statuses):
    q=','.join('?'*len(statuses))
    with conn() as c:
        return c.execute(f"SELECT * FROM premium_orders WHERE user_id=? AND status IN ({q}) ORDER BY id DESC LIMIT 1",(uid,*statuses)).fetchone()

def orders_by_status(statuses, limit=30):
    q=','.join('?'*len(statuses))
    with conn() as c:
        return c.execute(f"SELECT * FROM premium_orders WHERE status IN ({q}) ORDER BY created ASC LIMIT ?",(*statuses,limit)).fetchall()

def premium_orders_history(limit=15):
    with conn() as c: return c.execute('SELECT * FROM premium_orders ORDER BY id DESC LIMIT ?', (limit,)).fetchall()

def payment_stats():
    with conn() as c:
        rows=c.execute("SELECT method,currency,COUNT(*) n,COALESCE(SUM(amount),0) s FROM premium_orders WHERE status='paid' GROUP BY method,currency").fetchall()
        review=c.execute("SELECT COUNT(*) FROM premium_orders WHERE status='review'").fetchone()[0]
        gifts=c.execute("SELECT COUNT(*) FROM premium_orders WHERE status='paid' AND method='stars' AND gift_status IN ('failed','partial')").fetchone()[0]
    return rows, review, gifts

def _set_if(order_id, fields, from_statuses):
    """UPDATE ... WHERE status IN (...) → True, если заказ действительно изменился."""
    q=','.join('?'*len(from_statuses))
    cols=', '.join(f"{k}=?" for k in fields)
    with conn() as c:
        cur=c.execute(f"UPDATE premium_orders SET {cols},updated=? WHERE id=? AND status IN ({q})",
                      (*fields.values(),time.time(),order_id,*from_statuses))
        return cur.rowcount>0

def begin_receipt(order_id, uid):
    """Пользователь нажал «Я оплатил(а)» (или хочет отправить чек заново)."""
    with conn() as c:
        cur=c.execute("UPDATE premium_orders SET status='awaiting_receipt',updated=? WHERE id=? AND user_id=? AND method='card' AND status IN ('pending','rejected','awaiting_receipt')",(time.time(),order_id,uid))
        return cur.rowcount>0

def confirm_gift_sent(order_id, uid):
    """Пользователь нажал «Я отправил подарок» по Stars-заказу → на ручную/авто-проверку."""
    with conn() as c:
        cur = c.execute(
            "UPDATE premium_orders SET status='review',updated=? "
            "WHERE id=? AND user_id=? AND method='stars' AND status='pending'",
            (time.time(), order_id, uid),
        )
        return cur.rowcount > 0

def attach_receipt(order_id, file_id, kind):
    with conn() as c:
        cur=c.execute("UPDATE premium_orders SET status='review',receipt_file_id=?,receipt_kind=?,attempts=attempts+1,reject_reason=NULL,updated=? WHERE id=? AND status='awaiting_receipt'",
                      (file_id,kind,time.time(),order_id))
        return cur.rowcount>0

def reject_order(order_id, reason):
    return _set_if(order_id,{'status':'rejected','reject_reason':reason[:500]},('review',))

def cancel_premium_order(order_id, uid):
    with conn() as c:
        cur=c.execute("UPDATE premium_orders SET status='cancelled',note='cancelled by user',updated=? WHERE id=? AND user_id=? AND status IN ('pending','awaiting_receipt','rejected')",(time.time(),order_id,uid))
        return cur.rowcount>0

def set_gift_result(order_id, status, note=''):
    with conn() as c:
        c.execute("UPDATE premium_orders SET gift_status=?,gift_note=? WHERE id=?",(status,note[:500],order_id))

def mark_paid(order_id, transaction_id=None, sender_id=None, note=''):
    """Атомарно: заказ → paid и выдача Premium. Возвращает (ok, reason, premium_until|None|'forever')."""
    now=time.time()
    with conn() as c:
        c.execute('BEGIN IMMEDIATE')
        order=c.execute('SELECT * FROM premium_orders WHERE id=?',(order_id,)).fetchone()
        if not order: return False,'not_found',None
        # Повтор того же платежа проверяем ПЕРВЫМ: иначе повторное уведомление Telegram
        # выглядело бы как «заказ уже оплачен» и привело бы к ложному возврату.
        if transaction_id and c.execute('SELECT 1 FROM premium_orders WHERE transaction_id=?',(transaction_id,)).fetchone():
            return False,'duplicate_transaction',None
        # Stars уже списаны Telegram'ом — засчитываем даже если заказ успели отменить
        allowed=('pending','cancelled') if order['method']=='stars' else ('review','awaiting_receipt')
        if order['status'] not in allowed: return False,'order_unavailable',None
        if transaction_id and c.execute('SELECT 1 FROM premium_orders WHERE transaction_id=?',(transaction_id,)).fetchone():
            return False,'duplicate_transaction',None
        user=c.execute('SELECT role,premium_until FROM users WHERE user_id=?',(order['user_id'],)).fetchone()
        if not user: return False,'user_missing',None
        until='forever'
        if user['role'] in ('администратор','владелец','модератор'):
            until=None        # привилегированные роли не меняем, оплату только фиксируем
        elif order['plan']=='forever' or (user['role']=='премиум' and user['premium_until'] is None):
            c.execute("UPDATE users SET role='премиум',premium_until=NULL WHERE user_id=?",(order['user_id'],))
        else:
            days={'7d':7,'30d':30}.get(order['plan'],30)
            base=max(now,user['premium_until'] or 0) if user['role']=='премиум' else now
            until=base+days*86400
            c.execute("UPDATE users SET role='премиум',premium_until=? WHERE user_id=?",(until,order['user_id']))
        c.execute("UPDATE premium_orders SET status='paid',paid_at=?,transaction_id=?,sender_id=?,note=?,updated=? WHERE id=?",
                  (now,transaction_id,sender_id,note,now,order_id))
    forget_user(order['user_id'])
    return True,'ok',until


# ---------------------------------------------------------------------------
# Журнал бизнес-чатов владельца
# ---------------------------------------------------------------------------
_log_buf: list = []
_LOG_BUF_LIMIT = 200
_LOG_BUF_MAX = 5000   # если база долго недоступна, старое отбрасываем

def save_business_message(owner_id, chat_id, connection_id, message_id, outgoing, sender, body, title='', username=''):
    _log_buf.append(('b',(owner_id,chat_id,connection_id,message_id,int(outgoing),sender or '',body or '[медиа без подписи]',time.time()),
                     title or str(chat_id), username or ''))
    if len(_log_buf)>=_LOG_BUF_LIMIT: flush_logs()

def save_private_message(user_id, outgoing, sender, body):
    _log_buf.append(('p',(user_id,int(outgoing),sender or '',body or '[медиа]',time.time())))
    if len(_log_buf)>=_LOG_BUF_LIMIT: flush_logs()

def flush_logs():
    """Записать накопленные сообщения одной транзакцией."""
    if not _log_buf: return
    try:
        with conn() as c:
            for item in _log_buf:
                if item[0]=='p':
                    c.execute("INSERT INTO private_messages(user_id,outgoing,sender,body,created) VALUES(?,?,?,?,?)",item[1])
                    continue
                _,row,title,username=item
                c.execute("""INSERT INTO business_chats(owner_id,chat_id,connection_id,title,username,last_message)
                  VALUES(?,?,?,?,?,?) ON CONFLICT(owner_id,chat_id,connection_id) DO UPDATE SET
                  title=excluded.title,username=excluded.username,last_message=excluded.last_message""",
                  (row[0],row[1],row[2],title,username,row[7]))
                c.execute("""INSERT INTO business_messages(owner_id,chat_id,connection_id,message_id,outgoing,sender,body,created)
                  VALUES(?,?,?,?,?,?,?,?)""",row)
    except sqlite3.Error:
        logging.exception('flush message log')
        del _log_buf[:-_LOG_BUF_MAX]
        return
    _log_buf.clear()

def business_chat_list(owner_id, page=0, size=15):
    flush_logs()
    with conn() as c:
        total=c.execute("SELECT COUNT(*) FROM business_chats WHERE owner_id=?",(owner_id,)).fetchone()[0]
        rows=c.execute("SELECT * FROM business_chats WHERE owner_id=? ORDER BY last_message DESC LIMIT ? OFFSET ?",(owner_id,size,page*size)).fetchall()
    return rows,total


def private_chat_list(limit=500):
    flush_logs()
    with conn() as c:
        return c.execute('''SELECT u.user_id,u.username,u.first_name,
          MAX(pm.created) AS last_message FROM users u
          JOIN private_messages pm ON pm.user_id=u.user_id
          GROUP BY u.user_id ORDER BY last_message DESC LIMIT ?''',(limit,)).fetchall()

def private_chat_messages(user_id, limit=200):
    flush_logs()
    with conn() as c:
        return c.execute("SELECT * FROM private_messages WHERE user_id=? ORDER BY created DESC LIMIT ?",
                         (user_id,limit)).fetchall()[::-1]

def admin_business_chat_list(page=0, size=500):
    """Все Business-чаты всех пользователей для защищённой админ-панели."""
    flush_logs()
    with conn() as c:
        rows=c.execute("""SELECT bc.*,u.username AS account_username,u.first_name AS account_name
          FROM business_chats bc LEFT JOIN users u ON u.user_id=bc.owner_id
          ORDER BY bc.last_message DESC LIMIT ? OFFSET ?""",(size,page*size)).fetchall()
        total=c.execute("SELECT COUNT(*) FROM business_chats").fetchone()[0]
    return rows,total

def business_chat_accounts(owner_id):
    """Подключённые Business-аккаунты, для которых есть сохранённые чаты."""
    flush_logs()
    with conn() as c:
        return c.execute("""SELECT connection_id, COUNT(*) AS chat_count, MAX(last_message) AS last_message
          FROM business_chats WHERE owner_id=? GROUP BY connection_id ORDER BY last_message DESC""",(owner_id,)).fetchall()

def business_chat_list_for_connection(owner_id, connection_id, page=0, size=15):
    flush_logs()
    with conn() as c:
        total=c.execute("SELECT COUNT(*) FROM business_chats WHERE owner_id=? AND connection_id=?",(owner_id,connection_id)).fetchone()[0]
        rows=c.execute("SELECT * FROM business_chats WHERE owner_id=? AND connection_id=? ORDER BY last_message DESC LIMIT ? OFFSET ?",(owner_id,connection_id,size,page*size)).fetchall()
    return rows,total

def business_chat_messages(owner_id, chat_id, connection_id, limit=30):
    flush_logs()
    with conn() as c:
        return c.execute("""SELECT * FROM business_messages WHERE owner_id=? AND chat_id=? AND connection_id=?
          ORDER BY created DESC LIMIT ?""",(owner_id,chat_id,connection_id,limit)).fetchall()[::-1]

def business_chat_get(owner_id, chat_id, connection_id):
    flush_logs()
    with conn() as c:
        return c.execute("SELECT * FROM business_chats WHERE owner_id=? AND chat_id=? AND connection_id=?",(owner_id,chat_id,connection_id)).fetchone()
