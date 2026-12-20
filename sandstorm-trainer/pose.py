"""Read local third-person animation transforms and body centers (UE 4.27)."""
import math
import struct
import time

BONES = {"head": "b_ch_head", "neck": "b_ch_neck", "chest": "b_ch_spine4"}
JOINTS = ("pelvis", "neck", "head") + tuple(
    side + "_" + joint for side in ("l", "r")
    for joint in ("upperarm", "forearm", "hand", "calf", "foot")
)
TRANSFORM = struct.Struct("<4f3f4x3f4x")


def transform(data, point):
    """Apply component scale, quaternion rotation and translation to a local point."""
    x, y, z, w, tx, ty, tz, sx, sy, sz = TRANSFORM.unpack(data)
    if not (.98 < x*x+y*y+z*z+w*w < 1.02 and
            all(.5 < v < 2 for v in (sx, sy, sz))):
        raise ValueError("invalid transform")
    a, b, c = (point[0]*sx, point[1]*sy, point[2]*sz)
    i, j, k = 2*(y*c-z*b), 2*(z*a-x*c), 2*(x*b-y*a)
    return (tx+a+w*i+y*k-z*j, ty+b+w*j+z*i-x*k, tz+c+w*k+x*j-y*i)


class PoseReader:
    def __init__(self, ue):
        self.ue = ue
        self.gm = ue.gm
        self.cache = {}
        self._poses = {}

    def reset(self):
        self.cache.clear()
        self._poses.clear()

    def _animated(self, actor, parts, joints):
        # Ignore camera and actor movement. Allow a short interval between
        # animation ticks so a faster overlay does not blink on repeated frames.
        now = time.monotonic()
        previous = self._poses.get(actor)
        if previous is None and len(self._poses) >= 256:
            self._poses.clear()
        changed = None
        if previous and previous[0] is parts and now - previous[1] < .15:
            _, _, changed, baseline = previous
            if any(math.dist(joints[k], baseline[k]) > .01 for k in joints.keys() & baseline.keys()):
                changed = now
            else:
                joints = baseline
        self._poses[actor] = (parts, now, changed, joints)
        return changed is not None and now - changed < .08

    def _array(self, addr, limit):
        ptr, count, capacity = struct.unpack("<Qii", self.gm.read(addr, 16))
        if not (ptr >= 65536 and 0 < count <= capacity <= limit):
            raise ValueError("invalid array")
        return ptr, count

    def _layout(self, asset, physics):
        # Merged character meshes can differ. Match bodies by name.
        gm = self.gm
        ptr, count = self._array(asset + 0x1B0, 1024)
        info = gm.read(ptr, count*12)
        indices = {self.ue.fname(idx, num): i for i, (idx, num, _) in
                   enumerate(struct.iter_unpack("<IIi", info))}
        ptr, size = self._array(physics + 0x40, 128)
        parts = {}
        for (body,) in struct.iter_unpack("<Q", gm.read(ptr, size*8)):
            if body < 65536:
                continue
            name = self.ue.fname(*struct.unpack("<II", gm.read(body+40, 8)))
            if name not in BONES.values() or name not in indices:
                continue
            capsules, n = self._array(body + 0x68, 32)
            center = struct.unpack("<3f", gm.read(capsules + 48, 12))
            if n == 1 and math.hypot(*center) < 30:
                parts[name] = indices[name], center
        # Limb segments use joint pivots, not the centers of their hit volumes.
        for joint in JOINTS:
            name = "b_ch_" + joint
            if name in indices:
                parts[joint] = (indices[name], (0., 0., 0.))
        return count, parts

    def _frame(self, actor):
        gm = self.gm
        mesh = gm.u64(actor + 0x280)
        asset = gm.u64(mesh + 0x490)
        physics = gm.u64(mesh + 0x5B8)
        if min(mesh, asset, physics) < 65536:
            raise ValueError("invalid mesh frame")
        key = asset, physics
        if key not in self.cache:
            if len(self.cache) >= 256:
                self.cache.clear()
            self.cache[key] = self._layout(*key)
        count, parts = self.cache[key]
        active = gm.u32(mesh + 0x504)
        if active not in (0, 1):
            raise ValueError("invalid mesh frame")
        ptr, size = self._array(mesh + 0x4C0 + active*16, 1024)
        if size != count:
            raise ValueError("invalid mesh frame")
        return parts, ptr, gm.read(mesh + 0x1D0, 48)

    def joints(self, actor, root):
        try:
            parts, ptr, world = self._frame(actor)
            layout = {j: parts[j] for j in JOINTS if j in parts}
            if BONES["head"] in parts:
                layout["head"] = parts[BONES["head"]]
            last = max(index for index, _ in layout.values())
            data = self.gm.read(ptr, (last + 1)*48)
            result = {}
            local_pose = {}
            for name, (index, offset) in layout.items():
                try:
                    local = transform(data[index*48:(index+1)*48], offset)
                    pos = transform(world, local)
                except ValueError:
                    continue
                if math.dist(root, pos) <= 160 and math.hypot(*local) > 1:
                    result[name] = pos
                    local_pose[name] = local
            if not {"neck", "pelvis"} <= result.keys():
                self._poses.pop(actor, None)
                return {}
            return result if self._animated(actor, parts, local_pose) else {}
        except (OSError, ValueError, KeyError, struct.error, OverflowError):
            self._poses.pop(actor, None)
            return {}

    def point(self, actor, root, part):
        gm = self.gm
        try:
            parts, ptr, frame = self._frame(actor)
            index, center = parts[BONES[part]]
            local = transform(gm.read(ptr + index*48, 48), center)
            if not 20 < math.hypot(*local) < 230:
                return None
            world = transform(frame, local)
            if math.dist(root, world) <= 140:
                return world
        except (OSError, ValueError, KeyError, struct.error, OverflowError):
            return None
        return None
