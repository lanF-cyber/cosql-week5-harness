"""Overlay verified historical CoSQL deliveries on a frozen baseline's misses."""

import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from clarification.adaptive_score import final
from formal_scope import ROOT, single_writer
from week4.protocol import database_path, digest, read, save
from week4.transport import fingerprint
from week5.bank import GRADES, OUT, STUDIES
from week5.scoring import evaluate
from 查题 import read_rows


BATCH = OUT / "aafbd0befd72"
SCORES = BATCH / "原库评分/全量"
REPORTS = ROOT / "reports"
STATUS = OUT.parent / "原库状态/结果.json"
STUDY_RESULTS = STUDIES.parent / "results/studies"

REPAIR_CONDITIONS = {
    "专项引用的存值历史对照": {"存值版", "答后补问"},
    "专项引用的续问版本对照": {"存值版"},
    "专项引用的查值工具对照": {"开"},
    "RSI 连续对话": {"v3"},
    "指代与范围筛查": {"候选基线", "隐式切换候选"},
    "历史失分题定向复测": {"v3"},
    "候选策略版本对照": {"v1", "v2", "v3"},
    "缺项与报表范围对照": {"缺项策略"},
}


def receipt_records(path, statement):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        return {qid: json.loads(record) for qid, record in connection.execute(statement)}


def project_path(path):
    return path.relative_to(ROOT.parent).as_posix()


def verify_inputs():
    summary = read(SCORES / "结果.json")
    signature = summary.pop("摘要SHA256")
    if fingerprint(summary) != signature or summary["批次"] != BATCH.name:
        raise ValueError("基线评分摘要不匹配")
    for name, checksum in summary["表格SHA256"].items():
        if digest(SCORES / name) != checksum:
            raise ValueError(f"基线逐题结果已发生变化：{name}")
    protocol = read(BATCH / "protocol.json")
    if (digest(OUT / "输入.json") != protocol["inputs"]
            or digest(GRADES / "参考.json") != summary["参考SHA256"]
            or fingerprint(protocol)[:12] != BATCH.name):
        raise ValueError("基线协议、题面或参考答案不匹配")
    if any(digest(database_path(db)) != sha for db, sha in protocol["databases"].items()):
        raise ValueError("原始 SQLite 数据库已发生变化")
    return summary


def baseline_prefixes(misses):
    records = receipt_records(BATCH / "state.sqlite3", "SELECT qid,record FROM turns WHERE arm='plain'")
    prefixes = {}
    for group in read(OUT / "输入.json").values():
        prefix = []
        for turn in group["turns"]:
            qid = turn["id"]
            messages = tuple(event["question"] for event in records[qid])
            first, *supplements = messages
            supplement = supplements[0] if supplements else ""
            prefix.append((qid, first, supplement))
            if qid in misses:
                old = misses[qid]
                if (len(supplements) > 1 or group["database"] != old["数据库"]
                        or (first, supplement) != (old["用户原问"], old["实际补充"])):
                    raise ValueError(f"{qid} 的基线用户输入与评分表不匹配")
                prefixes[qid] = tuple(prefix)
    return prefixes


def study_candidates(qid, database):
    path = STUDY_RESULTS / f"{qid}.json"
    if not path.is_file():
        return
    study = read(path)
    if (study["case"], study["database"], study["verified"], study["receipt_checked"]) != (qid, database, True, True):
        raise ValueError(f"{path} 的专项回执校验未通过")
    for run in study["deliveries"]:
        series, variant = run["series"], run["condition"]
        allowed = set(variant.split(" · ")) & REPAIR_CONDITIONS.get(series, set())
        selected = series == "RSI 历史引用" and variant.partition(" · ")[0].endswith("-selected")
        if not (allowed or selected) or run["action"] != "submit_answer" or not run["columns"]:
            continue
        prefix = tuple((t["id"], t["user"], t.get("follow") or "") for t in run["questions"])
        origin = {"专项": True, "来源": project_path(path), "实验": series, "条件": variant}
        receipt = {"accepted": True, "columns": run["columns"], "row_count": run["rows"],
                   "rows_sha256": run["table_sha256"]}
        yield prefix, run["sql"], receipt, origin


def archive_candidates(misses, prefixes):
    sources = [(source["批次"], Path(source["路径"])) for source in read(STATUS)["来源"]]
    sources += [("早期查值定向", REPORTS / "2026-11-22_cosql_adaptive_values"),
                ("先交付再补问", REPORTS / "2026-11-22_cosql_answer_first_v2")]
    for label, folder in sources:
        path = folder / "state.sqlite3"
        records = receipt_records(path, "SELECT id,record FROM turns")
        for qid in misses.keys() & records.keys():
            delivery = final(records[qid])
            receipt = delivery["receipt"]
            if delivery["tool"] != "submit_answer" or not receipt["accepted"]:
                continue
            prior = [records.get(turn_id) for turn_id, *_ in prefixes[qid]]
            if any(rec is None or rec["db"] != misses[qid]["数据库"] for rec in prior):
                continue
            prefix = tuple((rec["id"], rec["first"]["user"],
                            rec["follow"]["user"] if rec["follow"] else "") for rec in prior)
            receipt_hash = receipt.get("handle") or fingerprint(receipt["rows"])
            origin = {"专项": False, "来源": project_path(path), "实验": label}
            yield qid, (prefix, delivery["args"]["sql"], {**receipt, "rows_sha256": receipt_hash}, origin)


def merge_saved_answers(misses, refs):
    prefixes = baseline_prefixes(misses)
    matched = defaultdict(list)
    unanswered = Counter()
    accepted = {}
    replays = {}

    def verify(qid, candidate):
        prefix, sql, receipt, origin = candidate
        if prefix != prefixes[qid]:
            unanswered[qid] += 1
            return
        key = (qid, sql, receipt["rows_sha256"], tuple(receipt["columns"]), receipt["row_count"])
        if key not in replays:
            passed, _ = evaluate(misses[qid]["数据库"], sql, refs[qid], receipt)
            replays[key] = passed
        passed = replays[key]
        matched[qid].append({**origin, "整表通过": passed})
        if passed and qid not in accepted:
            accepted[qid] = {**origin, "交付SQL": sql, "交付行数": receipt["row_count"],
                             "交付整表SHA256": receipt["rows_sha256"]}

    for qid, row in misses.items():
        for candidate in study_candidates(qid, row["数据库"]):
            verify(qid, candidate)
    for qid, candidate in archive_candidates(misses, prefixes):
        verify(qid, candidate)

    return [{
        "题号": qid, "数据库": row["数据库"], "用户原问": row["用户原问"], "基线交付SQL": row["交付SQL"],
        "用户前缀SHA256": fingerprint(prefixes[qid]),
        "基线待复核": row["复核状态"], "替换": accepted.get(qid), "同输入回执": matched[qid],
        "不同用户输入的回执数": unanswered[qid],
    } for qid, row in misses.items()], len(replays)


def main():
    output = SCORES / "错题合并.json"
    with single_writer(SCORES):
        summary = verify_inputs()
        refs = read(GRADES / "参考.json")
        rows = [row for row in read_rows(SCORES / "逐题.csv") if row["条件"] == "plain"]
        misses = {row["题号"]: row for row in rows if row["整表通过"] == "False"}
        passed = sum(row["整表通过"] == "True" for row in rows)
        total = len(refs)
        if (len(rows) != total or {row["题号"] for row in rows} != refs.keys()
                or passed != summary["两组"]["plain"]["通过"] or passed + len(misses) != total):
            raise ValueError("全量基线与冻结题单不一致")
        checks, trials = merge_saved_answers(misses, refs)
        replaced = {item["题号"]: item["替换"] for item in checks if item["替换"]}
        specialized = sum(candidate["专项"] for candidate in replaced.values())
        still_wrong = [qid for qid in misses if qid not in replaced]
        report = {
            "基线": {"批次": BATCH.name, "条件": "plain", "计分题": total, "通过": passed, "失分": len(misses),
                   "逐题成绩来源": project_path(SCORES / "逐题.csv"), "逐题成绩SHA256": summary["表格SHA256"]["逐题.csv"],
                   "参考SHA256": summary["参考SHA256"]},
            "口径": "按已知失分题替换。回执须匹配同一原库和截至本轮的实际用户消息，包括补充。"
                    "旧回执的助手答复由其原运行产生。该成绩用于逐题回放。",
            "只用专项回执": {"替换": specialized, "通过": passed + specialized, "失分": len(misses) - specialized},
            "合并其他历史回执后": {"替换": len(replaced), "通过": passed + len(replaced), "失分": len(still_wrong),
                             "其余失分": still_wrong},
            "同输入且有SQL回执的原错题数": sum(bool(item["同输入回执"]) for item in checks),
            "原库复放候选数": trials, "模型请求": 0, "逐题替换证据": checks,
        }
        save(output, report)
    print(f"整表通过 {passed} → {passed + len(replaced)}/{total}，仍失分 {len(still_wrong)} 问，模型请求 0。")
    print(output)


if __name__ == "__main__":
    main()
