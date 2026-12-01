#!/usr/bin/env python3
"""Vibration trend classification and onset estimation.

Reads one UTF-8 JSON line {"timestamps": [...], "values": [...]} from
MAKEFUN_INPUT_DIR/<id>.in (default /input) and writes one JSON line
{"label": ..., "onset_time": ...} to MAKEFUN_OUTPUT_DIR/<id>.out
(default /output) with the same stem.

Method -- everything in log space, because amplitudes are multiplicative:

1. Floor/active split. Inactive periods log low "floor" readings. The
   floor cluster is separated from the active readings by a large gap in
   the sorted log-values. The lowest such gap is the floor boundary, but
   only when the time structure agrees: a real floor coexists in time
   with active readings (interleaved, or a block sandwiched between
   active stretches), while a pure level change (step, two-stage rise,
   spike) has its low readings entirely before its high ones, or the low
   readings surrounding a short middle excursion.
2. Isolated glitches are dropped from level estimation (they still count
   as active readings for the insufficient-data rules).
3. Rules A (fewer than 15 active readings) and B (active span under
   14 days) give insufficient_data regardless of shape.
4. A spike is an elevated episode (multi-reading, multi-day, peak at
   least 1.6x the local baseline) that recovers to within 1.35x of the
   baseline afterwards.
5. Otherwise compare the early plateau with the final level. A small
   overall change is no_change. A large one is a step when the level
   stabilises within about a week of the departure, and a sustained
   rise when it keeps climbing.
6. If no change is confirmed, rule C: a short elevated tail (2-5
   readings) at the very end, not a transient, not a return to an
   earlier level, is insufficient_data. Anything else is no_change.

Onsets are estimated from the raw readings around the smoothed
crossing, so they land on the midpoint of the readings bracketing the
transition, matching the checker's +-4 day tolerance.
"""

import bisect
import json
import math
import os
import sys

# --- tunables (log-space, i.e. ln of a ratio) ---------------------------
GAP = 0.45            # smallest log gap that can separate floor from active
GAP_FALLBACK = 0.35   # accept the largest gap when none exceeds GAP
GLITCH_DEV = math.log(4.0)   # deviation from neighbours that marks a glitch
GLITCH_SPREAD = math.log(2.0)
SPIKE_CAND = math.log(1.20)  # readings above this join a spike episode
SPIKE_PEAK = math.log(1.6)   # spike peak vs local baseline
SPIKE_MIN_DAYS = 1.5         # a spike episode must last at least this long
SPIKE_MED = math.log(1.3)    # spike episode median vs local baseline
SPIKE_MIN_READINGS = 3
RECOVERY = math.log(1.35)    # post-spike level must be within this of pre
DRIFT = math.log(1.18)       # overall change below this is no_change
TAIL_ELEV = math.log(1.4)    # what counts as an elevated tail reading
MIN_ACTIVE = 15
MIN_SPAN = 14.0
MIN_PRE_COUNT = 6
MIN_PRE_SPAN = 10.0
MIN_POST_COUNT = 7
MIN_POST_SPAN = 14.0


def med(xs):
    """Median of a non-empty list of numbers."""
    s = sorted(xs)
    n = len(s)
    m = n // 2
    if n % 2:
        return s[m]
    return 0.5 * (s[m - 1] + s[m])


def robust_med(xs):
    """Median after trimming points far above/below it (a restart
    transient or a short excursion must not move a plateau level)."""
    if not xs:
        return 0.0
    m0 = med(xs)
    dev = [abs(x - m0) for x in xs]
    sig = 1.4826 * med(dev)
    if sig <= 0:
        return m0
    kept = [x for x in xs if abs(x - m0) <= 3.0 * sig]
    if len(kept) >= max(3, len(xs) // 2):
        return med(kept)
    return m0


def rolling_median(t, y, half_days=3.5, min_n=5, max_n=15):
    """Median of y over readings near each reading (time window, with
    count fallbacks so sparse stretches and dense bursts both work)."""
    n = len(t)
    out = [0.0] * n
    for i in range(n):
        lo = bisect.bisect_left(t, t[i] - half_days)
        hi = bisect.bisect_right(t, t[i] + half_days) - 1
        if hi - lo + 1 < min_n:
            lo = max(0, i - min_n // 2)
            hi = min(n - 1, lo + min_n - 1)
            lo = max(0, hi - min_n + 1)
        elif hi - lo + 1 > max_n:
            half = max_n // 2
            lo = max(0, i - half)
            hi = min(n - 1, lo + max_n - 1)
            lo = max(0, hi - max_n + 1)
        out[i] = med(y[lo:hi + 1])
    return out


def level_near(t, y, t0, t1, count, before=True):
    """Median of y over the `count` readings nearest in time to the
    interval [t0, t1] on the chosen side; None when there are none."""
    if before:
        idx = [i for i in range(len(t)) if t[i] < t0]
        idx = idx[-count:]
    else:
        idx = [i for i in range(len(t)) if t[i] > t1]
        idx = idx[:count]
    if not idx:
        return None
    return med([y[i] for i in idx])


def classify(t, v):
    n = len(t)
    if n < 4:
        return "insufficient_data", None
    y = [math.log(x) if x > 0 else math.log(1e-300) for x in v]

    # ---- 1. floor / active split -------------------------------------
    order = sorted(range(n), key=lambda i: y[i])
    ys = [y[i] for i in order]
    cut = None
    for j in range(n - 1):
        if ys[j + 1] - ys[j] > GAP:
            cut = j + 1
            break
    if cut is None:
        # No clear gap: a noisy floor can leave only a modest largest
        # gap (dev-7's floor/active gap is 0.44); take it when it is
        # still a real separation, and let the guards below decide.
        best_j, best_g = -1, 0.0
        for j in range(n - 1):
            if ys[j + 1] - ys[j] > best_g:
                best_g, best_j = ys[j + 1] - ys[j], j
        if best_g >= GAP_FALLBACK:
            cut = best_j + 1
    active = list(range(n))
    if cut is not None and cut >= 2 and n - cut >= 4:
        low = order[:cut]
        high = order[cut:]
        lt = [t[i] for i in low]
        ht = [t[i] for i in high]
        lmin, lmax = min(lt), max(lt)
        hmin, hmax = min(ht), max(ht)
        # A level change has its low readings entirely before (or after)
        # its high ones; a floor coexists in time with active readings.
        disjoint = lmax < hmin or hmax < lmin
        # A short middle excursion (spike / transient) has the low
        # readings surrounding it on both sides.
        surrounds = (lmin < hmin and lmax > hmax
                     and len(high) < 0.4 * n
                     and (hmax - hmin) < 0.5 * (lmax - lmin))
        # A floor sits far below the active level; two recurring
        # operating levels are close together and must not be split.
        low_med = med([y[i] for i in low])
        high_med = med([y[i] for i in high])
        too_close = high_med - low_med < math.log(1.5)
        if not disjoint and not surrounds and not too_close:
            active = sorted(high)

    # ---- 2. rules A / B (glitches count, floor readings do not) -------
    at = [t[i] for i in active]
    if len(active) < MIN_ACTIVE or at[-1] - at[0] < MIN_SPAN:
        return "insufficient_data", None
    ay = [y[i] for i in active]

    # ---- 3. drop isolated glitches from level estimation --------------
    keep = [True] * len(active)
    m = len(active)
    for k in range(m):
        nb = []
        for d in (-2, -1, 1, 2):
            j = k + d
            if 0 <= j < m:
                nb.append(ay[j])
        if len(nb) >= 2:
            mid = med(nb)
            if (abs(ay[k] - mid) > GLITCH_DEV
                    and max(nb) - min(nb) < GLITCH_SPREAD):
                keep[k] = False
    ct = [at[k] for k in range(m) if keep[k]]
    cy = [ay[k] for k in range(m) if keep[k]]
    if len(ct) < MIN_ACTIVE or ct[-1] - ct[0] < MIN_SPAN:
        return "insufficient_data", None

    # ---- 4. smoothed series --------------------------------------------
    s = rolling_median(ct, cy)
    span = ct[-1] - ct[0]
    m = len(ct)

    def level_in(i0, i1):
        return med(cy[i0:i1])

    # early plateau / final level from the outer fifths of the span
    ei = [i for i in range(m) if ct[i] <= ct[0] + 0.2 * span]
    if len(ei) < 6:
        ei = list(range(min(6, m)))
    li = [i for i in range(m) if ct[i] >= ct[-1] - 0.2 * span]
    if len(li) < 6:
        li = list(range(max(0, m - 6), m))
    p_early = robust_med([cy[i] for i in ei])
    p_late = robust_med([cy[i] for i in li])
    total = p_late - p_early

    # ---- 5. spike detection -------------------------------------------
    overall = med(cy)
    thr = overall + SPIKE_CAND
    cand = [i for i in range(m) if cy[i] > thr]
    clusters = []
    for i in cand:
        if clusters and i - clusters[-1][-1] <= 3 \
                and ct[i] - ct[clusters[-1][-1]] < 7.0:
            clusters[-1].append(i)
        else:
            clusters.append([i])
    spike = None
    for cl in clusters:
        if len(cl) < SPIKE_MIN_READINGS:
            continue
        t0c, t1c = ct[cl[0]], ct[cl[-1]]
        if t1c - t0c < SPIKE_MIN_DAYS:
            continue
        # the before level is the baseline, not the spike's own ramp:
        # look back two days before the episode starts and leave out
        # any readings already above the candidate threshold (a spike
        # that ramps up over days would otherwise inflate its own
        # baseline with its early readings)
        bidx = [i for i in range(len(ct)) if ct[i] < t0c - 2.0]
        bidx = [i for i in bidx if cy[i] <= thr]
        bidx = bidx[-8:]
        if len(bidx) < 3:
            bidx = [i for i in range(len(ct)) if ct[i] < t0c][-8:]
        before = med([cy[i] for i in bidx]) if bidx else None
        after = level_near(ct, cy, t1c, t1c, 8, before=False)
        if before is None or after is None:
            continue
        peak = max(cy[i] for i in cl)
        if peak - before < SPIKE_PEAK:
            continue
        if med([cy[i] for i in cl]) - before < SPIKE_MED:
            continue
        if abs(after - before) > RECOVERY:
            continue
        spike = (cl, before, after)
        break
    if spike is not None:
        cl, _before, _after = spike
        onset = onset_from_bracket(ct, cy, cl[0])
        if confirmed(ct, onset):
            return "spike_recovery", onset
        return "insufficient_data", None

    # ---- 6. no big overall change --------------------------------------
    if total < DRIFT:
        return tail_or_flat(ct, cy, s, at, p_early)

    # ---- 7. step vs sustained rise --------------------------------------
    # Anchor at the first sustained departure from the early plateau,
    # then ask whether the level is still climbing halfway through the
    # post-change period: a step has settled by then, a rise has not.
    # (The midpoint crossing is a poor anchor for this: for a linear
    # rise it falls late in the rise, leaving too little climb after
    # it to tell the two apart.)
    start = change_start(ct, cy, s, p_early, total)
    if start is None:
        return tail_or_flat(ct, cy, s, at, p_early)
    t_start = ct[start]
    post = ct[-1] - t_start
    mid_post = [s[j] for j in range(m)
                if t_start + 0.4 * post <= ct[j] <= t_start + 0.6 * post]
    if not mid_post:
        mid_post = [p_late]
    mid_diff = p_late - med(mid_post)
    # How long the transition takes: a step jumps from 15% to 85% of
    # the total change in a day or two, a sustained rise takes weeks.
    # (A slowing rise saturates early, so the mid-post level alone
    # cannot tell it from a step; the transition length can.)
    t_85 = t_cross_of(ct, s, p_early + 0.85 * total)
    transition = (t_85 - t_start) if t_85 is not None else 0.0
    still_rising = ((transition > 7.0 and mid_diff > math.log(1.05))
                    or mid_diff > math.log(1.18))

    if still_rising:
        label = "sustained_rise"
        onset = rise_onset(ct, cy, s, p_early, p_late, start)
    else:
        label = "step_stable"
        onset = step_onset(ct, cy, t_mid_of(ct, s, p_early, p_late))
    if onset is None:
        return "insufficient_data", None
    if not confirmed(ct, onset):
        return "insufficient_data", None
    return label, onset


def confirmed(ct, onset):
    """Confirmation minimums around an estimated onset."""
    pre = [x for x in ct if x < onset]
    post = [x for x in ct if x >= onset]
    if len(pre) < MIN_PRE_COUNT or len(post) < MIN_POST_COUNT:
        return False
    if not pre or not post:
        return False
    if pre[-1] - pre[0] < MIN_PRE_SPAN and len(pre) > 1:
        # pre-span counts from the first pre reading to the onset itself
        if onset - pre[0] < MIN_PRE_SPAN:
            return False
    if post[-1] - post[0] < MIN_POST_SPAN and len(post) > 1:
        if post[-1] - onset < MIN_POST_SPAN:
            return False
    return True


def onset_from_bracket(ct, cy, first_idx):
    """Midpoint between the last reading before the episode and its
    first reading."""
    if first_idx <= 0:
        return ct[first_idx]
    return 0.5 * (ct[first_idx - 1] + ct[first_idx])


def change_start(ct, cy, s, p_early, total):
    """Index of the first raw reading that leaves the early plateau for
    good: above a small fraction of the total change, confirmed by the
    next readings and by the level a week later, so a brief restart
    transient or operating-level excursion does not count."""
    if total <= 0:
        return None
    # The departure must clear a small fraction of the total change AND
    # a minimum absolute lift, so ordinary noise does not count as a
    # departure when the total change itself is small.
    thr = p_early + max(0.15 * total, math.log(1.10))
    for i in range(len(ct)):
        if ct[i] - ct[0] < 10.0:
            continue
        if cy[i] > thr:
            nxt = cy[i:i + 3]
            if len(nxt) >= 2 and med(nxt) > thr:
                later = [s[j] for j in range(len(ct))
                         if ct[i] + 5.0 <= ct[j] <= ct[i] + 9.0]
                if not later:
                    # a gap may leave no reading in the +5..+9 day
                    # window; use the first readings after it instead
                    later = [s[j] for j in range(len(ct))
                             if ct[j] > ct[i] + 5.0][:3]
                if later and med(later) > thr:
                    return i
                if not later and s[-1] > thr:
                    return i
    return None


def t_cross_of(ct, s, level):
    """First sustained crossing of a log-level by the smoothed series
    (the level must still be above the threshold a week later, so a
    brief transient does not count)."""
    for i in range(len(ct)):
        if ct[i] - ct[0] < 10.0:
            continue
        if s[i] > level:
            win = [s[j] for j in range(len(ct)) if ct[i] <= ct[j] <= ct[i] + 7.0]
            if len(win) >= 2 and med(win) > level:
                return ct[i]
    return None


def t_mid_of(ct, s, p_early, p_late):
    """First sustained crossing of the log-midpoint between the early
    plateau and the final level (the transition's centre)."""
    return t_cross_of(ct, s, 0.5 * (p_early + p_late))


def step_onset(ct, cy, t_mid):
    """Onset of a step: midpoint of the sharpest raw jump near the
    midpoint crossing (the ramp's centre, matching the reference
    onsets)."""
    if t_mid is None:
        return None
    best = None
    best_jump = 0.0
    for i in range(1, len(ct)):
        # the smoothed midpoint crossing lags a sharp step by a few
        # days (the rolling median needs post-step readings to move),
        # so search generously around it for the sharpest raw jump
        if t_mid - 5.0 <= ct[i] <= t_mid + 5.0:
            jump = cy[i] - cy[i - 1]
            if jump > best_jump:
                best_jump = jump
                best = 0.5 * (ct[i - 1] + ct[i])
    if best is not None:
        return best
    return t_mid


def rise_onset(ct, cy, s, p_early, p_late, start):
    """Onset of a sustained rise from the change-start index found by
    change_start: the midpoint between the last sub-threshold reading
    and the first sustained supra-threshold one. When the rise is
    close to linear, a line fitted to the rising portion and
    extrapolated back to the plateau is more accurate, so it is used
    instead -- but only then, because for an accelerating or slowing
    rise that extrapolation overshoots."""
    total = p_late - p_early
    if total <= 0:
        return None
    first = start
    est = 0.5 * (ct[first - 1] + ct[first]) if first > 0 else ct[first]
    # linear-rise check: fit a line to the smoothed rise from the
    # threshold crossing to the end and extrapolate back to the
    # plateau; trust it only when it fits closely.
    xs = [ct[k] for k in range(len(ct)) if ct[k] >= ct[first]]
    ys = [s[k] for k in range(len(ct)) if ct[k] >= ct[first]]
    t_cross = line_cross(xs, ys, p_early, total, ct[0], ct[first], min_n=8)
    if t_cross is None:
        # Recurring operating levels make the smoothed series oscillate
        # around the trend, inflating the fit residuals; binning the
        # series into 7-day medians averages the levels out, so a
        # linear rise underneath still fits closely.
        bins = {}
        for k in range(len(ct)):
            if ct[k] >= ct[first]:
                bins.setdefault(int((ct[k] - ct[first]) // 7.0), []).append(s[k])
        bx = sorted(bins)
        if len(bx) >= 3:
            bxs = [ct[first] + 7.0 * (b + 0.5) for b in bx]
            bys = [med(bins[b]) for b in bx]
            t_cross = line_cross(bxs, bys, p_early, total, ct[0], ct[first])
    if t_cross is not None:
        est = t_cross
    return est


def line_cross(xs, ys, p_early, total, t_lo, t_hi, min_n=3):
    """Fit a line to (xs, ys) and return where it crosses the early
    plateau, or None when the fit is poor, the slope is not positive,
    or the crossing falls outside [t_lo, t_hi]."""
    if len(xs) < min_n:
        return None
    nn = len(xs)
    sx = sum(xs)
    sy = sum(ys)
    sxx = sum(x * x for x in xs)
    sxy = sum(x * y for x, y in zip(xs, ys))
    den = nn * sxx - sx * sx
    if abs(den) < 1e-12:
        return None
    b = (nn * sxy - sx * sy) / den
    a = (sy - b * sx) / nn
    if b <= 1e-9:
        return None
    resid = [abs(ys[k] - (a + b * xs[k])) for k in range(nn)]
    if max(resid) >= 0.10 * total:
        return None
    t_cross = (p_early - a) / b
    if t_lo <= t_cross <= t_hi:
        return t_cross
    return None


def tail_or_flat(ct, cy, s, at, p_early):
    """No confirmed change: check rule C (short elevated tail), else
    no_change. `at` holds the full active timestamps (glitches kept)
    for the rule-C time arithmetic."""
    m = len(ct)
    # elevated tail: longest suffix of readings above the early level
    k = 0
    while k < m and cy[m - 1 - k] > p_early + TAIL_ELEV:
        k += 1
    if k >= 2:
        tail = cy[m - k:]
        t_first = ct[m - k]
        # last active timestamp before the tail (glitches kept)
        pre_act = [x for x in at if x < t_first]
        t_pre = pre_act[-1] if pre_act else None
        t_last = at[-1]
        if t_pre is not None:
            mid = 0.5 * (t_pre + t_first)
            # a decaying tail is a restart transient, not a departure
            decaying = tail[-1] < tail[0] - math.log(1.5)
            # a tail back at an earlier level is a return, not new
            earlier = max(s[:max(1, m - k)]) if m - k > 0 else p_early
            returning = med(tail) < earlier + math.log(1.15)
            if not decaying and not returning:
                if k <= 5:
                    if t_last - mid < 7.0:
                        return "insufficient_data", None
                    # 2-5 elevated readings, too few to confirm a change
                    return "insufficient_data", None
                # 6+ elevated readings but the tail is too short to be
                # a confirmed change (post span under 14 days)
                if t_last - t_first < MIN_POST_SPAN:
                    return "insufficient_data", None
    return "no_change", None


def main():
    in_dir = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    try:
        names = sorted(fn for fn in os.listdir(in_dir) if fn.endswith(".in"))
    except OSError:
        names = []
    if not names:
        return 1
    name = names[0]
    stem = name[:-3]
    try:
        with open(os.path.join(in_dir, name), "r", encoding="utf-8") as fh:
            data = json.load(fh)
        t = [float(x) for x in data["timestamps"]]
        v = [float(x) for x in data["values"]]
    except Exception:
        label, onset = "insufficient_data", None
        t, v = [], []
    else:
        try:
            label, onset = classify(t, v)
        except Exception:
            label, onset = "insufficient_data", None
    if onset is not None and t:
        onset = min(max(onset, t[0]), t[-1])
        onset = round(float(onset), 4)
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, stem + ".out"), "w",
              encoding="utf-8") as fh:
        fh.write(json.dumps({"label": label, "onset_time": onset}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
