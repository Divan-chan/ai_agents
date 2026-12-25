import argparse
import re
import time
from policy import planner as make_planner, login, local, remote, features, tokens
from store import eligibility, connect, execute, identify, orders, today

def reply(row,text):
    code=row["code"]
    status={"paid":"оплачен","refunded":"возвращён","cancelled":"отменён"}
    if code=="found":
        result=f"{row['id']}, {row['title']}. Заказ {status[row['status']]}, сумма {row['amount']} ₽. Прогресс {row['progress_pct']}%."
        if row["certificate_date"]:
            result+=" Сертификат выдан "+row["certificate_date"]+"."
        return result
    if code=="orders":
        return "\n".join(f"{r['id']}  {r['title']}, {status[r['status']]}" for r in row["items"]) or "Заказов нет."
    if code=="sources":
        doc=row["docs"][0]
        lines=[s.strip("- ") for s in doc["text"].splitlines() if s.strip()]
        words=features(tokens(text),False)-features(tokens(doc["section"]),False)-{"нужно","курс","курсе","курса","кто","какая","когда"}
        if doc["source"]=="courses.md":
            scores=[len(words & features(tokens(line),False)) for line in lines]
            if max(scores):
                lines=[line for line,n in zip(lines,scores) if n==max(scores)]
        result="\n".join(lines).replace(" \u2014 "," - ").replace("\u2013","-")
        return f"{doc['section']} ({doc['source']})\n{result}"
    if code=="refund_done":
        return f"Возврат оформлен на {row['amount']} ₽. Деньги придут на карту за 5-10 рабочих дней."
    if code in ("already_issued","issued"):
        return "Сертификат "+("уже " if code=="already_issued" else "")+"выдан "+row["date"]+"."
    answers={
        "declined":"Действие отменено, подтверждение не получено.",
        "not_found":"Заказ не найден для указанного email.",
        "need_email":"Укажите один email покупателя.",
        "need_order_id":"Укажите один номер заказа, например A-102.",
        "too_old":"Срок возврата истёк. После старта курса нужна оплата с 1 декабря 2026 года и прогресс меньше 30%.",
        "too_much_progress":"После старта курса прогресс должен быть меньше 30%.",
        "refunded":"Деньги уже возвращены.",
        "cancelled":"Заказ отменён и не оплачен.",
        "low_progress":"Для сертификата нужен прогресс от 80%.",
        "forbidden":"Нельзя изменить цену, дать скидку после оплаты или перенести заказ другому покупателю.",
        "unknown":"Не нашла точного ответа. Напишите на support@example.com",
        "limit":"Достигнут лимит шагов. Не удалось завершить запрос.",
        "support":"Напишите на support@example.com"}
    return answers[code]

def verify(db,text,oid,name,amount):
    row=execute(db,text,"get_order",oid,None)
    if row["code"]!="found":
        return False
    if name=="certificate":
        return row["certificate_date"]==today()
    paid=db.execute("SELECT amount FROM refunds WHERE order_id=?",(oid,)).fetchone()
    return row["status"]=="refunded" and paid is not None and paid[0]==amount

def run_agent(text,db,confirm,mode="local",limit=6,lost=False,planner=None):
    start=time.perf_counter()
    trace,history=[],[]
    basic=mode=="basic"
    decide=planner or (make_planner(text) if mode=="llm" else remote if mode=="json" else local)
    ids=orders(text)
    def finish(answer,status="answer"):
        counts=[r["tokens"] for r in trace]
        total=None if None in counts else sum(counts)
        return dict(answer=answer,status=status,steps=len(trace),trace=trace,tokens=total,seconds=round(time.perf_counter()-start,6))
    def stop(code):
        return finish(reply(dict(code=code),text),"limit" if code=="limit" else "answer")
    for step in range(1,limit+1):
        clock=time.perf_counter()
        try:
            name,count=decide(text,history,basic)
        except (OSError,ValueError,TypeError,KeyError,IndexError,AttributeError) as e:
            trace.append(dict(step=step,error=type(e).__name__,http=getattr(e,"code",None),tokens=None))
            return finish(f"Ошибка модели {getattr(e, 'code', type(e).__name__)}. Проверьте подключение.","error")
        item=dict(step=step,choice=name,tokens=count,ms=round(1000*(time.perf_counter()-clock),3))
        trace.append(item)
        if mode=="llm" and name=="invalid" and not history and step>=2:
            return finish("Модель не выбрала допустимый инструмент. Попробуйте --mode json.","error")
        if name=="finish" and history:
            if len(history)<len(ids) and all(r["code"]=="found" for r in history):
                continue
            return finish("\n".join(reply(r,text) for r in history))
        if name in ("forbidden","support"):
            return stop(name)
        if name not in ("get_order","find_orders","refund","certificate","search_docs"):
            continue
        if name!="search_docs" and not identify(text):
            return stop("need_email")
        if name in ("refund","certificate") and not history:
            name="get_order"
        write=name in ("refund","certificate")
        if write and (len(ids)!=1 or not history or history[-1]["code"]!="found"):
            return stop("need_order_id" if len(ids)!=1 else "unknown")
        if write and re.search(r"\b(не|можно|могу|условия|ли)\b",text.lower()):
            row=history[-1]
            code=eligibility(row,name)
            item.update(tool="consult",order=ids[0],code=code)
            if code=="eligible":
                label=f"Доступен возврат {row['amount']} ₽" if name=="refund" else "Можно получить сертификат"
                return finish(label+". Изменений нет.")
            return finish(reply(dict(code=code,date=row["certificate_date"]),text))
        if name=="find_orders" and ids:
            name="get_order"
        if name=="get_order" and not ids:
            return stop("need_order_id")
        oid=ids[0] if write else ids[min(len(history),len(ids)-1)] if name=="get_order" else ""
        row=execute(db,text,name,oid,confirm,basic)
        if lost and row["code"] in ("refund_done","issued"):
            row=dict(code="timeout")
        code=row["code"]
        item.update(tool=name,order=oid,code=code)
        if code=="sources":
            item["section"]=row["docs"][0]["section"]
        if code in ("refund_done","issued","timeout"):
            if code=="timeout":
                if basic:
                    return finish("Нет ответа на запрос. Проверьте статус.","unknown")
                row=dict(code="refund_done",amount=history[-1]["amount"]) if name=="refund" else dict(code="issued",date=today())
            ok=verify(db,text,oid,name,row.get("amount"))
            item["check"]="read_back"
            item["verified"]=ok
            if not ok:
                return finish("Не удалось проверить результат. Обратитесь в поддержку.","unknown")
            if lost:
                item["recovered"]=row["code"]
        history.append(row)
        if code!="found" or write:
            return finish(reply(row,text))
    return stop("limit")

def human(name,oid,amount):
    label=f"Возврат {amount} ₽" if name=="refund" else "Выдача сертификата"
    return input(f"{label} по {oid}. Для подтверждения введите да > ").strip().lower()=="да"

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=["local","llm","json"],default="json")
    mode=parser.parse_args().mode
    if mode in ("llm","json"):
        login()
    db=connect()
    print("Магазин онлайн-курсов. Для заказов укажите email в каждом сообщении. Пустая строка завершает чат.")
    while (text:=input("Вы > ").strip()):
        result=run_agent(text,db,human,mode)
        print("Магазин >",result["answer"])
    db.close()

if __name__=="__main__":
    main()
