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
        keys = [key for _, group in s.PANEL_GROUPS for key in group]
        self.assertCountEqual(keys, [row[0] for row in s.PANEL_ITEMS])
        t = s.Trainer()
        t._save_settings = t.log = Mock()
        held = set()
        def press(key):
            held.add(key)
            t.handle_hotkeys()
            held.clear()
            t.handle_hotkeys()
        with patch.object(s.win32api, "GetAsyncKeyState", side_effect=lambda k: 32768 if k in held else 0):
            press(s.VK_F7)
            for page, (_, group) in enumerate(s.PANEL_GROUPS):
                self.assertEqual(t.panel_page, page)
                self.assertLessEqual(len(group), 7)
                press(s.VK_UP)
                self.assertEqual(t.panel_sel, len(group)-1)
                key = group[-1]
                before = t.opts.copy()
                press(s.VK_RETURN)
                self.assertEqual([k for k in before if t.opts[k] != before[k]], [key])
                press(s.VK_DOWN)
                self.assertEqual(t.panel_sel, 0)
                press(s.VK_PGDN)
            self.assertEqual(t.panel_page, 0)
            press(s.VK_PGUP)
            self.assertEqual(t.panel_page, 3)
            press(s.VK_F7)
            press(s.VK_F7)
            self.assertEqual(t.panel_page, 0)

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
                for page in range(len(s.PANEL_GROUPS)):
                    t.panel_page = page
                    panel = t._panel_data(1280, 720)
                    renderer._draw_panel(dc, 1280, 720, panel)
                    labels = [c.args[3] for c in draw.call_args_list]
                    for key, label in s.SHORTCUTS:
                        self.assertIn(key, labels)
                        self.assertIn(label, labels)
                    self.assertLess(panel["y"] + panel["h"], 720)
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
