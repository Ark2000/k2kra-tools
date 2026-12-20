"""Read local third-person animation transforms and body centers (UE 4.27)."""
import math
import struct

BONES = {"head": "b_ch_head", "neck": "b_ch_neck", "chest": "b_ch_spine4"}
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
        return count, parts

    def point(self, actor, root, part):
        gm = self.gm
        try:
            mesh = gm.u64(actor + 0x280)
            asset = gm.u64(mesh + 0x490)
            physics = gm.u64(mesh + 0x5B8)
            if min(mesh, asset, physics) < 65536:
                return None
            key = asset, physics
            if key not in self.cache:
                if len(self.cache) >= 256:
                    self.cache.clear()
                self.cache[key] = self._layout(*key)
            count, parts = self.cache[key]
            index, center = parts[BONES[part]]
            active = gm.u32(mesh + 0x504)
            if active not in (0, 1):
                return None
            ptr, size = self._array(mesh + 0x4C0 + active*16, 1024)
            if size != count:
                return None
            local = transform(gm.read(ptr + index*48, 48), center)
            if not 20 < math.hypot(*local) < 230:
                return None
            world = transform(gm.read(mesh + 0x1D0, 48), local)
            if math.dist(root, world) <= 140:
                return world
        except (OSError, ValueError, KeyError, struct.error, OverflowError):
            return None
        return None
