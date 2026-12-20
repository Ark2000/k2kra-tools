import math, struct, unittest, tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import sandstorm_trainer as s
import tracking as tr

def enemy(x=2000., y=0., ps=1):
    return dict(kind='enemy', ps=ps, loc=(x, y, -64.), hh=85.)

def model():
    return SimpleNamespace(ready=True, local_ok=True, ads=True, pc=99999,
                           view=((0,0,0),(0,0,0),75.,0.))

class Review(unittest.TestCase):
    def test_current_combat_target(self):
        gm = Mock()
        ue = Mock(gm=gm, num_objects=1000, obj_chunks=[0x50000])
        ue.class_name.return_value = "INSAISoldierController"
        gm.u64.side_effect = {0x10258: 0x20000, 0x20460: 0x30000}.__getitem__
        m = s.EspModel(ue)
        data = {0x40028: struct.pack("<ii", 11, 42),
                0x50000 + 11*s.OBJ_ITEM_STRIDE: struct.pack("<Q8xi", 0x60000, 42)}
        gm.read.side_effect = lambda ptr, n: data[ptr]
        for slots, expected in (((0,0),False), ((0x40000,0),True), ((0,0x40000),True)):
            data[0x30030] = struct.pack("<QQ", *slots)
            self.assertEqual(m.has_target(0x10000), expected)
        data[0x40028] = struct.pack("<ii", 11, 43)
        self.assertFalse(m.has_target(0x10000))
        gm.read.side_effect = OSError()
        self.assertFalse(m.has_target(0x10000))

    def test_target_indicator(self):
        opts = dict(s.DEFAULT_OPTS, boxes=False, show_labels=False, show_hpbar=False)
        bot = dict(enemy(), dist=20, threat=True)
        for enabled in (True, False):
            opts["threat"] = enabled
            shapes, _ = s.build_primitives(model(), [bot], 1280,720,opts)
            self.assertEqual(any(p[0]=="alert" for p in shapes), enabled)
            shapes, _ = s.build_primitives(model(), [dict(bot, loc=(-2000,0,0))], 1280,720,opts)
            self.assertEqual(shapes[0][0], "arrow")
            self.assertEqual(shapes[0][-1], enabled)
            s.Renderer(Mock()).collect_rects(shapes,1280,720)

    def test_frozen_pose(self):
        import pose
        gm = Mock()
        reader = pose.PoseReader(SimpleNamespace(gm=gm))
        parts = {"neck": (0, (0,0,0)), "pelvis": (1, (0,0,0))}
        def transform(x, z):
            return pose.TRANSFORM.pack(0,0,0,1,x,0,z,1,1,1)
        def sample(actor, x, z):
            reader._frame = lambda a: (parts, 100000, transform(x, -85))
            gm.read.return_value = transform(0,z) + transform(0,85)
            return reader.joints(actor, (x,0,0))
        with patch.object(pose.time, "monotonic", return_value=1.) as clock:
            self.assertFalse(sample(1, 0, 140))
            self.assertFalse(sample(1, 10, 140))
            self.assertTrue(sample(1, 10, 141))
            self.assertFalse(sample(2, 10, 141))
            clock.return_value = 1.03
            self.assertTrue(sample(1, 20, 141))
            clock.return_value = 1.09
            self.assertFalse(sample(1, 30, 141))
            self.assertTrue(sample(1, 30, 142))
            clock.return_value = 2.
            self.assertFalse(sample(1, 30, 143))
            self.assertTrue(sample(1, 30, 144))
            gm.read.side_effect = OSError()
            self.assertFalse(sample(1, 30, 144))
            gm.read.side_effect = None
            self.assertFalse(sample(1, 30, 145))

    def test_stick_render(self):
        m = model()
        m.status = ""
        m.pose = Mock()
        m.pose.joints.return_value = {
            "head": (1000,0,70), "neck": (1000,0,53), "pelvis": (1000,0,-5),
            "l_upperarm": (1000,-18,48), "l_forearm": (1000,-36,25),
            "l_hand": (1000,-50,10), "r_hand": (1000,800,0),
        }
        bot = dict(enemy(1000), actor=10, name="Bot", dist=10, hp=100, maxhp=100)
        opts = dict(s.DEFAULT_OPTS, boxes=False, show_ally=True, show_labels=False, show_hpbar=False)
        renderer = s.Renderer(Mock())
        for mode, expected in ((0,0),(1,1),(2,2)):
            opts["stick"] = mode
            shapes, stats = s.build_primitives(m,[bot,dict(bot,kind="ally")],1280,720,opts)
            self.assertEqual(len(shapes),expected)
            for kind, _, lines, bounds in shapes:
                self.assertEqual(kind, "stick")
                self.assertEqual(len(lines), 21)
                self.assertIn(bounds, renderer.collect_rects(shapes,1280,720))
            dc = Mock()
            renderer.draw(dc,1280,720,shapes,m,opts,stats)
            self.assertEqual(dc.LineTo.call_count,21*expected)
        m.pose.joints.return_value = {}
        self.assertFalse(s.build_primitives(m,[bot],1280,720,opts)[0])

    def test_pose_turn(self):
        import pose
        gm = Mock()
        reader = pose.PoseReader(SimpleNamespace(gm=gm))
        reader.cache[(0x30000, 0x40000)] = (114, {"b_ch_head": (8, (6., 0., 0.))})
        gm.u64.side_effect = {0x10280: 0x20000, 0x20490: 0x30000, 0x205B8: 0x40000}.__getitem__
        gm.u32.return_value = 1
        data = {0x204D0: struct.pack("<Qii", 0x50000, 114, 124),
                0x50180: pose.TRANSFORM.pack(0,0,0,1, 14,0,154, 1,1,1)}
        gm.read.side_effect = lambda ptr, size: data[ptr]
        bot = enemy()
        bot["loc"] = (2000,0,-70)
        tracker = tr.Tracker()
        for i, (z,w,y) in enumerate(((0,1,0),(.5**.5,.5**.5,20),(1,0,0))):
            data[0x201D0] = pose.TRANSFORM.pack(0,0,z,w, 2000,0,-154, 1,1,1)
            point = reader.point(0x10000,bot["loc"],"head")
            self.assertAlmostEqual(point[1],y,places=4)
            self.assertAlmostEqual(point[0],2020-20*i,places=4)
            bot["aim_point"] = point
            result = tracker.step([bot],model().view,1+i/60,64/85,5,"angle",14)
            self.assertAlmostEqual(result[0][1],math.degrees(math.atan2(y,2000)),places=4)
        data[0x50180] = bytes(48)
        bot["aim_point"] = reader.point(0x10000,bot["loc"],"head")
        self.assertIsNone(bot["aim_point"])
        self.assertEqual(tr.select([bot],model().view,64/85,5,"angle",None)[2], (2000,0,-6))
        gm.read.side_effect = OSError("stale")
        self.assertIsNone(reader.point(0x10000,bot["loc"],"head"))

    def test_fractional_health_and_death_flags(self):
        gm = Mock()
        gm.u64.return_value = 0x20000
        gm.f32.return_value = 85.
        esp = s.EspModel(SimpleNamespace(gm=gm))
        esp.ps_team[0x20000] = 1
        esp.ps_name[0x20000] = "Bot"
        # Recorded sequence: 100 -> 0.20 (still active) -> -116.55 (dead).
        for hp, active, dying, visible in (
            (100., 1, 0, True), (.2, 1, 0, True), (-116.55, 0, 1, False),
            (.5, 1, 0, True), (0., 1, 0, False), (-1., 1, 0, False),
            (.2, 0, 0, False), (.2, 1, 1, False), (float("nan"), 1, 0, False),
        ):
            with self.subTest(hp=hp, active=active, dying=dying):
                gm.read.side_effect = [
                    struct.pack("<ff", hp, 100.),
                    bytes([active]) + bytes(15) + bytes([dying]),
                    struct.pack("<fff", 6490., 0., 0.),
                ]
                char = esp._read_char(0x30000)
                self.assertEqual(char is not None, visible)
                if visible:
                    _, health, maximum, loc, name, ps, hh = char
                    cmd = dict(kind="enemy", hp=health, maxhp=maximum, loc=loc,
                               dist=64.9, name=name, ps=ps, hh=hh)
                    shapes, _ = s.build_primitives(model(), [cmd], 2560, 1600, s.DEFAULT_OPTS)
                    self.assertIn("box", [shape[0] for shape in shapes])

    def test_command_feedback(self):
        t = s.Trainer()
        t.model = SimpleNamespace(ready=True, pc=1, local_ps=1, ps_team={1:0,2:0,3:1,4:1})
        t.menu.move(s.menu.HOME.index("quick"))
        t.menu.enter()
        with tempfile.TemporaryDirectory() as d:
            t._history_path = Path(d)/"Input.ini"
            t.log = Mock()
            with patch.object(s.fast, "send", return_value="adminsetgamemodeproperty soloenemies 17") as send, patch.object(s.time, "monotonic", return_value=1.) as clock:
                t._send_quick("SoloEnemies",17)
                t._send_quick("SoloEnemies",17)
                send.assert_called_once()
                t._history_path.write_text("HistoryBuffer=adminsetgamemodeproperty soloenemies 17")
                clock.return_value = 1.6
                panel = t._panel_data(1280,720,[{"ps":3},{"ps":2}])
                self.assertIn("游戏已记录",panel["hint"])
                self.assertIn("敌方名单 2    检出存活 1    队友 1",panel["roster"])

    def test_quick_ignores_existing_history_and_matching_roster(self):
        t = s.Trainer()
        t.menu.move(s.menu.HOME.index("quick"))
        t.menu.enter()
        t.model = SimpleNamespace(ready=True, pc=1, local_ps=1, ps_team={1:0, 2:1})
        t.drafts["SoloEnemies"] = 1
        with tempfile.TemporaryDirectory() as d:
            t._history_path = Path(d)/"Input.ini"
            original = "HistoryBuffer=AdminSetGamemodeProperty SoloEnemies 1"
            t._history_path.write_text(original)
            old, _ = s.fast.history(t._history_path)
            typed = "adminsetgamemodeproperty soloenemies 1"
            t._result_until = math.inf
            for content in (original, original + chr(10) + "HistoryBuffer=other", original.lower()):
                t._last_send = ("SoloEnemies", 1, old, typed, 0)
                t._history_path.write_text(content)
                panel = t._panel_data(1280, 720)
                self.assertIn("游戏已记录" if content == original.lower() else "未见匹配", panel["hint"])
            self.assertEqual(s.fast.history(t._history_path)[1], {"SoloEnemies": 1})

    def test_fast_commands(self):
        t = s.Trainer()
        held = set()
        def press(k):
            held.add(k)
            t.handle_hotkeys()
            held.clear()
            t.handle_hotkeys()
        with patch.object(s.win32api, "GetAsyncKeyState", side_effect=lambda k: 32768 if k in held else 0):
            press(s.VK_F6)
            self.assertEqual(t.menu.page, "quick")
            press(s.VK_RIGHT)
            self.assertIsNone(t._pending_command)
            self.assertEqual(t._panel_data(1280,720)["command"], "AdminSetGamemodeProperty SoloEnemies 17")
            press(s.VK_DOWN)
            press(s.VK_RETURN)
            self.assertEqual(t._pending_command, ("FriendlyBotQuota", 4))
            press(s.VK_F6)
            self.assertFalse(t.panel_open)
        self.assertEqual(s.fast.command("AIDifficulty", 7), "AdminSetGamemodeProperty AIDifficulty 0.7")
        for key, (_, lo, hi, _) in s.fast.COMMANDS.items():
            for value in (lo-1, hi+1, "1"):
                with self.assertRaises(ValueError):
                    s.fast.command(key, value)

    def test_fast_command_focus_guard(self):
        with patch.object(s.win32gui, "GetForegroundWindow", side_effect=[1,1,2]),              patch.object(s.win32process, "GetWindowThreadProcessId", return_value=(3,4)),              patch.object(s.win32gui, "GetClassName", return_value="UnrealWindow"),              patch.object(s.win32api, "GetAsyncKeyState", return_value=0),              patch.object(s.win32gui, "PostMessage") as post, patch.object(s.time, "sleep"):
            with self.assertRaises(RuntimeError):
                s.fast.send(1,4,"SoloEnemies",16,lambda: False)
            post.assert_not_called()
            with self.assertRaises(RuntimeError):
                s.fast.send(1,4,"SoloEnemies",16,lambda: True)
            self.assertEqual(post.call_count,2)

    def test_focus(self):
        t=s.Trainer()
        with patch.object(s.win32api,'GetAsyncKeyState',return_value=32768) as key:
            t._poll_inputs(False)
            key.assert_not_called()
            t._poll_inputs(True)
            t._poll_inputs(True)
            self.assertTrue(t.running)
            self.assertFalse(t.opts['aim_enabled'])
            self.assertFalse(t.panel_open)

    def test_settings(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'config.json'
            s.save_opts(dict(master=False,aim_enabled=True),p)
            self.assertFalse(s.load_opts(p)['master'])
            self.assertFalse(s.load_opts(p)['aim_enabled'])
            with patch.object(s.os,'replace',side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    s.save_opts(dict(master=True),p)
            self.assertFalse(s.load_opts(p)['master'])
            self.assertEqual(list(Path(d).iterdir()),[p])

    def test_probe(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'events'
            probe=s.ScreenBlackProbe(p)
            probe._feed(10,10,1,None)
            probe._feed(0,10,2,None)
            self.assertIn('BLACK-END',p.read_text())
            self.assertEqual(list(Path(d).iterdir()),[p])

    def test_manual(self):
        t=s.Trainer()
        t.game_hwnd=12
        t.model=model()
        t.gm=Mock()
        t.gm.read.side_effect=[struct.pack('<fff',0,i,0) for i in (0.,1.,1.,1.)]
        with patch.object(s.win32gui,'GetForegroundWindow',return_value=12):
            for now in (1.,1.02,1.15):
                t._apply_aim([enemy()],now)
            self.assertEqual(t.gm.write.call_count,1)
            t._apply_aim([enemy()],1.3)
            self.assertEqual(t.gm.write.call_count,2)
            t.model.ads=False
            t._apply_aim([enemy()],1.32)
            self.assertFalse(t.aim_locked)
            self.assertEqual(t.gm.write.call_count,2)

    def test_selection(self):
        view=model().view
        pick=lambda cs:tr.select(cs,view,64/85,5,'angle',1)
        self.assertEqual(pick([enemy(y=5),enemy(ps=2)])[1],1)
        self.assertEqual(pick([enemy(y=100),enemy(ps=2)])[1],2)
        self.assertIsNone(pick([enemy(y=200),enemy(y=float('nan')),dict(enemy(),kind='ally')]))

    def test_wrap(self):
        self.assertEqual(tr.smooth((0,359),((0,1),(0,0),.5)),(0,0))

    def test_reload_failure(self):
        t=s.Trainer()
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'release'
            p.write_text('invalid')
            with patch.object(s,'UPDATE',p),patch.object(t,'log') as log:
                t._check_update()
                log.assert_called_once()
                self.assertIs(t.engine,tr)

    def test_pages(self):
        t = s.Trainer()
        t.log = Mock()
        held = set()
        def press(key):
            held.add(key)
            t.handle_hotkeys()
            held.clear()
            t.handle_hotkeys()
        with patch.object(s.win32api, "GetAsyncKeyState", side_effect=lambda k: 32768 if k in held else 0):
            press(s.VK_F7)
            press(s.VK_UP)
            self.assertEqual(t.menu.key, "hud")
            press(s.VK_RETURN)
            press(s.VK_DOWN)
            press(s.VK_RIGHT)
            self.assertEqual(t.menu.page, "custom")
            old = t.opts["hud_enemy"]
            press(s.VK_RETURN)
            self.assertNotEqual(t.opts["hud_enemy"], old)
            press(s.VK_BACK)
            self.assertEqual(t.menu.key, "custom")
            press(s.VK_BACK)
            self.assertEqual(t.menu.key, "hud")
            press(s.VK_DOWN)
            self.assertEqual(t.menu.key, "master")
            press(s.VK_F7)
            self.assertFalse(t.panel_open)

    def test_shortcuts_and_save(self):
        t = s.Trainer()
        t.log = Mock()
        with patch.object(s.time, "monotonic", return_value=1.) as clock, patch.object(s, "save_opts") as save:
            for vk, key in zip((s.VK_INSERT, s.VK_F8, s.VK_DELETE, s.VK_HOME), s.menu.HOME):
                old = t.opts[key]
                with patch.object(s.win32api, "GetAsyncKeyState", side_effect=lambda k: 32768 if k == vk else 0):
                    t.handle_hotkeys()
                    t.handle_hotkeys()
                self.assertNotEqual(t.opts[key], old)
                self.assertIn(t._opt_label(key), t._notice)
                self.assertEqual(t._notice_until, 3.)
            t._flush_settings()
            save.assert_not_called()
            clock.return_value = 1.5
            t._flush_settings()
            t._flush_settings()
            save.assert_called_once()
            t._save_settings()
            t._flush_settings(force=True)
            self.assertEqual(save.call_count, 2)

    def test_no_repeated_toggle(self):
        t = s.Trainer()
        t.panel_open = True
        t.log = Mock()
        with patch.object(s.time, "monotonic", return_value=1.) as clock, patch.object(
            s.win32api, "GetAsyncKeyState", side_effect=lambda k: 32768 if k == s.VK_RIGHT else 0
        ):
            old = t.opts["master"]
            t.handle_hotkeys()
            clock.return_value = 2.
            t.handle_hotkeys()
            self.assertNotEqual(t.opts["master"], old)

    def test_presets(self):
        opts = s.DEFAULT_OPTS.copy()
        for key, (_, fields, choices) in s.menu.PRESETS.items():
            before = opts.copy()
            names = set()
            for _ in choices:
                name = s.menu.cycle_preset(key, opts, 1)
                self.assertEqual(name, s.menu.preset_name(key, opts))
                names.add(name)
            self.assertEqual(names, set(choices))
            self.assertTrue(all(opts[k] == before[k] for k in opts if k not in fields))
        opts.update(hud_enemy=False, hud_aim=True)
        self.assertEqual(s.menu.preset_name("hud_style", opts), "自定义")
        keys = {k for group in s.menu.PAGES.values() for k in group}
        self.assertEqual(set(s.DEFAULT_OPTS)-keys, {"fps", "submit_mode"})

    def test_panel_render(self):
        t = s.Trainer()
        ov = s.Overlay.__new__(s.Overlay)
        ov._font_cache = {}
        renderer = s.Renderer(ov)
        dc = s.win32ui.CreateDC()
        dc = dc.CreateCompatibleDC()
        bmp = s.win32ui.CreateBitmap()
        bmp.CreateCompatibleBitmap(dc, 1280, 720)
        old = dc.SelectObject(bmp)
        try:
            with patch.object(renderer, "text", wraps=renderer.text) as draw:
                for page, keys in s.menu.PAGES.items():
                    for i, key in enumerate(keys):
                        t.menu.path = [(page, i)]
                        panel = t._panel_data(1280, 720)
                        renderer._draw_panel(dc, 1280, 720, panel)
                        labels = [c.args[3] for c in draw.call_args_list]
                        for label in ("F7", "End", panel["hint"]):
                            self.assertIn(label, labels)
                        if page == "home":
                            for shortcut in s.menu.SHORTCUTS.values():
                                self.assertIn(shortcut, labels)
                        else:
                            self.assertIn("Backspace  返回", labels)
                        self.assertLess(panel["y"] + panel["h"], 720)
                        for call in draw.call_args_list:
                            _, x, y, text, _, size, weight = call.args
                            dc.SelectObject(ov.font(size, weight))
                            width, height = dc.GetTextExtent(text)
                            x -= width * {"left": 0, "center": .5, "right": 1}[call.kwargs["align"]]
                            self.assertGreaterEqual(x, panel["x"], text)
                            self.assertLessEqual(x+width, panel["x"]+panel["w"], text)
                            self.assertLessEqual(y+height, panel["y"]+panel["h"], text)
                        draw.reset_mock()
        finally:
            dc.SelectObject(old)
            dc.DeleteDC()
            s.win32gui.DeleteObject(bmp.GetHandle())

    def test_current_bone_at_range(self):
        for distance in (5000., 10000., 20000.):
            tracker = tr.Tracker()
            current = (0., 0.)
            for i in range(121):
                y = 800 * min(i, 120-i) / 60
                point = (distance, y, 0.)
                bot = dict(enemy(x=distance, y=y), aim_point=point)
                view = ((0.,0.,0.), (*current, 0.), 22.5, 0.)
                result = tracker.step([bot], view, 1+i/60, 64/85, 5, "angle", 28)
                current = tr.smooth(current, result)
                self.assertAlmostEqual(distance*math.tan(math.radians(current[1])), y, places=6)

    def test_motion(self):
        for fps in (30, 60, 90, 120):
            for mode in ("move", "stop", "strafe"):
                with self.subTest(fps=fps, mode=mode):
                    self.assertLess(motion_error(fps, mode), .01)


def motion_error(fps, mode):
    t = s.Trainer()
    t.opts.update(aim_strength=7.,aim_fov=5.,aim_part='head',aim_pick='angle')
    t.game_hwnd=123
    t.model=model()
    t.gm=Mock()
    rot=[0.,0.,0.]
    t.gm.read.side_effect=lambda *_:struct.pack('<fff',*rot)
    def record(addr,b):
        rot[:]=struct.unpack('<fff',b)
    t.gm.write.side_effect=record
    err=[]
    with patch.object(s.win32gui,'GetForegroundWindow',return_value=123):
        for i in range(fps+1):
            now=i/fps
            y=500*(min(now,.5) if mode=='stop' else now)
            origin=-y if mode=='strafe' else 0.
            t.model.view=((0,origin,0),tuple(rot),75.,now)
            t._apply_aim([enemy(y=y+origin)],1+now)
            ideal=math.degrees(math.atan2(y,2000))
            if now>=.5:
                err.append(tr.wrap(rot[1]-ideal)**2)
    return math.sqrt(sum(err)/len(err))


if __name__ == "__main__":
    unittest.main()
