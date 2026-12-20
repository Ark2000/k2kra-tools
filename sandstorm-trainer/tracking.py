"""Local training calculations. Distances in cm, angles in degrees."""
import math


def wrap(degrees):
    return (degrees + 180) % 360 - 180


def velocity(previous, loc, now):
    """Filter horizontal motion only. Stance transitions change capsule Z."""
    if previous:
        old, stamp, speed = previous
        dt = now - stamp
        if 0 <= dt < .004:
            return previous
        if 0 < dt <= .15:
            vx, vy = ((loc[i] - old[i]) / dt for i in (0, 1))
            if math.hypot(vx, vy) <= 1800:
                k = -math.expm1(-dt / .026)
                if vx * speed[0] + vy * speed[1] < 0:
                    k = 1.0
                return loc, now, tuple(a + k * (b - a) for a, b in zip(speed, (vx, vy)))
    return loc, now, (0., 0.)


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
        x, y, z = (v - o for v, o in zip(c['loc'], origin))
        point = x, y, z + ratio * c['hh']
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
        self.motion = {}
        self.last = None
        self.time = None
        self.bearing = None

    def step(self, cmds, camera, now, ratio, limit, mode, strength, speed):
        if self.time is None or not 0 < now - self.time <= .15:
            self.__init__()
        dt = 1/60 if self.time is None else now - self.time
        self.time = now
        self.motion = {c['ps']: velocity(self.motion.get(c['ps']), c['loc'], now)
                       for c in cmds if c['kind'] == 'enemy' and c.get('ps')
                       and all(map(math.isfinite, c['loc']))}
        choice = select(cmds, camera, ratio, limit, mode, self.last)
        if not choice:
            self.last = self.bearing = None
            return None
        _, key, (x, y, z) = choice
        if speed:
            vx, vy = self.motion[key][2]
            flight = math.hypot(x, y, z) / (100 * speed)
            x += vx * flight
            y += vy * flight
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
    result = Tracker().step([sample], camera, 1., 0., 5., 'angle', 14., 600.)
    if not result or smooth((0., 0.), result) != (0., 0.):
        raise ValueError('tracking self-test failed')
