#!/usr/bin/env python3
"""
Packs your Prisma3D map (_Originals/hgcm/BestesterestererGoodCaves.obj) into the game's runtime map file:

    python Tools/pack_hgcm_map.py        ->  Assets/Resources/Map/hgcm.bytes  + Assets/Resources/Map/Textures/hgcm_*.jpg

The game (GtagBootstrap.BuildWorld) loads Map/hgcm when that file exists, otherwise the old Map/map. To go back to the old map
just delete hgcm.bytes. Needs numpy + Pillow only.

What it does
  * drops the leftovers of the Prisma3D project (the 4-vertex texture preview squares, 1-triangle strays) and the one stray
    triangle that reached up to height 1719 (any triangle with a corner higher than MAX_Y)
  * sorts the pieces by shape: caves (the big labyrinth), tube (the small connector between maze and caves), maze, hall (the big
    pillar room above the caves)
  * textures every triangle by where it faces and gives it box-mapped (world space) UVs, so nothing is stretched:
        caves + tube      -> brown rock
        walls (everything)-> tan wallpaper
        floors            -> grey tiles (hall + spawn room) / grey concrete (maze)
        ceilings          -> grey concrete (hall + spawn room) / grey tiles (maze)
  * writes the start point into the file ('spawn'), which GtagBootstrap uses. By default it is inside the big room at the top of the
    stairs (the room the caves connect to): SPAWN_XZ below. (Optionally ROOM_ENABLED builds a walled spawn room in the pillar hall.)
Change the settings below and run it again.
"""
import os, sys, json
import numpy as np
from PIL import Image
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pack_assets as PA

ROOT = PA.ROOT
SRC = os.path.join(ROOT, '_Originals', 'hgcm')
OUT = os.path.join(PA.RES, 'Map', 'hgcm.bytes')
TEXDIR = os.path.join(PA.RES, 'Map', 'Textures')

MAX_Y = 130.0            # triangles with a corner above this are the stray spike (the real map tops out around y=107)
CHUNK = 32.0             # chunk size in metres (culling + collider size)
# start point (OBJ coordinates, i.e. before the game's x flip): inside the big room at the top of the stairs from the caves,
# ~4 m from its north wall (the game puts its mirror on the nearest wall). The floor height is found automatically.
SPAWN_XZ = (-33.0, -210.0)
SPAWN_NEAR_Y = 75.8
# optional extra walled room in the pillar hall (not used by default)
ROOM_ENABLED = False
ROOM_CENTER = (-51.0, -274.0)
FLOOR_Y = 76.3
ROOM_HALF = 6.0          # interior is 12 x 12 m
ROOM_HEIGHT = 5.0
WALL_T = 0.4
DOOR_W, DOOR_H = 5.0, 3.8
TILE = {'rock': 6.0, 'wall': 4.0, 'tiles': 4.0, 'concrete': 6.0}   # metres covered by one copy of each texture
TEXTURES = {'rock': 'rock_caves.jpeg', 'wall': 'wallpaper_tan.jpeg', 'tiles': 'tiles_grey.jpeg', 'concrete': 'concrete_grey.jpeg'}


# ------------------------------------------------------------------ OBJ
def read_obj(path):
    V, VT, VN = [], [], []
    objs = []
    cur = None
    with open(path, errors='replace') as fh:
        for line in fh:
            if line.startswith('v '):
                p = line.split(); V.append((float(p[1]), float(p[2]), float(p[3])))
            elif line.startswith('vt '):
                p = line.split(); VT.append((float(p[1]), float(p[2])))
            elif line.startswith('vn '):
                p = line.split(); VN.append((float(p[1]), float(p[2]), float(p[3])))
            elif line.startswith('o '):
                cur = {'name': line[2:].strip(), 'f': []}; objs.append(cur)
            elif line.startswith('f '):
                if cur is None: cur = {'name': '?', 'f': []}; objs.append(cur)
                toks = line.split()[1:]
                if len(toks) != 3: raise SystemExit('only triangles are supported (got a %d-gon)' % len(toks))
                cur['f'].append([[int(x) if x else 0 for x in t.split('/')] for t in toks])
    return np.array(V, float), np.array(VT, float), np.array(VN, float), objs


def obj_to_faces(V, VT, VN, o):
    f = np.array(o['f'], dtype=np.int64)            # (nf, 3, 3): v / vt / vn (1-based)
    P = V[f[:, :, 0] - 1]                            # (nf, 3, 3)
    return P


# ------------------------------------------------------------------ geometry helpers
def face_normals(P):
    n = np.cross(P[:, 1] - P[:, 0], P[:, 2] - P[:, 0])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    return n / np.maximum(ln, 1e-12)


def box_uv(P, N, size):
    """world-space box mapping: project on the plane the face looks at most"""
    a = np.abs(N)
    ax = a.argmax(1)                                 # 0 = x, 1 = y, 2 = z
    U = np.zeros((len(P), 3, 2))
    for k in range(3):
        m = ax == k
        if not m.any(): continue
        if k == 0: U[m] = P[m][:, :, [2, 1]]
        elif k == 1: U[m] = P[m][:, :, [0, 2]]
        else: U[m] = P[m][:, :, [0, 1]]
    return U / size


def box_tris(x0, x1, y0, y1, z0, z1):
    """a closed box as (12, 3, 3) triangles, outward facing (right-handed, counter-clockwise from outside)"""
    c = np.array([[x0, y0, z0], [x1, y0, z0], [x1, y1, z0], [x0, y1, z0],
                  [x0, y0, z1], [x1, y0, z1], [x1, y1, z1], [x0, y1, z1]], float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 4, 7, 3), (1, 2, 6, 5), (0, 1, 5, 4), (3, 7, 6, 2)]   # -z, +z, -x, +x, -y, +y
    t = []
    for a, b, cc, d in quads:
        t.append([c[a], c[b], c[cc]]); t.append([c[a], c[cc], c[d]])
    return np.array(t)


def room_tris(cx, cz):
    h, t, y0, y1 = ROOM_HALF, WALL_T, FLOOR_Y, FLOOR_Y + ROOM_HEIGHT
    xi0, xi1, zi0, zi1 = cx - h, cx + h, cz - h, cz + h
    xo0, xo1, zo0, zo1 = xi0 - t, xi1 + t, zi0 - t, zi1 + t
    dw = DOOR_W / 2.0
    yd = y0 + DOOR_H
    parts = []
    # north wall (+z) and east/west walls have a doorway in the middle; the south wall (-z) is closed
    parts.append(box_tris(xo0, xo1, y0, y1, zo0, zi0))                      # south: closed
    for (za, zb) in ((zi1, zo1),):                                           # north wall with a door
        parts.append(box_tris(xo0, cx - dw, y0, y1, za, zb))
        parts.append(box_tris(cx + dw, xo1, y0, y1, za, zb))
        parts.append(box_tris(cx - dw, cx + dw, yd, y1, za, zb))
    for (xa, xb) in ((xo0, xi0), (xi1, xo1)):                                # west + east walls with a door
        parts.append(box_tris(xa, xb, y0, y1, zi0, cz - dw))
        parts.append(box_tris(xa, xb, y0, y1, cz + dw, zi1))
        parts.append(box_tris(xa, xb, yd, y1, cz - dw, cz + dw))
    walls = np.concatenate(parts)
    ceiling = box_tris(xo0, xo1, y1, y1 + WALL_T, zo0, zo1)
    floor = box_tris(xo0 - 0.0, xo1, y0, y0 + 0.04, zo0, zo1)               # thin slab 4 cm above the hall floor
    return walls, ceiling, floor


def find_floor(pieces, x, z, near_y):
    """height of the up-facing surface under (x, z) that is closest to near_y (vertical ray against every triangle)"""
    best = None
    for cls, P in pieces:
        N = face_normals(P)
        up = N[:, 1] > 0.7
        T = P[up]
        if not len(T): continue
        a, b, c = T[:, 0], T[:, 1], T[:, 2]
        d = (b[:, 2] - c[:, 2]) * (a[:, 0] - c[:, 0]) + (c[:, 0] - b[:, 0]) * (a[:, 2] - c[:, 2])
        ok = np.abs(d) > 1e-12
        d = np.where(ok, d, 1)
        l1 = ((b[:, 2] - c[:, 2]) * (x - c[:, 0]) + (c[:, 0] - b[:, 0]) * (z - c[:, 2])) / d
        l2 = ((c[:, 2] - a[:, 2]) * (x - c[:, 0]) + (a[:, 0] - c[:, 0]) * (z - c[:, 2])) / d
        l3 = 1 - l1 - l2
        m = ok & (l1 >= 0) & (l2 >= 0) & (l3 >= 0)
        for y in (l1 * a[:, 1] + l2 * b[:, 1] + l3 * c[:, 1])[m]:
            if best is None or abs(y - near_y) < abs(best - near_y): best = float(y)
    if best is None: raise SystemExit('no floor under the spawn point (%g, %g)' % (x, z))
    return best


# ------------------------------------------------------------------ main
def main():
    V, VT, VN, objs = read_obj(os.path.join(SRC, 'BestesterestererGoodCaves.obj'))
    print('read', len(V), 'verts,', len(objs), 'objects')
    pieces = []    # (cls, P (n,3,3))
    for o in objs:
        if not o['f']: continue
        P = obj_to_faces(V, VT, VN, o)
        nf = len(P)
        keep = (P[:, :, 1].max(1) <= MAX_Y)
        if (~keep).any(): print('  removed %d stray triangle(s) above y=%g from "%s"' % ((~keep).sum(), MAX_Y, o['name']))
        P = P[keep]; nf = len(P)
        if nf == 0: continue
        lo, hi = P.reshape(-1, 3).min(0), P.reshape(-1, 3).max(0)
        # tiny pieces (1-2 triangles): the Prisma3D texture preview squares and strays are dropped, but the ones inside the
        # junction between maze, tube and caves (the stair risers and the floor sliver at the top of the stairs) are real and kept
        if nf <= 2:
            in_junction = lo[0] > -48 and hi[0] < -18 and lo[2] > -264 and hi[2] < -214 and lo[1] > 62 and hi[1] < 80
            if not in_junction: print('  dropped stray / texture preview "%s" (%d tris) at' % (o['name'], nf), np.round(lo, 1)); continue
            cls = 'maze' if o['name'].startswith('Map') else 'tube'
        elif nf > 40000: cls = 'cave'
        elif o['name'] == 'Map' and nf > 1000: cls = 'maze'
        elif lo[1] > 70 and hi[1] < 92 and hi[2] < -249: cls = 'hall'
        elif lo[0] > -48 and hi[0] < -18 and lo[2] > -264 and hi[2] < -234 and lo[1] > 62 and hi[1] < 78: cls = 'tube'
        else: print('  WARNING: "%s" (%d tris) did not match a part - dropped' % (o['name'], nf)); continue
        print('  %-5s <- "%s" %d tris, x[%.0f,%.0f] y[%.0f,%.0f] z[%.0f,%.0f]' % (cls, o['name'], nf, lo[0], hi[0], lo[1], hi[1], lo[2], hi[2]))
        pieces.append((cls, P))

    if ROOM_ENABLED: walls, ceiling, floor = room_tris(*ROOM_CENTER)
    pack = PA.Pack()
    mats = {}
    os.makedirs(TEXDIR, exist_ok=True)
    for key, fn in TEXTURES.items():
        PA.save_texture(Image.open(os.path.join(SRC, 'textures', fn)), 'hgcm_' + key, TEXDIR, False)
        mats[key] = pack.add_material(tex='Map/Textures/hgcm_' + key, color=[1.0, 1.0, 1.0, 1.0], unlit=False, alpha=False, surf='concrete')

    # every triangle: (class, material key, P)
    all_tris = []
    def add(cls, P, floor_t, wall_t, ceil_t):
        N = face_normals(P)
        for kind, tkey, m in (('floor', floor_t, N[:, 1] > 0.7), ('ceil', ceil_t, N[:, 1] < -0.7), ('wall', wall_t, np.abs(N[:, 1]) <= 0.7)):
            if m.any(): all_tris.append((cls, tkey, P[m], N[m]))
    for cls, P in pieces:
        if cls in ('cave', 'tube'): add(cls, P, 'rock', 'rock', 'rock')
        elif cls == 'maze': add(cls, P, 'concrete', 'wall', 'tiles')
        else: add(cls, P, 'tiles', 'wall', 'concrete')
    if ROOM_ENABLED:
        add('room', walls, 'tiles', 'wall', 'concrete')
        add('room', floor, 'tiles', 'tiles', 'tiles')
        add('room', ceiling, 'concrete', 'concrete', 'concrete')

    # to Unity space: x is negated, winding swapped
    def to_unity(P):
        Q = P.copy(); Q[:, :, 0] *= -1; return Q[:, [0, 2, 1], :]
    cells = {}
    for cls, tkey, P, N in all_tris:
        Q = to_unity(P)
        UV = box_uv(P, N, TILE[tkey])[:, [0, 2, 1], :]
        UV[:, :, 1] *= -1.0                          # Unity v
        Nn = N.copy(); Nn[:, 0] *= -1
        cen = Q.mean(1)
        if cls == 'room': keys = [('room', 0, 0)] * len(Q)
        else: keys = [(cls, int(np.floor(c[0] / CHUNK)), int(np.floor(c[2] / CHUNK))) for c in cen]
        for i, k in enumerate(keys):
            cells.setdefault(k, []).append((tkey, Q[i], UV[i], Nn[i]))
    allQ = []
    cave_q = []
    for k, items in sorted(cells.items()):
        pos = np.array([it[1] for it in items]).reshape(-1, 3)
        uv = np.array([it[2] for it in items]).reshape(-1, 2)
        nrm = np.repeat(np.array([it[3] for it in items]), 3, axis=0)
        matid = np.array([mats[it[0]] for it in items])
        idx = np.arange(len(pos))
        pos2, nrm2, uv2, idx2 = PA.weld(pos, nrm, uv, idx)
        tri = idx2.reshape(-1, 3)
        subs = []
        for m in sorted(set(matid.tolist())):
            subs.append((m, tri[matid == m].ravel()))
        name = 'spawnroom' if k[0] == 'room' else '%s_%d_%d' % (k[0], k[1] + 100, k[2] + 100)
        pack.add_chunk(name, 'spawnroom' if k[0] == 'room' else '', True, pos2, nrm2, uv2, subs)
        allQ.append(pos); 
        if k[0] == 'cave': cave_q.append(pos)
    allP = np.vstack(allQ); cq = np.vstack(cave_q)
    pack.extra['bounds'] = {'min': [float(v) for v in allP.min(0)], 'max': [float(v) for v in allP.max(0)]}
    pack.extra['cave'] = {'min': [float(v) for v in cq.min(0)], 'max': [float(v) for v in cq.max(0)]}
    sx, sz = SPAWN_XZ
    sy = find_floor(pieces, sx, sz, SPAWN_NEAR_Y)
    pack.extra['spawn'] = [float(-sx), float(sy + 0.05), float(sz)]
    print('floor under the spawn point: y = %.2f' % sy)
    pack.save(OUT)
    print('spawn (Unity coords):', pack.extra['spawn'])
    print('bounds', pack.extra['bounds']); print('cave', pack.extra['cave'])


if __name__ == '__main__':
    main()
