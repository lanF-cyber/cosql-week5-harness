"""Verify the known-error overlay using the original CoSQL SQLite databases."""

import argparse
import csv
import hashlib
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from functools import lru_cache
from itertools import permutations
from pathlib import Path


EVIDENCE = Path(__file__).resolve().parent / "evidence"
READ_ACTIONS = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


def require(condition, description):
    if not condition:
        raise ValueError(f"核验失败：{description}")


def load(name):
    return json.loads((EVIDENCE / name).read_bytes())


def file_sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def json_cell(value):
    if isinstance(value, bytes):
        return {"sqlite_blob_hex": value.hex()}
    if isinstance(value, str) and any("\udc80" <= c <= "\udcff" for c in value):
        return {"sqlite_text_hex": value.encode("utf-8", "surrogateescape").hex()}
    return value


def table_sha(rows):
    content = json.dumps([[json_cell(cell) for cell in row] for row in rows],
                         ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(content.encode()).hexdigest()


def execute(path, sql):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as connection:
        connection.text_factory = lambda value: value.decode("utf-8", "surrogateescape")
        connection.execute("PRAGMA query_only=ON")
        connection.set_authorizer(lambda action, *_: sqlite3.SQLITE_OK if action in READ_ACTIONS else sqlite3.SQLITE_DENY)
        deadline = time.monotonic() + 30
        connection.set_progress_handler(lambda: int(time.monotonic() > deadline), 2000)
        cursor = connection.execute(sql)
        return [col[0] for col in cursor.description], cursor.fetchall()


def same_table(expected, actual, ordered):
    if len(actual) != len(expected):
        return False
    if not expected:
        return True
    width = len(expected[0])
    if len(actual[0]) != width:
        return False
    canonicalize = list if ordered else Counter
    wanted = canonicalize(expected)
    expected_columns = [set(col) for col in zip(*expected)]
    actual_columns = [set(col) for col in zip(*actual)]
    for order in permutations(range(width)):
        if any(expected_columns[i] != actual_columns[j] for i, j in enumerate(order)):
            continue
        if wanted == canonicalize(tuple(row[i] for i in order) for row in actual):
            return True
    return False


def normalized_reference(sql):
    return sql.replace("> =", ">=").replace("< =", "<=").replace("! =", "!=")


def verify(root):
    manifest = load("manifest.json")
    for name, sha in manifest["files"].items():
        require(file_sha(EVIDENCE / name) == sha, name)
    databases = {db: (root / db / f"{db}.sqlite").resolve(strict=True) for db in manifest["databases"]}
    for db, sha in manifest["databases"].items():
        require(file_sha(databases[db]) == sha, f"{db} 原库版本")
    report = load("repair-result.json")
    refs = load("references.json")
    bundle = load("candidates.json")
    with (EVIDENCE / "baseline.csv").open(encoding="utf-8-sig", newline="") as source:
        baseline = {r["题号"]: r for r in csv.DictReader(source) if r["条件"] == "plain"}
    misses = {qid for qid, row in baseline.items() if row["整表通过"] == "False"}
    require(set(refs) == set(baseline) and misses == set(bundle), "基线题目和候选覆盖范围")
    index = {item["题号"]: item for item in report["逐题替换证据"]}
    require(misses == set(index), "逐题合并覆盖范围")
    patched = {}
    replays = set()

    @lru_cache(maxsize=32)
    def table(db, sql):
        return execute(databases[db], sql)

    for qid in baseline:
        if qid not in misses:
            continue
        row, proof, case = baseline[qid], index[qid], bundle[qid]
        db = row["数据库"]
        bind = hashlib.sha256(json.dumps(case["user_prefix"], ensure_ascii=False,
                                        separators=(",", ":")).encode()).hexdigest()
        require(bind == proof["用户前缀SHA256"], f"{qid} 前文")
        require(case["user_prefix"][-1] == [qid, row["用户原问"], row["实际补充"]], f"{qid} 本轮问题")
        targets = [(table(db, normalized_reference(sql))[1], "order by" in sql.lower()) for sql in refs[qid]]
        expected_receipts = []
        for candidate in case["candidates"]:
            require(candidate["user_prefix"] == case["user_prefix"], f"{qid} 候选用户前文")
            sql, origin = candidate["sql"], candidate["origin"]
            cols, rows = table(db, sql)
            require(cols == candidate["columns"] and len(rows) == candidate["row_count"]
                    and table_sha(rows) == candidate["rows_sha256"], f"{qid} 历史交付")
            replays.add((qid, sql, candidate["rows_sha256"], tuple(cols), len(rows)))
            passed = any(same_table(expected, rows, ordered) for expected, ordered in targets)
            expected_receipts.append({**origin, "整表通过": passed})
            if passed and qid not in patched:
                patched[qid] = {**origin, "交付SQL": sql, "交付行数": len(rows), "交付整表SHA256": table_sha(rows)}
        require(expected_receipts == proof["同输入回执"] and patched.get(qid) == proof["替换"],
                f"{qid} 逐题合并")

    total = len(baseline)
    base = total - len(misses)
    specialized = sum(result["专项"] for result in patched.values())
    wrong = [qid for qid in baseline if qid in misses and qid not in patched]
    require((total, base, specialized, len(patched), len(wrong)) == (979, 903, 35, 56, 20), "汇总计数")
    require(wrong == report["合并其他历史回执后"]["其余失分"], "剩余失分")
    require(len(replays) == report["原库复放候选数"], "实际复放范围")
    print(f"原基线 {base}/{total}，专项替换后 {base + specialized}/{total}，"
          f"合并后 {base + len(patched)}/{total}，剩余失分 {len(wrong)}。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-root", required=True, type=Path, help="CoSQL 原始 database 目录")
    verify(parser.parse_args().database_root)
