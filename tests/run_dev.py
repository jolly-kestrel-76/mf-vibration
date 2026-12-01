#!/usr/bin/env python3
"""Run main.py on the dev examples (or synthetic cases) and score them
with the kit's reference checker."""
import json, os, subprocess, sys, time

KIT = os.path.expanduser("~/workspace/makefun/kits/u-quick-pika-95-7579-"
    "vibration-trend-classification-8b5c2a08/u-quick-pika-95-7579-"
    "vibration-trend-classification-8b5c2a08-kit")
BUILD = os.path.expanduser("~/workspace/makefun/builds/u-quick-pika-95-7579-"
    "vibration-trend-classification-8b5c2a08")
CHECKER = os.path.join(KIT, "examples/reference/checker/main.ts")

def run_case(in_path, ref_path, work):
    ind = os.path.join(work, "in")
    outd = os.path.join(work, "out")
    os.makedirs(ind, exist_ok=True)
    os.makedirs(outd, exist_ok=True)
    for f in os.listdir(ind):
        os.remove(os.path.join(ind, f))
    for f in os.listdir(outd):
        os.remove(os.path.join(outd, f))
    stem = os.path.basename(in_path)[:-3]
    import shutil
    shutil.copy(in_path, os.path.join(ind, stem + ".in"))
    env = dict(os.environ, MAKEFUN_INPUT_DIR=ind, MAKEFUN_OUTPUT_DIR=outd)
    t0 = time.time()
    r = subprocess.run([sys.executable, os.path.join(BUILD, "main.py")],
                       env=env, capture_output=True, text=True)
    dt = time.time() - t0
    outp = os.path.join(outd, stem + ".out")
    got = None
    if os.path.exists(outp):
        got = json.load(open(outp))
    chk = subprocess.run(["node", CHECKER, in_path, ref_path, outp],
                         capture_output=True, text=True)
    ok = chk.returncode == 0
    exp = json.load(open(ref_path)) if ref_path else None
    return ok, got, exp, dt, chk.stderr.strip(), r.stderr.strip()

def main():
    work = os.path.join(BUILD, "tests", "work")
    os.makedirs(work, exist_ok=True)
    total = 0
    passed = 0
    for i in range(1, 9):
        cid = f"dev-{i}"
        inp = os.path.join(KIT, "examples/input", cid + ".in")
        ref = os.path.join(KIT, "examples/reference", cid + ".out")
        ok, got, exp, dt, cerr, rerr = run_case(inp, ref, work)
        total += 1
        passed += 1 if ok else 0
        mark = "PASS" if ok else "FAIL"
        print(f"{cid}: {mark}  got={got} exp={exp} ({dt*1000:.0f}ms)"
              + (f"  checker: {cerr}" if cerr else "")
              + (f"  stderr: {rerr}" if rerr else ""))
    print(f"\nDev score: {passed}/{total}")

if __name__ == "__main__":
    main()
