// Jitter buffer, playout timing, resampler and gap concealment for the player.
//
// Pure logic without I/O, so test_jitter.c can replay hours of recorded USB
// jitter through it on the PC in seconds.
//
// How latency is chosen. Every source frame has an absolute position. T is the
// device clock counted in source frames, so with a perfectly regular sender
// (frames received - T) is a sawtooth at constant height. A late packet lets it
// dip. Playback has to stay below those dips, and is steered to stay `guard`
// below the deepest dip of the last minute that is worth surviving, no more:
//
//     received - T    /|    /|   /|     /|
//                    / |   / |  / |    / |
//                      |  /  |/   |   /  |      `low` = the dip playback must
//     low  ............|./........|../...|....          survive
//     playback edge ---|----------|-/----|----
//                      |/         |/  one deeper dip per minute is let through
//                                     and concealed
//
// Steering is a speed change of at most 0.2 % (3 cents, inaudible) done by a
// windowed-sinc resampler, which also absorbs the drift between the clocks of
// PC and device. While the audio is silent corrections are instant, and after a
// stall playback continues with live audio instead of working off the backlog.
#pragma once
#include <stdint.h>

#define RING     65536   // frames, power of two: 1.36 s at 48 kHz
#define MAXTAPS  128
#define PHASES   256
#define BUCKETS  60      // seconds of jitter history
#define HIST     2048    // frames of played audio kept for concealment

#define MAX_SPEED   0.002    // largest speed correction
#define STEER_SEC   3.0      // time constant of the correction
#define FLOOR_SEC   0.001    // jitter always allowed for ...
#define PRIOR_SEC   0.008    // ... and at first, while nothing is known yet,
#define PRIOR_FOR   20       //     for this many seconds
#define CAP_SEC     0.020    // lateness beyond this is a stall, not jitter
#define JUMP_SEC    0.040    // excess latency that is cut instead of steered
#define GUARD_STEP  0.001    // extra guard after each gap ...
#define GUARD_DECAY (0.001 / 60)  // ... lost again per second: aims at one gap a minute
#define GUARD_MAX   0.008    // above the base value
#define QUIET       1e-5f    // -100 dBFS

#define LAG_MIN  240         // concealment repeats 5 to 20 ms of audio
#define LAG_MAX  960
#define MATCH    240         // compared length when looking for the best repeat
#define HOLD     960         // concealment at full level ...
#define FADE     1920        // ... then fading out
#define JOIN     128         // crossfade back to real audio

typedef struct {
    double out_rate, rate;       // device and source sample rate
    double guard_base, guard;    // seconds; negative if the caller can wait for data
    double floor;                // jitter allowance requested by the user, seconds
    int taps, half, pkt;
    int64_t w, r;                // next frame to write / read, absolute
    double frac;                 // fraction of r
    int64_t loud;                // one past the last audible frame
    int64_t last_ns;
    double T;                    // device clock in source frames
    double drift, corr;
    double low, edge, err;       // relative to T; err = latency above target
    double lo[BUCKETS], hi[BUCKETS], left;
    int cur, age;                // current bucket, seconds of history
    int64_t seen;                // w at the previous callback
    double dip;                  // lowest point since the last arrival
    int started, fresh, starved, snapped;
    double starved_sec, flowing_sec;
    // concealment
    int lag, ext, join;          // repeat length, frames made so far, crossfade left
    float offset[2];
    float loop[LAG_MAX][2], hist[HIST][2];
    // counters
    int64_t late, stalls, jumps, lost;
    float kern[PHASES + 1][MAXTAPS];
    float ring[RING + MAXTAPS][2];
} Jitter;

static double jb_abs(double x) { return x < 0 ? -x : x; }
static double jb_clamp(double x, double lo, double hi) { return x < lo ? lo : x > hi ? hi : x; }
static int64_t jb_floor(double x) { int64_t i = (int64_t)x; return i > x ? i - 1 : i; }

// ---- resampler ---------------------------------------------------------------

static double jb_bessel(double x) {
    double sum = 1, t = 1;
    for (int k = 1; k < 40; k++) { t *= (x / (2 * k)) * (x / (2 * k)); sum += t; }
    return sum;
}

// Kaiser-windowed sinc. At equal rates and zero fraction it is exactly a unit
// impulse, so audio passes through bit for bit when no correction is needed.
static void jb_kernel(Jitter *j) {
    const double pi = 3.14159265358979323846, beta = 9.0;
    double cut = j->rate > j->out_rate ? j->out_rate / j->rate : 1.0;
    j->taps = j->rate > j->out_rate * 1.5 ? 96 : 32;
    j->half = j->taps / 2;
    double norm = jb_bessel(beta);
    for (int p = 0; p <= PHASES; p++) {
        double sum = 0;
        for (int i = 0; i < j->taps; i++) {
            double x = i - (j->half - 1) - (double)p / PHASES;
            double u = x / j->half, a = 1 - u * u;
            double root = 0;
            if (a > 0) { root = a > 1 ? 1 : a; for (int k = 0; k < 30; k++) root = 0.5 * (root + a / root); }
            double sinc = jb_abs(x) < 1e-9 ? cut : sin(pi * cut * x) / (pi * x);
            double v = a > 0 ? sinc * jb_bessel(beta * root) / norm : 0;
            j->kern[p][i] = (float)v;
            sum += v;
        }
        for (int i = 0; i < j->taps; i++) j->kern[p][i] = (float)(j->kern[p][i] / sum);
    }
}

static void jb_mix(const Jitter *j, int64_t r, double frac, double step, float *out, int n) {
    int taps = j->taps;
    for (int i = 0; i < n; i++) {
        double p = frac + i * step;
        int64_t k = (int64_t)p;
        double ph = (p - k) * PHASES;
        int q = (int)ph;
        float t = (float)(ph - q);
        const float *a = j->kern[q], *b = j->kern[q + 1];
        const float (*s)[2] = &j->ring[(r + k - j->half + 1) & (RING - 1)];
        float l = 0, rr = 0;
        for (int m = 0; m < taps; m++) {
            float c = a[m] + (b[m] - a[m]) * t;
            l += c * s[m][0];
            rr += c * s[m][1];
        }
        out[2 * i] = l;
        out[2 * i + 1] = rr;
    }
}

// ---- receiving -----------------------------------------------------------------

static void jb_init(Jitter *j, double out_rate, double guard) {
    memset(j, 0, sizeof *j);
    j->out_rate = out_rate;
    j->guard_base = j->guard = guard;
}

static void jb_history(Jitter *j) {
    for (int i = 0; i < BUCKETS; i++) { j->lo[i] = 1e18; j->hi[i] = -1e18; }
    j->cur = j->age = 0;
    j->left = 1;
    j->dip = 1e18;
}

static void jb_put(Jitter *j, int64_t at, int c, float v) {
    int64_t m = at & (RING - 1);
    j->ring[m][c] = v;
    if (m < MAXTAPS) j->ring[RING + m][c] = v;      // mirrored, so kernels never wrap
}

// Append audio that starts at absolute position `pos`.
static void jb_push(Jitter *j, int64_t pos, const float *pcm, int n, double rate, int restart) {
    if (!j->started || restart || rate != j->rate || pos < j->w || pos - j->w > RING / 2) {
        if (rate != j->rate || !j->taps) { j->rate = rate; jb_kernel(j); }
        memset(j->ring, 0, sizeof j->ring);
        j->w = j->loud = pos;
        j->started = j->fresh = 1;
        j->drift = j->corr = 0;
        jb_history(j);
    }
    int join = 0;
    if (pos > j->w) {               // frames were dropped upstream: fade both edges of the hole
        j->lost += pos - j->w;
        join = 64;
        for (int i = 0; i < join; i++)
            for (int c = 0; c < 2; c++) jb_put(j, j->w - 1 - i, c, j->ring[(j->w - 1 - i) & (RING - 1)][c] * (i + 0.5f) / join);
        for (; j->w < pos; j->w++) for (int c = 0; c < 2; c++) jb_put(j, j->w, c, 0);
    }
    for (int i = 0; i < n; i++, j->w++) {
        for (int c = 0; c < 2; c++) {
            float v = pcm[2 * i + c];
            if (i < join) v *= (i + 0.5f) / join;
            jb_put(j, j->w, c, v);
            if (v > QUIET || v < -QUIET) j->loud = j->w + 1;
        }
    }
    j->pkt = n;
}

// ---- timing --------------------------------------------------------------------

static double jb_step(const Jitter *j) { return j->rate / j->out_rate * (1 + j->drift + j->corr); }

// One past the last source frame needed to render n output frames.
static double jb_edge(const Jitter *j, int n) {
    return (double)j->r + j->frac + n * jb_step(j) + j->half;
}

// Will rendering n frames now leave a gap? Then waiting a moment may pay off.
static int jb_short(const Jitter *j, int n) {
    return j->started && !j->fresh && !j->starved && jb_edge(j, n) > (double)j->w;
}

static void jb_move(Jitter *j, double frames) {
    double p = j->frac + frames;
    int64_t k = jb_floor(p);
    j->r += k;
    j->frac = p - k;
    j->edge += frames;
}

// Highest point just before an on-time packet, from the last ten seconds.
static double jb_level(const Jitter *j) {
    double hi = -1e18;
    for (int age = 0; age < 10; age++) {
        double v = j->hi[(j->cur - age + BUCKETS) % BUCKETS];
        if (v > hi) hi = v;
    }
    return hi - j->pkt;
}

// The dip to survive: the second deepest second of the last minute.
static double jb_low(const Jitter *j) {
    double first = 1e18, second = 1e18, level = jb_level(j);
    for (int i = 0; i < BUCKETS; i++) {
        double v = j->lo[i];
        if (v < first) { second = first; first = v; }
        else if (v < second) second = v;
    }
    double least = j->age < PRIOR_FOR ? PRIOR_SEC : FLOOR_SEC;
    if (j->floor > least) least = j->floor;
    double top = level - least * j->rate, bottom = level - (CAP_SEC > least ? CAP_SEC : least) * j->rate;
    return jb_clamp(second, bottom, top);
}

// Update timing from the state right after the socket was drained.
static void jb_observe(Jitter *j, int n, int64_t now_ns) {
    double dt = j->last_ns ? (now_ns - j->last_ns) * 1e-9 : 0;
    j->last_ns = now_ns;
    if (!j->started) return;
    if (j->fresh) {
        j->fresh = 0;
        j->T = (double)j->w;                      // keeps numbers near zero
        j->hi[0] = 0;
        j->low = jb_low(j);
        j->edge = j->low - j->guard * j->rate;
        double want = j->T + j->edge - n * jb_step(j) - j->half;
        j->r = jb_floor(want);
        j->frac = want - j->r;
        j->starved = 0;
        j->seen = j->w;
        dt = 0;
    }
    j->T += dt * j->rate * (1 + j->drift);
    double x = (double)j->w - j->T;
    if (j->w != j->seen) {       // data arrived, so the previous gap is over
        if (j->dip >= jb_level(j) - CAP_SEC * j->rate && j->dip < j->lo[j->cur]) j->lo[j->cur] = j->dip;
        j->seen = j->w;
        j->dip = 1e18;
        if (j->starved && j->flowing_sec == 0) j->flowing_sec = 1e-9;
    }
    if (x > j->hi[j->cur]) j->hi[j->cur] = x;
    if (x < j->dip) j->dip = x;
    j->low = jb_low(j);
    // Data flows but stays behind the playout line: the source timeline moved.
    if (!j->starved) j->flowing_sec = 0;
    else if (j->flowing_sec > 0 && (j->flowing_sec += dt) > 0.05) {
        j->fresh = 1;
        jb_history(j);
        j->flowing_sec = 0;
        jb_observe(j, n, now_ns);
        j->starved = 1;
        return;
    }

    // Smooth out wake-up noise of the audio callback, follow real jumps.
    double edge = jb_edge(j, n) - j->T;
    if (jb_abs(edge - j->edge) > 0.006 * j->rate) {
        if (++j->snapped >= 4 || jb_abs(edge - j->edge) > 0.030 * j->rate) { j->edge = edge; j->snapped = 0; }
    } else {
        j->snapped = 0;
        j->edge += (edge - j->edge) * 0.02;
    }
    j->err = j->low - j->guard * j->rate - j->edge;

    double want = jb_clamp(j->err / (STEER_SEC * j->rate), -MAX_SPEED, MAX_SPEED);
    j->corr += (want - j->corr) * jb_clamp(dt / 0.2, 0, 1);
    j->drift = jb_clamp(j->drift + jb_clamp(j->corr, -5e-5, 5e-5) * dt / 50, -3e-4, 3e-4);
    j->guard = jb_clamp(j->guard - GUARD_DECAY * dt, j->guard_base, j->guard_base + GUARD_MAX);

    j->left -= dt;
    if (j->left <= 0) {
        j->left += 1;
        if (j->left <= 0) j->left = 1;
        j->cur = (j->cur + 1) % BUCKETS;
        j->age++;
        j->lo[j->cur] = 1e18;
        j->hi[j->cur] = -1e18;
    }
}

// ---- concealment ------------------------------------------------------------------

// Keep the newest output for concealment.
static void jb_remember(Jitter *j, const float *out, int n) {
    if (n > HIST) { out += 2 * (n - HIST); n = HIST; }
    memmove(j->hist, j->hist + n, (HIST - n) * sizeof *j->hist);
    memcpy(j->hist + HIST - n, out, n * sizeof *j->hist);
}

static float jb_dot(const float *a, const float *b, int n) {
    float s[4] = {0, 0, 0, 0};
    for (int i = 0; i + 4 <= n; i += 4) for (int k = 0; k < 4; k++) s[k] += a[i + k] * b[i + k];
    return s[0] + s[1] + s[2] + s[3];
}

// How well audio `lag` earlier matches the newest n values, -1 to 1 in square.
static float jb_match(const float *end, int lag, int n) {
    float c = jb_dot(end - n, end - n - lag, n), e = jb_dot(end - n - lag, end - n - lag, n) + 1e-12f;
    return c < 0 ? -c * c / e : c * c / e;
}

// The data ran out. Continue by repeating the stretch of recent audio that ends
// most like the present moment, in other words a whole number of pitch periods.
static void jb_extend(Jitter *j) {
    static float mono[HIST / 4];
    for (int i = 0; i < HIST / 4; i++) {
        float s = 0;
        for (int k = 0; k < 4; k++) s += j->hist[4 * i + k][0] + j->hist[4 * i + k][1];
        mono[i] = s;
    }
    int best = LAG_MIN / 4;
    float score = -1e30f, v;
    for (int lag = LAG_MIN / 4; lag <= LAG_MAX / 4; lag++)      // coarse, at a quarter of the rate
        if ((v = jb_match(mono + HIST / 4, lag, MATCH / 4)) > score) { score = v; best = lag; }
    int around = best * 4;
    score = -1e30f;
    for (int lag = around - 4; lag <= around + 4; lag++)
        if (lag >= LAG_MIN && lag <= LAG_MAX && (v = jb_match(j->hist[HIST], lag * 2, MATCH * 2)) > score) { score = v; j->lag = lag; }

    const float (*end)[2] = j->hist + HIST;
    int blend = 64;
    for (int i = 0; i < j->lag; i++) {
        float g = i < j->lag - blend ? 0 : (i - (j->lag - blend) + 0.5f) / blend;   // so the loop closes smoothly
        for (int c = 0; c < 2; c++) j->loop[i][c] = end[i - j->lag][c] * (1 - g) + (g > 0 ? end[i - 2 * j->lag][c] * g : 0);
    }
    for (int c = 0; c < 2; c++) j->offset[c] = end[-1][c] - end[-1 - j->lag][c];    // and so does the first joint
    j->ext = 0;
}

static void jb_repeat(Jitter *j, float *out, int n) {
    for (int i = 0; i < n; i++, j->ext++) {
        float g = j->ext < HOLD ? 1 : j->ext < HOLD + FADE ? 1 - (j->ext - HOLD) / (float)FADE : 0;
        float o = j->ext < 48 ? 1 - j->ext / 48.0f : 0;
        const float *s = j->loop[j->ext % j->lag];
        for (int c = 0; c < 2; c++) out[2 * i + c] = s[c] * g + j->offset[c] * o * o;
        if (j->ext >= HOLD + FADE + LAG_MAX) j->ext -= j->lag;
    }
}

// ---- playing -----------------------------------------------------------------------

static void jb_render(Jitter *j, float *out, int n) {
    if (!j->started || j->fresh) { memset(out, 0, n * 2 * sizeof *out); return; }
    static float old[2 * 4096];
    double step = jb_step(j), f0 = 0;
    int64_t r0 = 0;
    int jump = 0;

    // Corrections are free while nothing is audible: either the data ran out
    // or the audio itself is silent. A backlog is cut with a crossfade.
    double back = j->err < 0 ? j->err : 0;
    int silent = (double)j->loud <= (double)j->r + back - j->half;
    if ((j->starved && j->err > 0) || (silent && jb_abs(j->err) > 0.0004 * j->rate)) {
        jb_move(j, j->err);
        j->err = 0;
    } else if (j->err > JUMP_SEC * j->rate && n <= 4096) {
        r0 = j->r;
        f0 = j->frac;
        jump = 1;
        jb_move(j, j->err);
        j->err = 0;
        j->jumps++;
    }
    j->edge -= n * step;         // T advances; jb_move below adds what we play

    double room = (double)(j->w - j->half - j->r) - j->frac;
    int have = room >= n * step ? n : room <= 0 ? 0 : (int)(room / step);
    if (have > n) have = n;
    if (j->starved) {
        if (have < n) {
            jb_repeat(j, out, n);
            jb_remember(j, out, n);
            j->starved_sec += n / j->out_rate;
            return;
        }
        if (j->starved_sec > CAP_SEC) j->stalls++;
        else { j->late++; j->guard += GUARD_STEP; }
        j->starved = 0;
        j->join = JOIN;
    }
    jb_mix(j, j->r, j->frac, step, out, have);
    if (jump) {
        jb_mix(j, r0, f0, step, old, have);
        for (int i = 0; i < have; i++) {
            float g = (i + 0.5f) / have;
            for (int c = 0; c < 2; c++) out[2 * i + c] = old[2 * i + c] + (out[2 * i + c] - old[2 * i + c]) * g;
        }
    }
    jb_move(j, have * step);
    for (int i = 0; i < have && j->join > 0; i++, j->join--) {
        float g = (j->join - 0.5f) / JOIN, e[2];
        jb_repeat(j, e, 1);
        for (int c = 0; c < 2; c++) out[2 * i + c] += (e[c] - out[2 * i + c]) * g;
    }
    jb_remember(j, out, have);
    if (have < n) {
        jb_extend(j);
        j->starved = 1;
        j->starved_sec = (n - have) / j->out_rate;
        jb_repeat(j, out + 2 * have, n - have);
        jb_remember(j, out + 2 * have, n - have);
    }
}
