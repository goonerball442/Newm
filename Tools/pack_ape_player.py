#!/usr/bin/env python3
"""
Packs YOUR gorilla (_Originals/ape/NoLegsTEMPLATENEW.glb) into the player model the game loads:

    python Tools/pack_ape_player.py   ->  Assets/Resources/Rig/player.bytes + player_fur.png + player_face.png

(the old player.bytes is kept as _Originals/old_player.bytes; copy it back to go back to the old gorilla)

Your rig has, per arm, upper arm / forearm / hand bones and 3 finger chains of 3 bones (two long fingers + a thumb), but no
shoulder bone and different bone names. The game's IK and finger-curl code (MonkeSkin in MonkeModel.cs) looks bones up by NAME and
expects every arm bone to have the same rest orientation, so this tool:
  * renames the bones:  Bone_01 -> Torso, Bone.001 -> neck, Bone.002 -> head,
        Bone.004 -> upper_arm, Bone.005 -> forearm, Bone.006 -> hand,
        Bone.012/.013/.014 (the long finger next to the thumb) -> index_01..03,
        Bone.008/.009/.010 (the other long finger) -> middle_01..03,   Bone.016/.016.L.001/.017 -> thumb_01..03
  * adds an (unweighted) shoulder bone at the top of each upper arm, which the first-person hands need
  * gives every arm / hand / finger bone the game's rest frame (bone +y along the arm, +z forward, the palm facing down).
    This does not change how the mesh is skinned (the game builds the bind pose from these same rest transforms).
FINGER CURL (already in the game): front trigger = index finger, side trigger (grip) = middle finger, A/B/X/Y = thumb.
"""
import os, sys, re, json, struct
import numpy as np
from scipy.spatial.transform import Rotation as Rot
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pack_assets as PA

GLB = os.path.join(PA.ROOT, '_Originals', 'ape', 'NoLegsTEMPLATENEW.glb')
OUTDIR = os.path.join(PA.RES, 'Rig')

# rest frame of every arm / hand / finger bone in Unity space (columns = the bone's x, y, z axes) - same as the old rig
FRAME = {'L': np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]], float),    # y = -x (out to the left), x = up
         'R': np.array([[0, 1, 0], [-1, 0, 0], [0, 0, 1]], float)}    # y = +x (out to the right), x = down

PARTS = [('Bone.016.L.001.', 'thumb_02'), ('Bone.016.', 'thumb_01'), ('Bone.017.', 'thumb_03'),
         ('Bone.004.', 'upper_arm'), ('Bone.005.', 'forearm'), ('Bone.006.', 'hand'),
         ('Bone.008.', 'middle_01'), ('Bone.009.', 'middle_02'), ('Bone.010.', 'middle_03'),
         ('Bone.012.', 'index_01'), ('Bone.013.', 'index_02'), ('Bone.014.', 'index_03')]


def classify(k, raw):
    n = raw.strip()
    if n.startswith('Bone_01'): return 'Torso_%d' % k, None
    if n.startswith('Bone.001'): return 'neck_%d' % k, None
    if n.startswith('Bone.002'): return 'head_%d' % k, None
    m = re.search(r'\.(L|R)_[0-9]+_[0-9]+$', n)
    if m:
        side = m.group(1)
        for pre, part in PARTS:
            if n.startswith(pre): return '%s.%s_%d' % (part, side, k), side
    return n, None


def main(path=GLB):
    g = PA.Glb(path); nodes = g.nodes
    parent = {}; world = {}

    def walk(i, P):
        W = P @ g.node_matrix(nodes[i]); world[i] = W
        for c in nodes[i].get('children', []):
            parent[c] = i; walk(c, W)
    for r in g.js['scenes'][0]['nodes']: walk(r, np.eye(4))
    skin = g.js['skins'][0]; joints = skin['joints']
    ibm = g.read(skin['inverseBindMatrices']).reshape(-1, 4, 4).transpose(0, 2, 1)
    M = np.diag([-1.0, 1.0, 1.0])
    pos_w, rot_w = [], []
    for j in joints:
        W = world[j]
        R = W[:3, :3] / np.linalg.norm(W[:3, 0])
        pos_w.append(M @ W[:3, 3]); rot_w.append(M @ R @ M)

    # ---- new bone list: same order, with a shoulder inserted in front of each upper arm
    bones = []                        # dicts: name, parent, wpos, wrot
    old2new = {}
    for k, j in enumerate(joints):
        name, side = classify(k, nodes[j]['name'])
        par_old = joints.index(parent[j]) if parent.get(j) in joints else -1
        par = old2new[par_old] if par_old >= 0 else -1
        wrot = FRAME[side] if side else rot_w[k]
        if name.startswith('upper_arm'):
            bones.append({'name': 'shoulder.%s_s' % side, 'parent': par, 'wpos': pos_w[k], 'wrot': FRAME[side]})
            par = len(bones) - 1
        bones.append({'name': name, 'parent': par, 'wpos': pos_w[k], 'wrot': wrot})
        old2new[k] = len(bones) - 1
    for b in bones:
        if b['parent'] < 0: lp, lr = b['wpos'], b['wrot']
        else:
            p = bones[b['parent']]
            lp = p['wrot'].T @ (b['wpos'] - p['wpos']); lr = p['wrot'].T @ b['wrot']
        b['out'] = {'name': b['name'], 'parent': b['parent'], 'pos': [float(x) for x in lp],
                    'rot': [float(x) for x in Rot.from_matrix(lr).as_quat()]}
    out_bones = [b['out'] for b in bones]
    remap = np.zeros(256, np.uint8)
    for o, n in old2new.items(): remap[o] = n

    # ---- mesh: fur (material 0) first - it is the part that gets tinted - then the face
    order = []
    for n in nodes:
        if 'mesh' not in n: continue
        for p in g.js['meshes'][n['mesh']]['primitives']: order.append(p)
    order.sort(key=lambda p: p['material'])
    os.makedirs(OUTDIR, exist_ok=True)
    tex_of = {0: 'Rig/player_fur', 1: 'Rig/player_face'}
    for mi, name in ((0, 'player_fur'), (1, 'player_face')):
        src = g.js['textures'][g.js['materials'][mi]['pbrMetallicRoughness']['baseColorTexture']['index']]['source']
        g.image(src).convert('RGB').save(os.path.join(OUTDIR, name + '.png'))
    P_all, N_all, U_all, J_all, W_all, subs = [], [], [], [], [], []
    base = 0
    for p in order:
        at = p['attributes']
        P = g.read(at['POSITION']).astype(float); N = g.read(at['NORMAL']).astype(float); U = g.read(at['TEXCOORD_0']).astype(float)
        J = remap[g.read(at['JOINTS_0']).astype(np.uint8)]; Wt = g.read(at['WEIGHTS_0']).astype(np.float32)
        Wt /= np.maximum(Wt.sum(1, keepdims=True), 1e-9)
        idx = g.read(p['indices']).astype(np.int64).reshape(-1, 3)[:, [0, 2, 1]].ravel()
        P[:, 0] *= -1; N[:, 0] *= -1
        U = np.stack([U[:, 0], 1.0 - U[:, 1]], 1)
        P_all.append(P); N_all.append(N); U_all.append(U); J_all.append(J); W_all.append(Wt)
        subs.append({'count': int(len(idx)), 'tex': tex_of[p['material']], 'mat': p['material'], '_idx': idx + base}); base += len(P)
    P = np.vstack(P_all).astype('<f4'); N = np.vstack(N_all).astype('<f4'); U = np.vstack(U_all).astype('<f4')
    J = np.vstack(J_all).astype('u1'); Wt = np.vstack(W_all).astype('<f4')
    # merge the sub-meshes that use the same material (the game gives each sub-mesh one material: fur, then face)
    merged = []
    for mat in (0, 1):
        sel = [s for s in subs if s['mat'] == mat]
        if not sel: continue
        merged.append({'count': int(sum(s['count'] for s in sel)), 'tex': sel[0]['tex'], '_idx': np.concatenate([s['_idx'] for s in sel])})
    head = [i for i, b in enumerate(out_bones) if b['name'].startswith('head')][0]
    dom = J[np.arange(len(J)), Wt.argmax(1)]
    hv = P[dom == head]
    head_center = ((hv.min(0) + hv.max(0)) / 2) if len(hv) else np.array([0, 0.5, 0])
    blob = bytearray(P.tobytes() + N.tobytes() + U.tobytes() + J.tobytes() + Wt.tobytes())
    for sdef in merged: blob += np.asarray(sdef.pop('_idx'), '<i4').tobytes()
    hdr = {'bones': out_bones, 'n': int(len(P)), 'headCenter': [float(x) for x in head_center], 'subs': merged}
    js = json.dumps(hdr, separators=(',', ':')).encode()
    with open(os.path.join(OUTDIR, 'player.bytes'), 'wb') as f:
        f.write(b'GTR1' + struct.pack('<I', len(js)) + js + bytes(blob))
    # sanity: skeleton and mesh must agree (bind pose of the original file: world matrix of each joint times its inverse bind = identity)
    dev = max(np.abs(world[j] @ ibm[k] - np.eye(4)).max() for k, j in enumerate(joints))
    print('skeleton vs inverse-bind deviation: %.5f (should be ~0)' % dev)
    print('bones', len(out_bones), '| verts', len(P), '| sub-meshes', [(s['count'] // 3, s['tex']) for s in merged], '| head centre', np.round(head_center, 3))
    print('weights on the new shoulders (should be 0):', int((np.isin(J, [i for i, b in enumerate(out_bones) if b['name'].startswith('shoulder')]) & (Wt > 0)).sum()))


if __name__ == '__main__':
    main(*sys.argv[1:2])
