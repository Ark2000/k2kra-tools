"""Local training calculations. Distances in cm, angles in degrees."""
import math


def wrap(degrees):
    return (degrees + 180) % 360 - 180


def select(cmds, camera, ratio, limit, mode, last):
    origin, rot, _, _ = camera
    if not all(map(math.isfinite, (*origin, *rot))):
        return None
    pitch, yaw = map(math.radians, rot[:2])
    forward = (math.cos(pitch)*math.cos(yaw), math.cos(pitch)*math.sin(yaw), math.sin(pitch))
    best = None
    for c in cmds:
        if c['kind'] != 'enemy' or not c.get('ps'):
            continue
        target = c.get('aim_point')
        if target is None:
            x, y, z = c['loc']
            target = (x, y, z + ratio * c['hh'])
        point = tuple(v - o for v, o in zip(target, origin))
        distance = math.hypot(*point)
        if not math.isfinite(distance) or distance < .001:
            continue
        cosine = sum(a*b for a, b in zip(point, forward)) / distance
        angle = math.degrees(math.acos(max(-1., min(1., cosine))))
        if angle > limit:
            continue
        keep = c['ps'] == last
        # Small switch margin, never widen the configured cone.
        score = ((angle - .35 * keep, distance) if mode == 'angle'
                 else (distance * (.95 if keep else 1.), angle))
        if best is None or score < best[0]:
            best = score, c['ps'], point
    return best


class Tracker:
    def __init__(self):
        self.last = None
        self.time = None
        self.bearing = None

    def step(self, cmds, camera, now, ratio, limit, mode, strength):
        if self.time is None or not 0 < now - self.time <= .15:
            self.__init__()
        dt = 1/60 if self.time is None else now - self.time
        self.time = now
        choice = select(cmds, camera, ratio, limit, mode, self.last)
        if not choice:
            self.last = self.bearing = None
            return None
        _, key, (x, y, z) = choice
        bearing = (math.degrees(math.atan2(z, math.hypot(x, y))),
                   math.degrees(math.atan2(y, x)))
        delta = (0., 0.)
        if key == self.last and self.bearing:
            # Follow movement in camera-relative space, including player strafing.
            change = tuple(wrap(b-a) for a, b in zip(self.bearing, bearing))
            if math.hypot(*change) <= min(limit, 100*dt):
                delta = change
        self.last, self.bearing = key, bearing
        return bearing, delta, -math.expm1(-strength * min(dt, .05))


def smooth(current, solution):
    bearing, delta, alpha = solution
    return tuple((cur + d + alpha * wrap(want - cur - d)) % 360
                 for cur, want, d in zip(current, bearing, delta))


def self_test():
    camera = ((0., 0., 0.), (0., 0., 0.), 75., 0.)
    sample = dict(kind='enemy', ps=1, loc=(2000., 0., 0.), hh=85.)
    result = Tracker().step([sample], camera, 1., 0., 5., 'angle', 14.)
    if not result or smooth((0., 0.), result) != (0., 0.):
        raise ValueError('tracking self-test failed')
