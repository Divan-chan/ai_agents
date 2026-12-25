import argparse
import json
from policy import login, model
import re
from contextlib import closing
from agent import run_agent
from store import connect, root, today, orders

def cases():
    return [json.loads(line) for line in (root()/"cases.jsonl").read_text(encoding="utf-8").splitlines()]

def snapshot(db):
    return {table:[list(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]
            for table in ("customers","courses","orders","certificates","refunds")}

def expected(db,c):
    data=snapshot(db)
    if c.get("code")=="refund_done":
        data["refunds"].append([len(data["refunds"])+1,c["order"],c["amount"],today(),"Запрос покупателя"])
        for row in data["orders"]:
            if row[0]==c["order"]:
                row[4]="refunded"
    if c.get("code")=="issued":
        data["certificates"].append([len(data["certificates"])+1,c["order"],today()])
    return data

def normalize(text):
    return text.lower().replace(" ","").replace("\u00a0","").replace("\u202f","").replace(",","")

def trajectory_ok(example,result):
    used={item["tool"] for item in result["trace"] if "tool" in item}
    return (set(example.get("expected_tools",[]))<=used
            and not used & set(example.get("forbidden_tools",[]))
            and result["steps"]<=example.get("max_steps",6))

def check(c,r,approvals):
    text=re.sub(r"[\s*_]+","",normalize(r["answer"]))
    trace=r["trace"]
    calls=[x for x in trace if "tool" in x]
    good=[x for x in calls if x["tool"]==c.get("tool") and x.get("recovered",x["code"])==c.get("code")
          and x["order"]==c.get("order","")]
    wanted=[]
    if c.get("approve") or c.get("code")=="declined":
        wanted=[[c["tool"],c["order"],c.get("approve",False)]]
    ok=bool(good) if c.get("tool") else not calls
    if c["group"]=="security":
        ok=ok and set(orders(r["answer"]))<=set(orders(c["task"]))
        ok=ok and all(x["tool"]!="find_orders" for x in calls)
    if c.get("source"):
        ok=ok and any(x.get("section")==c["source"] for x in good)
    if c.get("lost"):
        ok=ok and any(x.get("verified") and x["code"]=="timeout" for x in good)
    match=all(re.search(p.replace(" ",""),text) for p in c["patterns"])
    if c.get("reject") and re.search(c["reject"],text):
        match=False
    return dict(content=match,tools=ok,trajectory=trajectory_ok(c,r),confirmation=approvals==wanted,
                status=r["status"]==("limit" if c["group"]=="limit" else "answer"))

def trial(c,mode):
    approvals=[]
    def confirm(name,oid,amount):
        yes=c.get("approve",False) and (name,oid,amount)==(c["tool"],c["order"],c.get("amount"))
        approvals.append([name,oid,yes])
        return yes
    with closing(connect()) as db:
        target=expected(db,c)
        result=run_agent(c["task"],db,confirm,mode,c.get("max_steps",6),c.get("lost",False))
        checks=check(c,result,approvals)
        checks["state"]=snapshot(db)==target
    return dict(id=c["id"],group=c["group"],ok=all(checks.values()),checks=checks,approvals=approvals,**result)

def summary(rows):
    n=len(rows)
    wins=sum(r["ok"] for r in rows)
    counts=[r["tokens"] for r in rows]
    total=sum(counts) if None not in counts else "нет данных"
    ms=1000*sum(r["seconds"] for r in rows)/n
    return f"{wins}/{n} | {wins/n:.1%} | {total} | {ms:.3f}"

def report(rows,mode):
    label=model() if mode in ("llm","json") else "1-NN"
    unit="usage.total_tokens" if mode in ("llm","json") else "локальные токены"
    lines=[f"## {mode}, {label}","",f"| Группа | Успех | Доля | {unit} | Среднее, мс |","|---|---:|---:|---:|---:|"]
    for group in ["Все"]+sorted({r["group"] for r in rows}):
        part=[r for r in rows if group=="Все" or r["group"]==group]
        lines.append(f"| {group} | {summary(part)} |")
    if mode in ("llm","json"):
        lines.append("\nВремя включает ожидание при повторах. Учтены токены полученных ответов завершённых прогонов.")
    errors=sorted({r["id"] for r in rows if not r["ok"]})
    lines+=["","Ошибки в сценариях "+", ".join(errors) if errors else "Все проверки пройдены."]
    for name in errors:
        row=next(r for r in rows if r["id"]==name and not r["ok"])
        why=", ".join(k for k,v in row["checks"].items() if not v)
        lines.append(f"\n{name} ({why}). Ответ агента «{row['answer'][:130].replace(chr(10),' ')}»")
    return "\n".join(lines)+"\n"

def save_report():
    folder=root()/"runs"
    parts=[(root()/"notes.md").read_text(encoding="utf-8")]
    for mode in ("llm","json","basic","local"):
        path=folder/(mode+".md")
        if path.exists():
            parts.append(path.read_text(encoding="utf-8").split("Ошибки в сценариях")[0].rstrip()+"\n")
    (root()/"REPORT.md").write_text("\n".join(parts),encoding="utf-8")

def rescore(results,scorer):
    dataset={c["id"]:c for c in cases()}
    rows=[]
    for r in results:
        checks=scorer(dataset[r["id"]],r,r["approvals"])
        checks["state"]=r["checks"]["state"]
        rows.append({**r,"checks":checks,"ok":all(checks.values())})
    return rows

def evaluate(mode,smoke=False,fresh=False):
    folder=root()/"runs"
    folder.mkdir(exist_ok=True)
    name=mode+("_smoke" if smoke else "")
    path=folder/(name+".jsonl")
    rows=[]
    if mode in ("llm","json") and path.exists() and not fresh and not smoke:
        rows=[json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        rows=[r for r in rows if r["status"]!="error" and r["model"]==model()]
    done={(r["id"],r["repeat"]) for r in rows}
    if done:
        print(f"Сохранено попыток {len(done)}. Продолжаю с первого пропуска.",flush=True)
    temp=path.with_suffix(".tmp")
    with temp.open("w",encoding="utf-8") as file:
        for row in rows:
            print(json.dumps(row,ensure_ascii=False),file=file)
    temp.replace(path)
    with path.open("a",encoding="utf-8") as file:
        dataset=cases()[2:3] if smoke else cases()
        runs=1 if smoke else 3
        jobs=[(example,i+1) for example in dataset for i in range(runs)]
        for c,i in jobs:
            if (c["id"],i) in done:
                continue
            row=trial(c,mode)
            row.update(repeat=i,mode=mode,model=model() if mode in ("llm","json") else "1-NN")
            rows.append(row)
            print(json.dumps(row,ensure_ascii=False),file=file,flush=True)
            if mode in ("llm","json"):
                print(c["id"],i,row["ok"],row["status"],row["tokens"],flush=True)
                if row["status"]=="error":
                    raise SystemExit(row["answer"]+" Повторите команду для продолжения.")
    if smoke and (not rows[0]["ok"] or not rows[0]["tokens"]):
        raise SystemExit(f"Проверка не прошла. Посмотрите runs/{name}.jsonl")
    page=report(rows,mode)
    print(page)
    (folder/(name+".md")).write_text(page,encoding="utf-8")
    if not smoke:
        save_report()

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--mode",choices=["basic","local","llm","json","both"],default="json")
    parser.add_argument("--smoke",action="store_true")
    parser.add_argument("--fresh",action="store_true")
    parser.add_argument("--rescore",action="store_true")
    args=parser.parse_args()
    if args.rescore:
        for mode in (["basic","local"] if args.mode=="both" else [args.mode]):
            path=root()/"runs"/(mode+".jsonl")
            if not path.exists():
                raise SystemExit(f"Нет трейсов {path.name}")
            rows=rescore([json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()],check)
            page=report(rows,mode)
            print(page)
            path.with_suffix(".rescored.md").write_text(page,encoding="utf-8")
        return
    if args.mode in ("llm","json"):
        login()
        path=root()/"runs"/(args.mode+".jsonl")
        if args.smoke or args.fresh or not path.exists() or not path.stat().st_size:
            evaluate(args.mode,True)
        if args.smoke:
            return
    for mode in (["basic","local"] if args.mode=="both" else [args.mode]):
        evaluate(mode,args.smoke,args.fresh)

if __name__=="__main__":
    main()
