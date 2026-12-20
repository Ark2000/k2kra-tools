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

    def test_motion(self):
        for fps in (30, 60, 90, 120):
            for mode in ("move", "stop", "strafe"):
                with self.subTest(fps=fps, mode=mode):
                    self.assertLess(motion_error(fps, mode), .15 if mode == "stop" else .01)


def motion_error(fps, mode):
    t = s.Trainer()
    t.opts.update(aim_strength=7.,aim_fov=5.,aim_part='head',aim_lead=1,aim_pick='angle')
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
            speed=0 if mode=='strafe' or mode=='stop' and now>=.5 else 500
            ideal=math.degrees(math.atan2(y+speed*math.hypot(2000,y)/60000,2000))
            if now>=.5:
                err.append(tr.wrap(rot[1]-ideal)**2)
    return math.sqrt(sum(err)/len(err))


if __name__ == "__main__":
    unittest.main()
