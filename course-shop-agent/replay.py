import json
from unittest.mock import patch
from evaluate import cases, trial
from store import root

def replay():
    items={c["id"]:c for c in cases()}
    rows=list(map(json.loads,(root()/"runs/json.jsonl").read_text(encoding="utf-8").splitlines()))
    pairs={(r["id"],r["repeat"]) for r in rows}
    if len(pairs)!=len(rows) or pairs!={(key,i) for key in items for i in range(1,4)}:
        raise ValueError("Есть дубли или пропущенные попытки")
    for row in rows:
        actions=[(step["choice"],step["tokens"]) for step in row["trace"]]
        with patch("agent.remote",side_effect=actions):
            result=trial(items[row["id"]],"json")
        fields=["answer","tokens","approvals","checks","status","steps","ok"]
        if any(result[key]!=row[key] for key in fields):
            raise ValueError((row["id"],row["repeat"]))
    print(f"Результаты совпали для {len(rows)} прогонов")

if __name__=="__main__":
    replay()
