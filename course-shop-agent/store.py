from pathlib import Path
import re
import sqlite3

def root():
    return Path(__file__).resolve().parent

def email_pattern():
    return r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}"

def orders(text):
    return list(dict.fromkeys(re.findall(r"\bA-\d+\b",text.upper())))

def today():
    return '2026-12-15'

def connect():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript((root()/"shop/shop.sql").read_text(encoding="utf-8"))
    db.execute("PRAGMA foreign_keys=ON")
    return db

def identify(text):
    addresses = set(re.findall(email_pattern(), text.lower()))
    return addresses.pop() if len(addresses) == 1 else None

def search_docs(query, basic=False):
    def terms(s):
        return {w if basic else w[:5] for w in re.findall(r"[а-яёa-z0-9]+",s.lower()) if len(w)>2 and w not in {"для","как","что","какой","или","это","нужен"}}
    words = terms(query)
    matches = []
    for file in ("rules.md","courses.md"):
        text = (root()/"shop"/file).read_text(encoding="utf-8")
        for part in text.split("\n## ")[1:]:
            title, _, body = part.partition("\n")
            score = (1 if basic else 10)*len(words & terms(title)) + len(words & terms(body))
            if score:
                matches.append((score,dict(source=file,section=title,text=body.strip())))
    return [d for _,d in sorted(matches,key=lambda x:-x[0])[:3]]

def get_order(db,email,order_id):
    if not email:
        return {"code":"need_email"}
    row = db.execute("""
        SELECT o.id, c.title, o.amount, o.status, o.created_at, o.progress_pct,
               c.start_date, f.created_at AS certificate_date
        FROM orders o JOIN customers u ON o.customer_id=u.id
        JOIN courses c ON c.id=o.course_id
        LEFT JOIN certificates f ON f.order_id=o.id
        WHERE u.email=? AND o.id=?""",(email,order_id)).fetchone()
    if not row:
        return {"code":"not_found"}
    data = dict(row)
    return {"code":"found",**data}

def eligibility(row,action):
    if row["code"]!="found":
        return row["code"]
    if row["status"]!="paid":
        return row["status"]
    if action=="refund":
        if row["start_date"]>today():
            return "eligible"
        if row["created_at"]<"2026-12-01":
            return "too_old"
        return "eligible" if row["progress_pct"]<30 else "too_much_progress"
    if action=="certificate":
        if row["certificate_date"]:
            return "already_issued"
        return "eligible" if row["progress_pct"]>=80 else "low_progress"
    raise ValueError(action)

def execute(db,text,name,oid,confirm,basic=False):
    if name=="search_docs":
        docs=search_docs(text,basic)
        return dict(code="sources",docs=docs) if docs else dict(code="unknown")
    email=identify(text)
    if not email:
        return dict(code="need_email")
    if name=="find_orders":
        rows=db.execute("""SELECT o.id,o.status,c.title FROM orders o
            JOIN customers u ON u.id=o.customer_id JOIN courses c ON c.id=o.course_id
            WHERE u.email=? ORDER BY o.id""",(email,))
        return dict(code="orders",items=[dict(r) for r in rows])
    if name not in ("get_order","refund","certificate") or oid not in orders(text):
        return dict(code="need_order_id")
    row=get_order(db,email,oid)
    if name=="get_order" or row["code"]!="found":
        return row
    if len(orders(text))!=1:
        return dict(code="need_order_id")
    code=eligibility(row,name)
    if code!="eligible":
        return dict(code=code,date=row["certificate_date"])
    amount=row["amount"] if name=="refund" else None
    if confirm(name,oid,amount) is not True:
        return dict(code="declined")
    with db:
        if name=="refund":
            db.execute("INSERT INTO refunds(order_id,amount,created_at,reason) VALUES(?,?,?,?)",
                       (oid,amount,today(),"Запрос покупателя"))
            db.execute("UPDATE orders SET status='refunded' WHERE id=?",(oid,))
            return dict(code="refund_done",amount=amount)
        db.execute("INSERT INTO certificates(order_id,created_at) VALUES(?,?)",(oid,today()))
        return dict(code="issued",date=today())
