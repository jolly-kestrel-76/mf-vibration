#!/usr/bin/env python3
"""Synthetic test cases mimicking the dev generator's structure, with
known truth, to check the classifier generalises to hidden cases."""
import json, math, os, random, subprocess, sys, time

BUILD = os.path.expanduser("~/workspace/makefun/builds/u-quick-pika-95-7579-"
                           "vibration-trend-classification-8b5c2a08")
KIT = os.path.expanduser("~/workspace/makefun/kits/u-quick-pika-95-7579-"
    "vibration-trend-classification-8b5c2a08/u-quick-pika-95-7579-"
    "vibration-trend-classification-8b5c2a08-kit")
CHECKER = os.path.join(KIT, "examples/reference/checker/main.ts")


def make_series(seed, base=1.0, floor_ratio=20.0, span=90.0, n=95,
                shape=None, onset=None, floor_p=0.25, gaps=(),
                glitch_p=0.01, transient_after=(), cycle=0.0,
                op_levels=None, burst_end=True):
    """shape: function(t) -> log-multiplier of the baseline (0 = flat).
    gaps: list of (t0, t1) with no readings at all.
    transient_after: list of times after which a decaying transient
    (1.4x over ~2 days) is added.
    Returns (timestamps, values)."""
    rnd = random.Random(seed)
    floor = base / floor_ratio
    t = []
    x = 0.0
    # step scales with span/n so a sparse series still covers the span
    # (the burst fills the end, so the generated readings cover span)
    step = span / float(max(1, n - 10 if burst_end else n))
    while len(t) < (n - 10 if burst_end else n):
        x += rnd.uniform(0.5, 1.5) * step
        if x > span - 1.0:
            break
        if any(a <= x <= b for a, b in gaps):
            continue
        t.append(round(x, 4))
    if burst_end:
        t += [round(span - 0.15 + 0.01 * k, 4) for k in range(10)]
    t = sorted(set(t))
    v = []
    for tt in t:
        if rnd.random() < floor_p:
            val = floor * math.exp(rnd.gauss(0, 0.3))
        else:
            lvl = base * math.exp(shape(tt) if shape else 0.0)
            if op_levels:
                # alternate between two operating levels in ~10d blocks
                lvl *= op_levels[int(tt // 10) % len(op_levels)]
            if cycle:
                lvl *= 1.0 + cycle * math.sin(2 * math.pi * tt / 7.0)
            val = lvl * math.exp(rnd.gauss(0, 0.06))
            if rnd.random() < glitch_p:
                val *= rnd.choice([6.0, 12.0, 0.15])
        for tr in transient_after:
            if tr <= tt <= tr + 2.5:
                val *= 1.0 + 0.45 * math.exp(-(tt - tr) / 0.8)
        v.append(round(val, 4))
    return t, v


def make_tail_case(seed, n_tail, amp, base=1.0):
    """Flat baseline on a fixed 1-day grid, with exactly n_tail
    elevated active readings at the very end (a rule-C case)."""
    rnd = random.Random(seed)
    t = [round(0.5 + k + rnd.uniform(-0.2, 0.2), 4) for k in range(89)]
    t = sorted(set(t))
    v = []
    for k, tt in enumerate(t):
        lvl = base * amp if k >= len(t) - n_tail else base
        v.append(round(lvl * math.exp(rnd.gauss(0, 0.06)), 4))
    return t, v


def run_case(name, t, v, exp_label, exp_onset):
    work = os.path.join(BUILD, "tests", "work")
    ind = os.path.join(work, "in")
    outd = os.path.join(work, "out")
    os.makedirs(ind, exist_ok=True)
    os.makedirs(outd, exist_ok=True)
    for f in os.listdir(ind):
        os.remove(os.path.join(ind, f))
    for f in os.listdir(outd):
        os.remove(os.path.join(outd, f))
    stem = "synth"
    with open(os.path.join(ind, stem + ".in"), "w") as fh:
        json.dump({"timestamps": t, "values": v}, fh)
    ref = {"label": exp_label, "onset_time": exp_onset}
    with open(os.path.join(work, "ref.out"), "w") as fh:
        json.dump(ref, fh)
    env = dict(os.environ, MAKEFUN_INPUT_DIR=ind, MAKEFUN_OUTPUT_DIR=outd)
    t0 = time.time()
    r = subprocess.run([sys.executable, os.path.join(BUILD, "main.py")],
                       env=env, capture_output=True, text=True)
    dt = time.time() - t0
    outp = os.path.join(outd, stem + ".out")
    got = json.load(open(outp)) if os.path.exists(outp) else None
    chk = subprocess.run(["node", CHECKER, os.path.join(ind, stem + ".in"),
                          os.path.join(work, "ref.out"), outp],
                         capture_output=True, text=True)
    ok = chk.returncode == 0
    print(f"{name:28s} {'PASS' if ok else 'FAIL'} got={got} exp={ref} "
          f"({dt*1000:.0f}ms)" + (f"  {chk.stderr.strip()}" if chk.stderr.strip() else "")
          + (f"  STDERR:{r.stderr.strip()[:200]}" if r.stderr.strip() else ""))
    return ok


def main():
    cases = []
    # --- sustained_rise variants ---
    cases.append(("rise_linear", *make_series(
        11, base=10.0, shape=lambda tt: 0.0 if tt < 40 else math.log(3) * (tt - 40) / 50),
        "sustained_rise", 40.0))
    cases.append(("rise_accel_fast", *make_series(
        12, base=10.0, shape=lambda tt: 0.0 if tt < 35 else math.log(6) * (
            0.09 + 0.91 * ((tt - 35) / 55) ** 1.6)),
        "sustained_rise", 35.0))
    cases.append(("rise_twostage", *make_series(
        13, base=10.0, shape=lambda tt: 0.0 if tt < 30 else (
            math.log(1.8) * (tt - 30) / 20 if tt < 50 else (
                math.log(1.8) if tt < 60 else
                math.log(1.8) + math.log(4 / 1.8) * (tt - 60) / 30))),
        "sustained_rise", 30.0))
    cases.append(("rise_slowing", *make_series(
        14, base=10.0, shape=lambda tt: 0.0 if tt < 25 else math.log(2.5) * (1 - math.exp(-3 * (tt - 25) / 65))),
        "sustained_rise", 25.0))
    cases.append(("rise_sparse", *make_series(
        15, base=5.0, n=30, shape=lambda tt: 0.0 if tt < 45 else math.log(4) * (tt - 45) / 45),
        "sustained_rise", 45.0))
    cases.append(("rise_with_transient", *make_series(
        16, base=8.0, shape=lambda tt: 0.0 if tt < 42 else math.log(5) * (tt - 42) / 48,
        transient_after=[20.0], gaps=[(18.0, 20.0)]),
        "sustained_rise", 42.0))
    cases.append(("rise_with_levels", *make_series(
        17, base=10.0, shape=lambda tt: 0.0 if tt < 38 else math.log(4) * (tt - 38) / 52,
        op_levels=[1.0, 1.25]),
        "sustained_rise", 38.0))
    # --- step_stable variants ---
    cases.append(("step_small", *make_series(
        21, base=1.0, shape=lambda tt: 0.0 if tt < 55 else math.log(1.26)),
        "step_stable", 55.0))
    cases.append(("step_big_ramp", *make_series(
        22, base=6.0, shape=lambda tt: 0.0 if tt < 50 else (
            math.log(27 / 6) * (tt - 50) / 1.5 if tt < 51.5 else math.log(27 / 6))),
        "step_stable", 50.75))
    cases.append(("step_across_gap", *make_series(
        23, base=2.0, shape=lambda tt: 0.0 if tt < 45 else math.log(3),
        gaps=[(40.0, 60.0)]),
        "step_stable", 52.5))
    cases.append(("step_ramp_4d", *make_series(
        24, base=1.0, shape=lambda tt: 0.0 if tt < 45 else (
            math.log(2.5) * (tt - 45) / 4 if tt < 49 else math.log(2.5))),
        "step_stable", 47.0))
    cases.append(("step_overshoot", *make_series(
        25, base=3.0, shape=lambda tt: 0.0 if tt < 50 else (
            math.log(3.5) if tt < 52 else (
                math.log(3.5) - math.log(3.5 / 2.6) * (tt - 52) / 6 if tt < 58
                else math.log(2.6)))),
        "step_stable", 50.0))
    cases.append(("step_with_glitches", *make_series(
        26, base=1.0, glitch_p=0.05,
        shape=lambda tt: 0.0 if tt < 48 else math.log(2.2)),
        "step_stable", 48.0))
    cases.append(("step_with_levels", *make_series(
        27, base=4.0, shape=lambda tt: 0.0 if tt < 52 else math.log(2.0),
        op_levels=[1.0, 1.2]),
        "step_stable", 52.0))
    # --- spike_recovery variants ---
    def spike_shape(tt, on=40.0, peak=3.0, rise=4.0, fall=12.0):
        if tt < on:
            return 0.0
        if tt < on + rise:
            return math.log(peak) * (tt - on) / rise
        if tt < on + rise + fall:
            return math.log(peak) * (1 - (tt - on - rise) / fall)
        return 0.0
    cases.append(("spike_basic", *make_series(
        31, base=1.0, shape=lambda tt: spike_shape(tt, 40.0, 3.0, 4.0, 12.0)),
        "spike_recovery", 40.0))
    cases.append(("spike_gap_after", *make_series(
        32, base=0.25, floor_ratio=3.6, floor_p=0.0,
        shape=lambda tt: spike_shape(tt, 39.0, 2.8, 3.0, 4.0),
        gaps=[(43.0, 83.0)]),
        "spike_recovery", 39.0))
    cases.append(("spike_small", *make_series(
        33, base=2.0, shape=lambda tt: spike_shape(tt, 45.0, 1.8, 3.0, 10.0)),
        "spike_recovery", 45.0))
    cases.append(("spike_cycle", *make_series(
        34, base=1.0, cycle=0.12,
        shape=lambda tt: spike_shape(tt, 42.0, 2.5, 4.0, 12.0)),
        "spike_recovery", 42.0))
    # --- no_change variants ---
    cases.append(("flat", *make_series(41, base=1.0), "no_change", None))
    cases.append(("drift_10pct", *make_series(
        42, base=15.0, shape=lambda tt: math.log(1.11) * tt / 90),
        "no_change", None))
    cases.append(("flat_transients", *make_series(
        43, base=1.0, transient_after=[4.0, 30.0], gaps=[(28.0, 30.0), (11.0, 30.0)]),
        "no_change", None))
    cases.append(("flat_levels", *make_series(
        44, base=0.38, floor_ratio=12.0, op_levels=[1.0, 1.3]),
        "no_change", None))
    cases.append(("flat_big_gap", *make_series(
        45, base=15.0, gaps=[(14.0, 84.0)]),
        "no_change", None))
    cases.append(("flat_glitches", *make_series(
        46, base=1.0, glitch_p=0.06), "no_change", None))
    cases.append(("flat_cycle", *make_series(
        47, base=1.0, cycle=0.15), "no_change", None))
    cases.append(("flat_sparse", *make_series(
        48, base=2.0, n=30), "no_change", None))
    # --- insufficient_data variants ---
    t, v = make_series(51, base=1.0, n=10)
    cases.append(("insuff_A_few", t, v, "insufficient_data", None))
    t, v = make_series(52, base=1.0, span=8.0, n=30)
    cases.append(("insuff_B_short_span", t, v, "insufficient_data", None))
    cases.append(("insuff_C_tail3", *make_tail_case(53, 3, 2.5),
                    "insufficient_data", None))
    cases.append(("insuff_C_tail5", *make_tail_case(54, 5, 2.0),
                    "insufficient_data", None))
    # tail with 2 elevated readings only
    cases.append(("insuff_C_tail2", *make_tail_case(55, 2, 3.0),
                    "insufficient_data", None))

    passed = 0
    for name, t, v, lab, on in cases:
        passed += run_case(name, t, v, lab, on)
    print(f"\nSynthetic score: {passed}/{len(cases)}")


if __name__ == "__main__":
    main()
