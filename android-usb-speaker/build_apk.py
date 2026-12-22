#!/usr/bin/env python3
"""
Zero-SDK pure-Python Android APK builder for android-usb-speaker.

Generates a signed (~6 KB) Android APK (package: local.k2kra.usbspeaker)
that streams uncompressed 48 kHz 16-bit stereo PCM over USB (`adb reverse
tcp:65531 tcp:65531`) directly into Android's hardware FastMixer path
(`AudioTrack.PERFORMANCE_MODE_LOW_LATENCY`).

Features:
  - No JDK, Gradle, or Android SDK required (Python stdlib + cryptography)
  - PowerManager PARTIAL_WAKE_LOCK to prevent OEM background throttling
  - 2880-frame (60 ms) FastMixer buffer with instant 1440-frame (30 ms) prefill
  - Closed-loop clock-drift servo comparing framesWritten vs hardware
    getPlaybackHeadPosition() (+/-1 frame micro-adjust keeps fill in 20..45 ms
    indefinitely, eliminating crystal drift between PC and Android DAC)
  - Backlog cap: after a stall, late packets are discarded until AudioTrack
    fill + unread socket data is at most 60 ms, so latency cannot accumulate
"""

import datetime
import hashlib
import os
import struct
import zipfile
import zlib

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID


# =============================================================================
# 1. Binary AndroidManifest.xml (AXML) builder
# =============================================================================

RES_XML_TYPE = 0x0003
RES_STRING_POOL_TYPE = 0x0001
RES_XML_START_NAMESPACE_TYPE = 0x0100
RES_XML_END_NAMESPACE_TYPE = 0x0101
RES_XML_START_ELEMENT_TYPE = 0x0102
RES_XML_END_ELEMENT_TYPE = 0x0103
RES_XML_RESOURCE_MAP_TYPE = 0x0180

TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11
TYPE_INT_BOOLEAN = 0x12

ANDROID_NS = "http://schemas.android.com/apk/res/android"
PKG_NAME = "local.k2kra.usbspeaker"

ATTR_RES_IDS = {
    "label": 0x01010001,
    "name": 0x01010003,
    "exported": 0x01010010,
    "minSdkVersion": 0x0101020C,
    "versionCode": 0x0101021B,
    "versionName": 0x0101021C,
    "targetSdkVersion": 0x01010270,
    "foregroundServiceType": 0x01010599,
}


def build_axml_manifest() -> bytes:
    res_names = sorted(ATTR_RES_IDS.keys(), key=lambda k: ATTR_RES_IDS[k])
    res_ids = [ATTR_RES_IDS[k] for k in res_names]
    strings = list(res_names)

    def sidx(s: str) -> int:
        if s not in strings:
            strings.append(s)
        return strings.index(s)

    ns_prefix = sidx("android")
    ns_uri = sidx(ANDROID_NS)
    body = bytearray()

    def chunk(ctype: int, header_extra: bytes, payload: bytes) -> bytes:
        header_size = 8 + len(header_extra)
        total_size = header_size + len(payload)
        return struct.pack("<HHI", ctype, header_size, total_size) + header_extra + payload

    def start_ns(prefix_i: int, uri_i: int, line: int) -> bytes:
        return chunk(RES_XML_START_NAMESPACE_TYPE, struct.pack("<II", line, 0xFFFFFFFF), struct.pack("<II", prefix_i, uri_i))

    def end_ns(prefix_i: int, uri_i: int, line: int) -> bytes:
        return chunk(RES_XML_END_NAMESPACE_TYPE, struct.pack("<II", line, 0xFFFFFFFF), struct.pack("<II", prefix_i, uri_i))

    def start_elem(tag: str, attrs: list, line: int) -> bytes:
        attr_bytes = bytearray()
        for a_ns, a_name, a_raw, a_type, a_data in attrs:
            raw_idx = sidx(a_raw) if a_raw is not None else 0xFFFFFFFF
            data_val = sidx(a_data) if a_type == TYPE_STRING else a_data
            attr_bytes += struct.pack("<IIIHBBI", a_ns, sidx(a_name), raw_idx, 8, 0, a_type, data_val)
        payload = struct.pack("<IIHHHHHH", 0xFFFFFFFF, sidx(tag), 0x14, 0x14, len(attrs), 0, 0, 0) + bytes(attr_bytes)
        return chunk(RES_XML_START_ELEMENT_TYPE, struct.pack("<II", line, 0xFFFFFFFF), payload)

    def end_elem(tag: str, line: int) -> bytes:
        return chunk(RES_XML_END_ELEMENT_TYPE, struct.pack("<II", line, 0xFFFFFFFF), struct.pack("<II", 0xFFFFFFFF, sidx(tag)))

    body += start_ns(ns_prefix, ns_uri, 1)
    body += start_elem(
        "manifest",
        [
            (ns_uri, "versionCode", None, TYPE_INT_DEC, 1),
            (ns_uri, "versionName", "1.0", TYPE_STRING, "1.0"),
            (0xFFFFFFFF, "package", PKG_NAME, TYPE_STRING, PKG_NAME),
        ],
        2,
    )
    body += start_elem(
        "uses-sdk",
        [
            (ns_uri, "minSdkVersion", None, TYPE_INT_DEC, 26),
            (ns_uri, "targetSdkVersion", None, TYPE_INT_DEC, 34),
        ],
        3,
    )
    body += end_elem("uses-sdk", 3)

    for perm in (
        "android.permission.INTERNET",
        "android.permission.WAKE_LOCK",
        "android.permission.FOREGROUND_SERVICE",
        "android.permission.FOREGROUND_SERVICE_MEDIA_PLAYBACK",
    ):
        body += start_elem("uses-permission", [(ns_uri, "name", perm, TYPE_STRING, perm)], 4)
        body += end_elem("uses-permission", 4)

    body += start_elem("application", [(ns_uri, "label", "UsbSpeaker", TYPE_STRING, "UsbSpeaker")], 5)
    body += start_elem(
        "service",
        [
            (ns_uri, "name", ".SpeakerService", TYPE_STRING, ".SpeakerService"),
            (ns_uri, "exported", None, TYPE_INT_BOOLEAN, 0xFFFFFFFF),
            (ns_uri, "foregroundServiceType", None, TYPE_INT_HEX, 0x00000002),
        ],
        6,
    )
    body += end_elem("service", 6)
    body += end_elem("application", 7)
    body += end_elem("manifest", 8)
    body += end_ns(ns_prefix, ns_uri, 8)

    offsets = []
    str_data = bytearray()
    for s in strings:
        offsets.append(len(str_data))
        encoded = s.encode("utf-16le")
        str_data += struct.pack("<H", len(encoded) // 2) + encoded + b"\x00\x00"
    while len(str_data) % 4 != 0:
        str_data += b"\x00"

    sp_header_size = 28
    strings_start = sp_header_size + 4 * len(strings)
    sp_total_size = strings_start + len(str_data)
    string_pool = (
        struct.pack("<HHIIIIII", RES_STRING_POOL_TYPE, sp_header_size, sp_total_size, len(strings), 0, 0, strings_start, 0)
        + b"".join(struct.pack("<I", o) for o in offsets)
        + bytes(str_data)
    )
    res_map_payload = b"".join(struct.pack("<I", r) for r in res_ids)
    res_map = struct.pack("<HHI", RES_XML_RESOURCE_MAP_TYPE, 8, 8 + len(res_map_payload)) + res_map_payload
    full_payload = string_pool + res_map + bytes(body)
    return struct.pack("<HHI", RES_XML_TYPE, 8, 8 + len(full_payload)) + full_payload


# =============================================================================
# 2. Minimal DEX (classes.dex) builder for SpeakerService
# =============================================================================

def uleb128(val: int) -> bytes:
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def align4(buf: bytearray) -> None:
    while len(buf) % 4 != 0:
        buf.append(0)


def build_dex() -> bytes:
    T_V = "V"
    T_Z = "Z"
    T_I = "I"
    T_J = "J"
    T_B_ARR = "[B"
    T_OBJ = "Ljava/lang/Object;"
    T_STR = "Ljava/lang/String;"
    T_CS = "Ljava/lang/CharSequence;"
    T_RUN = "Ljava/lang/Runnable;"
    T_THR = "Ljava/lang/Thread;"
    T_SYS = "Ljava/lang/System;"
    T_IS = "Ljava/io/InputStream;"
    T_DIS = "Ljava/io/DataInputStream;"
    T_SOCK = "Ljava/net/Socket;"
    T_CTX = "Landroid/content/Context;"
    T_INTENT = "Landroid/content/Intent;"
    T_IBIND = "Landroid/os/IBinder;"
    T_PROC = "Landroid/os/Process;"
    T_PM = "Landroid/os/PowerManager;"
    T_WL = "Landroid/os/PowerManager$WakeLock;"
    T_SVC = "Landroid/app/Service;"
    T_NM = "Landroid/app/NotificationManager;"
    T_NC = "Landroid/app/NotificationChannel;"
    T_NOTIF = "Landroid/app/Notification;"
    T_NB = "Landroid/app/Notification$Builder;"
    T_AA = "Landroid/media/AudioAttributes;"
    T_AAB = "Landroid/media/AudioAttributes$Builder;"
    T_AF = "Landroid/media/AudioFormat;"
    T_AFB = "Landroid/media/AudioFormat$Builder;"
    T_AT = "Landroid/media/AudioTrack;"
    T_ATB = "Landroid/media/AudioTrack$Builder;"
    T_SELF = "L" + PKG_NAME.replace(".", "/") + "/SpeakerService;"

    all_types = [
        T_V, T_Z, T_I, T_J, T_B_ARR, T_OBJ, T_STR, T_CS, T_RUN, T_THR, T_SYS,
        T_IS, T_DIS, T_SOCK, T_CTX, T_INTENT, T_IBIND, T_PROC, T_PM, T_WL, T_SVC,
        T_NM, T_NC, T_NOTIF, T_NB, T_AA, T_AAB, T_AF, T_AFB, T_AT, T_ATB, T_SELF,
    ]

    proto_defs = [
        ("V", T_V, []),
        ("VI", T_V, [T_I]),
        ("VJ", T_V, [T_J]),
        ("VZ", T_V, [T_Z]),
        ("VL", T_V, [T_RUN]),
        ("VL", T_V, [T_NC]),
        ("VL", T_V, [T_IS]),
        ("VLI", T_V, [T_STR, T_I]),
        ("VLL", T_V, [T_CTX, T_STR]),
        ("VIL", T_V, [T_I, T_NOTIF]),
        ("VLLI", T_V, [T_STR, T_CS, T_I]),
        ("VLII", T_V, [T_B_ARR, T_I, T_I]),
        ("VLILII", T_V, [T_OBJ, T_I, T_OBJ, T_I, T_I]),
        ("I", T_I, []),
        ("II", T_I, [T_I]),
        ("ILII", T_I, [T_INTENT, T_I, T_I]),
        ("IIII", T_I, [T_I, T_I, T_I]),
        ("ILII", T_I, [T_B_ARR, T_I, T_I]),
        ("LL", T_IBIND, [T_INTENT]),
        ("LL", T_OBJ, [T_STR]),
        ("LIL", T_WL, [T_I, T_STR]),
        ("LL", T_NB, [T_CS]),
        ("LI", T_NB, [T_I]),
        ("L", T_NOTIF, []),
        ("L", T_IS, []),
        ("LI", T_AAB, [T_I]),
        ("L", T_AA, []),
        ("LI", T_AFB, [T_I]),
        ("L", T_AF, []),
        ("LL", T_ATB, [T_AA]),
        ("LL", T_ATB, [T_AF]),
        ("LI", T_ATB, [T_I]),
        ("L", T_AT, []),
    ]

    method_defs = [
        (T_SVC, "<init>", (T_V, ())),
        (T_SVC, "onCreate", (T_V, ())),
        (T_SVC, "getSystemService", (T_OBJ, (T_STR,))),
        (T_SVC, "startForeground", (T_V, (T_I, T_NOTIF))),
        (T_PM, "newWakeLock", (T_WL, (T_I, T_STR))),
        (T_WL, "acquire", (T_V, ())),
        (T_NC, "<init>", (T_V, (T_STR, T_CS, T_I))),
        (T_NM, "createNotificationChannel", (T_V, (T_NC,))),
        (T_NB, "<init>", (T_V, (T_CTX, T_STR))),
        (T_NB, "setContentTitle", (T_NB, (T_CS,))),
        (T_NB, "setSmallIcon", (T_NB, (T_I,))),
        (T_NB, "build", (T_NOTIF, ())),
        (T_THR, "<init>", (T_V, (T_RUN,))),
        (T_THR, "start", (T_V, ())),
        (T_THR, "sleep", (T_V, (T_J,))),
        (T_SYS, "arraycopy", (T_V, (T_OBJ, T_I, T_OBJ, T_I, T_I))),
        (T_PROC, "setThreadPriority", (T_V, (T_I,))),
        (T_AAB, "<init>", (T_V, ())),
        (T_AAB, "setUsage", (T_AAB, (T_I,))),
        (T_AAB, "setContentType", (T_AAB, (T_I,))),
        (T_AAB, "build", (T_AA, ())),
        (T_AFB, "<init>", (T_V, ())),
        (T_AFB, "setEncoding", (T_AFB, (T_I,))),
        (T_AFB, "setSampleRate", (T_AFB, (T_I,))),
        (T_AFB, "setChannelMask", (T_AFB, (T_I,))),
        (T_AFB, "build", (T_AF, ())),
        (T_AT, "getMinBufferSize", (T_I, (T_I, T_I, T_I))),
        (T_AT, "getPlaybackHeadPosition", (T_I, ())),
        (T_AT, "setBufferSizeInFrames", (T_I, (T_I,))),
        (T_AT, "play", (T_V, ())),
        (T_AT, "write", (T_I, (T_B_ARR, T_I, T_I))),
        (T_ATB, "<init>", (T_V, ())),
        (T_ATB, "setAudioAttributes", (T_ATB, (T_AA,))),
        (T_ATB, "setAudioFormat", (T_ATB, (T_AF,))),
        (T_ATB, "setBufferSizeInBytes", (T_ATB, (T_I,))),
        (T_ATB, "setTransferMode", (T_ATB, (T_I,))),
        (T_ATB, "setPerformanceMode", (T_ATB, (T_I,))),
        (T_ATB, "build", (T_AT, ())),
        (T_SOCK, "<init>", (T_V, (T_STR, T_I))),
        (T_SOCK, "setTcpNoDelay", (T_V, (T_Z,))),
        (T_SOCK, "setReceiveBufferSize", (T_V, (T_I,))),
        (T_SOCK, "getInputStream", (T_IS, ())),
        (T_DIS, "<init>", (T_V, (T_IS,))),
        (T_DIS, "readFully", (T_V, (T_B_ARR, T_I, T_I))),
        (T_DIS, "available", (T_I, ())),
        (T_SELF, "<init>", (T_V, ())),
        (T_SELF, "onCreate", (T_V, ())),
        (T_SELF, "onStartCommand", (T_I, (T_INTENT, T_I, T_I))),
        (T_SELF, "onBind", (T_IBIND, (T_INTENT,))),
        (T_SELF, "run", (T_V, ())),
    ]

    S_NOTIF_SVC = "notification"
    S_POWER_SVC = "power"
    S_WL_TAG = "usbspeaker:audio"
    S_CH_ID = "usb_speaker"
    S_TITLE = "USB Speaker (Low Latency)"
    S_HOST = "127.0.0.1"

    str_set = set(all_types)
    for shorty, _, _ in proto_defs:
        str_set.add(shorty)
    for _, mname, _ in method_defs:
        str_set.add(mname)
    for lit in (S_NOTIF_SVC, S_POWER_SVC, S_WL_TAG, S_CH_ID, S_TITLE, S_HOST):
        str_set.add(lit)

    strings = sorted(str_set, key=lambda s: s.encode("utf-8"))
    sidx = {s: i for i, s in enumerate(strings)}

    types = sorted(all_types, key=lambda t: sidx[t])
    tidx = {t: i for i, t in enumerate(types)}

    protos = sorted(proto_defs, key=lambda p: (tidx[p[1]], tuple(tidx[x] for x in p[2])))
    pidx = {(p[1], tuple(p[2])): i for i, p in enumerate(protos)}

    methods = sorted(method_defs, key=lambda m: (tidx[m[0]], sidx[m[1]], pidx[m[2]]))
    midx = {m: i for i, m in enumerate(methods)}

    def op_10x(op): return [op]
    def op_20t(op, off): return [op, off & 0xFFFF]
    def op_11n(op, a, b): return [op | ((a & 0xF) << 8) | ((b & 0xF) << 12)]
    def op_11x(op, aa): return [op | ((aa & 0xFF) << 8)]
    def op_21s(op, aa, bbbb): return [op | ((aa & 0xFF) << 8), bbbb & 0xFFFF]
    def op_21c(op, aa, bbbb): return [op | ((aa & 0xFF) << 8), bbbb & 0xFFFF]
    def op_21t(op, aa, off): return [op | ((aa & 0xFF) << 8), off & 0xFFFF]
    def op_22t(op, a, b, off): return [op | ((a & 0xF) << 8) | ((b & 0xF) << 12), off & 0xFFFF]
    def op_22s(op, a, b, cccc): return [op | ((a & 0xF) << 8) | ((b & 0xF) << 12), cccc & 0xFFFF]
    def op_23x(op, aa, bb, cc): return [op | ((aa & 0xFF) << 8), (bb & 0xFF) | ((cc & 0xFF) << 8)]
    def op_31i(op, aa, val): return [op | ((aa & 0xFF) << 8), val & 0xFFFF, (val >> 16) & 0xFFFF]
    def op_22c(op, a, b, cccc): return [op | ((a & 0xF) << 8) | ((b & 0xF) << 12), cccc & 0xFFFF]
    def op_35c(op, mi, regs):
        cnt = len(regs)
        r = regs + [0] * (5 - cnt)
        return [
            op | ((r[4] & 0xF) << 8) | ((cnt & 0xF) << 12),
            mi & 0xFFFF,
            (r[0] & 0xF) | ((r[1] & 0xF) << 4) | ((r[2] & 0xF) << 8) | ((r[3] & 0xF) << 12),
        ]

    OP_MOVE_RESULT = 0x0A
    OP_MOVE_RESULT_OBJECT = 0x0C
    OP_MOVE_EXCEPTION = 0x0D
    OP_RETURN_VOID = 0x0E
    OP_RETURN = 0x0F
    OP_RETURN_OBJECT = 0x11
    OP_CONST_4 = 0x12
    OP_CONST_16 = 0x13
    OP_CONST = 0x14
    OP_CONST_WIDE_16 = 0x16
    OP_CONST_STRING = 0x1A
    OP_CHECK_CAST = 0x1F
    OP_NEW_INSTANCE = 0x22
    OP_NEW_ARRAY = 0x23
    OP_GOTO_16 = 0x29
    OP_IF_LT = 0x34
    OP_IF_GT = 0x36
    OP_IF_LTZ = 0x3A
    OP_INVOKE_VIRTUAL = 0x6E
    OP_INVOKE_SUPER = 0x6F
    OP_INVOKE_DIRECT = 0x70
    OP_INVOKE_STATIC = 0x71
    OP_ADD_INT = 0x90
    OP_SUB_INT = 0x91
    OP_ADD_INT_LIT16 = 0xD0
    OP_SHL_INT_LIT8 = 0xE0

    code_init = (
        op_35c(OP_INVOKE_DIRECT, midx[(T_SVC, "<init>", (T_V, ()))], [0])
        + op_10x(OP_RETURN_VOID)
    )
    code_onbind = op_11n(OP_CONST_4, 0, 0) + op_11x(OP_RETURN_OBJECT, 0)
    code_onstart = op_11n(OP_CONST_4, 0, 1) + op_11x(OP_RETURN, 0)

    code_oncreate = (
        op_35c(OP_INVOKE_SUPER, midx[(T_SVC, "onCreate", (T_V, ()))], [5])
        + op_21c(OP_CONST_STRING, 1, sidx[S_POWER_SVC])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_SVC, "getSystemService", (T_OBJ, (T_STR,)))], [5, 1])
        + op_11x(OP_MOVE_RESULT_OBJECT, 0)
        + op_21c(OP_CHECK_CAST, 0, tidx[T_PM])
        + op_11n(OP_CONST_4, 1, 1)
        + op_21c(OP_CONST_STRING, 2, sidx[S_WL_TAG])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_PM, "newWakeLock", (T_WL, (T_I, T_STR)))], [0, 1, 2])
        + op_11x(OP_MOVE_RESULT_OBJECT, 0)
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_WL, "acquire", (T_V, ()))], [0])
        + op_21c(OP_CONST_STRING, 1, sidx[S_NOTIF_SVC])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_SVC, "getSystemService", (T_OBJ, (T_STR,)))], [5, 1])
        + op_11x(OP_MOVE_RESULT_OBJECT, 0)
        + op_21c(OP_CHECK_CAST, 0, tidx[T_NM])
        + op_21c(OP_NEW_INSTANCE, 1, tidx[T_NC])
        + op_21c(OP_CONST_STRING, 2, sidx[S_CH_ID])
        + op_21c(OP_CONST_STRING, 3, sidx[S_TITLE])
        + op_11n(OP_CONST_4, 4, 2)
        + op_35c(OP_INVOKE_DIRECT, midx[(T_NC, "<init>", (T_V, (T_STR, T_CS, T_I)))], [1, 2, 3, 4])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_NM, "createNotificationChannel", (T_V, (T_NC,)))], [0, 1])
        + op_21c(OP_NEW_INSTANCE, 0, tidx[T_NB])
        + op_35c(OP_INVOKE_DIRECT, midx[(T_NB, "<init>", (T_V, (T_CTX, T_STR)))], [0, 5, 2])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_NB, "setContentTitle", (T_NB, (T_CS,)))], [0, 3])
        + op_31i(OP_CONST, 1, 0x01080024)
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_NB, "setSmallIcon", (T_NB, (T_I,)))], [0, 1])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_NB, "build", (T_NOTIF, ()))], [0])
        + op_11x(OP_MOVE_RESULT_OBJECT, 0)
        + op_11n(OP_CONST_4, 1, 1)
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_SVC, "startForeground", (T_V, (T_I, T_NOTIF)))], [5, 1, 0])
        + op_21c(OP_NEW_INSTANCE, 0, tidx[T_THR])
        + op_35c(OP_INVOKE_DIRECT, midx[(T_THR, "<init>", (T_V, (T_RUN,)))], [0, 5])
        + op_35c(OP_INVOKE_VIRTUAL, midx[(T_THR, "start", (T_V, ()))], [0])
        + op_10x(OP_RETURN_VOID)
    )

    run_insns = []
    patches = []
    labels = {}

    def emit(u): run_insns.extend(u)
    def pc(): return len(run_insns)
    def label(name): labels[name] = pc()
    def emit_branch_21t(op, reg, target_name):
        idx = pc()
        emit(op_21t(op, reg, 0))
        patches.append((idx, target_name))
    def emit_branch_22t(op, r1, r2, target_name):
        idx = pc()
        emit(op_22t(op, r1, r2, 0))
        patches.append((idx, target_name))
    def emit_goto16(target_name):
        idx = pc()
        emit(op_20t(OP_GOTO_16, 0))
        patches.append((idx, target_name))

    emit(op_21s(OP_CONST_16, 0, -19))
    emit(op_35c(OP_INVOKE_STATIC, midx[(T_PROC, "setThreadPriority", (T_V, (T_I,)))], [0]))

    emit(op_21c(OP_NEW_INSTANCE, 0, tidx[T_AAB]))
    emit(op_35c(OP_INVOKE_DIRECT, midx[(T_AAB, "<init>", (T_V, ()))], [0]))
    emit(op_11n(OP_CONST_4, 1, 1))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AAB, "setUsage", (T_AAB, (T_I,)))], [0, 1]))
    emit(op_11n(OP_CONST_4, 1, 2))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AAB, "setContentType", (T_AAB, (T_I,)))], [0, 1]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AAB, "build", (T_AA, ()))], [0]))
    emit(op_11x(OP_MOVE_RESULT_OBJECT, 0))

    emit(op_21c(OP_NEW_INSTANCE, 1, tidx[T_AFB]))
    emit(op_35c(OP_INVOKE_DIRECT, midx[(T_AFB, "<init>", (T_V, ()))], [1]))
    emit(op_11n(OP_CONST_4, 2, 2))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AFB, "setEncoding", (T_AFB, (T_I,)))], [1, 2]))
    emit(op_31i(OP_CONST, 2, 48000))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AFB, "setSampleRate", (T_AFB, (T_I,)))], [1, 2]))
    emit(op_21s(OP_CONST_16, 2, 12))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AFB, "setChannelMask", (T_AFB, (T_I,)))], [1, 2]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AFB, "build", (T_AF, ()))], [1]))
    emit(op_11x(OP_MOVE_RESULT_OBJECT, 1))

    emit(op_31i(OP_CONST, 3, 48000))
    emit(op_21s(OP_CONST_16, 4, 12))
    emit(op_11n(OP_CONST_4, 5, 2))
    emit(op_35c(OP_INVOKE_STATIC, midx[(T_AT, "getMinBufferSize", (T_I, (T_I, T_I, T_I)))], [3, 4, 5]))
    emit(op_11x(OP_MOVE_RESULT, 2))

    emit(op_21c(OP_NEW_INSTANCE, 6, tidx[T_ATB]))
    emit(op_35c(OP_INVOKE_DIRECT, midx[(T_ATB, "<init>", (T_V, ()))], [6]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_ATB, "setAudioAttributes", (T_ATB, (T_AA,)))], [6, 0]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_ATB, "setAudioFormat", (T_ATB, (T_AF,)))], [6, 1]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_ATB, "setBufferSizeInBytes", (T_ATB, (T_I,)))], [6, 2]))
    emit(op_11n(OP_CONST_4, 3, 1))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_ATB, "setTransferMode", (T_ATB, (T_I,)))], [6, 3]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_ATB, "setPerformanceMode", (T_ATB, (T_I,)))], [6, 3]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_ATB, "build", (T_AT, ()))], [6]))
    emit(op_11x(OP_MOVE_RESULT_OBJECT, 6))

    emit(op_21s(OP_CONST_16, 3, 2880))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "setBufferSizeInFrames", (T_I, (T_I,)))], [6, 3]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "play", (T_V, ()))], [6]))

    emit(op_21s(OP_CONST_16, 0, 1924))
    emit(op_22c(OP_NEW_ARRAY, 7, 0, tidx[T_B_ARR]))
    emit(op_21s(OP_CONST_16, 0, 5760))
    emit(op_22c(OP_NEW_ARRAY, 10, 0, tidx[T_B_ARR]))
    emit(op_11n(OP_CONST_4, 11, 0))

    label("outer_loop")
    try1_start = pc()

    emit(op_21c(OP_NEW_INSTANCE, 0, tidx[T_SOCK]))
    emit(op_21c(OP_CONST_STRING, 1, sidx[S_HOST]))
    emit(op_31i(OP_CONST, 2, 65531))
    emit(op_35c(OP_INVOKE_DIRECT, midx[(T_SOCK, "<init>", (T_V, (T_STR, T_I)))], [0, 1, 2]))
    emit(op_11n(OP_CONST_4, 1, 1))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_SOCK, "setTcpNoDelay", (T_V, (T_Z,)))], [0, 1]))
    emit(op_31i(OP_CONST, 1, 32768))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_SOCK, "setReceiveBufferSize", (T_V, (T_I,)))], [0, 1]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_SOCK, "getInputStream", (T_IS, ()))], [0]))
    emit(op_11x(OP_MOVE_RESULT_OBJECT, 2))
    emit(op_21c(OP_NEW_INSTANCE, 8, tidx[T_DIS]))
    emit(op_35c(OP_INVOKE_DIRECT, midx[(T_DIS, "<init>", (T_V, (T_IS,)))], [8, 2]))

    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "getPlaybackHeadPosition", (T_I, ()))], [6]))
    emit(op_11x(OP_MOVE_RESULT, 9))
    emit(op_21s(OP_CONST_16, 1, 5760))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "write", (T_I, (T_B_ARR, T_I, T_I)))], [6, 10, 11, 1]))
    emit(op_22s(OP_ADD_INT_LIT16, 9, 9, 1440))

    label("inner_loop")
    emit(op_21s(OP_CONST_16, 2, 1920))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_DIS, "readFully", (T_V, (T_B_ARR, T_I, T_I)))], [8, 7, 11, 2]))

    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "getPlaybackHeadPosition", (T_I, ()))], [6]))
    emit(op_11x(OP_MOVE_RESULT, 1))
    emit(op_23x(OP_SUB_INT, 0, 9, 1))

    # Drop this packet if fill (frames * 4 bytes) + unread socket bytes > 60 ms.
    # Reading without playing drains the TCP/adb queues behind the socket too;
    # the +/-1 frame servo alone would need many minutes to do that.
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_DIS, "available", (T_I, ()))], [8]))
    emit(op_11x(OP_MOVE_RESULT, 3))
    emit(op_23x(OP_SHL_INT_LIT8, 4, 0, 2))
    emit(op_23x(OP_ADD_INT, 3, 3, 4))
    emit(op_21s(OP_CONST_16, 4, 11520))
    emit_branch_22t(OP_IF_GT, 3, 4, "inner_loop")

    emit_branch_21t(OP_IF_LTZ, 0, "resync")
    emit(op_21s(OP_CONST_16, 3, 960))
    emit_branch_22t(OP_IF_LT, 0, 3, "stuff_one")
    emit(op_21s(OP_CONST_16, 3, 2160))
    emit_branch_22t(OP_IF_GT, 0, 3, "trim_one")

    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "write", (T_I, (T_B_ARR, T_I, T_I)))], [6, 7, 11, 2]))
    emit(op_22s(OP_ADD_INT_LIT16, 9, 9, 480))
    emit_goto16("inner_loop")

    label("resync")
    emit(op_21s(OP_CONST_16, 3, 5760))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "write", (T_I, (T_B_ARR, T_I, T_I)))], [6, 10, 11, 3]))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "write", (T_I, (T_B_ARR, T_I, T_I)))], [6, 7, 11, 2]))
    emit(op_22s(OP_ADD_INT_LIT16, 9, 1, 1920))
    emit_goto16("inner_loop")

    label("stuff_one")
    emit(op_21s(OP_CONST_16, 0, 1916))
    emit(op_21s(OP_CONST_16, 1, 1920))
    emit(op_11n(OP_CONST_4, 3, 4))
    emit(op_35c(OP_INVOKE_STATIC, midx[(T_SYS, "arraycopy", (T_V, (T_OBJ, T_I, T_OBJ, T_I, T_I)))], [7, 0, 7, 1, 3]))
    emit(op_21s(OP_CONST_16, 2, 1924))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "write", (T_I, (T_B_ARR, T_I, T_I)))], [6, 7, 11, 2]))
    emit(op_22s(OP_ADD_INT_LIT16, 9, 9, 481))
    emit_goto16("inner_loop")

    label("trim_one")
    emit(op_21s(OP_CONST_16, 2, 1916))
    emit(op_35c(OP_INVOKE_VIRTUAL, midx[(T_AT, "write", (T_I, (T_B_ARR, T_I, T_I)))], [6, 7, 11, 2]))
    emit(op_22s(OP_ADD_INT_LIT16, 9, 9, 479))
    emit_goto16("inner_loop")

    try1_end = pc()

    catch1_pc = pc()
    emit(op_11x(OP_MOVE_EXCEPTION, 0))
    try2_start = pc()
    emit(op_21s(OP_CONST_WIDE_16, 0, 500))
    emit(op_35c(OP_INVOKE_STATIC, midx[(T_THR, "sleep", (T_V, (T_J,)))], [0, 1]))
    try2_end = pc()
    emit_goto16("outer_loop")

    catch2_pc = pc()
    emit(op_11x(OP_MOVE_EXCEPTION, 0))
    emit_goto16("outer_loop")

    for idx, tname in patches:
        delta = labels[tname] - idx
        assert -32768 <= delta <= 32767
        run_insns[idx + 1] = delta & 0xFFFF

    def pack_code_item(regs, ins, outs, insns, tries=None):
        tries = tries or []
        hdr = struct.pack("<HHHHII", regs, ins, outs, len(tries), 0, len(insns))
        body = b"".join(struct.pack("<H", u) for u in insns)
        if not tries:
            return hdr + body
        if len(insns) % 2 == 1:
            body += b"\x00\x00"
        handlers = bytearray()
        handlers += uleb128(len(tries))
        handler_offs = []
        for _, _, catch_addr in tries:
            handler_offs.append(len(handlers))
            handlers += b"\x00" + uleb128(catch_addr)
        try_items = b"".join(
            struct.pack("<IHH", start_a, end_a - start_a, hoff)
            for (start_a, end_a, _), hoff in zip(tries, handler_offs)
        )
        return hdr + body + try_items + bytes(handlers)

    run_tries = [
        (try1_start, try1_end, catch1_pc),
        (try2_start, try2_end, catch2_pc),
    ]

    code_items_spec = [
        ((T_SELF, "<init>", (T_V, ())), 0x10001, pack_code_item(1, 1, 1, code_init), True),
        ((T_SELF, "onCreate", (T_V, ())), 0x0001, pack_code_item(6, 1, 4, code_oncreate), False),
        ((T_SELF, "onStartCommand", (T_I, (T_INTENT, T_I, T_I))), 0x0001, pack_code_item(5, 4, 0, code_onstart), False),
        ((T_SELF, "onBind", (T_IBIND, (T_INTENT,))), 0x0001, pack_code_item(2, 2, 0, code_onbind), False),
        ((T_SELF, "run", (T_V, ())), 0x0001, pack_code_item(13, 1, 5, run_insns, run_tries), False),
    ]

    HEADER_SIZE = 0x70
    string_ids_off = HEADER_SIZE
    type_ids_off = string_ids_off + 4 * len(strings)
    proto_ids_off = type_ids_off + 4 * len(types)
    field_ids_off = proto_ids_off + 12 * len(protos)
    method_ids_off = field_ids_off
    class_defs_off = method_ids_off + 8 * len(methods)
    data_off = class_defs_off + 32

    data = bytearray()
    def cur_off(): return data_off + len(data)

    align4(data)
    type_list_off_start = cur_off()
    proto_param_offs = {}
    type_list_count = 0
    for i, (_, _, params) in enumerate(protos):
        if params:
            align4(data)
            proto_param_offs[i] = cur_off()
            data += struct.pack("<I", len(params))
            for pt in params:
                data += struct.pack("<H", tidx[pt])
            type_list_count += 1
        else:
            proto_param_offs[i] = 0

    align4(data)
    interfaces_off = cur_off()
    data += struct.pack("<IH", 1, tidx[T_RUN])
    type_list_count += 1

    align4(data)
    code_item_off_start = cur_off()
    code_offs = {}
    for mkey, _, cbytes, _ in code_items_spec:
        align4(data)
        code_offs[mkey] = cur_off()
        data += cbytes

    string_data_off_start = cur_off()
    string_data_offs = []
    for s in strings:
        string_data_offs.append(cur_off())
        raw = s.encode("utf-8")
        data += uleb128(len(s)) + raw + b"\x00"

    class_data_off = cur_off()
    direct_methods = sorted(
        [(midx[mkey], flags, code_offs[mkey]) for mkey, flags, _, is_dir in code_items_spec if is_dir],
        key=lambda x: x[0],
    )
    virtual_methods = sorted(
        [(midx[mkey], flags, code_offs[mkey]) for mkey, flags, _, is_dir in code_items_spec if not is_dir],
        key=lambda x: x[0],
    )
    data += uleb128(0) + uleb128(0) + uleb128(len(direct_methods)) + uleb128(len(virtual_methods))
    prev = 0
    for mi, flags, coff in direct_methods:
        data += uleb128(mi - prev) + uleb128(flags) + uleb128(coff)
        prev = mi
    prev = 0
    for mi, flags, coff in virtual_methods:
        data += uleb128(mi - prev) + uleb128(flags) + uleb128(coff)
        prev = mi

    align4(data)
    map_off = cur_off()
    map_entries = [
        (0x0000, 1, 0),
        (0x0001, len(strings), string_ids_off),
        (0x0002, len(types), type_ids_off),
        (0x0003, len(protos), proto_ids_off),
        (0x0005, len(methods), method_ids_off),
        (0x0006, 1, class_defs_off),
        (0x1001, type_list_count, type_list_off_start),
        (0x2001, len(code_items_spec), code_item_off_start),
        (0x2002, len(strings), string_data_off_start),
        (0x2000, 1, class_data_off),
        (0x1000, 1, map_off),
    ]
    map_entries.sort(key=lambda x: x[2])
    data += struct.pack("<I", len(map_entries))
    for mtype, msize, moff in map_entries:
        data += struct.pack("<HHII", mtype, 0, msize, moff)

    align4(data)
    data_size = len(data)
    file_size = data_off + data_size

    string_ids_bytes = b"".join(struct.pack("<I", o) for o in string_data_offs)
    type_ids_bytes = b"".join(struct.pack("<I", sidx[t]) for t in types)
    proto_ids_bytes = b"".join(
        struct.pack("<III", sidx[shorty], tidx[ret], proto_param_offs[i])
        for i, (shorty, ret, _) in enumerate(protos)
    )
    method_ids_bytes = b"".join(struct.pack("<HHI", tidx[c], pidx[p], sidx[n]) for c, n, p in methods)
    class_defs_bytes = struct.pack(
        "<IIIIIIII", tidx[T_SELF], 0x0001, tidx[T_SVC], interfaces_off, 0xFFFFFFFF, 0, class_data_off, 0
    )

    body_after_hash = (
        struct.pack(
            "<IIIIIIIIIIIIIIIIIIII",
            file_size, HEADER_SIZE, 0x12345678, 0, 0, map_off,
            len(strings), string_ids_off, len(types), type_ids_off,
            len(protos), proto_ids_off, 0, 0, len(methods), method_ids_off,
            1, class_defs_off, data_size, data_off,
        )
        + string_ids_bytes + type_ids_bytes + proto_ids_bytes
        + method_ids_bytes + class_defs_bytes + bytes(data)
    )
    sha1_digest = hashlib.sha1(body_after_hash).digest()
    after_checksum = sha1_digest + body_after_hash
    adler = zlib.adler32(after_checksum) & 0xFFFFFFFF
    return b"dex\n035\x00" + struct.pack("<I", adler) + after_checksum


# =============================================================================
# 3. APK Packaging + APK Signature Scheme v2
# =============================================================================

def lp(b: bytes) -> bytes:
    return struct.pack("<I", len(b)) + b


def chunked_sha256(sections: list[bytes]) -> bytes:
    chunk_size = 1024 * 1024
    digests = []
    for sec in sections:
        if len(sec) == 0:
            digests.append(hashlib.sha256(b"\xa5" + struct.pack("<I", 0)).digest())
        else:
            for pos in range(0, len(sec), chunk_size):
                c = sec[pos : pos + chunk_size]
                digests.append(hashlib.sha256(b"\xa5" + struct.pack("<I", len(c)) + c).digest())
    return hashlib.sha256(b"\x5a" + struct.pack("<I", len(digests)) + b"".join(digests)).digest()


def sign_apk_v2(unsigned_apk: bytes) -> bytes:
    eocd_off = unsigned_apk.rfind(b"PK\x05\x06")
    eocd = bytearray(unsigned_apk[eocd_off:])
    cd_size, cd_off = struct.unpack_from("<II", eocd, 12)
    contents = unsigned_apk[:cd_off]
    central_dir = unsigned_apk[cd_off:eocd_off]

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "UsbSpeaker Local")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject).issuer_name(issuer).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .sign(key, hashes.SHA256())
    )
    cert_der = cert.public_bytes(serialization.Encoding.DER)
    pubkey_der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)

    eocd_for_digest = bytearray(eocd)
    struct.pack_into("<I", eocd_for_digest, 16, len(contents))
    apk_digest = chunked_sha256([contents, central_dir, bytes(eocd_for_digest)])

    SIG_ALGO = 0x0103
    digests_field = lp(struct.pack("<I", SIG_ALGO) + lp(apk_digest))
    signed_data = lp(digests_field) + lp(lp(cert_der)) + lp(b"")
    sig_bytes = key.sign(signed_data, padding.PKCS1v15(), hashes.SHA256())
    signatures_field = lp(struct.pack("<I", SIG_ALGO) + lp(sig_bytes))
    v2_block_value = lp(lp(lp(signed_data) + lp(signatures_field) + lp(pubkey_der)))

    pair = struct.pack("<QI", 4 + len(v2_block_value), 0x7109871A) + v2_block_value
    block_size = len(pair) + 8 + 16
    signing_block = struct.pack("<Q", block_size) + pair + struct.pack("<Q", block_size) + b"APK Sig Block 42"
    struct.pack_into("<I", eocd, 16, len(contents) + len(signing_block))
    return contents + signing_block + central_dir + bytes(eocd)


def main():
    out_dir = os.path.dirname(os.path.abspath(__file__))
    unsigned_path = os.path.join(out_dir, "usbspeaker_unsigned.apk")
    signed_path = os.path.join(out_dir, "usbspeaker.apk")

    manifest_axml = build_axml_manifest()
    dex_bytes = build_dex()

    with zipfile.ZipFile(unsigned_path, "w") as zf:
        zi_d = zipfile.ZipInfo("classes.dex", date_time=(2026, 1, 1, 0, 0, 0))
        zi_d.compress_type = zipfile.ZIP_STORED
        zi_d.extra = struct.pack("<HH", 0xD935, 3) + b"\x00\x00\x00"
        zf.writestr(zi_d, dex_bytes)

        zi_m = zipfile.ZipInfo("AndroidManifest.xml", date_time=(2026, 1, 1, 0, 0, 0))
        zi_m.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(zi_m, manifest_axml)

    with open(unsigned_path, "rb") as f:
        signed_bytes = sign_apk_v2(f.read())
    with open(signed_path, "wb") as f:
        f.write(signed_bytes)
    os.remove(unsigned_path)
    print(f"Built signed APK: {signed_path} ({len(signed_bytes)} bytes)")


if __name__ == "__main__":
    main()
