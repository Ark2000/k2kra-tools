// USB speaker player for Android. Started over adb by usb_speaker_server.exe:
// audio packets arrive on stdin, text status lines leave on stdout, and the
// process ends when the PC closes the connection.
//
// It runs as the adb shell user instead of an app. That keeps it out of reach of
// the vendor power managers that freeze background apps, and lets it use AAudio's
// MMAP path, where our callback writes straight into the audio DSP's buffer.
#include "android.h"
#include "jitter.h"

#define MAGIC      0x32505355   // "USP2"
#define F_RESTART  1            // new source timeline
#define MAX_FRAMES 4800
#define MS         1000000LL

typedef struct {
    uint32_t magic, seq, frames, rate, flags, reserved;
    int64_t pc_ns;              // PC clock when the packet was captured
    int64_t pos;                // position of the first frame on the source timeline
} Header;                       // little endian, followed by float32 stereo frames

static int64_t now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000000000LL + t.tv_nsec;
}

static void sleep_ms(int ms) {
    struct timespec t = {ms / 1000, ms % 1000 * MS};
    clock_nanosleep(CLOCK_MONOTONIC, 0, &t, 0);
}

static void say(const char *f, ...) {
    char b[512];
    va_list a;
    va_start(a, f);
    int n = vsnprintf(b, sizeof b, f, a);
    va_end(a);
    if (n > (int)sizeof b - 1) n = sizeof b - 1;
    write(1, b, n);             // never blocks; a full pipe just loses the line
}

// ---- receiving ------------------------------------------------------------

static Jitter jb;
static unsigned char in[256 * 1024] __attribute__((aligned(16)));
static int in_have;
static volatile int eof, garbage, urgent;
static Header last_h;           // newest packet, and when it arrived
static int64_t last_rx;

static int trace;               // --trace: report the arrival time of every packet
static struct { int64_t pc, rx; } tr[4096];
static volatile unsigned tr_w;
static unsigned tr_r;

static void take(int64_t t) {
    for (;;) {
        ssize_t n = read(0, in + in_have, sizeof in - in_have);
        if (n == 0) eof = 1;
        if (n <= 0) return;
        in_have += n;
        int p = 0;
        while (in_have - p >= (int)sizeof(Header)) {
            Header h;
            memcpy(&h, in + p, sizeof h);
            if (h.magic != MAGIC || h.frames > MAX_FRAMES || h.rate < 8000 || h.rate > 384000) { garbage = 1; return; }
            int size = sizeof h + h.frames * 8;
            if (in_have - p < size) break;
            jb_push(&jb, h.pos, (const float *)(in + p + sizeof h), h.frames, h.rate, h.flags & F_RESTART);
            if (last_rx && t - last_rx > 50 * MS) urgent = 1;   // the PC may be holding back until it hears from us
            last_h = h;
            last_rx = t;
            if (trace) { tr[tr_w % 4096].pc = h.pc_ns; tr[tr_w % 4096].rx = t; __sync_synchronize(); tr_w++; }
            p += size;
        }
        memmove(in, in + p, in_have - p);
        in_have -= p;
    }
}

// ---- playing --------------------------------------------------------------

static Stream *stream;
static volatile int broken;     // the stream reported an error
static volatile int64_t alive;  // time of the last callback
static int burst, bufsize, is_mmap, exclusive;
static int64_t written, due, slack, saved;
static volatile float peak;     // loudest sample since the last status line

// Consistent snapshot for the status line: output frame `written` plays source
// position `pos` at `step` source frames per output frame.
static volatile unsigned snap_seq;
static struct { int64_t written, rx, pkt_pos, pc_ns; double pos, step; uint32_t seq; } snap;

static int on_audio(Stream *s, void *user, void *out, int n) {
    int64_t t = now();
    take(t);
    jb_observe(&jb, n, t);
    // The device still holds a little audio, so data that is only just late can
    // be waited for. Count from when this callback should have come.
    due = !due || t < due || t - due > 20 * MS ? t : due + (t - due) / 64;
    int64_t limit = due + slack;
    due += n * 1000000000LL / 48000;
    int late = jb_short(&jb, n);
    while (late && !eof) {
        int64_t left = limit - now();
        if (left <= 0) break;
        struct pollfd p = {0, POLLIN, 0};
        struct timespec ts = {0, left};
        if (ppoll(&p, 1, &ts, 0) <= 0) break;
        take(now());
        if (!jb_short(&jb, n)) { late = 0; saved++; }
    }
    double pos = (double)jb.r + jb.frac, step = jb_step(&jb);
    jb_render(&jb, out, n);
    float top = peak;
    for (int i = 0; i < 2 * n; i++) {
        float v = ((float *)out)[i];
        if (v > top || -v > top) top = v < 0 ? -v : v;
    }
    peak = top;

    snap_seq++;
    __sync_synchronize();
    snap.written = written;
    snap.pos = pos;
    snap.step = step;
    snap.seq = last_h.seq;
    snap.pc_ns = last_h.pc_ns;
    snap.pkt_pos = last_h.pos;
    snap.rx = last_rx;
    __sync_synchronize();
    snap_seq++;
    written += n;
    alive = t;
    return 0;
}

static void on_error(Stream *s, void *user, int error) { broken = error ? error : -1; }

// The vendor's libaaudio asks a per-app allow list before using MMAP. These two
// functions take the place of its own, so the platform default applies.
static int no_mmap;
__attribute__((visibility("default"), used)) bool _ZN6aaudio18AudioStreamBuilder17isMmapModeAllowedEb(void *self, bool allowed) { return allowed && !no_mmap; }
__attribute__((visibility("default"), used)) bool _ZN6aaudio18AudioStreamBuilder19isFastEffectAllowedEb(void *self, bool allowed) { return allowed; }

static void set_buffer(int frames) {
    int got = AAudioStream_setBufferSizeInFrames(stream, frames);
    if (got > 0) bufsize = got;
    // How long a callback may wait: MMAP asks for the next burst with the buffer
    // still full, the ordinary mixer only once there is room for it. Leave one
    // burst for the device to fetch and 0.4 ms for our own rendering.
    slack = (int64_t)(bufsize - burst * (is_mmap ? 1 : 2)) * 1000000000LL / 48000 - 400000;
    if (slack < 0) slack = 0;
    jb.guard_base = 0.0015 - slack * 1e-9;
}

static int open_once(void) {
    Builder *b;
    if (AAudio_createStreamBuilder(&b)) return -1;
    AAudioStreamBuilder_setPerformanceMode(b, AAUDIO_PERFORMANCE_MODE_LOW_LATENCY);
    AAudioStreamBuilder_setSharingMode(b, AAUDIO_SHARING_MODE_EXCLUSIVE);
    AAudioStreamBuilder_setFormat(b, AAUDIO_FORMAT_PCM_FLOAT);
    AAudioStreamBuilder_setChannelCount(b, 2);
    AAudioStreamBuilder_setSampleRate(b, 48000);
    AAudioStreamBuilder_setDataCallback(b, on_audio, 0);
    AAudioStreamBuilder_setErrorCallback(b, on_error, 0);
    void (*set)(Builder *, int);
    if ((set = dlsym(0, "AAudioStreamBuilder_setUsage"))) set(b, 1);         // media
    if ((set = dlsym(0, "AAudioStreamBuilder_setContentType"))) set(b, 2);   // music
    broken = 0;
    due = written = 0;
    int e = AAudioStreamBuilder_openStream(b, &stream);
    AAudioStreamBuilder_delete(b);
    if (e) { say("W open failed: %s\n", AAudio_convertResultToText(e)); return -1; }
    int (*mmap)(Stream *) = dlsym(0, "AAudioStream_isMMapUsed");
    is_mmap = mmap && mmap(stream);
    exclusive = AAudioStream_getSharingMode(stream) == AAUDIO_SHARING_MODE_EXCLUSIVE;
    return 0;
}

static int open_stream(void) {
    if (open_once()) return -1;
    if (!no_mmap && !(is_mmap && exclusive)) {
        // The system may still be closing the stream of an earlier run. Ask once more.
        AAudioStream_close(stream);
        sleep_ms(500);
        if (open_once()) return -1;
    }
    burst = AAudioStream_getFramesPerBurst(stream);
    set_buffer(burst * 2);
    alive = now();
    int e = AAudioStream_requestStart(stream);
    if (e) { say("W start failed: %s\n", AAudio_convertResultToText(e)); AAudioStream_close(stream); return -1; }
    say("H mmap=%d exclusive=%d burst=%d buffer=%d\n", is_mmap, exclusive, burst, bufsize);
    return 0;
}

// ---- keeping the small cores awake ---------------------------------------

// A packet passes through several threads before it gets here (USB interrupt,
// two in adbd), and a core that dozed off needs over a millisecond to wake up for
// each. While audio is playing, a thread of the lowest scheduling class spins on
// every small core, so that they neither doze off nor clock down. It only uses
// time nobody else wants. Measured: hiccups over 3 ms drop from 78 to 7 a minute.
static volatile int64_t busy_until;

static void *spin(void *core) {
    unsigned long mask = 1UL << (long)core;
    int zero = 0;
    if (sched_setaffinity(0, sizeof mask, &mask) || sched_setscheduler(0, SCHED_IDLE, &zero)) return 0;
    for (;;) {
        while (now() < busy_until) for (volatile int i = 0; i < 2000; i++) {}
        sleep_ms(20);
    }
}

static int capacity(int core) {
    char path[64], b[16];
    snprintf(path, sizeof path, "/sys/devices/system/cpu/cpu%d/cpu_capacity", core);
    int fd = open(path, O_RDONLY), n = 0;
    if (fd < 0) return -1;
    n = read(fd, b, sizeof b - 1);
    close(fd);
    if (n <= 0) return -1;
    b[n] = 0;
    return atoi(b);
}

static void start_spinning(void) {
    int low = 1 << 30, c;
    long thread;
    for (int i = 0; i < 16; i++) if ((c = capacity(i)) > 0 && c < low) low = c;
    for (long i = 0; i < 16; i++) if (capacity(i) == low) pthread_create(&thread, 0, spin, (void *)i);
}

// ---- status and supervision ------------------------------------------------

static void report(void) {
    unsigned a;
    typeof(snap) s;
    int tries = 0;
    do { a = snap_seq; __sync_synchronize(); s = snap; __sync_synchronize(); } while ((a & 1 || a != snap_seq) && ++tries < 100);
    int64_t f, ft, dac = 0;
    if (s.step > 0 && AAudioStream_getTimestamp(stream, CLOCK_MONOTONIC, &f, &ft) == 0)   // when the first frame of the newest packet is heard
        dac = ft + (int64_t)(((double)(s.written - f) + ((double)s.pkt_pos - s.pos) / s.step) * 1e9 / 48000);
    double us = 1e6 / jb.rate;
    say("S seq=%u pc=%lld rx=%lld tx=%lld dac=%lld margin=%d guard=%d err=%d ppm=%d late=%lld saved=%lld stalls=%lld jumps=%lld lost=%lld xruns=%d buffer=%d peak=%d\n",
        s.seq, (long long)s.pc_ns, (long long)s.rx, (long long)now(), (long long)dac,
        jb.started ? (int)((jb_level(&jb) - jb.low) * us) : 0, (int)(jb.guard * 1e6), (int)(jb.err * us), (int)((jb.drift + jb.corr) * 1e6),
        (long long)jb.late, (long long)saved, (long long)jb.stalls, (long long)jb.jumps, (long long)jb.lost, AAudioStream_getXRunCount(stream), bufsize, (int)(peak * 1e6f));
    peak = 0;
}

static void *deadline(void *arg) {      // closing a stuck stream may never return
    sleep_ms(3000);
    _exit(3);
}

int main(int argc, char **argv) {
    jb_init(&jb, 48000, 0.0015);
    int spinning = 1;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--no-mmap")) no_mmap = 1;
        if (!strcmp(argv[i], "--no-spin")) spinning = 0;
        if (!strcmp(argv[i], "--trace")) trace = 1;
        if (!strncmp(argv[i], "--margin=", 9)) jb.floor = atoi(argv[i] + 9) * 0.001;
    }
    setpriority(0, 0, -20);
    fcntl(0, F_SETFL, fcntl(0, F_GETFL) | O_NONBLOCK);
    fcntl(1, F_SETFL, fcntl(1, F_GETFL) | O_NONBLOCK);
    memset(in, 1, sizeof in);           // touch every page before real time starts
    jb.rate = 48000;
    jb_kernel(&jb);
    long thread;
    if (spinning) start_spinning();

    int fails = 0, xruns = 0, code = 0;
    int64_t opened = 0, reported = 0, quiet_xruns = 0;
    while (!eof && !garbage) {
        if (!stream) {
            if (open_stream()) {
                stream = 0;
                if (++fails > 20) { code = 2; break; }
                if (fails == 3) no_mmap = 1;
                for (int i = 0; i < 25 && !eof; i++) { sleep_ms(10); take(now()); }
                continue;
            }
            opened = quiet_xruns = now();
            xruns = 0;
        }
        sleep_ms(10);
        int64_t t = now();
        int stuck = t - alive > (written ? 1000 : 4000) * MS;   // Bluetooth starts slowly
        if (broken || stuck) {          // headphones plugged in, another app took the device, ...
            say("W stream lost: %s\n", stuck ? "no callbacks" : AAudio_convertResultToText(broken));
            if (stuck) { code = 3; break; }
            AAudioStream_requestStop(stream);
            sleep_ms(20);
            AAudioStream_close(stream);
            stream = 0;
            if (t - opened > 30000 * MS) fails = 0;
            else if (++fails == 3) no_mmap = 1;
            continue;
        }
        if (jb.started && (double)jb.loud > (double)jb.r - 10 * jb.rate) busy_until = t + 100 * MS;

        int x = AAudioStream_getXRunCount(stream);
        if (x > xruns && t - opened > 500 * MS && bufsize < burst * 8) { set_buffer(bufsize + burst); quiet_xruns = t; }
        else if (t - quiet_xruns > 600000 * MS && bufsize > burst * 2) { set_buffer(bufsize - burst); quiet_xruns = t; }
        xruns = x;

        if (urgent || t - reported >= 100 * MS) {
            urgent = 0;
            reported = t;
            report();
        }
        while (trace && tr_r != tr_w) {
            char b[480];
            int n = 0;
            for (; tr_r != tr_w && n < 420; tr_r++) n += snprintf(b + n, sizeof b - n, "P %lld %lld\n", (long long)tr[tr_r % 4096].pc, (long long)tr[tr_r % 4096].rx);
            write(1, b, n);
        }
    }
    if (garbage) { say("W bad packet\n"); code = 4; }
    pthread_create(&thread, 0, deadline, 0);
    if (stream) { AAudioStream_requestStop(stream); AAudioStream_close(stream); }
    _exit(code);
}
