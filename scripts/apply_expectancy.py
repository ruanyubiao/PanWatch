"""用 E×10 新口径的结果做收尾：导出 → 筛 → 删 → 去重 → 改名 → 写分。

用法：
    python apply_expectancy.py /opt/PanWatch/data/preset_scores_e.jsonl          # 只看，不动库
    python apply_expectancy.py /opt/PanWatch/data/preset_scores_e.jsonl --apply  # 真删/改名/写分

筛选：胜率 p ≥ 60%、样本 n ≥ 300、期望 E > 0（三条全过才留）。
"""
import io
import json
import os
import re
import sys
from datetime import datetime

sys.path.insert(0, "/opt/PanWatch/app")
for line in io.open("/opt/stock/.env", encoding="utf-8"):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

from src.modules.market.fork_screen import presets as preset_api  # noqa: E402

P_MIN = 0.60
N_MIN = 300
BACKUP_DIR = "/opt/PanWatch/data/backups/presets"


def canon(request):
    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in sorted(node.items()) if k != "id"}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    payload = request
    if isinstance(payload, bytes):
        payload = payload.decode()
    if isinstance(payload, str):
        payload = json.loads(payload)
    return json.dumps(strip(payload), sort_keys=True, ensure_ascii=False)


def main() -> int:
    path = sys.argv[1]
    apply = "--apply" in sys.argv

    results = {}
    for line in io.open(path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        results[row["name"]] = row  # 同名后写的覆盖前面的

    rows = preset_api.list_all()
    by_name = {str(r["name"]): r for r in rows}

    missing = [n for n in by_name if n not in results]
    print(f"库里 {len(by_name)} 条，有评分 {len(results)} 条，未评分 {len(missing)}: {missing}")

    keep, drop = [], []
    for name, rec in by_name.items():
        res = results.get(name)
        if res is None:
            drop.append((name, "无评分", None, None, None))
            continue
        p = res.get("win_rate")
        n = res.get("resolved") or 0
        e = res.get("expectancy")
        if p is None or e is None:
            drop.append((name, "算不出", p, n, e))
        elif p < P_MIN:
            drop.append((name, f"胜率 {p * 100:.1f}% < 60%", p, n, e))
        elif n < N_MIN:
            drop.append((name, f"样本 {n} < 300", p, n, e))
        elif e <= 0:
            drop.append((name, f"期望 {e * 100:+.2f}% ≤ 0", p, n, e))
        else:
            keep.append((name, res))

    # 同一套规则被反复保存时只留一条（名字最短的那条），其余按重复删
    groups = {}
    for name, res in keep:
        groups.setdefault(canon(by_name[name]["request"]), []).append(name)
    survivors, dupes = [], []
    for key, names in groups.items():
        names.sort(key=lambda x: (len(x), x))
        survivors.append(names[0])
        dupes.extend((n, f"与 {names[0]} 规则相同") for n in names[1:])

    print(f"\n=== 通过（{len(survivors)} 条，去重前 {len(keep)}）===")
    for name in sorted(survivors, key=lambda n: -results[n]["expectancy"]):
        r = results[name]
        print(f"{name}\tp={r['win_rate'] * 100:.1f}%\tW={r['avg_win'] * 100:.2f}%\t"
              f"L={r['avg_loss'] * 100:.2f}%\tE={r['expectancy'] * 100:+.2f}%\t"
              f"分={r['score']}\tn={r['resolved']}")
    print(f"\n=== 淘汰（{len(drop) + len(dupes)} 条）===")
    for name, why, p, n, e in drop:
        print(f"{name}\t{why}")
    for name, why in dupes:
        print(f"{name}\t{why}")

    if not apply:
        print("\n（只读模式，未改库；加 --apply 才删/改名/写分）")
        return 0

    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    full = os.path.join(BACKUP_DIR, f"presets_predel_{stamp}.json")
    with io.open(full, "w", encoding="utf-8") as handle:
        json.dump({"exported_at": stamp, "scope": "删除前全量（E×10 口径）",
                   "items": rows}, handle, ensure_ascii=False, indent=1, default=str)
    print(f"\n备份全量 → {full}（{os.path.getsize(full)} 字节，{len(rows)} 条）")

    deleted = [name for name, *_ in drop] + [name for name, _ in dupes]
    gone = os.path.join(BACKUP_DIR, f"presets_deleted_{stamp}.json")
    with io.open(gone, "w", encoding="utf-8") as handle:
        json.dump({"exported_at": stamp, "scope": "本次删除（E×10 口径未通过）",
                   "items": [by_name[n] for n in deleted]}, handle,
                  ensure_ascii=False, indent=1, default=str)
    print(f"备份被删 → {gone}（{len(deleted)} 条）")

    for name in deleted:
        preset_api.delete(name)
    print(f"已删 {len(deleted)} 条")

    renamed = []
    for name in survivors:
        r = results[name]
        target = preset_api.strip_score_suffix(name)
        if target != name and preset_api.exists(target) and target not in survivors:
            preset_api.delete(target)  # 旧的无后缀同规则残留
        if target != name:
            preset_api.rename(name, target)
            renamed.append((name, target))
        preset_api.set_score(target, r["score"], round(r["win_rate"] * 100, 1))
    print(f"已改名 {len(renamed)} 条，已写分 {len(survivors)} 条")
    for old, new in renamed:
        print(f"  {old} → {new}")

    left = preset_api.list_all()
    print(f"\n库里现在 {len(left)} 条：")
    for row in left:
        print(f"  {row['name']}\tscore={row['score']}\tprob={row.get('prob')}\t{row.get('score_at')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
