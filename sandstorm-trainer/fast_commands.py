"""Local match commands. Values are drafts, never a readback of game settings."""
import time
import win32api
import win32con
import win32gui
import win32process

# property -> label, minimum, maximum, initial draft; difficulty uses tenths
COMMANDS = {
    "SoloEnemies": ("敌方 Bot 人数", 1, 64, 16),
    "FriendlyBotQuota": ("友方 Bot 人数", 0, 32, 4),
    "AIDifficulty": ("AI 难度", 0, 10, 5),
}


def value_text(key, number):
    _, low, high, _ = COMMANDS[key]
    if type(number) is not int or not low <= number <= high:
        raise ValueError("参数超出可选范围")
    return f"{number / 10:.1f}" if key == "AIDifficulty" else str(number)


def command(key, number):
    return f"AdminSetGamemodeProperty {key} {value_text(key, number)}"


def send(hwnd, pid, key, number, local_match):
    """Address only the game's own window, without clipboard or system-wide input."""
    line = command(key, number)

    def check():
        if (not hwnd or win32gui.GetForegroundWindow() != hwnd
                or win32process.GetWindowThreadProcessId(hwnd)[1] != pid
                or win32gui.GetClassName(hwnd) != "UnrealWindow" or not local_match()):
            raise RuntimeError("仅在前台本地对局中发送")

    def tap(vk):
        bits = 1 | (win32api.MapVirtualKey(vk, 0) << 16)
        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, bits)
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, bits | 0xC0000000)

    check()
    if any(win32api.GetAsyncKeyState(k) & 0x8000 for k in (16, 17, 18)):
        raise RuntimeError("请松开 Shift、Ctrl 和 Alt 后重试")
    tap(0xC0)  # US tilde / backtick, default console key
    time.sleep(.24)
    check()
    # UE processes keyboard events before accepting text in its console.
    for char in line:
        check()
        tap(0xBE if char == "." else ord(char.upper()))
        time.sleep(.008)
    time.sleep(.12)
    check()
    tap(win32con.VK_RETURN)
    return line.lower()


def roster(model, cmds):
    if not model or not model.ready or not model.pc or model.local_ps not in model.ps_team:
        return "等待本地对局数据", None
    team = model.ps_team[model.local_ps]
    enemies = {ps for ps, side in model.ps_team.items() if side != team}
    friends = len(model.ps_team) - len(enemies) - 1
    alive = len({c["ps"] for c in cmds if c["ps"] in enemies})
    return f"敌方名单 {len(enemies)}    检出存活 {alive}    队友 {friends}（不含自己）", len(enemies)


def history(path):
    """Keep only the latest recognized settings, never unrelated console history."""
    values = {}
    records = []
    keys = {k.lower(): k for k in COMMANDS}
    try:
        for row in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            words = row.strip().split()
            if len(words) != 3 or words[0].lower() != "historybuffer=adminsetgamemodeproperty":
                continue
            key = keys.get(words[1].lower())
            if key not in COMMANDS:
                continue
            try:
                number = round(float(words[2])*10) if key == "AIDifficulty" else int(words[2])
                value_text(key, number)
            except (ValueError, OverflowError):
                continue
            values[key] = number
            records.append(" ".join([words[0].split("=", 1)[1], *words[1:]]))
        return tuple(records), values
    except OSError:
        return None, {}
