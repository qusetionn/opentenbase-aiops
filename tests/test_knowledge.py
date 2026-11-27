"""快速验证知识库检索质量。"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / ".pywheels"))

from app import knowledge  # noqa: E402

print("知识库:", knowledge.meta()["count"], "条")
print("分类:", knowledge.meta()["categories"])

QUERIES = [
    "ERROR: (42P10) Unique index of distributed table must contain the distribution column",
    "分片表一插入数据连接就断了，日志里有 forward port 0",
    "psql: command not found",
    "查询很慢，索引没走，走了全表扫描",
    "排序的时候出现 Sort Disk 落盘",
    "gcc: fatal error: Killed signal terminated program cc1",
    "两个会话卡住了，怎么查锁",
    "SELECT DISTINCT 在分布式下很慢",
    "表上的索引太多了，怎么找没用的索引",
    "分区表建表报 syntax error at or near PARTITION",
    "value too long for type character varying",
    "函数里不能写 COMMIT 吗",
]

for q in QUERIES:
    print("\n" + "=" * 78)
    print("Q:", q)
    rs = knowledge.search(q, top_k=3)
    if not rs:
        print("  !! 无命中")
        continue
    for i, r in enumerate(rs, 1):
        c = r["case"]
        flag = " [报错码命中]" if r["code_hit"] else ""
        print(f"  {i}. [{r['score']:6.2f}]{flag} {c['id']} {c['title']}")
        print(f"      命中词: {', '.join(r['matched_terms'][:8])}")
