// The few Android system functions the player uses, declared by hand so that it
// builds without the NDK. build.py makes link stubs from the same names.
#pragma once
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

typedef long ssize_t;
struct timespec { long tv_sec, tv_nsec; };
struct pollfd { int fd; short events, revents; };
#define POLLIN 1
#define O_RDONLY 0
#define O_NONBLOCK 04000
#define F_GETFL 3
#define F_SETFL 4
#define CLOCK_MONOTONIC 1
#define SCHED_IDLE 5

int open(const char *, int, ...);
int close(int);
ssize_t read(int, void *, size_t);
ssize_t write(int, const void *, size_t);
int fcntl(int, int, ...);
int ppoll(struct pollfd *, unsigned long, const struct timespec *, const void *);
int clock_gettime(int, struct timespec *);
int clock_nanosleep(int, int, const struct timespec *, struct timespec *);
int setpriority(int, int, int);
int sched_setaffinity(int, size_t, const void *);
int sched_setscheduler(int, int, const void *);
int pthread_create(long *, const void *, void *(*)(void *), void *);
void _exit(int) __attribute__((noreturn));
int atoi(const char *);
int strcmp(const char *, const char *);
int strncmp(const char *, const char *, size_t);
int snprintf(char *, size_t, const char *, ...);
int vsnprintf(char *, size_t, const char *, va_list);
void *memcpy(void *, const void *, size_t);
void *memmove(void *, const void *, size_t);
void *memset(void *, int, size_t);
void *dlsym(void *, const char *);
double sin(double);

// AAudio, all available since Android 8.0. Newer calls are looked up at run time.
typedef struct AAudioStreamBuilder Builder;
typedef struct AAudioStream Stream;
enum { AAUDIO_FORMAT_PCM_FLOAT = 2, AAUDIO_SHARING_MODE_EXCLUSIVE = 0, AAUDIO_PERFORMANCE_MODE_LOW_LATENCY = 12 };

int AAudio_createStreamBuilder(Builder **);
void AAudioStreamBuilder_setSharingMode(Builder *, int);
void AAudioStreamBuilder_setPerformanceMode(Builder *, int);
void AAudioStreamBuilder_setFormat(Builder *, int);
void AAudioStreamBuilder_setChannelCount(Builder *, int);
void AAudioStreamBuilder_setSampleRate(Builder *, int);
void AAudioStreamBuilder_setDataCallback(Builder *, int (*)(Stream *, void *, void *, int), void *);
void AAudioStreamBuilder_setErrorCallback(Builder *, void (*)(Stream *, void *, int), void *);
int AAudioStreamBuilder_openStream(Builder *, Stream **);
int AAudioStreamBuilder_delete(Builder *);
int AAudioStream_requestStart(Stream *);
int AAudioStream_requestStop(Stream *);
int AAudioStream_close(Stream *);
int AAudioStream_getFramesPerBurst(Stream *);
int AAudioStream_getBufferCapacityInFrames(Stream *);
int AAudioStream_setBufferSizeInFrames(Stream *, int);
int AAudioStream_getXRunCount(Stream *);
int AAudioStream_getTimestamp(Stream *, int, int64_t *, int64_t *);
int AAudioStream_getSharingMode(Stream *);
int AAudioStream_getSampleRate(Stream *);
const char *AAudio_convertResultToText(int);
