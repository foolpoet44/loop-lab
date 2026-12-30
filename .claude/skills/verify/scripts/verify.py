"""원장 → 판정 → 카드 전 구간 검증. 종료 코드: 0 통과, 1 실패, 2 사람 확인 필요."""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
PII = {
    "이메일": r"[\w.+-]+@[\w-]+\.[\w.-]+",
    "휴대전화": r"(?<!\d)01[016789][-. ]?\d{3,4}[-. ]?\d{4}(?!\d)",
    "주민등록번호": r"(?<!\d)\d{6}-[1-4]\d{6}(?!\d)",
}
fails, asks = [], []


def report(ok, name, detail="", ask=False):
    if not ok:
        (asks if ask else fails).append(name)
    mark = "통과" if ok else ("확인" if ask else "실패")
    print(f"[{mark}] {name}" + (f": {detail}" if detail and not ok else ""))


def run(root, *args):
    r = subprocess.run([sys.executable, *map(str, args)], cwd=root,
                       capture_output=True, text=True, encoding="utf-8",
                       env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return r.returncode, (r.stdout + r.stderr).strip()


def tracked_text(root):
    """커밋됐거나 커밋될 수 있는 파일(무시 파일 제외)의 텍스트."""
    r = subprocess.run(["git", "ls-files", "-z", "-co", "--exclude-standard"],
                       cwd=root, capture_output=True, check=True)
    for name in filter(None, r.stdout.decode("utf-8").split("\0")):
        p = root / name
        if p.is_file():
            yield name, p.read_text(encoding="utf-8", errors="ignore")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--page", help="눈으로 볼 카드 페이지를 저장할 경로")
    a = ap.parse_args()
    root = Path(a.root).resolve()
    ledger = root / "data" / "ledger"

    # 1. 기존 단위 테스트
    tests = sorted((root / "tests").glob("test_*.py"))
    bad = [t.name for t in tests if run(root, t)[0] != 0]
    report(bool(tests) and not bad, f"단위 테스트 {len(tests)}종", ", ".join(bad) or "테스트 없음")

    with tempfile.TemporaryDirectory() as tmp:
        out, page = Path(tmp) / "verdicts", Path(tmp) / "index.html"

        # 2. 전 구간 실행
        for label, args in (("판정 실행", ("scripts/judge.py", ledger, out)),
                            ("카드 생성", ("scripts/build_site.py", out, page))):
            code, log = run(root, *args)
            report(code == 0, label, log[-600:])
            if code:
                return finish()
        rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(ledger.glob("*.json"))]
        verdicts = {v["id"]: v for v in
                    (json.loads(p.read_text(encoding="utf-8")) for p in out.glob("*.json"))}
        text = page.read_text(encoding="utf-8")
        if a.page:
            shutil.copy(page, a.page)

    # 3. 연결: 행 = 판정 = 카드
    ids = Counter(r["id"] for r in rows)
    dup = [i for i, n in ids.items() if n > 1]
    report(not dup, "원장 ID 중복 없음", ", ".join(dup))
    cards = {}
    for c in re.findall(r'<article class="card">.*?</article>', text, re.S):
        m = re.search(r"WL-\d{4}", c)
        b = re.search(r'<div class="badge ([\w-]+)">(.*?)</div>', c)
        cards[m.group() if m else "?"] = (b.group(1), html.unescape(b.group(2))) if b else ("", "")
    report(set(ids) == set(verdicts) == set(cards), "행·판정·카드가 모두 이어짐",
           f"행 {sorted(ids)} / 판정 {sorted(verdicts)} / 카드 {sorted(cards)}")
    wrong = [i for i, v in verdicts.items()
             if cards.get(i, ("", ""))[1] != v["verdict"] or cards[i][0] in ("", "v-none")]
    report(not wrong, "카드 배지가 판정과 같고 색이 지정됨", ", ".join(wrong))
    none = [i for i, v in verdicts.items() if not v["rule_id"]]
    report(not none, "규칙에 걸리지 않은 행 없음", ", ".join(none))

    # 4. 합의한 기대 판정
    exp = json.loads((SKILL / "expected.json").read_text(encoding="utf-8"))
    diff = [f"{i} 기대 {exp[i]['verdict']}({exp[i]['rule_id']}) → 실제 {v['verdict']}({v['rule_id']})"
            for i, v in sorted(verdicts.items())
            if i in exp and (v["verdict"], v["rule_id"]) != (exp[i]["verdict"], exp[i]["rule_id"])]
    report(not diff, "기대 판정과 일치", "; ".join(diff))
    gone = sorted(set(exp) - set(verdicts))
    report(not gone, "기대 판정의 행이 원장에 있음", ", ".join(gone))
    new = [f"{i} {verdicts[i]['verdict']}" for i in sorted(set(verdicts) - set(exp))]
    report(not new, "모든 행에 합의한 기대 판정이 있음", ", ".join(new), ask=True)
    draft = [r["id"] for r in rows if r["tags"]["status"] != "확인"]
    report(not draft, "태그가 사람 손으로 확정됨", ", ".join(draft), ask=True)

    # 5. 공개해도 되는가 (찾은 값은 출력하지 않는다)
    files = [*tracked_text(root), ("(카드 페이지)", text)]
    hits = {f"{n} {k}" for n, t in files for k, p in PII.items() if re.search(p, t)}
    report(not hits, "이메일·전화·주민번호 패턴 없음", ", ".join(sorted(hits)))
    deny = os.environ.get("VERIFY_DENYLIST")
    path = Path(deny).expanduser() if deny else None
    words = [w.strip().lower() for w in path.read_text(encoding="utf-8-sig").splitlines()
             if w.strip()] if path and path.is_file() else []
    if words:
        found = sorted({n for n, t in files if any(w in t.lower() for w in words)})
        report(not found, "금칙어 없음", ", ".join(found))
    else:
        report(False, "금칙어 검사", "VERIFY_DENYLIST 파일이 없거나 비어 있어 검사하지 못함", ask=True)

    # 6. 이전 실행의 찌꺼기
    old = root / "out" / "verdicts"
    stale = sorted(p.name for p in old.glob("*.json") if p.stem not in ids) if old.is_dir() else []
    report(not stale, "out/에 지난 판정이 남지 않음", ", ".join(stale))
    return finish()


def finish():
    code = 1 if fails else 2 if asks else 0
    print(f"\n결과: {['통과', '실패', '사람 확인 필요'][code]} (실패 {len(fails)}, 확인 {len(asks)})")
    return code


if __name__ == "__main__":
    sys.exit(main())
