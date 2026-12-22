// Offline tests of the playout core. test_player.py builds this and runs the
// cases in parallel:  test_jitter CASE [trace.bin]
// A trace is what usb_speaker_server.exe --trace=FILE writes: pairs of int64,
// send time on the PC and arrival time on the device, in nanoseconds.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "jitter.h"

static const double PI = 3.14159265358979323846;
static unsigned long long seed = 1;
static double rnd(void) { seed = seed * 6364136223846793005ULL + 1442695040888963407ULL; return (seed >> 11) / 9007199254740992.0; }

static int fails;
static void check(const char *what, int ok) { if (!ok) { fails++; printf("   FAIL: %s\n", what); } }

// ---- recorded or invented USB delays ---------------------------------------

static double *trace;
static int trace_n;
static void load(const char *path) {
    static long long rec[400000][2];
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); exit(2); }
    int n = (int)fread(rec, 16, 400000, f);
    fclose(f);
    trace = malloc(n * sizeof *trace);
    for (int from = 100; from + 200 <= n; from += 200) {        // remove clock drift, two seconds at a time
        double best = 1e30;
        for (int i = from; i < from + 200; i++) { double v = (double)(rec[i][1] - rec[i][0]); if (v < best) best = v; }
        for (int i = from; i < from + 200; i++) trace[trace_n++] = ((double)(rec[i][1] - rec[i][0]) - best) * 1e-9;
    }
}

enum { SMOOTH, ROUGH, RECORDED };
static double delay(long k, int kind) {
    if (kind == RECORDED && trace_n) return 0.0002 + trace[k % trace_n];
    double u = rnd(), v = 0.0002 - 0.0002 * log(1 - rnd() * 0.999);
    if (kind == SMOOTH) return v;
    if (u > 0.99) v += 0.001 + 0.003 * rnd();
    if (u > 0.9997) v += 0.004 + 0.010 * rnd();        // about twice a minute
    return v;
}

// ---- simulation --------------------------------------------------------------

typedef struct {
    double secs, src_rate, src_ppm, dac_ppm;
    int burst, kind, chord;
    double stall_at, stall_len, resume;     // USB stalls; the sender holds back after 0.3 s and until `resume` later
    double freeze_at, freeze_len;           // player not scheduled
    double shift_at, shift_len;             // capture lost audio without noticing
} Sim;
typedef struct { double avg, min, max, end, recover, click, dip; long late, stalls, jumps; } Res;

static Jitter jb;

static float sound[5 * 96000];      // five seconds, repeats seamlessly
static void compose(int rate, int chord) {
    static const double f[] = {110, 164.8, 220, 277.2, 329.6}, h[] = {1, 0.4, 0.25, 0.15};
    for (int n = 0; n < 5 * rate; n++) {
        double t = (double)n / rate, v = 0;
        if (!chord) v = 0.5 * sin(2 * PI * 997 * t);
        else for (int i = 0; i < 5; i++) for (int k = 0; k < 4; k++) v += 0.08 * h[k] * sin(2 * PI * f[i] * (k + 1) * t + i * 1.7 + k);
        sound[n] = (float)v;
    }
}

static Res run(Sim s) {
    static float buf[4096 * 2], pcm[4096 * 2];
    static double queue[4096][2];
    if (!s.burst) s.burst = 96;
    if (!s.src_rate) s.src_rate = 48000;
    int pkt = (int)(s.src_rate / 100);
    compose((int)s.src_rate, s.chord);
    double slack = s.burst / 48000.0 - 0.0004;             // as in player.c with a buffer of two bursts
    jb_init(&jb, 48000, 0.0015 - slack);
    double srate = s.src_rate * (1 + s.src_ppm * 1e-6), drate = 48000 * (1 + s.dac_ppm * 1e-6);
    double event = s.stall_len ? s.stall_at + s.stall_len + s.resume : s.freeze_len ? s.freeze_at + s.freeze_len : s.shift_at;
    double last = 0, shift = 0, frozen = 0, prev[2] = {0, 0}, level = 0, warm = 30;
    long k = 0, qh = 0, qt = 0, cnt = 0, warm_late = -1;
    Res r = {.min = 1e9, .max = -1e9, .recover = -1, .dip = 1e9};
    for (double t = 0.02; t < s.secs; t += s.burst / drate) {
        if (s.freeze_len && !frozen && t >= s.freeze_at) t += frozen = s.freeze_len;
        double wake = t + 0.0001 * rnd() + (rnd() > 0.999 ? 0.001 * rnd() : 0);
        while ((k + 1) * pkt / srate <= wake + slack) {    // a packet is sent when its last frame was recorded
            double sent = (k + 1) * pkt / srate, arrives = sent + delay(k, s.kind);
            if (s.stall_len && sent >= s.stall_at && sent < s.stall_at + s.stall_len + s.resume) {
                if (sent > s.stall_at + 0.3) { k++; continue; }
                if (sent < s.stall_at + s.stall_len) arrives = s.stall_at + s.stall_len + 0.001 + (sent - s.stall_at) * 0.02;
            }
            if (s.shift_len && sent >= s.shift_at) shift = s.shift_len;
            if (arrives < last) arrives = last;
            last = arrives;
            queue[qt % 4096][0] = arrives + shift;
            queue[qt++ % 4096][1] = k++;
        }
        for (int pass = 0; pass < 2; pass++) {
            double limit = pass ? t + slack : wake;
            while (qh < qt && queue[qh % 4096][0] <= limit && (!pass || jb_short(&jb, s.burst))) {
                long q = (long)queue[qh++ % 4096][1];
                for (int i = 0; i < pkt; i++) { pcm[2 * i] = sound[(q * pkt + i) % (long)(5 * s.src_rate)]; pcm[2 * i + 1] = -pcm[2 * i]; }
                jb_push(&jb, q * (long)pkt, pcm, pkt, s.src_rate, q == 0);
            }
            if (!pass) jb_observe(&jb, s.burst, (int64_t)(wake * 1e9) + 1);
        }
        jb_render(&jb, buf, s.burst);

        // From the end of recording a packet to its first frame leaving for the device.
        double lat = t + s.burst / drate - ((double)jb.r + jb.frac + pkt) / srate;
        r.end = lat;
        double energy = 0;
        for (int i = 0; i < s.burst; i++) {
            double y = buf[2 * i], c = fabs(y - 2 * cos(2 * PI * 997 / 48000) * prev[0] + prev[1]);  // zero for the pure tone
            if (t > warm && c > r.click) r.click = c;
            prev[1] = prev[0];
            prev[0] = y;
            energy += y * y;
        }
        level = level ? level * 0.7 + energy * 0.3 : energy;       // about 5 ms
        if (t > event && r.recover < 0 && !jb.starved && lat < 0.030) r.recover = t - event;
        if (t < warm) continue;
        if (warm_late < 0) warm_late = jb.late;
        r.avg += lat;
        cnt++;
        if (lat < r.min) r.min = lat;
        if (lat > r.max) r.max = lat;
        if (level < r.dip) r.dip = level;
    }
    r.avg /= cnt ? cnt : 1;
    r.late = jb.late - warm_late;
    r.stalls = jb.stalls;
    r.jumps = jb.jumps;
    return r;
}

static Res show(const char *name, Sim s) {
    Res r = run(s);
    printf("%-28s %4.1f ms (%4.1f-%4.1f), end %4.1f | gaps/min %4.2f, stalls %ld, jumps %ld | drift %+4.0f ppm, guard %4.1f ms",
        name, r.avg * 1e3, r.min * 1e3, r.max * 1e3, r.end * 1e3, r.late / (s.secs - 30) * 60, r.stalls, r.jumps, (jb.drift + jb.corr) * 1e6, jb.guard * 1e3);
    if (r.recover >= 0 && (s.stall_len || s.freeze_len || s.shift_len)) printf(" | back after %.0f ms", r.recover * 1e3);
    printf("\n");
    return r;
}

// ---- resampler -----------------------------------------------------------------

// Signal to noise at a fixed speed, by least-squares sine fit.
static double snr(double rate, double freq, double speed) {
    static float in[2 * 512], out[2 * 64];
    static double y[48000];
    jb_init(&jb, 48000, 0.001);
    long pos = 0;
    int n = 0;
    for (int i = 0; i < 400; i++, pos += 256) {
        for (int m = 0; m < 256; m++) in[2 * m] = in[2 * m + 1] = (float)(0.5 * sin(2 * PI * freq * (pos + m) / rate));
        jb_push(&jb, pos, in, 256, rate, i == 0);
        if (i == 0) { jb.r = 0; jb.frac = 0; jb.fresh = 0; }
        while (jb.w - jb.r > 300 && n < 48000) {
            double step = rate / 48000 * (1 + speed);
            jb_mix(&jb, jb.r, jb.frac, step, out, 64);
            jb_move(&jb, 64 * step);
            for (int m = 0; m < 64 && n < 48000; m++) y[n++] = out[2 * m];
        }
    }
    double w = 2 * PI * freq * (1 + speed) / 48000, ss = 0, cc = 0, sc = 0, ys = 0, yc = 0;
    for (int i = 400; i < n; i++) { double sn = sin(w * i), cs = cos(w * i); ss += sn * sn; cc += cs * cs; sc += sn * cs; ys += y[i] * sn; yc += y[i] * cs; }
    double det = ss * cc - sc * sc, a = (ys * cc - yc * sc) / det, b = (yc * ss - ys * sc) / det, e = 0, p = 0;
    for (int i = 400; i < n; i++) { double f = a * sin(w * i) + b * cos(w * i); e += (y[i] - f) * (y[i] - f); p += f * f; }
    return 10 * log10(p / (e + 1e-30));
}

static void resampler(void) {
    static const struct { double rate, f, speed, least; } q[] = {
        {48000, 997, 0.0005, 95}, {48000, 10007, 0.0005, 85}, {48000, 16001, -0.0013, 75}, {44100, 997, 0, 95},
        {44100, 15013, 0.0002, 75}, {96000, 997, 0, 90}, {96000, 10007, 0, 75}, {192000, 997, 0, 80}};
    for (int i = 0; i < 8; i++) {
        double v = snr(q[i].rate, q[i].f, q[i].speed);
        printf("resampler: %6.0f Hz source, %5.0f Hz tone, speed %+.2f %%: noise %.0f dB down\n", q[i].rate, q[i].f, q[i].speed * 100, v);
        check("noise", v > q[i].least);
    }
    static float in[2 * 480], out[2 * 256];
    jb_init(&jb, 48000, 0.001);
    for (int i = 0; i < 960; i++) in[i] = (float)(rnd() * 2 - 1);
    jb_push(&jb, 0, in, 480, 48000, 1);
    jb_mix(&jb, 100, 0, 1.0, out, 256);
    int same = !memcmp(out, in + 200, sizeof out);
    printf("resampler: at normal speed %s\n", same ? "bit-exact" : "ALTERED");
    check("bit-exact", same);
}

// ---- cases -----------------------------------------------------------------------

int main(int argc, char **argv) {
    int which = argc > 1 ? atoi(argv[1]) : 0;
    if (argc > 2) load(argv[2]);
    Res r;
    switch (which) {
    case 0: resampler(); break;
    case 1:
        r = show("calm USB, 20 min", (Sim){.secs = 1200, .src_ppm = 25, .kind = SMOOTH});
        check("no gaps", r.late == 0);
        check("latency", r.avg < 0.007);
        break;
    case 2:
        r = show("busy device, 60 min", (Sim){.secs = 3600, .src_ppm = 25, .kind = ROUGH});
        check("gaps", r.late <= 3600 / 60 * 1.5);
        check("latency", r.avg < 0.015);
        break;
    case 3:
        if (!trace_n) break;
        r = show("recorded trace, 60 min", (Sim){.secs = 3600, .src_ppm = 25, .kind = RECORDED});
        check("gaps", r.late <= 3600 / 60 * 1.5);
        check("latency", r.avg < 0.018);
        break;
    case 4:
        r = show("PC clock fast by 150 ppm", (Sim){.secs = 1200, .src_ppm = 150, .kind = SMOOTH});
        check("holds", r.avg < 0.010 && r.late <= 5);
        break;
    case 5:
        r = show("PC clock slow by 190 ppm", (Sim){.secs = 1200, .src_ppm = -150, .dac_ppm = 40, .kind = SMOOTH});
        check("holds", r.avg < 0.010 && r.late <= 5);
        break;
    case 6:
        r = show("USB stall, 3 s", (Sim){.secs = 90, .stall_at = 60, .stall_len = 3, .resume = 0.02});
        check("back quickly", r.recover >= 0 && r.recover < 0.1 && r.end < 0.012);
        r = show("USB stall, 120 ms", (Sim){.secs = 90, .stall_at = 60, .stall_len = 0.12});
        check("back quickly", r.recover >= 0 && r.recover < 0.1 && r.end < 0.012);
        break;
    case 7:
        r = show("player frozen, 3 s", (Sim){.secs = 90, .freeze_at = 60, .freeze_len = 3});
        check("back quickly", r.recover >= 0 && r.recover < 0.1 && r.end < 0.012);
        r = show("capture lost 50 ms", (Sim){.secs = 90, .shift_at = 60, .shift_len = 0.05});
        check("back quickly", r.recover < 0 || r.recover < 0.25);
        break;
    case 8:
        r = show("44.1 kHz source", (Sim){.secs = 300, .src_rate = 44100, .src_ppm = 10, .kind = SMOOTH});
        check("latency", r.avg < 0.008 && r.late == 0);
        r = show("96 kHz source", (Sim){.secs = 300, .src_rate = 96000, .kind = SMOOTH});
        check("latency", r.avg < 0.008 && r.late == 0);
        break;
    case 9:
        r = show("callback of 192 frames", (Sim){.secs = 300, .burst = 192, .kind = SMOOTH});
        check("latency", r.avg < 0.010 && r.late == 0);
        r = show("callback of 1443 frames", (Sim){.secs = 120, .burst = 1443, .kind = SMOOTH});
        check("no gaps", r.late == 0);
        break;
    case 10: {      // concealed gaps must neither click nor drop out
        Res base = run((Sim){.secs = 200, .kind = SMOOTH});
        r = show("tone with concealed gaps", (Sim){.secs = 1200, .src_ppm = 25, .kind = ROUGH});
        printf("   largest click %.4f (steady tone %.4f)\n", r.click, base.click);
        check("there were gaps", r.late > 5);
        check("no clicks", r.click < 0.02);
        base = run((Sim){.secs = 200, .kind = SMOOTH, .chord = 1});
        r = show("chord with concealed gaps", (Sim){.secs = 1200, .src_ppm = 25, .kind = ROUGH, .chord = 1});
        printf("   deepest 5 ms level dip %.1f dB below the steady chord's lowest\n", 10 * log10(base.dip / r.dip));
        check("there were gaps", r.late > 3);
        check("no dropouts", r.dip > base.dip * 0.4);
        break;
    }
    default: return 99;
    }
    return fails != 0;
}
