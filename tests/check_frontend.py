"""前端静态检查：JS 语法 + DOM id 引用一致性。

因为没法用浏览器肉眼看界面，这里用静态分析把最容易出问题的两类错误抓出来：
1. app.js 语法错误（会导致整个页面白屏）；
2. app.js 里 $('#xxx') / $$('#xxx') 引用的元素在 index.html 里不存在（运行时报 null 异常）。
"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
sys.stdout.reconfigure(encoding="utf-8")

ok = True

print("=" * 70)
print("1. app.js 语法检查（node --check）")
print("=" * 70)
r = subprocess.run(["node", "--check", str(WEB / "app.js")], capture_output=True, text=True)
if r.returncode == 0:
    print("  语法 OK")
else:
    ok = False
    print("  语法错误：")
    print("  " + (r.stderr or "")[:1500].replace("\n", "\n  "))

print()
print("=" * 70)
print("2. DOM id 引用一致性")
print("=" * 70)
html = (WEB / "index.html").read_text(encoding="utf-8")
js = (WEB / "app.js").read_text(encoding="utf-8")

html_ids = set(re.findall(r'\bid="([^"]+)"', html))
js_ids = set(re.findall(r"\$\$?\(\s*['\"]#([a-zA-Z0-9_-]+)['\"]", js))
js_ids |= set(re.findall(r"querySelector(?:All)?\(\s*['\"]#([a-zA-Z0-9_-]+)['\"]", js))
js_ids |= set(re.findall(r"getElementById\(\s*['\"]([a-zA-Z0-9_-]+)['\"]", js))

missing = sorted(js_ids - html_ids)
print(f"  index.html 里定义的 id: {len(html_ids)} 个")
print(f"  app.js 里引用的 id    : {len(js_ids)} 个")
if missing:
    ok = False
    print(f"  !! 有 {len(missing)} 个 id 在 HTML 里不存在：")
    for m in missing:
        print(f"     - #{m}")
else:
    print("  引用全部存在 OK")

unused = sorted(html_ids - js_ids - {"nav"})
if unused:
    print(f"  （HTML 有 {len(unused)} 个 id 未被 JS 直接引用，属正常：{', '.join(unused[:8])}{'...' if len(unused) > 8 else ''}）")

print()
print("=" * 70)
print("3. 前端调用的 API 路径 vs 后端已注册路由")
print("=" * 70)
main_py = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
backend = set(re.findall(r'@app\.(?:get|post)\(\s*["\']([^"\']+)["\']', main_py))
fe_paths = set(re.findall(r"['\"](/api/[a-zA-Z0-9_/{}.-]+)", js)) | set(
    re.findall(r"`(/api/[a-zA-Z0-9_/{}.?=&$-]+)`", js)
)
# 去掉查询串
fe_paths = {p.split("?")[0] for p in fe_paths}
# 后端有路径参数的，前端可能传具体值，这里只做存在性判断
def matches(p: str) -> bool:
    if p in backend:
        return True
    for b in backend:
        if "{" in b:
            pat = "^" + re.sub(r"\{[^}]+\}", r"[^/]+", b) + "$"
            if re.match(pat, p):
                return True
    return False

bad = sorted(p for p in fe_paths if not matches(p))
print(f"  后端路由 {len(backend)} 个；前端引用 {len(fe_paths)} 个")
if bad:
    ok = False
    print(f"  !! 前端调用了后端不存在的接口：")
    for b in bad:
        print(f"     - {b}")
else:
    print("  前端调用的接口全部存在 OK")

print()
print("=" * 70)
print("结论：" + ("全部通过" if ok else "存在问题，见上"))
print("=" * 70)
sys.exit(0 if ok else 1)
