"""Settings navigation. Menu state is independent of the game and renderer."""
from fast_commands import COMMANDS

HOME = ("master", "aim_enabled", "show_ally", "show_arrows", "quick", "aim", "marks", "hud")
HUD = ("hud_enemy", "hud_nearest", "hud_aim", "hud_status", "hud_keys", "hud_fps", "hud_aim_cfg")
MARKS = ("show_enemy", "show_hpbar", "show_labels", "show_arrows", "snaplines", "max_dist")
AIM = ("aim_ads_only", "aim_part", "aim_strength", "aim_pick", "aim_fov")
PAGES = {
    "home": HOME,
    "quick": tuple(COMMANDS),
    "aim": ("aim_style", "aim_ads_only", "aim_part", "aim_strength", "advanced"),
    "advanced": AIM[3:],
    "marks": ("mark_style", "threat", "stick", "boxes", *MARKS),
    "hud": ("hud_style", "custom"),
    "custom": HUD,
}
TITLES = {"quick": "快速指令", "home": "训练助手", "aim": "瞄准设置", "marks": "视觉标记",
          "hud": "界面显示", "advanced": "高级瞄准", "custom": "自定义显示"}
SHORTCUTS = dict(zip(HOME[:4], ("Insert", "F8", "Delete", "Home")))
SHORTCUTS["quick"] = "F6"
PRESETS = {
    "aim_style": ("跟随风格", AIM, {
        "默认": (True, "head", 14., "dist", 5.),
        "轻柔": (True, "head", 7., "angle", 5.),
        "均衡": (True, "head", 14., "angle", 5.),
        "快速": (True, "head", 28., "angle", 5.),
    }),
    "mark_style": ("标记方案", MARKS, {
        "简洁": (True, False, False, False, False, 0),
        "标准": (True, True, True, True, False, 0),
        "完整": (True, True, True, True, True, 0),
    }),
    "hud_style": ("显示方案", HUD, {
        "精简": (True, True, True, True, True, False, False),
        "极简": (True, False, False, False, True, False, False),
        "详细": (True,) * 7,
        "隐藏": (False,) * 7,
    }),
}
HINTS = {
    "quick": "在本地对局中调整双方 Bot 数量和 AI 难度。",
    "SoloEnemies": "敌方配额 1–64，实际出场人数由模式决定。",
    "FriendlyBotQuota": "友方配额 0–32，选 0 可请求取消友方 Bot。",
    "AIDifficulty": "0.0 最低，1.0 最高。每次调整 0.1。",
    "master": "关闭后仍可按 F7 打开设置，按 Insert 恢复。",
    "aim_enabled": "按 F8 快速切换。打开面板时暂停辅助瞄准。",
    "show_ally": "用绿色标记队友，方便区分阵营。",
    "show_arrows": "在屏幕边缘提示视野外的角色方向。",
    "aim": "调整跟随手感、瞄准部位与开镜条件。",
    "marks": "选择方框、血条、距离与方向提示。",
    "hud": "调整左上角的信息量，也可以逐项自定义。",
    "aim_style": "切换会重设瞄准参数。各方案均仅在开镜时启用。",
    "aim_ads_only": "开启后，松开开镜键即可停止跟随。",
    "aim_part": "随骨骼跟踪碰撞中心，姿态缺失时按身高估算。",
    "aim_strength": "力度越小，视角转动越缓慢。",
    "advanced": "选择目标优先级和角度范围。",
    "aim_pick": "多人同时进入范围时，决定优先跟随谁。",
    "aim_fov": "角度越小，目标越靠近准星才生效。",
    "mark_style": "切换会重设标记细节，并取消距离限制。",
    "show_enemy": "控制敌方角色的屏幕标记。",
    "show_hpbar": "在方框左侧显示剩余生命值。",
    "show_labels": "在方框上方显示角色名称和距离。",
    "threat": "敌方 Bot 有攻击目标时显示黄色感叹号。",
    "stick": "仅绘制头、躯干和四肢。队友标记受 Delete 控制。",
    "boxes": "单独控制方框，保留火柴人和血条。",
    "snaplines": "从屏幕底部画线指向敌人。",
    "max_dist": "隐藏超过指定距离的角色标记。",
    "hud_style": "切换会替换当前显示组合。隐藏后仍可按 F7。",
    "custom": "逐项调整显示内容，改动即时生效。",
}


class Menu:
    def __init__(self):
        self.path = [("home", 0)]

    @property
    def page(self):
        return self.path[-1][0]

    @property
    def key(self):
        return PAGES[self.page][self.path[-1][1]]

    def move(self, offset):
        page, index = self.path[-1]
        self.path[-1] = (page, (index + offset) % len(PAGES[page]))

    def enter(self):
        if self.key in PAGES:
            self.path.append((self.key, 0))
            return True
        return False

    def back(self):
        if len(self.path) > 1:
            self.path.pop()
            return True
        return False


def preset_name(key, opts):
    _, keys, choices = PRESETS[key]
    current = tuple(opts[k] for k in keys)
    return next((name for name, values in choices.items() if current == values), "自定义")


def cycle_preset(key, opts, step):
    _, keys, choices = PRESETS[key]
    names = list(choices)
    current = preset_name(key, opts)
    index = names.index(current) if current in names else (-1 if step > 0 else 0)
    name = names[(index + step) % len(names)]
    opts.update(zip(keys, choices[name]))
    return name
