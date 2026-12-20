# -*- coding: utf-8 -*-
"""
小喵 Insurgency: Sandstorm 本地训练助手 (ESP Overlay)
仅用于单机 / 本地主机 (Listen Server) 对抗 AI 的本地游戏。
读取游戏数据绘制叠加层。开启吸附并锁定时写入视角，仅在游戏前台工作。
"""
from pose import PoseReader
import fast_commands as fast
import trainer_menu as menu
import tempfile, hashlib, types, tracking
from pathlib import Path
import ctypes, ctypes.wintypes as wt, struct, math, time, sys, os, subprocess, traceback, json, threading

# ---------------- DPI awareness (必须最先调用) ----------------
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

import win32gui, win32con, win32ui, win32process, win32api
import numpy as np

try:
    import psutil
except Exception:
    psutil = None

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)

# ============================================================================
#  配置
# ============================================================================
GAME_DIR_DEFAULT = r"D:\SteamLibrary\steamapps\common\sandstorm"
CLIENT_REL = r"Insurgency\Binaries\Win64\InsurgencyClient-Win64-Shipping.exe"
PROC_NAME = "InsurgencyClient-Win64-Shipping.exe"

# 当前版本 (1.22.0 / CL 374269, UE 4.27.2) 静态偏移；若游戏更新，启动时会自动校验/搜索
GOBJECTS_RVA = 0x6821590
GNAMES_RVA = 0x67E4C80

OBJ_ITEM_STRIDE = 0x18
OBJ_CHUNK_SIZE = 0x10000
OFF_OBJ_CLASS = 0x10
OFF_OBJ_NAME = 0x18

# --- UE / Insurgency 字段偏移 (已对当前版本实测校准) ---
OFF_GI_LOCALPLAYERS = 0x38
OFF_LP_PC = 0x30
OFF_LP_VC = 0x70
OFF_PC_PS = 0x228
OFF_PC_PAWN = 0x250
OFF_PC_CAM = 0x2C0
OFF_PAWN_WEAPON = 0x958          # AINSSoldier::PendingWeapon 槽位（实机指向当前持有的 BP_Firearm_*）
OFF_WEAPON_ADS = 0x1F79          # 武器对象 bAimingDownSights（十进制 8057；实机 0=腰射 1=开镜）
OFF_ACTOR_CAPSULE = 0x290       # ACharacter::CapsuleComponent（胶囊体组件，也是角色 RootComponent）
OFF_CAPSULE_HALF_H = 0x478      # UCapsuleComponent::CapsuleHalfHeight（站立 85~88，蹲下 51）
OFF_PC_CONTROL_ROT = 0x290    # AController::ControlRotation (FRotator: Pitch, Yaw, Roll)，实机核对与 POV 旋转一致
OFF_VC_WORLD = 0x78
OFF_WORLD_PLEVEL = 0x30
OFF_WORLD_AUTHGAME = 0x118
OFF_LEVEL_ACTORS = 0x98
OFF_ACTOR_ROOT = 0x130
OFF_SCENE_RELLOC = 0x11C
OFF_SOLDIER_HEALTH = 0x57C
OFF_SOLDIER_MAXHEALTH = 0x580
OFF_SOLDIER_ACTIVE = 0x500        # bCharacterActive: 1=在场存活, 0=已死亡/隐藏
OFF_SOLDIER_DYING = 0x510         # bIsDying: 0=活着, 1=已死亡
OFF_SOLDIER_PS = 0x1230
OFF_CAM_CACHE_PRIVATE = 0x1AF0
OFF_TEAMINFO_TEAMID = 0x228
OFF_TEAMINFO_FACTION = 0x230
OFF_TEAMINFO_PLAYERARRAY = 0x298
OFF_PS_NAME = 0x300


def is_soldier_class_name(name: str) -> bool:
    if not name:
        return False
    if name in ("INSSoldier", "INSCharacter", "Character"):
        return True
    if name.startswith("BP_Character_Player") or name.endswith("_Character_Player_C"):
        return True
    return False


# 热键
VK_INSERT, VK_DELETE, VK_HOME, VK_END = 0x2D, 0x2E, 0x24, 0x23


# 颜色 (COLORREF = 0x00BBGGRR)
def rgb(r, g, b):
    return r | (g << 8) | (b << 16)


COL_BG        = rgb(0, 0, 0)          # 透明色键(纯黑)
COL_ENEMY     = rgb(255, 70, 70)
COL_ALLY      = rgb(90, 255, 140)
COL_HP_BG     = rgb(70, 24, 24)
COL_HP_HI     = rgb(90, 255, 100)
COL_HP_MID    = rgb(255, 210, 60)
COL_HP_LOW    = rgb(255, 80, 60)
COL_HUD       = rgb(120, 235, 255)
COL_HUD_DIM   = rgb(90, 170, 200)
COL_SHADOW    = rgb(0, 0, 0)

# 设 ESP_FULL_SUBMIT=1 时每帧整窗提交（关闭局部脏矩形提交，用于排查黑屏对比）
FORCE_FULL_SUBMIT = os.environ.get("ESP_FULL_SUBMIT", "") not in ("", "0")
# 设 ESP_LEGACY_SUBMIT=1 时改用原版同款的 UpdateLayeredWindow（每帧整窗提交），用于黑屏 A/B 对比
FORCE_LEGACY_SUBMIT = os.environ.get("ESP_LEGACY_SUBMIT", "") not in ("", "0")

APP_TITLE = "小喵 Sandstorm Trainer"
UPDATE = Path(__file__).with_name("tracking.release")
DIAGNOSTICS = os.getenv("SANDSTORM_BLACK_DIAGNOSTICS") == "1"
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")

STICK_MODES = ("关闭", "仅敌人", "敌我双方")
DEFAULT_OPTS = {
    "stick": 1, "boxes": True, "threat": True,
    "master": True, "show_enemy": True, "show_ally": False, "show_arrows": True,
    "snaplines": False, "show_hpbar": True, "show_labels": True,
    "max_dist": 0, "fps": 60, "submit_mode": "dirty",
    "aim_enabled": False, "aim_fov": 5.0, "aim_part": "head", "aim_strength": 14.0,
    "aim_pick": "dist", "aim_ads_only": True,
    "hud_enemy": True, "hud_nearest": True, "hud_aim": True, "hud_status": True,
    "hud_keys": True, "hud_fps": False, "hud_aim_cfg": False,
}
AIM_PICK_OPTIONS = ("dist", "angle")
AIM_PICK_TEXT = {"dist": "最近距离", "angle": "最靠近准星"}
SUBMIT_MODES = ("dirty", "full", "legacy")
FPS_OPTIONS = (30, 60, 90, 120)
DIST_OPTIONS = (0, 50, 100, 150, 200, 300)
AIM_FOV_OPTIONS = (3.0, 5.0, 8.0, 12.0, 18.0)
AIM_PART_OPTIONS = ("head", "neck", "chest")
AIM_PART_TEXT = {"head": "头部", "neck": "颈部", "chest": "胸部"}
AIM_STRENGTH_OPTIONS = (7.0, 14.0, 28.0, 80.0)
AIM_STRENGTH_TEXT = {7.0: "轻柔", 14.0: "均衡", 28.0: "快速", 80.0: "即时"}
# 瞄准部位相对角色中心的高度偏移（cm）：方框从 loc-88 到 loc+88
# 头部 76 落在头顶打不到，改为 头部 64（头中间）/ 颈部 52 / 胸部 15
AIM_PART_DZ = {"head": 64.0, "neck": 52.0, "chest": 15.0}
# 瞄准部位相对胶囊体半高的比例（站立基准 halfH=85：头部 64 / 颈部 52 / 胸部 15）；蹲下(51)、趴下按半高等比下移
AIM_HH_REF = 85.0
AIM_PART_RATIO = {k: v / AIM_HH_REF for k, v in AIM_PART_DZ.items()}

# 设置面板条目: (key, 显示名, 类型)
PANEL_ITEMS = [
    ("master", "总开关", "bool"),
    ("show_enemy", "显示敌人", "bool"),
    ("show_ally", "队友标记", "bool"),
    ("show_arrows", "屏外指示", "bool"),
    ("threat", "杀意感知", "bool"),
    ("stick", "火柴人", "cycle"),
    ("boxes", "角色方框", "bool"),
    ("snaplines", "敌人连线", "bool"),
    ("show_hpbar", "血量条", "bool"),
    ("show_labels", "名称 + 距离文字", "bool"),
    ("max_dist", "距离上限", "cycle"),
    ("aim_enabled", "辅助瞄准", "bool"),
    ("aim_fov", "吸附范围", "cycle"),
    ("aim_pick", "优先目标", "cycle"),
    ("aim_part", "瞄准部位", "cycle"),
    ("aim_strength", "跟随力度", "cycle"),
    ("aim_ads_only", "仅在开镜时启用", "bool"),
    ("hud_enemy", "HUD · 敌人数量", "bool"),
    ("hud_nearest", "HUD · 最近敌人距离", "bool"),
    ("hud_aim", "HUD · 吸附状态", "bool"),
    ("hud_status", "HUD · 状态提示", "bool"),
    ("hud_keys", "HUD · F7 面板提示", "bool"),
    ("hud_fps", "HUD · 叠加层帧率", "bool"),
    ("hud_aim_cfg", "HUD · 吸附参数详情", "bool"),
]
VK_F7, VK_F8, VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_RETURN = 0x76, 0x77, 0x26, 0x28, 0x25, 0x27, 0x0D

VK_F6 = 0x75
VK_BACK = 0x08
ITEM_INDEX = {item[0]: i for i, item in enumerate(PANEL_ITEMS)}
PANEL_W = 460
PANEL_ROW_H = 40
PANEL_MARGIN_RIGHT = 24
PANEL_Y = 64

COL_SPLINE_ENEMY = rgb(200, 75, 75)
COL_SPLINE_ALLY = rgb(75, 200, 110)
COL_PANEL_BG = rgb(23, 25, 27)
COL_PANEL_HEAD = rgb(49, 51, 52)
COL_PANEL_SEL = rgb(64, 51, 32)
COL_PANEL_LINE = rgb(72, 73, 72)
COL_PANEL_ACCENT = rgb(255, 190, 85)
COL_PANEL_TEXT = rgb(244, 242, 235)
COL_PANEL_DIM = rgb(185, 187, 186)


def load_opts(path=CONFIG_PATH):
    opts = dict(DEFAULT_OPTS)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            for k, dv in DEFAULT_OPTS.items():
                if k in data and isinstance(data[k], type(dv)):
                    opts[k] = data[k]
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        print(f"配置读取失败，使用默认值 {exc}", file=sys.stderr)
    if FORCE_FULL_SUBMIT:
        opts["submit_mode"] = "full"
    elif FORCE_LEGACY_SUBMIT:
        opts["submit_mode"] = "legacy"
    if opts.get("submit_mode") not in SUBMIT_MODES:
        opts["submit_mode"] = "dirty"
    if opts["stick"] not in range(len(STICK_MODES)):
        opts["stick"] = 1
    if opts.get("max_dist") not in DIST_OPTIONS:
        opts["max_dist"] = 0
    if opts.get("fps") not in FPS_OPTIONS:
        opts["fps"] = 60
    if opts.get("aim_fov") not in AIM_FOV_OPTIONS:
        opts["aim_fov"] = 5.0
    if opts.get("aim_part") not in AIM_PART_OPTIONS:
        opts["aim_part"] = "head"
    if opts.get("aim_pick") not in AIM_PICK_OPTIONS:
        opts["aim_pick"] = "dist"
    if opts.get("aim_strength") not in AIM_STRENGTH_OPTIONS:
        opts["aim_strength"] = 14.0
    opts["aim_enabled"] = False  # 每次启动由用户手动开启
    return opts


def save_opts(opts, path=CONFIG_PATH):
    data = {k: opts.get(k, v) for k, v in DEFAULT_OPTS.items()}
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                         dir=os.path.dirname(os.path.abspath(path))) as f:
            tmp = f.name
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if tmp and os.path.exists(tmp):
            os.unlink(tmp)


def opt_value_text(key, opts):
    v = opts.get(key, DEFAULT_OPTS.get(key))
    if key == "stick":
        return STICK_MODES[v]
    if key == "max_dist":
        return "不限" if not v else "%d m" % int(v)
    if key == "aim_fov":
        return "%g°" % float(v)
    if key == "aim_part":
        return AIM_PART_TEXT.get(v, str(v))
    if key == "aim_pick":
        return AIM_PICK_TEXT.get(v, str(v))
    if key == "aim_strength":
        return AIM_STRENGTH_TEXT.get(v, "%g" % float(v))
    return "● 开" if v else "○ 关"


def panel_adjust(opts, index, delta):
    """调整 PANEL_ITEMS[index] 对应选项；bool 直接取反，cycle 按 delta 循环。返回 key。"""
    key, label, kind = PANEL_ITEMS[index]
    if kind == "bool":
        opts[key] = not bool(opts.get(key, DEFAULT_OPTS[key]))
        return key
    if key == "stick":
        seq = tuple(range(len(STICK_MODES)))
    elif key == "max_dist":
        seq = DIST_OPTIONS
    elif key == "aim_fov":
        seq = AIM_FOV_OPTIONS
    elif key == "aim_part":
        seq = AIM_PART_OPTIONS
    elif key == "aim_pick":
        seq = AIM_PICK_OPTIONS
    elif key == "aim_strength":
        seq = AIM_STRENGTH_OPTIONS
    else:
        raise KeyError(key)
    cur = opts.get(key, DEFAULT_OPTS[key])
    i = seq.index(cur) if cur in seq else 0
    opts[key] = seq[(i + (delta if delta else 1)) % len(seq)]
    return key


def panel_rect(W, H, panel_open, page="home"):
    if not panel_open:
        return None
    ph = 166 + len(menu.PAGES[page]) * PANEL_ROW_H
    ph += {"home": 32, "hud": 56, "quick": 88}.get(page, 0)
    x = max(8, W - PANEL_W - PANEL_MARGIN_RIGHT)
    y = PANEL_Y
    if y + ph > H - 8:
        y = max(8, H - ph - 8)
    return x, y, PANEL_W, ph

# ============================================================================
#  Win32 内存读写
# ============================================================================
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.OpenProcess.restype = wt.HANDLE
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.CloseHandle.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.ReadProcessMemory.restype = wt.BOOL
k32.WriteProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.WriteProcessMemory.restype = wt.BOOL
k32.GetCurrentProcess.restype = wt.HANDLE
adv = ctypes.WinDLL("advapi32", use_last_error=True)
adv.OpenProcessToken.argtypes = [wt.HANDLE, wt.DWORD, ctypes.POINTER(wt.HANDLE)]
adv.OpenProcessToken.restype = wt.BOOL
adv.GetTokenInformation.argtypes = [wt.HANDLE, ctypes.c_int, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD)]
adv.GetTokenInformation.restype = wt.BOOL


class GameMem:
    """常驻句柄只读，写入时单独申请临时权限。"""

    def __init__(self):
        self.pid = None
        self.h = None
        self.base = None

    @staticmethod
    def find_pid():
        if psutil:
            for p in psutil.process_iter(["pid", "name"]):
                try:
                    if p.info["name"] and p.info["name"].lower() == PROC_NAME.lower():
                        return p.info["pid"]
                except Exception:
                    pass
        return None

    def attach(self, pid):
        self.close()
        self.pid = pid
        h = k32.OpenProcess(0x0410, False, pid)  # QUERY_INFORMATION | VM_READ
        if not h:
            raise OSError(f"OpenProcess err={ctypes.get_last_error()}")
        self.h = h
        self.base = self._find_base(pid)
        if not self.base:
            raise OSError("找不到游戏模块基址")
        self.read(self.base, 2)  # 试探读取，确认未被反作弊拦截

    def close(self):
        if self.h:
            try:
                k32.CloseHandle(self.h)
            except Exception:
                pass
        self.h = None
        self.pid = None
        self.base = None

    @staticmethod
    def _find_base(pid):
        if psutil:
            try:
                p = psutil.Process(pid)
                for m in p.memory_maps(grouped=False):
                    if "insurgencyclient" in (m.path or "").lower():
                        return int(m.addr, 16)
            except Exception:
                pass
        return None

    def alive(self):
        if not self.h or not self.pid:
            return False
        try:
            if psutil:
                return psutil.pid_exists(self.pid)
            return True
        except Exception:
            return False

    def read(self, addr, size):
        buf = ctypes.create_string_buffer(size)
        n = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(n))
        if not ok or n.value != size:
            raise OSError(f"RPM err={ctypes.get_last_error()}")
        return buf.raw

    def write(self, addr, data):
        """写游戏内存（目前仅用于瞄准吸附写 ControlRotation）"""
        if not self.h or addr < 0x10000:
            raise OSError("WPM invalid handle/addr")
        buf = ctypes.create_string_buffer(bytes(data), len(data))
        n = ctypes.c_size_t(0)
        handle = k32.OpenProcess(0x0028, False, self.pid)
        if not handle:
            raise OSError(f"写入权限被拒绝 {ctypes.get_last_error()}")
        try:
            ok = k32.WriteProcessMemory(handle, ctypes.c_void_p(addr), buf, len(data), ctypes.byref(n))
            if not ok or n.value != len(data):
                raise OSError(f"WPM err={ctypes.get_last_error()}")
        finally:
            k32.CloseHandle(handle)

    def u64(self, a):
        return struct.unpack("<Q", self.read(a, 8))[0]

    def u32(self, a):
        return struct.unpack("<I", self.read(a, 4))[0]

    def f32(self, a):
        return struct.unpack("<f", self.read(a, 4))[0]


# ============================================================================
#  UE 解析
# ============================================================================
class NotReadyError(RuntimeError):
    """游戏进程刚启动，UE 全局表尚未初始化"""
    pass


class UE:
    def __init__(self, gm: GameMem, allow_search=True):
        self.gm = gm
        self.base = gm.base
        self.name_blocks = []
        self.objs_ptr = 0
        self.obj_chunks = []
        self.num_objects = 0
        self._cache = {}
        self._init_gobjects(allow_search)
        self._init_gnames(allow_search)

    # -------- PE 段 --------
    def _pe_sections(self):
        out = []
        gm = self.gm; base = self.base
        try:
            e = gm.u32(base + 0x3C)
            nsec = struct.unpack("<H", gm.read(base + e + 6, 2))[0]
            opt = struct.unpack("<H", gm.read(base + e + 20, 2))[0]
            sec = base + e + 24 + opt
            for i in range(min(nsec, 16)):
                d = gm.read(sec + i * 40, 40)
                name = d[:8].rstrip(b"\x00")
                vsize, vaddr = struct.unpack_from("<II", d, 8)
                if name in (b".data", b".rdata") and vsize > 0:
                    out.append((base + vaddr, min(vsize, 64 * 1024 * 1024)))
        except Exception:
            pass
        return out

    # -------- GObjects --------
    @staticmethod
    def _valid_gobjects(gm, va):
        try:
            objects, pre, max_el, num_el, max_ch, num_ch = struct.unpack("<QQiiii", gm.read(va, 0x20))
        except OSError:
            return None
        if not (0x1000 <= num_el <= max_el <= 20_000_000):
            return None
        if not (1 <= num_ch <= max_ch <= 4096):
            return None
        if num_ch != (num_el + 0xFFFF) // 0x10000 or max_ch != (max_el + 0xFFFF) // 0x10000:
            return None
        if objects < 0x10000:
            return None
        try:
            ch0 = gm.u64(objects)
            item0 = gm.u64(ch0)
            vt = gm.u64(item0)
        except OSError:
            return None
        if not (gm.base <= vt < gm.base + 0x8000000):
            return None
        return objects, num_el, num_ch

    def _load_gobjects(self, va):
        hdr = self._valid_gobjects(self.gm, va)
        if not hdr:
            return False
        objects, num_el, num_ch = hdr
        self.objs_ptr = objects
        self.num_objects = num_el
        self.obj_chunks = list(struct.unpack("<%dQ" % num_ch, self.gm.read(objects, 8 * num_ch)))
        return True

    def _init_gobjects(self, allow_search=True):
        gm = self.gm
        if self._load_gobjects(gm.base + GOBJECTS_RVA):
            return
        if not allow_search:
            raise NotReadyError("GObjects 尚未初始化")
        print("[UE] 静态 GObjects 偏移失效，正在自动搜索 ...", flush=True)
        for va, size in self._pe_sections():
            try:
                buf = gm.read(va, size)
            except OSError:
                continue
            for off in range(0, len(buf) - 0x40, 8):
                max_el, num_el, max_ch, num_ch = struct.unpack_from("<iiii", buf, off + 0x10)
                if 0x1000 <= num_el <= max_el <= 20_000_000 and 1 <= num_ch <= max_ch <= 4096:
                    if num_ch == (num_el + 0xFFFF) // 0x10000 and max_ch == (max_el + 0xFFFF) // 0x10000:
                        if self._load_gobjects(va + off):
                            print(f"[UE] 找到 GObjects: RVA {va + off - gm.base:#x}", flush=True)
                            return
        raise RuntimeError("无法定位 GObjects（游戏可能已更新）")

    # -------- GNames / FNamePool --------
    def _valid_gnames(self, va):
        gm = self.gm
        try:
            d = gm.read(va, 0x20)
        except OSError:
            return False
        cb, cur = struct.unpack_from("<II", d, 8)
        if not (1 <= cb <= 4096 and 0x100 <= cur < 0x40000):
            return False
        b0 = struct.unpack_from("<Q", d, 0x10)[0]
        if b0 < 0x10000 or (b0 & 0xFFFF):
            return False
        try:
            return gm.read(b0, 6) == b"\x1e\x01None"
        except OSError:
            return False

    def _load_gnames(self, va):
        gm = self.gm
        d = gm.read(va, 0x10)
        cb, cur = struct.unpack_from("<II", d, 8)
        nblocks = cb + 1
        if not (1 <= nblocks <= 4096):
            return False
        self.name_blocks = list(struct.unpack("<%dQ" % nblocks, gm.read(va + 0x10, 8 * nblocks)))
        return True

    def _init_gnames(self, allow_search=True):
        gm = self.gm
        if self._valid_gnames(gm.base + GNAMES_RVA) and self._load_gnames(gm.base + GNAMES_RVA):
            return
        if not allow_search:
            raise NotReadyError("GNames 尚未初始化")
        print("[UE] 静态 GNames 偏移失效，正在自动搜索 ...", flush=True)
        for va, size in self._pe_sections():
            try:
                buf = gm.read(va, size)
            except OSError:
                continue
            for off in range(0, len(buf) - 0x40, 8):
                cb, cur = struct.unpack_from("<II", buf, off + 8)
                if not (1 <= cb <= 4096 and 0x100 <= cur < 0x40000):
                    continue
                b0 = struct.unpack_from("<Q", buf, off + 0x10)[0]
                if not (0x10000 < b0 < 0x800000000000) or (b0 & 0xFFFF):
                    continue
                try:
                    if gm.read(b0, 6) != b"\x1e\x01None":
                        continue
                except OSError:
                    continue
                if self._valid_gnames(va + off) and self._load_gnames(va + off):
                    print(f"[UE] 找到 GNames: RVA {va + off - gm.base:#x}", flush=True)
                    return
        raise RuntimeError("无法定位 GNames（游戏可能已更新）")

    def raw_name(self, idx):
        if idx <= 0:
            return "None" if idx == 0 else ""
        key = ("n", idx)
        s = self._cache.get(key)
        if s is not None:
            return s
        blk = idx >> 16
        off = (idx & 0xFFFF) * 2
        try:
            if blk >= len(self.name_blocks):
                s = ""
            else:
                addr = self.name_blocks[blk] + off
                hdr = struct.unpack("<H", self.gm.read(addr, 2))[0]
                ln = hdr >> 6
                if ln == 0:
                    s = ""
                elif hdr & 1:
                    s = self.gm.read(addr + 2, ln * 2).decode("utf-16le", "replace").rstrip("\x00")
                else:
                    s = self.gm.read(addr + 2, ln).decode("latin1", "replace")
        except OSError:
            s = ""
        self._cache[key] = s
        return s

    def fname(self, idx, number=0):
        s = self.raw_name(idx)
        return f"{s}_{number - 1}" if number > 0 else s

    # -------- 对象工具 --------
    def class_ptr(self, ptr):
        return self.gm.u64(ptr + OFF_OBJ_CLASS)

    def class_name(self, cls_ptr):
        if not cls_ptr or cls_ptr < 0x10000:
            return ""
        s = self._cache.get(cls_ptr)
        if s is not None:
            return s
        try:
            nidx, nnum = struct.unpack("<II", self.gm.read(cls_ptr + OFF_OBJ_NAME, 8))
            name = self.fname(nidx, nnum)
        except OSError:
            name = ""
        self._cache[cls_ptr] = name
        return name

    def obj_name(self, ptr):
        try:
            nidx, nnum = struct.unpack("<II", self.gm.read(ptr + OFF_OBJ_NAME, 8))
            return self.fname(nidx, nnum)
        except OSError:
            return ""

    def iter_objects(self):
        gm = self.gm
        for ch, base in enumerate(self.obj_chunks):
            cnt = min(OBJ_CHUNK_SIZE, self.num_objects - ch * OBJ_CHUNK_SIZE)
            if cnt <= 0:
                break
            try:
                buf = gm.read(base, cnt * OBJ_ITEM_STRIDE)
            except OSError:
                continue
            for it in range(cnt):
                ptr = struct.unpack_from("<Q", buf, it * OBJ_ITEM_STRIDE)[0]
                if ptr:
                    yield ptr

    def find_instances(self, class_names, limit=16):
        out = []
        for ptr in self.iter_objects():
            try:
                cn = self.class_name(self.class_ptr(ptr))
            except OSError:
                continue
            if cn in class_names:
                nm = self.obj_name(ptr)
                if nm.startswith("Default__"):
                    continue
                out.append((ptr, cn, nm))
                if len(out) >= limit:
                    break
        return out


# ============================================================================
#  ESP 数据模型
# ============================================================================
class EspModel:
    """每帧解析：本地玩家 / 摄像机 / 角色列表 / 队伍"""

    def __init__(self, ue: UE):
        self.ue = ue
        self.pose = PoseReader(ue)
        self.gm = ue.gm
        self.gi = 0
        self.world = 0
        self.level = 0
        self.char_ptrs = []
        self.teaminfo_ptrs = []
        self.teaminfo_scan_t = 0.0
        self.ps_team = {}
        self.ps_team_t = 0.0
        self.ps_name = {}
        self.local_team = 0
        self.local_ps = 0
        self.local_pawn = 0
        self.pc = 0
        self.status = "正在等待游戏 ..."
        self.view = None
        self.local_ok = False
        self.ads = False            # 本地玩家是否正在开镜（武器 bAimingDownSights）
        self.has_scope = False
        self._gi_scan_t = 0.0
        self.ready = False          # 主菜单加载完成 / 已进入对局后，才允许显示叠加层
        self.world_name = ""

    def locate_gi(self, now):
        self._gi_scan_t = now
        try:
            found = self.ue.find_instances({"INSGameInstance"}, limit=8)
        except OSError:
            found = []
        self.gi = found[0][0] if found else 0
        return bool(self.gi)

    # -------- 每帧主更新；返回 cmds 列表 --------
    def update(self, now):
        gm = self.gm; ue = self.ue
        self.ready = False
        self.pc = 0
        self.ads = False
        self.has_scope = False
        if not self.gi:
            if now - self._gi_scan_t > 3.0:
                self.locate_gi(now)
            self.status = "正在等待进入游戏 ..."
            return []
        try:
            arr = gm.u64(self.gi + OFF_GI_LOCALPLAYERS)
            cnt = gm.u32(self.gi + OFF_GI_LOCALPLAYERS + 8)
            lp = gm.u64(arr) if (cnt >= 1 and arr >= 0x10000) else 0
            pc = gm.u64(lp + OFF_LP_PC) if lp else 0
            vc = gm.u64(lp + OFF_LP_VC) if lp else 0
            world = gm.u64(vc + OFF_VC_WORLD) if vc else 0
        except OSError:
            # GameInstance 可能已失效（重开游戏/回主菜单切换）
            self._gi_scan_t = 0.0
            self.gi = 0
            self.status = "正在等待进入游戏 ..."
            return []
        if not pc or not world:
            self.status = "正在等待进入游戏 ..."
            return []
        try:
            pc_class = ue.class_name(ue.class_ptr(pc))
            world_name = ue.obj_name(world)
        except OSError:
            self.status = "等待本地玩家 ..."
            return []
        self.world_name = world_name
        if world != self.world:
            self._world_reset(world)
        if pc_class not in ("INSPlayerController", "INSBasePlayerController"):
            self.status = "主菜单 / 非战斗状态"
            # 关键：启动过程中 Entry/Transition 等过渡世界也在切换，必须等主菜单世界完全加载完
            self.ready = (world_name == "MainMenu_Hold")
            return []
        self.pc = pc
        try:
            pcdata = gm.read(pc + 0x220, 0xB0)   # 0x228..0x2D0
            cam = struct.unpack_from("<Q", pcdata, OFF_PC_CAM - 0x220)[0]
            pawn = struct.unpack_from("<Q", pcdata, OFF_PC_PAWN - 0x220)[0]
            local_ps = struct.unpack_from("<Q", pcdata, OFF_PC_PS - 0x220)[0]
        except OSError:
            self.status = "等待本地玩家 ..."
            return []
        self.local_ps = local_ps
        self.local_pawn = pawn
        if not cam or cam < 0x10000:
            self.status = "等待摄像机 ..."
            return []
        # 仅本地主机（单机 / Listen Server）生效：联机客户端该指针为空
        try:
            auth_gm = gm.u64(world + OFF_WORLD_AUTHGAME)
        except OSError:
            auth_gm = 0
        if not auth_gm or auth_gm < 0x10000:
            self.status = "仅本地游戏 (Listen Server) 生效"
            return []
        try:
            cd = gm.read(cam + OFF_CAM_CACHE_PRIVATE, 0x40)
        except OSError:
            self.status = "等待摄像机 ..."
            return []
        ts = struct.unpack_from("<f", cd, 0)[0]
        cloc = struct.unpack_from("<fff", cd, 0x10)
        crot = struct.unpack_from("<fff", cd, 0x1C)
        fov = struct.unpack_from("<f", cd, 0x28)[0]
        # 高倍镜开镜时主摄像机 FOV 会从 67.5 平滑缩到约 8.0（实测 M99 7 倍镜全程 67.5→8.0），
        # 投影公式 f=(H/2)/tan(fov/2) 对小 FOV 同样成立，所以这里放宽到 0.5°~150°。
        if not (math.isfinite(fov) and 0.5 <= fov <= 150.0):
            self.status = "等待进入战斗 ..."
            return []
        local_ok = False
        if pawn and pawn >= 0x10000:
            try:
                hp = gm.f32(pawn + OFF_SOLDIER_HEALTH)
                local_ok = 0 < hp <= 1000
            except OSError:
                local_ok = False
            try:
                w = gm.u64(pawn + OFF_PAWN_WEAPON)
                if w >= 0x10000:
                    st = gm.read(w + OFF_WEAPON_ADS, 3)   # +0 bAimingDownSights, +1 queued, +2 bHasScope
                    self.ads = st[0] != 0
                    self.has_scope = st[2] != 0
            except OSError:
                pass
        plvl = self.level
        if not plvl or plvl < 0x10000:
            self.status = "等待关卡 ..."
            return []
        if now - self.teaminfo_scan_t > 0.5 or not self.teaminfo_ptrs:
            self._scan_level(plvl, now)
        if now - self.ps_team_t > 0.15:
            self._refresh_teams()
        self.local_team = self.ps_team.get(local_ps, self.local_team)
        self.status = "" if local_ok else "已阵亡 / 等待重生 ..."
        cmds = []
        for car in self.char_ptrs:
            if car == pawn:
                continue
            try:
                c = self._read_char(car)
            except OSError:
                continue
            if not c:
                continue
            team, hp, maxhp, loc, name, ps, hh = c
            d = (loc[0] - cloc[0], loc[1] - cloc[1], loc[2] - cloc[2])
            dist = math.sqrt(d[0] * d[0] + d[1] * d[1] + d[2] * d[2]) / 100.0
            if dist < 0.3 or dist > 600:
                continue
            cmds.append({"kind": "enemy" if team != self.local_team else "ally",
                         "loc": loc, "hp": hp, "maxhp": maxhp, "dist": dist,
                         "name": name, "team": team, "ps": ps, "hh": hh, "actor": car})
        self.view = (cloc, crot, fov, ts)
        self.local_ok = local_ok
        self.ready = True
        return cmds

    def _world_reset(self, world):
        self.pose.reset()
        self.world = world
        self.pc = 0
        self.level = 0
        self.char_ptrs = []
        self.teaminfo_ptrs = []
        self.teaminfo_scan_t = 0.0
        self.ps_team = {}
        self.ps_team_t = 0.0
        self.ps_name = {}
        self.local_team = 0
        try:
            self.level = self.gm.u64(world + OFF_WORLD_PLEVEL)
        except OSError:
            self.level = 0

    def _scan_level(self, lvl, now):
        gm = self.gm; ue = self.ue
        self.teaminfo_scan_t = now
        try:
            aarr, acnt, amax = struct.unpack("<Qii", gm.read(lvl + OFF_LEVEL_ACTORS, 16))
            if acnt <= 0 or acnt > 30000 or aarr < 0x10000:
                return
            actors = struct.unpack("<%dQ" % acnt, gm.read(aarr, 8 * acnt))
        except OSError:
            return
        chars = []
        tinfos = []
        for a in actors:
            if a < 0x10000:
                continue
            try:
                cn = ue.class_name(gm.u64(a + OFF_OBJ_CLASS))
            except OSError:
                continue
            if cn == "TeamInfo":
                tinfos.append(a)
            elif is_soldier_class_name(cn):
                chars.append(a)
        self.char_ptrs = chars
        self.teaminfo_ptrs = tinfos
        self.ps_team_t = 0.0

    def _refresh_teams(self):
        gm = self.gm
        self.ps_team_t = time.time()
        mapping = {}
        new_ti = []
        for t in self.teaminfo_ptrs:
            try:
                tid = gm.read(t + OFF_TEAMINFO_TEAMID, 1)[0]
                if tid > 32:
                    continue
                new_ti.append(t)
                arr, cnt, mx = struct.unpack("<Qii", gm.read(t + OFF_TEAMINFO_PLAYERARRAY, 16))
                if 0 < cnt <= 64 and arr >= 0x10000:
                    for ps in struct.unpack("<%dQ" % cnt, gm.read(arr, 8 * cnt)):
                        if ps >= 0x10000:
                            mapping[ps] = tid
            except OSError:
                continue
        if new_ti:
            self.teaminfo_ptrs = new_ti
        if mapping:
            self.ps_team = mapping

    def _ps_name_of(self, ps):
        if ps in self.ps_name:
            return self.ps_name[ps]
        name = ""
        try:
            sarr, scnt, smx = struct.unpack("<Qii", self.gm.read(ps + OFF_PS_NAME, 16))
            if sarr >= 0x10000 and 0 < scnt <= 48:
                name = self.gm.read(sarr, scnt * 2).decode("utf-16le", "replace").rstrip("\x00")
        except OSError:
            name = ""
        if name:
            self.ps_name[ps] = name
        return name

    def has_target(self, actor):
        """Both current combat slots count, independent of target identity."""
        gm, ue = self.gm, self.ue
        try:
            controller = gm.u64(actor + 0x258)
            if controller < 65536 or ue.class_name(ue.class_ptr(controller)) != "INSAISoldierController":
                return False
            handler = gm.u64(controller + 0x460)
            if handler < 65536:
                return False
            visible, hidden = struct.unpack("<QQ", gm.read(handler + 0x30, 16))
        except OSError:
            return False
        for memory in (visible, hidden):
            if memory < 65536:
                continue
            try:
                index, serial = struct.unpack("<ii", gm.read(memory + 0x28, 8))
                if not 0 < index < ue.num_objects or serial <= 0:
                    continue
                chunk, slot = divmod(index, OBJ_CHUNK_SIZE)
                item = ue.obj_chunks[chunk] + slot * OBJ_ITEM_STRIDE
                pawn, actual = struct.unpack("<Q8xi", gm.read(item, 20))
                if pawn >= 65536 and actual == serial:
                    return True
            except (IndexError, OSError):
                continue
        return False

    def _read_char(self, a):
        gm = self.gm
        ps = gm.u64(a + OFF_SOLDIER_PS)
        if ps < 0x10000:
            return None
        team = self.ps_team.get(ps)
        if team is None:
            self._refresh_teams()
            team = self.ps_team.get(ps)
            if team is None:
                return None
        hp, maxhp = struct.unpack("<ff", gm.read(a + OFF_SOLDIER_HEALTH, 8))
        # Bot 受伤后可能只剩 0.20 HP，保留所有正血量角色，再检查存活状态。
        if not (maxhp > 0.5 and hp > 0.0):
            return None
        # 二次判活（实测校准）：存活角色 bCharacterActive(0x500)==1 且 bIsDying(0x510)==0；
        # 死亡角色 active=0 / dying=1。即使个别死亡方式下 Health 还没来得及变负，这里也会立即排除。
        st = gm.read(a + OFF_SOLDIER_ACTIVE, 17)
        if st[0] != 1 or st[16] != 0:
            return None
        root = gm.u64(a + OFF_ACTOR_ROOT)
        if root < 0x10000:
            return None
        loc = struct.unpack("<fff", gm.read(root + OFF_SCENE_RELLOC, 12))
        hh = AIM_HH_REF
        try:
            cap = gm.u64(a + OFF_ACTOR_CAPSULE)
            if cap >= 0x10000:
                v = gm.f32(cap + OFF_CAPSULE_HALF_H)
                if 12.0 <= v <= 130.0:
                    hh = v
        except OSError:
            pass
        return team, hp, maxhp, loc, self._ps_name_of(ps), ps, hh


# ============================================================================
#  投影
# ============================================================================
def rot_matrix(pitch, yaw, roll):
    cp, sp = math.cos(math.radians(pitch)), math.sin(math.radians(pitch))
    cy, sy = math.cos(math.radians(yaw)), math.sin(math.radians(yaw))
    cr, sr = math.cos(math.radians(roll)), math.sin(math.radians(roll))
    forward = (cp * cy, cp * sy, sp)
    right = (sr * sp * cy - cr * sy, sr * sp * sy + cr * cy, -sr * cp)
    up = (-(cr * sp * cy + sr * sy), cy * sr - cr * sp * sy, cr * cp)
    return forward, right, up


class Projector:
    def __init__(self, cloc, crot, fov, W, H):
        self.cloc = cloc
        self.W = W; self.H = H
        self.fwd, self.right, self.up = rot_matrix(crot[0], crot[1], crot[2])
        # 实测：Sandstorm 摄像机 POV 中的 FOV 为垂直视场角
        self.f = (H / 2.0) / math.tan(math.radians(fov) / 2.0)
        self.cx = W / 2.0; self.cy = H / 2.0

    def to_cam(self, loc):
        dx = loc[0] - self.cloc[0]; dy = loc[1] - self.cloc[1]; dz = loc[2] - self.cloc[2]
        fx, fy, fz = self.fwd; rx, ry, rz = self.right; ux, uy, uz = self.up
        return (dx * fx + dy * fy + dz * fz,
                dx * rx + dy * ry + dz * rz,
                dx * ux + dy * uy + dz * uz)

    def project_cam(self, x, y, z):
        if x <= 1.0:
            return None
        return self.cx + self.f * (y / x), self.cy - self.f * (z / x)


# ============================================================================
#  绘制图元
# ============================================================================
def _est_text_w(s, size=15):
    return sum((size * 0.98 if ord(ch) > 127 else size * 0.58) for ch in s)


def _spread(items, lo, hi, gap):
    """items: [(key, payload)] -> 在 [lo,hi] 区间内保持间距 gap、尽量贴近原 key 排序结果"""
    if not items:
        return []
    items.sort(key=lambda x: x[0])
    n = len(items)
    pos = [min(max(it[0], lo), hi) for it in items]
    for i in range(1, n):
        if pos[i] < pos[i - 1] + gap:
            pos[i] = pos[i - 1] + gap
    if pos[-1] > hi:
        pos[-1] = hi
        for i in range(n - 2, -1, -1):
            if pos[i] > pos[i + 1] - gap:
                pos[i] = pos[i + 1] - gap
    return [(pos[i], items[i][1]) for i in range(n)]


def targets_disappeared(prev_keys, keys):
    """上一帧还在标记列表里的目标，这一帧消失了（阵亡 / 被移除 / 切图）"""
    return bool(prev_keys - keys)


STICK_EDGES = (("neck", "pelvis", 90),) + tuple(
    (a, b, limit) for side in ("l_", "r_") for a, b, limit in (
        ("neck", side+"upperarm", 40),
        (side+"upperarm", side+"forearm", 50),
        (side+"forearm", side+"hand", 50),
        ("pelvis", side+"calf", 70),
        (side+"calf", side+"foot", 65),
    )
)


def stick_shape(joints, pr, enemy):
    points = {}
    for key, pos in joints.items():
        pixel = pr.project_cam(*pr.to_cam(pos))
        if pixel and all(math.isfinite(v) and abs(v) < 4*max(pr.W, pr.H) for v in pixel):
            points[key] = tuple(map(round, pixel))
    if not {"neck", "pelvis"} <= points.keys() or not 20 < math.dist(joints["neck"], joints["pelvis"]) < 90:
        return None
    lines = [(points[a], points[b]) for a, b, limit in STICK_EDGES
             if a in points and b in points and math.dist(joints[a], joints[b]) <= limit]
    if "head" in points and math.dist(joints["head"], joints["neck"]) < 35:
        x, y = points["head"]
        radius = max(2, min(55, round(9*pr.f/pr.to_cam(joints["head"])[0])))
        ring = [(round(x+radius*math.cos(i*math.pi/8)), round(y+radius*math.sin(i*math.pi/8)))
                for i in range(16)]
        lines.extend(zip(ring, ring[1:]+ring[:1]))
        dx, dy = points["neck"][0]-x, points["neck"][1]-y
        length = math.hypot(dx, dy)
        if length > radius:
            lines.append((points["neck"], (round(x+radius*dx/length), round(y+radius*dy/length))))
    xs, ys = zip(*(point for pair in lines for point in pair))
    return "stick", enemy, lines, (min(xs)-4, min(ys)-4, max(xs)+5, max(ys)+5)


def build_primitives(model: EspModel, cmds, W, H, opts):
    prims = []
    stats = {"n_enemy": 0, "n_far": 0, "nearest": None}
    if model.view is None:
        return prims, stats
    cloc, crot, fov, ts = model.view
    pr = Projector(cloc, crot, fov, W, H)
    half_h = 88.0
    placed_labels = []
    arrows = []           # 待分布的屏幕外箭头
    max_d = opts.get("max_dist", 0) or 0
    show_labels = opts.get("show_labels", True)
    show_hpbar = opts.get("show_hpbar", True)
    snaplines = bool(opts.get("snaplines", False))
    show_enemy = opts.get("show_enemy", True)
    show_ally = opts.get("show_ally", False)
    show_arrows = opts.get("show_arrows", True)
    for c in cmds:
        is_enemy = c["kind"] == "enemy"
        if is_enemy:
            stats["n_enemy"] += 1
            if not show_enemy:
                continue
        elif not show_ally:
            continue
        if max_d and c["dist"] > max_d:
            if is_enemy:
                stats["n_far"] += 1
            continue
        if is_enemy and (stats["nearest"] is None or c["dist"] < stats["nearest"]):
            stats["nearest"] = c["dist"]
        loc = c["loc"]
        threat = is_enemy and opts.get("threat", True) and c.get("threat", False)
        feet = (loc[0], loc[1], loc[2] - half_h)
        head = (loc[0], loc[1], loc[2] + half_h)
        cf = pr.to_cam(feet); ch = pr.to_cam(head)
        box = None
        if cf[0] > 1.0 and ch[0] > 1.0:
            pf = pr.project_cam(*cf); ph = pr.project_cam(*ch)
            if pf and ph:
                y_bot, y_top = (pf[1], ph[1]) if pf[1] >= ph[1] else (ph[1], pf[1])
                bh = y_bot - y_top
                if 4.0 <= bh <= H * 4:
                    bw = max(bh * 0.46, 10.0)
                    cx = (pf[0] + ph[0]) * 0.5
                    x0 = cx - bw * 0.5; x1 = cx + bw * 0.5
                    y0 = y_top; y1 = y_bot
                    if x1 > -100 and x0 < W + 100 and y1 > -100 and y0 < H + 100:
                        box = (x0, y0, x1, y1)
        if box is not None:
            x0, y0, x1, y1 = box
            cx = (x0 + x1) * 0.5
            if snaplines:
                prims.append(("spline", is_enemy, cx, y1))
            if threat:
                prims.append(("alert", round(max(11, min(W-11, x1+13))),
                              round(max(14, min(H-14, y0+12)))))
            if opts.get("boxes", True):
                prims.append(("box", is_enemy, x0, y0, x1, y1))
            if c.get("actor") and bh >= 18 and opts.get("stick", 0) >= (1 if is_enemy else 2):
                shape = stick_shape(model.pose.joints(c["actor"], loc), pr, is_enemy)
                if shape:
                    prims.append(shape)
            if show_hpbar:
                pct = max(0.0, min(1.0, c["hp"] / c["maxhp"]))
                prims.append(("hpbar", is_enemy, x0, y0, y1, pct))
            if show_labels:
                nm = c["name"] or ("敌人" if is_enemy else "队友")
                label = f"{nm}  {c['dist']:.0f}m"
                tw = _est_text_w(label, 15)
                tx = min(max(cx - tw / 2.0, 4.0), W - tw - 4.0)
                ty = max(4.0, y0 - 24.0)
                rect = (tx, ty, tx + tw, ty + 19.0)
                for _ in range(6):
                    hit = False
                    for r in placed_labels:
                        if not (rect[2] < r[0] or rect[0] > r[2] or rect[3] < r[1] or rect[1] > r[3]):
                            hit = True
                            break
                    if not hit:
                        break
                    ty -= 21.0
                    if ty < 4.0:
                        ty = y1 + 4.0       # 上方放不下则放到框下方
                    rect = (tx, ty, tx + tw, ty + 19.0)
                placed_labels.append(rect)
                prims.append(("text", is_enemy, rect[0], rect[1], label))
        elif show_arrows:
            # 屏外指示：先记录，稍后按所在边缘均匀排布
            tx_, ty_, tz_ = pr.to_cam((loc[0], loc[1], loc[2] + 20))
            if tx_ > 1.0:
                vx, vy = ty_ / tx_, -tz_ / tx_
            else:
                vx, vy = ty_, -tz_ * 0.25 + 0.35
                if abs(vx) < 1e-3 and abs(vy) < 1e-3:
                    vy = 1.0
            ln = math.hypot(vx, vy) or 1.0
            dx, dy = vx / ln, vy / ln
            hw, hh = W / 2.0 - 64.0, H / 2.0 - 84.0
            cx, cy = W / 2.0, H / 2.0
            t1 = hw / abs(dx) if abs(dx) > 1e-6 else 1e12
            t2 = hh / abs(dy) if abs(dy) > 1e-6 else 1e12
            t = min(t1, t2)
            ax, ay = cx + dx * t, cy + dy * t
            if abs(dx) >= abs(dy):
                edge = "R" if dx > 0 else "L"
                dx, dy = (1.0 if dx > 0 else -1.0), 0.0
                key = ay
            else:
                edge = "B" if dy > 0 else "T"
                dx, dy = 0.0, (1.0 if dy > 0 else -1.0)
                key = ax
            arrows.append((edge, key, ax, ay, dx, dy, c["dist"], is_enemy, threat))
    # ---- 箭头沿边缘均匀分布 ----
    if arrows:
        for edge in ("L", "R", "T", "B"):
            group = [a for a in arrows if a[0] == edge]
            if not group:
                continue
            if edge in ("L", "R"):
                lo, hi, gap = 140.0, H - 110.0, 62.0
                res = _spread([(a[1], a) for a in group], lo, hi, gap)
                x = 64.0 if edge == "L" else W - 64.0
                for y, a in res:
                    prims.append(("arrow", a[7], x, y, a[4], a[5], a[6], a[8]))
            elif edge == "T":
                lo, hi, gap = 860.0, W - 110.0, 86.0
                if hi < lo:
                    lo, hi = 110.0, W - 110.0
                res = _spread([(a[1], a) for a in group], lo, hi, gap)
                y = 96.0
                for x, a in res:
                    prims.append(("arrow", a[7], x, y, a[4], a[5], a[6], a[8]))
            else:
                lo, hi, gap = 120.0, W - 120.0, 86.0
                res = _spread([(a[1], a) for a in group], lo, hi, gap)
                y = H - 96.0
                for x, a in res:
                    prims.append(("arrow", a[7], x, y, a[4], a[5], a[6], a[8]))
    return prims, stats

# ============================================================================
#  叠加层窗口
# ============================================================================
class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class _ULWI(ctypes.Structure):
    """UPDATELAYEREDWINDOWINFO"""
    _fields_ = [("cbSize", wt.DWORD), ("hdcDst", wt.HDC), ("pptDst", ctypes.POINTER(_POINT)),
                ("psize", ctypes.POINTER(_SIZE)), ("hdcSrc", wt.HDC), ("pptSrc", ctypes.POINTER(_POINT)),
                ("crKey", wt.DWORD), ("pblend", ctypes.POINTER(_BLENDFUNCTION)), ("dwFlags", wt.DWORD),
                ("prcDirty", ctypes.c_void_p)]


gdi32.CreateDIBSection.argtypes = [wt.HDC, ctypes.POINTER(_BITMAPINFOHEADER), wt.UINT,
                                   ctypes.POINTER(ctypes.c_void_p), wt.HANDLE, wt.DWORD]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.POINTER(_POINT), ctypes.POINTER(_SIZE),
                                       wt.HDC, ctypes.POINTER(_POINT), wt.DWORD,
                                       ctypes.POINTER(_BLENDFUNCTION), wt.DWORD]
user32.UpdateLayeredWindow.restype = wt.BOOL
user32.UpdateLayeredWindowIndirect.argtypes = [wt.HWND, ctypes.POINTER(_ULWI)]
user32.UpdateLayeredWindowIndirect.restype = wt.BOOL


class Overlay:
    """Per-pixel alpha layered window, driven by UpdateLayeredWindow.
    逐像素透明(黑色=透明, 亮度=alpha)，文本抗锯齿边缘可以平滑叠在游戏画面上。"""
    CLASS_NAME = "MiaoSandstormEspOverlay"

    def __init__(self):
        self.hinst = win32api.GetModuleHandle(None)
        self.hwnd = None
        self.visible = False
        self.geom = (0, 0, 0, 0)
        self._canvas_size = (0, 0)
        self._hdc_mem = None
        self._hbmp = None
        self._old_bmp = None
        self._memdc = None
        self._arr = None
        self._bits = None
        self._u32_ok = True
        self._prev_dirty = []
        self._need_full = True          # 首帧 / 重新显示 / 画布变更 / 提交失败后需要整窗刷新一次
        self.last_mode = ""             # 上一帧提交方式: "full" / "local"
        self.last_union = 0
        self.last_area = 0.0
        self.last_full_ts = 0.0
        self.on_event = None            # 事件回调（由 Trainer 设置，用于写 black_events.log）
        self.submit_mode = None
        self.last_hide_why = ""         # 最近一次隐藏原因（写进黑屏日志方便定位）
        self._font_cache = {}
        self._pens = {}
        self.mode = os.environ.get("ESP_OVERLAY_MODE", "child").strip().lower() or "child"
        if self.mode not in ("child", "top"):
            self.mode = "child"
        self.parent_hwnd = 0            # child 模式下挂靠的游戏窗口
        self._cleared = False           # 当前画面是否已是全透明（避免重复提交空帧）
        self._register_class()
        if self.mode == "top":
            self._create_top()

    def _register_class(self):
        wc = win32gui.WNDCLASS()
        wc.hInstance = self.hinst
        wc.lpszClassName = self.CLASS_NAME
        wc.lpfnWndProc = self._wndproc
        wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
        wc.hbrBackground = 0
        self._wc = wc
        try:
            win32gui.RegisterClass(wc)
        except Exception:
            pass

    def _create_top(self):
        """旧方案：独立的全屏置顶分层窗口（ESP_OVERLAY_MODE=top 时使用）"""
        if self.hwnd and win32gui.IsWindow(self.hwnd):
            return
        ex = (win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_TOPMOST |
              win32con.WS_EX_TOOLWINDOW | win32con.WS_EX_NOACTIVATE)
        self.hwnd = win32gui.CreateWindowEx(ex, self.CLASS_NAME, "MiaoESP", win32con.WS_POPUP,
                                             0, 0, 1, 1, 0, 0, self.hinst, None)
        self.parent_hwnd = 0
        self.visible = False
        self.geom = (0, 0, 0, 0)
        self._cleared = False
        self._need_full = True

    def attach(self, parent_hwnd):
        """child 模式：把分层叠加层创建为游戏窗口的子窗口（随游戏窗口一起由 DWM 合成）"""
        if self.mode != "child":
            return
        if self.parent_hwnd == parent_hwnd and self.hwnd and win32gui.IsWindow(self.hwnd):
            return
        self._destroy_window()
        ex = win32con.WS_EX_LAYERED | win32con.WS_EX_TRANSPARENT | win32con.WS_EX_NOACTIVATE
        style = win32con.WS_CHILD | win32con.WS_CLIPSIBLINGS | win32con.WS_DISABLED
        hwnd = win32gui.CreateWindowEx(ex, self.CLASS_NAME, "MiaoESP", style,
                                       0, 0, 1, 1, parent_hwnd, 0, self.hinst, None)
        if not hwnd:
            raise RuntimeError("CreateWindowEx(child) failed err=%d" % ctypes.get_last_error())
        self.hwnd = hwnd
        self.parent_hwnd = parent_hwnd
        self.visible = False
        self.geom = (0, 0, 0, 0)        # 新子窗口初始 1x1，强制 show_at 重新 SetWindowPos 到客户区大小
        self._cleared = False
        self._need_full = True

    def detach(self):
        """child 模式：销毁子窗口（游戏进程退出 / 换窗口时调用）"""
        if self.mode == "child":
            self._destroy_window()

    def _destroy_window(self):
        h = self.hwnd
        self.hwnd = None
        self.parent_hwnd = 0
        self.visible = False
        self._cleared = False
        if h:
            try:
                if win32gui.IsWindow(h):
                    win32gui.DestroyWindow(h)
            except Exception:
                pass

    def clear(self):
        """把叠加层画面清空成全透明（不隐藏窗口：避免 ShowWindow/SW_HIDE 抖动影响游戏合成）"""
        if self.mode != "child":
            self.hide("clear")
            return
        if not self.hwnd or not win32gui.IsWindow(self.hwnd) or not self.visible:
            return
        if self._cleared or self._arr is None or self._memdc is None:
            return
        W, H = self._canvas_size
        try:
            self._memdc.FillSolidRect((0, 0, W, H), 0)
        except Exception:
            pass
        self._arr[...] = 0
        self._prev_dirty = []
        self._cleared = True
        self._need_full = True
        self.last_union = 0
        self.last_area = 0.0
        self._submit(None, True)

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == win32con.WM_NCHITTEST:
                return win32con.HTTRANSPARENT
            if msg == win32con.WM_ERASEBKGND:
                return 1
        except Exception:
            pass
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    # -------- 画布 (32bpp DIB) --------
    def _ensure_canvas(self, w, h):
        if self._memdc is not None and self._canvas_size == (w, h):
            return
        self._release_canvas()
        screen_dc = user32.GetDC(0)
        bi = _BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h            # top-down
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = 0        # BI_RGB
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        hdc_mem = gdi32.CreateCompatibleDC(screen_dc)
        user32.ReleaseDC(0, screen_dc)
        if not hbmp or not hdc_mem or not bits.value:
            raise RuntimeError("创建透明叠加层画布失败")
        old = gdi32.SelectObject(hdc_mem, hbmp)
        self._hdc_mem = hdc_mem
        self._hbmp = hbmp
        self._old_bmp = old
        self._bits = bits.value
        self._memdc = win32ui.CreateDCFromHandle(hdc_mem)
        self._arr = np.frombuffer((ctypes.c_ubyte * (w * h * 4)).from_address(bits.value), dtype=np.uint8).reshape(h, w, 4)
        self._canvas_size = (w, h)
        self._prev_dirty = []
        self._need_full = True

    def _release_canvas(self):
        self._arr = None
        self._memdc = None
        try:
            if self._hdc_mem:
                if self._old_bmp:
                    gdi32.SelectObject(self._hdc_mem, self._old_bmp)
                gdi32.DeleteDC(self._hdc_mem)
        except Exception:
            pass
        try:
            if self._hbmp:
                gdi32.DeleteObject(self._hbmp)
        except Exception:
            pass
        self._hdc_mem = None
        self._hbmp = None
        self._old_bmp = None
        self._bits = None
        self._canvas_size = (0, 0)

    def font(self, size=15, weight=700):
        key = (size, weight)
        f = self._font_cache.get(key)
        if f is None:
            f = win32ui.CreateFont({"name": "Microsoft YaHei UI", "height": -size, "weight": weight,
                                    "quality": 2})
            self._font_cache[key] = f
        return f

    def pen(self, color, width=2):
        key = (color, width)
        p = self._pens.get(key)
        if p is None:
            p = win32ui.CreatePen(win32con.PS_SOLID, width, color)
            self._pens[key] = p
        return p

    # -------- 显示/隐藏 --------
    def _emit(self, msg):
        cb = self.on_event
        if cb is not None:
            try:
                cb(msg)
            except Exception:
                pass

    def raise_topmost(self):
        """旧 top 模式：把叠加层抬到置顶窗口带的最上方。child 模式下叠加层是游戏窗口的子窗口，无需置顶。"""
        if self.mode == "child":
            return
        try:
            win32gui.SetWindowPos(self.hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                                  win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE)
            self._emit("RAISE_TOPMOST")
        except Exception:
            pass

    def is_above(self, other_hwnd):
        """旧 top 模式：在当前顶层窗口 z 序中，叠加层是否位于 other_hwnd 之上。child 模式恒为 True。"""
        if self.mode == "child":
            return True
        counter = [0]
        pos = {}

        def cb(h, extra):
            if h == self.hwnd:
                pos.setdefault("ov", counter[0])
            elif h == other_hwnd:
                pos.setdefault("game", counter[0])
            counter[0] += 1

        try:
            win32gui.EnumWindows(cb, None)
        except Exception:
            return True
        return pos.get("ov", 1 << 30) < pos.get("game", 1 << 30)

    def show_at(self, x, y, w, h):
        if w < 8 or h < 8:
            return
        if self.mode == "child":
            if not self.hwnd or not win32gui.IsWindow(self.hwnd):
                return
            self._ensure_canvas(w, h)
            new_geom = (0, 0, w, h)         # 子窗口坐标相对游戏窗口客户区，恒为 (0,0)
            if self.geom != new_geom:
                self.geom = new_geom
                ctypes.windll.user32.SetWindowPos(ctypes.c_void_p(self.hwnd), None, 0, 0, int(w), int(h),
                                                  win32con.SWP_NOACTIVATE | win32con.SWP_NOZORDER |
                                                  win32con.SWP_NOOWNERZORDER)
                self._need_full = True
            if not self.visible:
                win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
                self.visible = True
                self._need_full = True
                self._emit("OVERLAY_SHOW")
            return
        if not self.hwnd or not win32gui.IsWindow(self.hwnd):
            self._create_top()
        self._ensure_canvas(w, h)
        self.geom = (x, y, w, h)
        if not self.visible:
            self.visible = True
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            self.raise_topmost()
            self._need_full = True      # 重新显示后的第一帧整窗刷新，避免 DWM 表面残留 / 缺块
            self._emit("OVERLAY_SHOW")

    def hide(self, why=""):
        self.last_hide_why = why
        self._cleared = False
        if self.visible and self.hwnd and win32gui.IsWindow(self.hwnd):
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            self.visible = False
            self._emit("OVERLAY_HIDE")
        else:
            self.visible = False

    def destroy(self):
        try:
            if self.visible and self.hwnd and win32gui.IsWindow(self.hwnd):
                win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
        except Exception:
            pass
        self.visible = False
        self._release_canvas()
        h = self.hwnd
        self.hwnd = None
        self.parent_hwnd = 0
        try:
            if h and win32gui.IsWindow(h):
                win32gui.DestroyWindow(h)
        except Exception:
            pass

    @staticmethod
    def _norm_rects(rects, W, H):
        out = []
        for r in (rects or []):
            x0 = max(0, int(r[0]) - 1); y0 = max(0, int(r[1]) - 1)
            x1 = min(W, int(r[2]) + 1); y1 = min(H, int(r[3]) + 1)
            if x1 > x0 and y1 > y0:
                out.append((x0, y0, x1, y1))
        return out

    @staticmethod
    def _merge_rects(rects):
        rects = list(rects)
        changed = True
        while changed:
            changed = False
            out = []
            while rects:
                a = rects.pop()
                merged = False
                for i, b in enumerate(out):
                    if not (a[2] + 6 < b[0] or b[2] + 6 < a[0] or a[3] + 6 < b[1] or b[3] + 6 < a[1]):
                        out[i] = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
                        merged = True; changed = True
                        break
                if not merged:
                    out.append(a)
            rects = out
        return rects

    def _submit(self, dirty_rect, full):
        """把内存位图提交到分层窗口。
        full=True 或 dirty_rect 为空：整窗刷新（prcDirty=NULL）；
        否则用 UpdateLayeredWindowIndirect 只提交 dirty_rect 包围盒，其余区域沿用上一帧的合成结果。
        """
        if not self.visible or self._memdc is None:
            return False
        x, y, W, H = self.geom
        if self.mode == "child":
            x, y = 0, 0
        pt_dst = _POINT(int(x), int(y))
        size = _SIZE(int(W), int(H))
        pt_src = _POINT(0, 0)
        bf = _BLENDFUNCTION(0, 0, 255, 1)     # AC_SRC_OVER, AC_SRC_ALPHA
        if FORCE_LEGACY_SUBMIT or self.submit_mode == "legacy":
            # 与最初版本相同的提交方式：UpdateLayeredWindow 整窗提交（不用 Indirect/prcDirty）
            self.last_mode = "full" if full else "legacy"
            ok = user32.UpdateLayeredWindow(self.hwnd, None, ctypes.byref(pt_dst), ctypes.byref(size),
                                            self._hdc_mem, ctypes.byref(pt_src), 0, ctypes.byref(bf), 2)
            if not ok:
                self._need_full = True
                if self._u32_ok:
                    self._u32_ok = False
                    print("[overlay] UpdateLayeredWindow 失败 err=%d" % ctypes.get_last_error(), flush=True)
                return False
            if full:
                self._need_full = False
            return True
        wi = _ULWI()
        wi.cbSize = ctypes.sizeof(_ULWI)
        wi.hdcDst = None
        wi.pptDst = ctypes.pointer(pt_dst)
        wi.psize = ctypes.pointer(size)
        wi.hdcSrc = self._hdc_mem
        wi.pptSrc = ctypes.pointer(pt_src)
        wi.crKey = 0
        wi.pblend = ctypes.pointer(bf)
        wi.dwFlags = 2                        # ULW_ALPHA
        rect = None
        if (not full) and dirty_rect is not None:
            x0 = max(0, min(W, int(dirty_rect[0])))
            y0 = max(0, min(H, int(dirty_rect[1])))
            x1 = max(0, min(W, int(dirty_rect[2])))
            y1 = max(0, min(H, int(dirty_rect[3])))
            if x1 > x0 and y1 > y0:
                rect = _RECT(x0, y0, x1, y1)
                wi.prcDirty = ctypes.cast(ctypes.pointer(rect), ctypes.c_void_p).value
        ok = user32.UpdateLayeredWindowIndirect(self.hwnd, ctypes.byref(wi))
        if not ok and rect is not None:
            # 局部提交失败时回退整窗刷新，保证画面正确
            wi.prcDirty = None
            ok = user32.UpdateLayeredWindowIndirect(self.hwnd, ctypes.byref(wi))
            rect = None
        if not ok:
            self._need_full = True
            if self._u32_ok:
                self._u32_ok = False
                print("[overlay] UpdateLayeredWindowIndirect 失败 err=%d" % ctypes.get_last_error(), flush=True)
            return False
        if rect is None:
            self._need_full = False
        return True

    def render(self, draw_fn, rects=None, panel=None):
        """局部脏矩形渲染 + 局部提交：
        只清零/重算有变化的区域；提交时只把脏矩形的包围盒推给 DWM（整窗刷新的时机由 _need_full 控制）。"""
        if not self.visible or self._memdc is None:
            return
        self._cleared = False
        x, y, W, H = self.geom
        dc = self._memdc
        arr = self._arr
        new_dirty = self._norm_rects(rects, W, H)
        union = self._merge_rects(self._prev_dirty + new_dirty)
        area = sum((r[2] - r[0]) * (r[3] - r[1]) for r in union)
        dc.SetBkMode(1)  # TRANSPARENT
        full = (self._need_full or (not union) or area > W * H * 0.5 or FORCE_FULL_SUBMIT
                or self.submit_mode == "full")
        self.last_mode = "full" if full else "local"
        self.last_union = len(union)
        self.last_area = area
        if full:
            self.last_full_ts = time.time()
            # 全屏回退：整窗刷新
            dc.FillSolidRect((0, 0, W, H), 0)
            arr[...] = 0
            draw_fn(dc, W, H)
            np.maximum(np.maximum(arr[..., 0], arr[..., 1]), arr[..., 2], out=arr[..., 3])
            dirty_rect = None
        else:
            for (x0, y0, x1, y1) in union:
                arr[y0:y1, x0:x1] = 0
            draw_fn(dc, W, H)
            for (x0, y0, x1, y1) in union:
                sub = arr[y0:y1, x0:x1, :3]
                a = arr[y0:y1, x0:x1, 3]
                np.maximum(np.maximum(sub[..., 0], sub[..., 1]), sub[..., 2], out=a)
            dirty_rect = (min(r[0] for r in union), min(r[1] for r in union),
                          max(r[2] for r in union), max(r[3] for r in union))
        if panel:
            # Keep the dark card legible even against a bright sky.
            px, py = panel["x"], panel["y"]
            alpha = arr[py:py+panel["h"], px:px+panel["w"], 3]
            np.maximum(alpha, 235, out=alpha)
        self._prev_dirty = new_dirty
        self._submit(dirty_rect, full)

class ScreenBlackProbe:
    """只读黑屏探针（后台线程采样版）：
    - 实测本机桌面 DC 的 GetPixel 单点约 16ms，取 35 个点要 ~0.55s，放在主循环里会把帧率拖到个位数。
      现在全部交给后台守护线程：每 0.5s 用一次 StretchBlt 把采样区域缩成 32x20=640 点的缩略图，
      >=90% 的点接近纯黑(<=10) 才判定为整屏黑屏；主循环每帧只更新采样区域 _geom，零额外开销。
    - 仅在显式启用诊断时采样亮度，记录文字事件。
    - pixel_fn 仅用于单元测试（同步 poll 路径）。"""

    GRAB_W, GRAB_H = 32, 20     # 缩略图点阵：640 个采样点
    THREAD_INTERVAL = 0.5       # 后台采样间隔（秒）
    BLACK_FRAC = 0.9
    REL_PTS = tuple(((i + 0.5) / 7.0, (j + 0.5) / 5.0) for j in range(5) for i in range(7))

    def __init__(self, path, pixel_fn=None):
        self.path = path
        self._pixel_fn = pixel_fn          # 仅单元测试用：注入假的取色函数
        self.gdi = ctypes.WinDLL("gdi32")
        self.user = ctypes.WinDLL("user32")
        self.gdi.GetPixel.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.gdi.GetPixel.restype = ctypes.c_uint
        self.gdi.StretchBlt.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.DWORD]
        self.gdi.StretchBlt.restype = wt.BOOL
        self.user.GetDC.argtypes = [ctypes.c_void_p]
        self.user.GetDC.restype = ctypes.c_void_p
        self.user.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.hdc = None
        self.black = False
        self.start = 0.0
        self.count = 0
        self.total = 0.0
        self.last_colors = None
        self.last_dark = (0, 0)
        # 后台采样线程状态
        self._geom = (0, 0, 1, 1)       # 主循环每帧写入 (x, y, w, h)
        self._ctx_fn = None
        self._thread = None
        self._stop = threading.Event()
        self._s_hmem = None
        self._s_hbmp = None
        self._s_arr = None

    # -------- 后台线程 --------
    def start_thread(self, ctx_fn):
        if self._pixel_fn is not None or self._thread is not None:
            return
        self._ctx_fn = ctx_fn
        self._stop.clear()
        t = threading.Thread(target=self._thread_main, name="miao-black-probe", daemon=True)
        self._thread = t
        t.start()

    def stop(self):
        self._stop.set()

    def _init_sampler(self):
        if self._s_hmem is not None and self._s_arr is not None:
            return True
        sdc = self.user.GetDC(None)
        if not sdc:
            return False
        try:
            bi = _BITMAPINFOHEADER()
            bi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bi.biWidth = self.GRAB_W
            bi.biHeight = -self.GRAB_H
            bi.biPlanes = 1
            bi.biBitCount = 32
            bi.biCompression = 0
            bits = ctypes.c_void_p()
            hbmp = gdi32.CreateDIBSection(sdc, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
            hmem = gdi32.CreateCompatibleDC(sdc)
        finally:
            self.user.ReleaseDC(None, sdc)
        if not hbmp or not hmem or not bits.value:
            return False
        gdi32.SelectObject(hmem, hbmp)
        # 关键：新内存 DC 默认拉伸模式是 BLACKONWHITE，对彩色位图做缩小会做 AND 变暗（整屏偏黑误报）；
        # 改成 COLORONCOLOR(3) 才是正常的最近邻点采样
        self.gdi.SetStretchBltMode.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self.gdi.SetStretchBltMode.restype = ctypes.c_int
        self.gdi.SetStretchBltMode(hmem, 3)
        self._s_hmem = hmem
        self._s_hbmp = hbmp
        self._s_arr = np.frombuffer((ctypes.c_ubyte * (self.GRAB_W * self.GRAB_H * 4)).from_address(bits.value),
                                    dtype=np.uint8).reshape(self.GRAB_H, self.GRAB_W, 4)
        return True

    def _sample_screen(self, nx, ny, nw, nh):
        """一次 StretchBlt 把区域缩成 32x20，返回 (暗点数, 总点数)；失败返回 None"""
        if not self._init_sampler():
            return None
        sdc = self.user.GetDC(None)
        if not sdc:
            return None
        try:
            ok = self.gdi.StretchBlt(self._s_hmem, 0, 0, self.GRAB_W, self.GRAB_H,
                                     sdc, int(nx), int(ny), int(nw), int(nh), 0x00CC0020)   # SRCCOPY
        finally:
            self.user.ReleaseDC(None, sdc)
        if not ok:
            return None
        a = self._s_arr[..., :3]
        mx = np.maximum(np.maximum(a[..., 0], a[..., 1]), a[..., 2])
        dark = int((mx <= 10).sum())
        return dark, self.GRAB_W * self.GRAB_H

    def _thread_main(self):
        while not self._stop.is_set():
            t0 = time.time()
            try:
                nx, ny, nw, nh = self._geom
                if nw > 8 and nh > 8:
                    sample = self._sample_screen(nx, ny, nw, nh)
                    if sample is not None:
                        dark, total = sample
                        self._feed(dark, total, time.time(), self._ctx_fn)
            except Exception as e:
                self._write("probe-error " + repr(e))
            self._stop.wait(max(0.05, self.THREAD_INTERVAL - (time.time() - t0)))

    # -------- 记录 --------
    def _write(self, s):
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(time.strftime("[%H:%M:%S] ") + s + "\n")
        except Exception:
            pass

    def _getpixel(self, px, py):
        if self._pixel_fn is None:
            return 0xFFFFFFFF
        return self._pixel_fn(px, py)

    def _feed(self, dark, total, now, ctx_fn):
        try:
            self.last_dark = (dark, total)
            all_black = total > 0 and (dark / float(total)) >= self.BLACK_FRAC
            if all_black and not self.black:
                self.black = True; self.start = now; self.count += 1
                ctx = ctx_fn() if ctx_fn else ""
                self._write(f"BLACK-START #{self.count} dark={dark}/{total} {ctx}")
            elif (not all_black) and self.black:
                self.black = False
                dur = now - self.start
                self.total += dur
                ctx = ctx_fn() if ctx_fn else ""
                self._write(f"BLACK-END #{self.count} duration={dur:.2f}s dark={dark}/{total} {ctx}")
        except Exception as e:
            self._write("probe-error " + repr(e))

    def poll(self, nx, ny, nw, nh, ctx_fn):
        """主循环每帧调用：只更新采样区域；真实采样由后台线程完成，主循环零额外开销。
        pixel_fn 单元测试路径仍同步用 35 点网格计算。"""
        self._geom = (nx, ny, nw, nh)
        if self._pixel_fn is None:
            return
        try:
            dark = 0
            total = 0
            for rx, ry in self.REL_PTS:
                px = int(nx + nw * rx); py = int(ny + nh * ry)
                c = self._getpixel(px, py)
                if c == 0xFFFFFFFF:
                    return
                total += 1
                r = c & 0xFF; g = (c >> 8) & 0xFF; b = (c >> 16) & 0xFF
                if r <= 10 and g <= 10 and b <= 10:
                    dark += 1
            self._feed(dark, total, time.time(), ctx_fn)
        except Exception as e:
            self._write("probe-error " + repr(e))

    def reset(self, why="overlay hidden"):
        self._geom = (0, 0, 0, 0)
        if self.black:
            self.black = False
            self._write("BLACK-END   #%d  duration=%.2fs (%s)" % (self.count, time.time() - self.start, why))


# ============================================================================
#  绘制
# ============================================================================
class Renderer:
    def __init__(self, overlay: Overlay):
        self.ov = overlay
        self.panel = None       # 设置面板数据（由 Trainer 每帧填充；None = 不显示）

    def text(self, dc, x, y, s, color, size=15, weight=700, shadow=True, align="left"):
        dc.SelectObject(self.ov.font(size, weight))
        w = dc.GetTextExtent(s)[0]
        if align == "center":
            x -= w / 2.0
        elif align == "right":
            x -= w
        if shadow:
            dc.SetTextColor(COL_SHADOW)
            dc.TextOut(int(x) + 1, int(y) + 1, s)
        dc.SetTextColor(color)
        dc.TextOut(int(x), int(y), s)
        return w

    def collect_rects(self, prims, W, H):
        """渲染前预先计算所有绘制区域的包围盒（脏矩形），避免绘制后才知道画了哪里"""
        rects = [(0, 0, 760, 182)]         # 左上角 HUD
        for p in prims:
            kind = p[0]
            if kind == "alert":
                _, x, y = p
                rects.append((x-12, y-15, x+13, y+16))
            elif kind == "stick":
                rects.append(p[3])
            elif kind == "box":
                _, is_enemy, x0, y0, x1, y1 = p
                rects.append((x0 - 18, y0 - 6, x1 + 6, y1 + 6))      # 框 + 左侧血条
            elif kind == "spline":
                _, is_enemy, cx, cy = p
                rects.append((min(W / 2.0, cx) - 4, min(H - 2.0, cy) - 4,
                              max(W / 2.0, cx) + 4, max(H - 2.0, cy) + 4))
            elif kind == "text":
                _, is_enemy, tx, ty, txt = p
                tw = _est_text_w(txt, 15)
                rects.append((tx - 3, ty - 3, tx + tw + 10, ty + 24))
            elif kind == "arrow":
                _, is_enemy, ax, ay, dx, dy, dist, threat = p
                rects.append((ax - 34, ay - 34, ax + 34, ay + 34))   # 箭头
                cx = ax + dx * 26.0
                cy = ay + dy * 26.0
                rects.append((cx - 44, cy - 34, cx + 44, cy + 34))   # 距离文字（含边缘夹取余量）
        if self.panel is not None:
            pn = self.panel
            rects.append((pn["x"] - 4, pn["y"] - 4, pn["x"] + pn["w"] + 4, pn["y"] + pn["h"] + 4))
        return rects

    def draw(self, dc, W, H, prims, model, opts, stats, rects=None):
        if rects is None:
            rects = []      # 脏矩形已由 collect_rects() 预先计算；这里的 append 只是占位，不影响渲染
        for p in prims:
            kind = p[0]
            if kind == "stick":
                _, is_enemy, segments, bounds = p
                width = 2 if bounds[3] - bounds[1] > 100 else 1
                dc.SelectObject(self.ov.pen(COL_ENEMY if is_enemy else COL_ALLY, width))
                for start, end in segments:
                    dc.MoveTo(*start)
                    dc.LineTo(*end)
            elif kind == "spline":
                _, is_enemy, cx, cy = p
                col = COL_SPLINE_ENEMY if is_enemy else COL_SPLINE_ALLY
                dc.SelectObject(self.ov.pen(col, 1))
                dc.MoveTo(int(W / 2), int(H - 2)); dc.LineTo(int(cx), int(cy))
            elif kind == "box":
                _, is_enemy, x0, y0, x1, y1 = p
                col = COL_ENEMY if is_enemy else COL_ALLY
                dc.SelectObject(self.ov.pen(col, 2))
                for (a, b, c, d) in ((x0, y0, x1, y0), (x1, y0, x1, y1), (x1, y1, x0, y1), (x0, y1, x0, y0)):
                    dc.MoveTo(int(a), int(b)); dc.LineTo(int(c), int(d))
                L = max(5, min(14, (x1 - x0) * 0.28))
                dc.SelectObject(self.ov.pen(col, 3))
                dc.MoveTo(int(x0), int(y0 + L)); dc.LineTo(int(x0), int(y0)); dc.LineTo(int(x0 + L), int(y0))
                dc.MoveTo(int(x1 - L), int(y0)); dc.LineTo(int(x1), int(y0)); dc.LineTo(int(x1), int(y0 + L))
                dc.MoveTo(int(x1), int(y1 - L)); dc.LineTo(int(x1), int(y1)); dc.LineTo(int(x1 - L), int(y1))
                dc.MoveTo(int(x0 + L), int(y1)); dc.LineTo(int(x0), int(y1)); dc.LineTo(int(x0), int(y1 - L))
                rects.append((x0 - 4, y0 - 4, x1 + 4, y1 + 4))
            elif kind == "hpbar":
                _, is_enemy, x0, y0, y1, pct = p
                bx = int(x0) - 10
                bt = int(y0); bb = int(y1)
                if bb - bt >= 4:
                    dc.FillSolidRect((bx, bt, bx + 5, bb), COL_HP_BG)
                    fill_h = int((bb - bt - 2) * pct)
                    if fill_h > 0:
                        c = COL_HP_HI if pct > 0.55 else (COL_HP_MID if pct > 0.25 else COL_HP_LOW)
                        dc.FillSolidRect((bx + 1, bb - 1 - fill_h, bx + 4, bb - 1), c)
                    rects.append((bx - 2, bt - 2, bx + 7, bb + 2))
            elif kind == "text":
                _, is_enemy, tx, ty, s = p
                col = COL_ENEMY if is_enemy else COL_ALLY
                tw = self.text(dc, tx, ty, s, col, 15, 700, shadow=True)
                rects.append((tx - 2, ty - 2, tx + tw + 4, ty + 22))
            elif kind == "arrow":
                _, is_enemy, ax, ay, dx, dy, dist, threat = p
                col = COL_HP_MID if threat else (COL_ENEMY if is_enemy else COL_ALLY)
                px, py = -dy, dx
                s = 15.0
                tip = (ax + dx * s, ay + dy * s)
                b1 = (ax - dx * s * 0.55 + px * s * 0.75, ay - dy * s * 0.55 + py * s * 0.75)
                b2 = (ax - dx * s * 0.55 - px * s * 0.75, ay - dy * s * 0.55 - py * s * 0.75)
                dc.SelectObject(self.ov.pen(col, 3))
                dc.MoveTo(int(tip[0]), int(tip[1])); dc.LineTo(int(b1[0]), int(b1[1]))
                dc.LineTo(int(b2[0]), int(b2[1])); dc.LineTo(int(tip[0]), int(tip[1]))
                dc.SelectObject(self.ov.pen(col, 5))
                dc.MoveTo(int(tip[0]), int(tip[1])); dc.LineTo(int((b1[0] + b2[0]) / 2), int((b1[1] + b2[1]) / 2))
                label = ("! " if threat else "") + f"{dist:.0f}m"
                lx = ax + dx * 26.0
                ly = ay + dy * 26.0 - 9.0
                dc.SelectObject(self.ov.font(14, 700))
                tw = dc.GetTextExtent(label)[0]
                lx = max(4, min(W - tw - 4, lx - tw / 2.0))
                ly = max(4, min(H - 22, ly))
                self.text(dc, lx, ly, label, col, 14, 700, shadow=True)
                rects.append((min(ax, b1[0], b2[0], tip[0]) - 6, min(ay, b1[1], b2[1], tip[1]) - 6,
                              max(ax, b1[0], b2[0], tip[0]) + 6, max(ay, b1[1], b2[1], tip[1]) + 6))
                rects.append((lx - 2, ly - 2, lx + tw + 4, ly + 22))
        # Draw last so a label or another box cannot cover the alert.
        for p in prims:
            if p[0] == "alert":
                _, x, y = p
                dc.FillSolidRect((x-9, y-12, x+10, y+12), COL_HP_MID)
                dc.FillSolidRect((x-2, y-8, x+3, y+2), COL_PANEL_BG)
                dc.FillSolidRect((x-2, y+5, x+3, y+9), COL_PANEL_BG)
        if opts["master"]:
            self._hud(dc, W, H, model, opts, stats, prims)
        if self.panel is not None:
            self._draw_panel(dc, W, H, self.panel)
        elif stats.get("notice"):
            self.text(dc, 16, 151, stats["notice"], COL_PANEL_ACCENT, 17, 700)

    def _draw_panel(self, dc, W, H, panel):
        x, y, w, h = (panel[k] for k in ("x", "y", "w", "h"))

        def fill(left, top, width, height, color):
            dc.FillSolidRect((x+left, y+top, x+left+width, y+top+height), color)

        def text(left, top, label, color=COL_PANEL_TEXT, size=16, align="left"):
            self.text(dc, x+left, y+top, label, color, size, 600, shadow=False, align=align)

        accent, dim = COL_PANEL_ACCENT, COL_PANEL_DIM
        home = panel["page"] == "home"

        def keycap(left, top, label, width):
            fill(left, top, width, 24, COL_PANEL_HEAD)
            fill(left, top+23, width, 1, COL_PANEL_LINE)
            text(left+width//2, top+2, label, COL_PANEL_TEXT, 14, "center")

        fill(0, 0, w, h, COL_PANEL_BG)
        fill(0, 0, w, 3, accent)
        text(20, 15, "SANDSTORM   /   " + panel["title"], size=18)
        text(w-20, 17, panel["status"], accent, 15, "right")
        fill(18, 51, w-36, 1, COL_PANEL_LINE)
        top = 60
        for i, (label, value, kind, selected, key) in enumerate(panel["rows"]):
            if home and i == 4:
                fill(20, top+5, w-40, 1, COL_PANEL_LINE)
                text(21, top+10, "指令与设置", dim, 14)
                top += 32
            if selected:
                fill(10, top, w-20, PANEL_ROW_H-2, COL_PANEL_SEL)
                fill(10, top, 3, PANEL_ROW_H-2, accent)
            text(24, top+8, label, accent if selected else COL_PANEL_TEXT, 17)
            if key:
                keycap(w-164, top+7, key, 64)
            if kind == "bool":
                text(w-24, top+8, "●  开" if value else "○  关", accent if value else dim, 16, "right")
            elif kind == "link":
                text(w-49, top+9, value, dim, 15, "right")
                text(w-23, top+5, "›", accent, 21, "right")
            else:
                text(w-24, top+9, ("‹  "+value+"  ›") if selected else value,
                     accent if selected else COL_PANEL_TEXT, 16, "right")
            top += PANEL_ROW_H
        if panel["page"] == "quick":
            text(23, top+4, panel["roster"], accent, 15)
            text(23, top+32, "待发指令   /   提交后控制台会自动收起", dim, 14)
            text(23, top+54, panel["command"], size=15)
        if panel["page"] == "hud":
            text(23, top+9, "当前显示", dim, 14)
            text(23, top+30, panel["summary"], size=15)
        fill(18, h-96, w-36, 1, COL_PANEL_LINE)
        text(21, h-85, panel["hint"], dim, 15)
        action = "发送" if panel["page"] == "quick" else "确认"
        text(21, h-54, "↑ ↓  选择     ← →  调整     Enter  " + action, size=14)
        if not home:
            text(w-20, h-54, "Backspace  返回", dim, 14, "right")
        keycap(20, h-30, "F7", 36)
        text(63, h-28, "关闭面板", dim, 14)
        keycap(w-149, h-30, "End", 46)
        text(w-95, h-28, "退出助手", dim, 14)

    def _hud(self, dc, W, H, model, opts, stats, prims):
        """按界面显示设置绘制左上角信息。"""
        try:
            lines = []
            n_enemy = stats.get("n_enemy", 0)
            if opts.get("hud_status", True) and model.status:
                lines.append((model.status, COL_HUD, 15, 700))
            first = []
            if opts.get("hud_enemy", True):
                first.append("敌人 %d" % n_enemy)
            if opts.get("hud_nearest", True) and n_enemy and stats.get("nearest") is not None:
                first.append("最近 %.0fm" % stats["nearest"])
            if first:
                lines.append((" · ".join(first), COL_ENEMY if n_enemy else COL_HUD_DIM, 15, 700))
            if opts.get("hud_aim", True):
                locked = bool(stats.get("aim_locked"))
                if opts.get("aim_enabled", False):
                    parts = ["吸附: 开"]
                    if opts.get("aim_ads_only", True):
                        parts.append("已锁定" if locked else "仅开镜")
                    if opts.get("hud_aim_cfg", False):
                        parts.append("%g°" % float(opts.get("aim_fov", 5.0)))
                        parts.append(AIM_PART_TEXT.get(opts.get("aim_part", "head"), "头部"))
                        parts.append(AIM_STRENGTH_TEXT.get(opts.get("aim_strength", 14.0), "中"))
                    lines.append((" · ".join(parts), COL_PANEL_ACCENT if locked else COL_HUD_DIM, 14, 600))
                else:
                    lines.append(("吸附: 关", COL_HUD_DIM, 14, 600))
            if opts.get("hud_fps", False):
                lines.append(("叠加层 %d FPS" % int(round(stats.get("render_fps", 0.0))), COL_HUD_DIM, 14, 600))
            if opts.get("hud_keys", False):
                lines.append(("[F7] 设置面板", COL_HUD_DIM, 14, 600))
            y = 14
            for text, col, size, weight in lines[:6]:
                self.text(dc, 16, y, text, col, size, weight)
                y += size + 7
        except Exception:
            pass


# ============================================================================
#  主程序
# ============================================================================
class Trainer:
    def __init__(self):
        self.gm = GameMem()
        self.ue = None
        self.model = None
        self.opts = load_opts()
        self.panel_open = False
        self.menu = menu.Menu()
        self.drafts = {k: spec[3] for k, spec in fast.COMMANDS.items()}
        self._pending_command = None
        self._command_result = ""
        self._history_path = Path(os.getenv("LOCALAPPDATA", "")) / "Insurgency/Saved/Config/WindowsClient/Input.ini"
        self._last_send = None
        self._last_request = None
        self._result_until = 0.
        self._save_at = None
        self._notice_until = 0.
        self._notice = ""
        self.running = True
        self.game_hwnd = None
        self.last_init_try = 0.0
        self.overlay = None
        self.renderer = None
        self._hotkey_state = {}
        self._repeat_state = {}         # 面板导航键长按连发：vk -> 下次允许触发的时刻
        self._last_log = ""
        self._bad_handle = False
        self.fatal_hint = ""
        self._hwnd_check_t = 0.0
        self._zcheck_t = 0.0
        self._last_targets = frozenset()
        self._not_ready_since = 0.0     # 瞬时读失败/未就绪宽限：连续 0.8s 才隐藏叠加层，避免 hide→show 黑闪
        self._probe = None
        self._last_raise_t = 0.0
        self._active_since = time.time()
        self._focused = self.aim_locked = False
        self._last_output = None
        self._pause_until = self._next_update = 0.
        self._stamp = None
        self.engine = tracking
        self.tracker = tracking.Tracker()
        self.fps_ema = 0.0              # 叠加层实际循环帧率（指数平滑）

    def log(self, s, once=False):
        if once and s == self._last_log:
            return
        self._last_log = s
        try:
            print(time.strftime("[%H:%M:%S] ") + s, flush=True)
        except Exception:
            pass

    @staticmethod
    def find_game_dir():
        cands = [GAME_DIR_DEFAULT]
        try:
            import winreg, re
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
                sp = winreg.QueryValueEx(k, "SteamPath")[0]
            cands.append(os.path.join(sp, "steamapps", "common", "sandstorm"))
            lf = os.path.join(sp, "steamapps", "libraryfolders.vdf")
            if os.path.exists(lf):
                txt = open(lf, "r", encoding="utf-8", errors="ignore").read()
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    cands.append(os.path.join(m.group(1).replace("\\\\", "\\"), "steamapps", "common", "sandstorm"))
        except Exception:
            pass
        for c in cands:
            if os.path.exists(os.path.join(c, CLIENT_REL)):
                return c
        return None

    def launch_game(self):
        d = self.find_game_dir()
        if not d:
            self.log("找不到 Insurgency: Sandstorm 安装目录")
            return False
        exe = os.path.join(d, CLIENT_REL)
        env = dict(os.environ)
        env["EOS_USE_ANTICHEATCLIENTNULL"] = "1"
        env["SteamAppId"] = "581320"
        env["SteamGameId"] = "581320"
        self.log("正在以本地模式启动游戏 (不加载 EAC 客户端) ...")
        self.log("游戏启动期间训练助手不会连接或显示叠加层；进入主菜单后自动连接，点击游戏窗口即可看到 ESP。")
        try:
            subprocess.Popen([exe], cwd=os.path.dirname(exe), env=env, close_fds=True)
            return True
        except Exception as e:
            self.log(f"启动游戏失败: {e}")
            return False

    @staticmethod
    def _game_startup_ready(pid):
        """判断游戏是否已完成启动（到达主菜单）。
        只读取游戏启动日志文件，不打开进程、不读内存、不发送任何窗口消息，避免干扰启动。"""
        if psutil is None:
            return True
        try:
            proc = psutil.Process(pid)
            create_t = proc.create_time()
            age = time.time() - create_t
        except Exception:
            return True
        logp = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Insurgency", "Saved", "Logs", "Insurgency.log")
        try:
            st = os.stat(logp)
            if st.st_mtime >= create_t - 2.0:
                with open(logp, "rb") as f:
                    data = f.read(16 * 1024 * 1024)
                if b"Transitioning to state MainMenu" in data:
                    return True
                return age > 150.0          # 日志异常时的兜底
            return age > 150.0
        except OSError:
            return age > 30.0               # 找不到日志时的兜底

    def try_attach(self):
        pid = GameMem.find_pid()
        if not pid:
            return False, "未检测到游戏进程"
        if not self._game_startup_ready(pid):
            return False, "游戏启动中，正在等待进入主菜单 ...（此阶段不连接游戏，稍候自动继续）"
        try:
            self.gm.attach(pid)
        except OSError as e:
            if "err=5" in str(e):
                self.fatal_hint = ("内存读取被拒绝：游戏可能由 Steam 正常启动，EAC 拦截了读取。\n"
                                   "   请关闭游戏，然后使用本目录的 启动Trainer.bat 启动（仅本地游戏用）。")
                return False, self.fatal_hint
            return False, f"附加失败: {e}"
        allow_search = True
        if psutil:
            try:
                allow_search = (time.time() - psutil.Process(pid).create_time()) > 25.0
            except Exception:
                allow_search = True
        try:
            self.ue = UE(self.gm, allow_search=allow_search)
            self.model = EspModel(self.ue)
        except NotReadyError as e:
            self.gm.close()
            return False, f"游戏正在启动，等待模块初始化 ..."
        except Exception as e:
            self.gm.close()
            self.fatal_hint = f"解析游戏失败: {e}"
            return False, self.fatal_hint
        self.fatal_hint = ""
        self.log(f"已连接游戏 PID={pid}，基址 {self.gm.base:#x}，对象数 {self.ue.num_objects}")
        return True, ""

    def _reset_aim(self):
        self.aim_locked = False
        self._last_output = None
        if self.tracker.time is not None:
            self.tracker = self.engine.Tracker()

    def _check_update(self):
        now = time.monotonic()
        if now < self._next_update:
            return
        self._next_update = now + 1
        try:
            stamp = UPDATE.stat().st_mtime_ns
            if stamp == self._stamp:
                return
            self._stamp = stamp
            source = Path(tracking.__file__).read_bytes()
            if hashlib.sha256(source).hexdigest() != UPDATE.read_text(encoding="ascii").strip():
                raise ValueError("版本校验失败")
            candidate = types.ModuleType("tracking")
            exec(compile(source, tracking.__file__, "exec"), candidate.__dict__)
            candidate.self_test()
            instance = candidate.Tracker()
            self._reset_aim()
            self.engine, self.tracker = candidate, instance
            self.log("跟踪模块已在线更新 " + str(stamp))
        except FileNotFoundError:
            return
        except Exception as exc:
            self.log(f"更新失败，保留现有模块 {exc}")

    def _apply_aim(self, cmds, now):
        m = self.model
        if (not m.ready or not m.local_ok or not m.view or not m.pc
                or (self.opts["aim_ads_only"] and not m.ads)):
            self._reset_aim()
            return
        self.aim_locked = False
        # Only resolve animated targets while assistance is active. Preserve
        # the root for range and the existing ESP box.
        part = self.opts["aim_part"]
        for c in cmds:
            if c["kind"] == "enemy" and c.get("actor"):
                c["aim_point"] = m.pose.point(c["actor"], c["loc"], part)
        target = self.tracker.step(
            cmds, m.view, now, AIM_PART_RATIO[self.opts["aim_part"]],
            self.opts["aim_fov"], self.opts["aim_pick"], self.opts["aim_strength"])
        if target is None:
            self._last_output = None
            return
        addr = m.pc + OFF_PC_CONTROL_ROT
        current = struct.unpack("<fff", self.gm.read(addr, 12))
        if not all(map(math.isfinite, current)):
            self._reset_aim()
            return
        if self._last_output and any(abs(self.engine.wrap(a-b)) > .35
                                     for a,b in zip(current, self._last_output)):
            self._pause_until = now + .25
        if now < self._pause_until:
            self._last_output = current[:2]
            self.tracker = self.engine.Tracker()
            return
        pitch, yaw = self.engine.smooth(current, target)
        if self.game_hwnd and win32gui.GetForegroundWindow() == self.game_hwnd:
            self.gm.write(addr, struct.pack("<fff", pitch, yaw, current[2]))
            self._last_output = pitch, yaw
            self.aim_locked = True

    def _save_settings(self):
        self._save_at = time.monotonic() + .45

    def _flush_settings(self, force=False):
        if self._save_at is None or (not force and time.monotonic() < self._save_at):
            return
        self._save_at = None
        try:
            save_opts(self.opts)
        except OSError as exc:
            self._notice = "保存失败，改动仅本次有效"
            self._notice_until = time.monotonic() + 2
            self.log(f"设置只在本次运行生效，保存失败 {exc}")

    def _poll_inputs(self, active):
        if not active:
            self._focused = False
            self._pending_command = None
            self._reset_aim()
            self.panel_open = False
            self._notice_until = 0.
            return
        if not self._focused:
            self._focused = True
            self._repeat_state.clear()
            keys = (VK_INSERT, VK_DELETE, VK_HOME, VK_END, VK_F6, VK_F7, VK_F8,
                    VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_RETURN, VK_BACK)
            self._hotkey_state = {k: bool(win32api.GetAsyncKeyState(k) & 0x8000) for k in keys}
            return
        self.handle_hotkeys()

    def _key_pressed(self, vk):
        down = bool(win32api.GetAsyncKeyState(vk) & 0x8000)
        prev = self._hotkey_state.get(vk, False)
        self._hotkey_state[vk] = down
        return down and not prev

    def _key_repeat(self, vk, now, delay=0.38, interval=0.07):
        """按一下返回一次 True；按住不放时延迟 delay 秒后每 interval 秒再返回一次 True（长按连发）。"""
        down = bool(win32api.GetAsyncKeyState(vk) & 0x8000)
        prev = self._hotkey_state.get(vk, False)
        self._hotkey_state[vk] = down
        if not down:
            self._repeat_state.pop(vk, None)
            return False
        if not prev:
            self._repeat_state[vk] = now + delay
            return True
        nxt = self._repeat_state.get(vk)
        if nxt is not None and now >= nxt:
            self._repeat_state[vk] = now + interval
            return True
        return False

    @staticmethod
    def _opt_label(key):
        for k, label, kind in PANEL_ITEMS:
            if k == key:
                return label
        return key

    def _change(self, key, step, shortcut=False):
        if key in menu.PRESETS:
            message = menu.PRESETS[key][0] + "  " + menu.cycle_preset(key, self.opts, step)
        else:
            panel_adjust(self.opts, ITEM_INDEX[key], step)
            value = self.opts[key]
            state = ("已开启" if value else "已关闭") if isinstance(value, bool) else opt_value_text(key, self.opts)
            message = self._opt_label(key) + "  " + state
        self._save_settings()
        self.log(message)
        if shortcut and not self.panel_open:
            self._notice = message
            self._notice_until = time.monotonic() + 2

    def handle_hotkeys(self):
        if self._key_pressed(VK_END):
            self.running = False
            return
        for vk, key in ((VK_INSERT, "master"), (VK_F8, "aim_enabled"),
                        (VK_DELETE, "show_ally"), (VK_HOME, "show_arrows")):
            if self._key_pressed(vk):
                self._change(key, 1, shortcut=True)
        quick = self._key_pressed(VK_F6)
        toggle = self._key_pressed(VK_F7)
        back = self._key_pressed(VK_BACK)
        enter = self._key_pressed(VK_RETURN)
        now = time.monotonic()
        up, down, left, right = (self._key_repeat(k, now) for k in (VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT))
        if toggle or quick:
            self.panel_open = (not self.panel_open or self.menu.page != "quick") if quick else not self.panel_open
            self.menu = menu.Menu()
            self._result_until = 0.
            if quick and self.panel_open:
                self.menu.move(menu.HOME.index("quick"))
                self.menu.enter()
            self._notice_until = 0.
            self._repeat_state.clear()
            if self.overlay:
                self.overlay._need_full = True
            return
        if not self.panel_open:
            return
        if back:
            if not self.menu.back():
                self.panel_open = False
            return
        if up or down:
            self._result_until = 0.
            self.menu.move(down - up)
            return
        key = self.menu.key
        if key in fast.COMMANDS:
            if enter:
                self._pending_command = (key, self.drafts[key])
            elif left != right:
                _, lo, hi, _ = fast.COMMANDS[key]
                self.drafts[key] = max(lo, min(hi, self.drafts[key] + right - left))
                self._result_until = 0.
            return
        if key in menu.PAGES:
            if enter or right:
                self.menu.enter()
                self._repeat_state.clear()
            elif left:
                self.menu.back()
            return
        if enter or left != right:
            self._change(key, (right - left) or 1)
            if key in menu.PRESETS or isinstance(self.opts[key], bool):
                self._repeat_state.pop(VK_LEFT, None)
                self._repeat_state.pop(VK_RIGHT, None)

    def run(self):
        self.drafts.update(fast.history(self._history_path)[1])
        print("=" * 66)
        print("  小喵 Insurgency: Sandstorm 本地训练助手 (ESP Overlay)")
        print("  仅用于本地游戏 (Local Game / Listen Server 打 AI)")
        print("  热键: F6 快速指令 | INSERT 总开关 | DELETE 队友 | HOME 箭头 | F8 瞄准吸附 | F7 设置面板 | END 退出")
        print("  提示: 进入主菜单后才会连接并显示叠加层；游戏切到后台时自动隐藏。")
        print("=" * 66, flush=True)
        self.overlay = Overlay()
        self.overlay.on_event = self._ev
        self.overlay.submit_mode = self.opts.get("submit_mode", "dirty")
        self.renderer = Renderer(self.overlay)
        try:
            prev_loop_t = time.perf_counter()
            while self.running:
                t_frame = time.perf_counter()
                try:
                    # Keep the overlay thread responsive even while the game is in menus.
                    if win32gui.PumpWaitingMessages():
                        break
                    self.tick()
                except Exception:
                    self.log("循环异常:\n" + traceback.format_exc(), once=True)
                dt = time.perf_counter() - t_frame
                fps = self.opts["fps"] if self._focused else 20
                time.sleep(max(0.001, 1.0 / fps - dt))
                now_perf = time.perf_counter()
                elapsed = max(0.001, now_perf - prev_loop_t)
                prev_loop_t = now_perf
                self.fps_ema = self.fps_ema * 0.9 + (1.0 / elapsed) * 0.1 if self.fps_ema > 0 else (1.0 / elapsed)
        finally:
            self.shutdown()

    def _send_quick(self, key, number):
        def local_match():
            m = self.model
            return (m and m.ready and m.pc and m.world and m.view
                    and self.gm.u64(m.world + OFF_WORLD_AUTHGAME) >= 0x10000)
        try:
            if (self._last_request and self._last_request[:2] == (key, number)
                    and time.monotonic() - self._last_request[2] < 1.2):
                return
            before, _ = fast.history(self._history_path)
            line = fast.send(self.game_hwnd, self.gm.pid, key, number, local_match)
            self._last_request = (key, number, time.monotonic())
            self._last_send = (key, number, before, line, time.monotonic())
            self._command_result = "已模拟按键，等待控制台记录…"
            self.log("快速指令 " + line)
        except (RuntimeError, OSError, win32gui.error, ValueError) as exc:
            self._last_send = self._last_request = None
            self._command_result = str(exc) if isinstance(exc, RuntimeError) else "发送中断，请检查游戏控制台。"
            self.log(f"快速指令未完成 {exc}")
        self._result_until = time.monotonic() + 8

    def tick(self):
        now = time.time()
        self._flush_settings()
        self._check_update()
        if not self.gm.alive() or self._bad_handle:
            self._poll_inputs(False)
            if self.gm.h:
                self.gm.close()
                self.ue = None; self.model = None; self.game_hwnd = None
            if self.overlay.mode == "child":
                self.overlay.detach()
            else:
                self.overlay.hide("game_exit")
            if self._bad_handle:
                self.log("游戏进程已退出，等待重新启动 ...")
                self._bad_handle = False
            if now - self.last_init_try > 1.5:
                self.last_init_try = now
                ok, err = self.try_attach()
                if not ok:
                    self.log(err, once=True)
                    if self.fatal_hint:
                        self.running = False      # EAC 拦截 / 版本不匹配：直接退出并提示
            return
        if now - self._hwnd_check_t > 1.0 or not self.game_hwnd or not win32gui.IsWindow(self.game_hwnd):
            self._hwnd_check_t = now
            self.game_hwnd = self._find_game_window(self.gm.pid)
        if not self.game_hwnd:
            self._poll_inputs(False)
            self.overlay.hide("no_hwnd")
            return
        if self.overlay.mode == "child" and self.overlay.parent_hwnd != self.game_hwnd:
            try:
                self.overlay.attach(self.game_hwnd)
                self.log("叠加层已挂载为游戏窗口的子窗口（随游戏窗口一起合成）")
            except Exception as e:
                self.log("子窗口叠加层创建失败，回退到旧置顶窗口模式: %r" % (e,), once=True)
                self.overlay.mode = "top"
                self.overlay._create_top()
        fg = win32gui.GetForegroundWindow()
        active = (fg == self.game_hwnd) and not win32gui.IsIconic(self.game_hwnd)
        self._poll_inputs(active)
        pending = None
        if not active or not self.panel_open or self.menu.page != "quick":
            self._pending_command = None
        elif self._pending_command and not self._hotkey_state.get(VK_RETURN):
            pending, self._pending_command = self._pending_command, None
        if not self.running:
            return
        notice = self._notice if time.monotonic() < self._notice_until else ""
        if not active or (not self.opts["master"] and not self.panel_open and not notice):
            self._reset_aim()
            why = "inactive" if not active else "master_off"
            if self.overlay.mode == "child":
                self.overlay.last_hide_why = why
                self.overlay.clear()
            else:
                self.overlay.hide(why)
            if self._probe is not None:
                self._probe.reset("game inactive / master off")
            self._active_since = 0.0
            self._not_ready_since = 0.0
            return
        if not self._active_since:
            self._active_since = now
        # 只读取数据，不显示窗口；游戏启动/切图期间叠加层保持隐藏，等对局或主菜单就绪后再显示
        try:
            cmds = self.model.update(now)
        except OSError:
            self._reset_aim()
            # 读写失败通常是切图瞬间/个别对象被释放：下一帧重试；连续失败超过 0.8s 才隐藏并重新定位 GameInstance
            if not self._not_ready_since:
                self._not_ready_since = now
            if now - self._not_ready_since > 0.8:
                self.model.gi = 0
                self.overlay.last_hide_why = "update_oserror"
                if self.overlay.mode == "child":
                    self.overlay.clear()
                else:
                    self.overlay.hide("update_oserror")
            return
        # 目标消失（阵亡/移除）的那一帧强制整窗刷新一次：旧框区域必定被完整清掉，避免局部提交残留
        keys = frozenset((c["kind"], c["ps"]) for c in cmds)
        if targets_disappeared(self._last_targets, keys):
            self.overlay._need_full = True
        self._last_targets = keys
        if not self.model.ready:
            self._reset_aim()
            if not self._not_ready_since:
                self._not_ready_since = now
            if now - self._not_ready_since > 0.8:
                self.overlay.last_hide_why = "not_ready"
                if self.overlay.mode == "child":
                    self.overlay.clear()
                else:
                    self.overlay.hide("not_ready")
            return
        self._not_ready_since = 0.0
        if pending and self.panel_open and self.menu.page == "quick":
            self._send_quick(*pending)
        # 瞄准吸附（写 ControlRotation）：仅总开关打开、本地存活对局且游戏在前台时生效
        if (self.opts["aim_enabled"] and self.opts["master"] and not self.panel_open
                and self.model.local_ps in self.model.ps_team):
            try:
                self._apply_aim(cmds, time.monotonic())
            except OSError as exc:
                self._reset_aim()
                self.opts["aim_enabled"] = False
                self.log(f"吸附已停用 {exc}")
        else:
            self._reset_aim()
        try:
            l, t, r, b = win32gui.GetClientRect(self.game_hwnd)
            w, h = r - l, b - t
            cx, cy = win32gui.ClientToScreen(self.game_hwnd, (0, 0))
        except Exception:
            self.overlay.hide("rect_err"); return
        if w < 64 or h < 64:
            self.overlay.hide("tiny_rect"); return
        self.overlay.show_at(cx, cy, w, h)
        # 旧 top 模式：游戏的 UnrealWindow 也是 TOPMOST，若叠加层被盖到下面就重新抬起。
        # child 模式下叠加层是游戏窗口的子窗口，不存在被盖住的问题，完全跳过置顶检查。
        if self.overlay.mode != "child" and now - self._zcheck_t > 0.35:
            self._zcheck_t = now
            if not self.overlay.is_above(self.game_hwnd):
                self.overlay.raise_topmost()
                self._last_raise_t = now
        # 设置面板数据（F7 打开时显示）
        if self.panel_open:
            self.renderer.panel = self._panel_data(w, h, cmds)
        else:
            self.renderer.panel = None
        if self.opts["master"] and self.opts["show_enemy"] and self.opts["threat"]:
            for c in cmds:
                if c["kind"] == "enemy":
                    c["threat"] = self.model.has_target(c["actor"])
        prims, stats = build_primitives(self.model, cmds, w, h, self.opts) if self.opts["master"] else ([], {})
        stats["notice"] = notice
        stats["aim_locked"] = bool(self.aim_locked)
        stats["render_fps"] = self.fps_ema
        rects = self.renderer.collect_rects(prims, w, h)
        self.overlay.render(lambda dc, W, H: self.renderer.draw(dc, W, H, prims, self.model, self.opts, stats), rects, self.renderer.panel)
        self._poll_black(cx, cy, w, h)

    def _panel_data(self, width, height, cmds=()):
        opts, page = self.opts, self.menu.page
        rows = []
        for key in menu.PAGES[page]:
            if key in menu.PAGES:
                label, kind = menu.TITLES[key], "link"
                if key == "quick":
                    value = "Bot"
                elif key == "aim":
                    value = " · ".join(opt_value_text(k, opts) for k in ("aim_part", "aim_strength", "aim_fov"))
                elif key in ("marks", "hud"):
                    value = menu.preset_name("mark_style" if key == "marks" else "hud_style", opts)
                elif key == "advanced":
                    value = opt_value_text("aim_pick", opts)
                else:
                    value = f'{sum(opts[k] for k in menu.HUD)} / {len(menu.HUD)}'
            elif key in fast.COMMANDS:
                label, kind = fast.COMMANDS[key][0], "cycle"
                value = fast.value_text(key, self.drafts[key])
            elif key in menu.PRESETS:
                label, kind, value = menu.PRESETS[key][0], "cycle", menu.preset_name(key, opts)
            else:
                _, label, kind = PANEL_ITEMS[ITEM_INDEX[key]]
                label = label.removeprefix("HUD · ")
                value = opts[key] if kind == "bool" else opt_value_text(key, opts)
            rows.append((label, value, kind, key == self.menu.key, menu.SHORTCUTS.get(key)))
        summary = " · ".join(name for k, name in zip(menu.HUD, ("数量", "距离", "瞄准", "状态", "F7", "帧率", "参数")) if opts[k])
        status = "总开关已关" if not opts["master"] else ("瞄准已暂停" if opts["aim_enabled"] else "运行中")
        hint = menu.HINTS.get(self.menu.key, "调整左上角显示，关闭面板后保留。")
        if self._notice.startswith("保存失败") and time.monotonic() < self._notice_until:
            hint = self._notice
        line = roster = ""
        if page == "quick":
            roster, _ = fast.roster(self.model, cmds)
            if self._last_send:
                key, number, before, typed, sent = self._last_send
                if time.monotonic() - sent >= .45:
                    records, _ = fast.history(self._history_path)
                    if records and records != before and records[-1] == typed:
                        self._command_result = "游戏已记录 " + key + " " + fast.value_text(key, number)
                    else:
                        self._command_result = "未见匹配的新记录，请核对控制台和名单。"
                    self._last_send = None
            line = fast.command(self.menu.key, self.drafts[self.menu.key])
            status = "右侧为待发值"
            if time.monotonic() < self._result_until:
                hint = self._command_result
        x, y, w, h = panel_rect(width, height, True, page)
        return dict(rows=rows, x=x, y=y, w=w, h=h, page=page, title=menu.TITLES[page],
                    hint=hint, command=line, roster=roster, status=status, summary=summary or "已隐藏")

    def _black_ctx(self):
        try:
            ov = self.overlay
            now = time.time()
            extra = ""
            try:
                gh = self.game_hwnd
                fg = win32gui.GetForegroundWindow()
                fg_ok = bool(gh) and fg == gh
                hung = bool(gh) and bool(ctypes.windll.user32.IsHungAppWindow(ctypes.c_void_p(int(gh))))
                above = bool(gh) and ov.is_above(gh)
                q = ctypes.c_int(-1)
                try:
                    ctypes.WinDLL("shell32").SHQueryUserNotificationState(ctypes.byref(q))
                except Exception:
                    pass
                extra = " fg_ok=%s hung=%s above=%s notif=%d" % (fg_ok, hung, above, q.value)
            except Exception as e:
                extra = " extra_err=%r" % (e,)
            return ("ov=%s frame=%s union=%d area=%.0f need_full=%s since_full=%.2fs since_raise=%.2fs since_active=%.2fs "
                    "status=%r fov=%.2f targets=%d hide=%r%s" % (
                        getattr(ov, "mode", "?"), ov.last_mode, ov.last_union, ov.last_area, ov._need_full, now - ov.last_full_ts,
                        now - self._last_raise_t, now - self._active_since, self.model.status,
                        self.model.view[2] if self.model.view else -1.0, len(self._last_targets),
                        getattr(ov, "last_hide_why", ""), extra))
        except Exception as e:
            return "ctx-error %r" % (e,)

    def _ensure_probe(self):
        if self._probe is None:
            here = os.path.dirname(os.path.abspath(__file__))
            self._probe = ScreenBlackProbe(os.path.join(here, "black_events.log"))
            if DIAGNOSTICS:
                self._probe.start_thread(self._black_ctx)
            self._probe._write("probe started")
        return self._probe

    def _ev(self, msg):
        try:
            self._ensure_probe()._write("EVENT %-14s | %s" % (msg, self._black_ctx()))
        except Exception:
            pass

    def _poll_black(self, cx, cy, w, h):
        if DIAGNOSTICS:
            self._ensure_probe().poll(cx, cy, w, h, self._black_ctx)

    @staticmethod
    def _find_game_window(pid):
        out = []

        def cb(h, extra):
            try:
                _, pp = win32process.GetWindowThreadProcessId(h)
                if pp == pid and win32gui.IsWindowVisible(h):
                    if win32gui.GetClassName(h) == "UnrealWindow":
                        out.append(h)
            except Exception:
                pass
        win32gui.EnumWindows(cb, None)
        return out[0] if out else None

    def shutdown(self):
        self._flush_settings(force=True)
        try:
            if self._probe is not None:
                self._probe.stop()
        except Exception:
            pass
        try:
            self.overlay.destroy()
        except Exception:
            pass
        try:
            self.gm.close()
        except Exception:
            pass
        self.log("已退出，感谢使用喵~")


def main():
    tr = Trainer()
    if GameMem.find_pid() is None:
        tr.launch_game()
        t0 = time.time()
        while time.time() - t0 < 40 and GameMem.find_pid() is None:
            time.sleep(0.5)
    tr.run()
    if tr.fatal_hint:
        print("\n" + "!" * 66)
        print("  " + tr.fatal_hint.replace("\n    ", "\n  "))
        print("!" * 66, flush=True)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
