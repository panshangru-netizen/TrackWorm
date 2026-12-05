"""Native Assetto Corsa KN5 v5 static mesh export."""

import math
import struct

import numpy as np

from .backend.guardrail_collision import PavementIndex, guardrail_wall
from .backend.progress import checkpoint, section, update
from .ac_forest import render_meshes
from .local_materials import alpha_for, normal_for, shader_for, texture_dds
from .materials import MATERIALS, has_surface_normal, is_road, shader_settings
from .surface_textures import surface_dds, surface_pixels, surface_png
IDENTITY = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
VERTEX = struct.Struct("<11f")
TRIANGLE = struct.Struct("<3H")
_MAX_VERTICES = 65535
# Physical surfaces are also consumed by AC's collision loader. A densely
# tessellated road can exceed its index budget well before the vertex limit.
_PHYSICS_TRIANGLES_PER_NODE = 20_000


def _string(value):
    data = value.encode("utf-8")
    return struct.pack("<I", len(data)) + data


def _texture_slots(material,track=None):
    yield "txDiffuse", 0, material + ".dds", "diffuse"
    if normal_for(track,material):
        yield "txNormal", 1, material + "_nm.dds", "normal"


def _material_record(material,track=None):
    shader, props = shader_for(track,material)
    out = bytearray(_string("TrackWorm_" + material) + _string(shader))
    out.extend(struct.pack("<BBiI", 0, alpha_for(track,material), 0, len(props)))
    for key, value in props.items():
        out.extend(_string(key))
        out.extend(struct.pack("<f36x", value))
    slots = list(_texture_slots(material,track))
    out.extend(struct.pack("<I", len(slots)))
    for name, index, file_name, _ in slots:
        out.extend(_string(name) + struct.pack("<I", index) + _string(file_name))
    return out


def _node_header(kind, name, child_count=0):
    return struct.pack("<I", kind) + _string(name) + struct.pack("<IB", child_count, 1)


def _chunks(mesh, progress=None, *, physics=False):
    """Partition on triangle boundaries, preserving shared vertices within each draw call."""
    count = len(mesh.positions)
    if len(mesh.uvs) != count or len(mesh.normals) != count:
        raise ValueError(f"{mesh.name}: each vertex needs a normal and a UV")
    total = len(mesh.triangles)
    if not total:
        return
    faces = np.asarray(mesh.triangles)
    if faces.ndim != 2 or faces.shape[1] != 3 or faces.dtype.kind not in 'iu':
        raise ValueError(f"{mesh.name}: expected integer triangles")
    if faces.min() < 0 or faces.max() >= count:
        raise ValueError(f"{mesh.name}: vertex index out of bounds")
    start = 0
    while start < total:
        update(progress,100*start/total,f"正在写入 KN5 三角面 {start:,}/{total:,}")
        limit = min(total, start + _PHYSICS_TRIANGLES_PER_NODE) if physics else total
        end = min(limit, start + _MAX_VERTICES*2)
        while True:
            checkpoint(progress)
            ids, first, inv = np.unique(faces[start:end].ravel(),return_index=True,return_inverse=True)
            if len(ids) > _MAX_VERTICES:
                # First triangle whose new vertices would overflow the 16-bit draw call.
                end = start + int(np.partition(first,_MAX_VERTICES)[_MAX_VERTICES])//3
                ids,first,inv=np.unique(faces[start:end].ravel(),return_index=True,return_inverse=True)
                break
            if end == limit:
                break
            end = min(limit,end+_MAX_VERTICES)
        order = np.argsort(first)
        rank = np.empty(len(order),dtype='<u2')
        rank[order] = np.arange(len(order),dtype='<u2')
        yield ids[order], rank[inv].tobytes()
        start = end


def _road_tangents(positions, uvs, normals, indices):
    """Area-weighted UV derivative, orthogonalised against the actual vertex normal."""
    faces = np.frombuffer(indices, dtype="<u2").reshape(-1,3)
    dp1, dp2 = positions[faces[:,1]]-positions[faces[:,0]], positions[faces[:,2]]-positions[faces[:,0]]
    uv1, uv2 = uvs[faces[:,1]]-uvs[faces[:,0]], uvs[faces[:,2]]-uvs[faces[:,0]]
    determinant = uv1[:,0]*uv2[:,1]-uv2[:,0]*uv1[:,1]
    usable = np.abs(determinant) > 1.e-12
    face_t = (dp1*uv2[:,1,None] - dp2*uv1[:,1,None]) / np.where(usable, determinant, 1.)[:,None]
    area = np.linalg.norm(np.cross(dp1,dp2), axis=1)
    length = np.linalg.norm(face_t,axis=1)
    weighted = face_t * (np.where(usable,area,0.) / np.maximum(1.e-12,length))[:,None]
    tangent = np.zeros_like(positions)
    for corner in range(3):
        np.add.at(tangent, faces[:,corner], weighted)
    tangent -= normals * ((tangent*normals).sum(axis=1) / np.maximum(1.e-12,(normals*normals).sum(axis=1)))[:,None]
    length = np.linalg.norm(tangent,axis=1)
    tangent /= np.maximum(1.e-12,length)[:,None]
    return tangent, length


def _mesh_record(name, mesh, vertex_ids, indices, material_id, progress=None, *,
                 visible=True, track=None, vertex_arrays=None):
    checkpoint(progress)
    if vertex_arrays is None:
        vertex_arrays = tuple(np.asarray(data, dtype=np.float64)
                              for data in (mesh.positions, mesh.normals, mesh.uvs))
    positions, normals, uvs = (array[vertex_ids] for array in vertex_arrays)
    if not all(np.isfinite(a).all() for a in (positions,normals,uvs)):
        raise ValueError(f"{mesh.name}: non-finite vertex")
    if (np.linalg.norm(normals,axis=1)<1e-8).any():
        raise ValueError(f"{mesh.name}: invalid vertex normal")
    nx,ny,nz = normals.T
    use_y = np.abs(ny)>=np.abs(nz)
    tangent = np.column_stack((np.where(use_y,ny,nz),np.where(use_y,-nx,0.),np.where(use_y,0.,-nx)))
    tangent /= np.linalg.norm(tangent,axis=1)[:,None]
    if normal_for(track,mesh.material):
        fitted,lengths = _road_tangents(positions,uvs,normals,indices)
        valid = lengths>1.e-10
        tangent[valid] = fitted[valid]
    uvs[:,1] *= -1
    vertices = np.column_stack((positions,normals,uvs,tangent)).astype('<f4').tobytes()
    low,high = positions.min(axis=0),positions.max(axis=0)
    center = tuple((a + b) / 2 for a, b in zip(low, high))
    radius = math.dist(center, high)
    # Zero LOD distances select the engine's ordinary, unbounded track mesh.
    return b"".join((
        # Stock collision-only walls keep the active and visible flags set and
        # clear the independent renderable flag at the end of the mesh record.
        _node_header(2, name), struct.pack("<BBBI", (mesh.material in ("rail","leaf_cards","bark") or mesh.material.startswith("ac_tree_")) and visible, 1, 0, len(vertex_ids)),
        vertices, struct.pack("<I", len(indices) // 2), indices,
        struct.pack("<II6fB", material_id, 0, 0.0, 0.0, *center, radius, visible),
    ))


def write_kn5(track, markers, stream, *, geometry=True, progress=None):
    """Write a self-contained scene and return counts from the written draw calls."""
    scene_meshes = render_meshes(track,progress) if geometry else ()
    update(progress, 0, "正在生成原生 KN5")
    used = list(dict.fromkeys(m.material for m in scene_meshes if len(m.triangles)))
    if geometry and not any(is_road(material) for material in used):
        raise ValueError("The track needs a drivable road mesh")
    for key in used:
        if key not in MATERIALS:
            raise ValueError(f"Unknown material: {key}")
    textures = [(key, slot) for key in used for slot in _texture_slots(key,track)]
    stream.write(b"sc6969" + struct.pack("<II", 5, len(textures)))
    for key, (_, _, file_name, channel) in textures:
        checkpoint(progress)
        texture = texture_dds(track,key,channel)
        stream.write(struct.pack("<I", 1) + _string(file_name) + struct.pack("<I", len(texture)))
        stream.write(texture)
    stream.write(struct.pack("<I", len(used)))
    for key in used:
        stream.write(_material_record(key,track))
    stream.write(struct.pack("<I", 1) + _string("TRACK"))
    # The seekable staging stream allows filling in the root's child count after splitting.
    count_offset = stream.tell()
    stream.write(struct.pack("<IB16f", 0, 1, *IDENTITY))
    for name, matrix in markers.items():
        stream.write(_node_header(1, name) + struct.pack("<16f", *matrix))
    meshes = vertices = triangles = 0
    total = sum(len(mesh.triangles) for mesh in scene_meshes)
    done = 0
    pavement = None
    for mesh_index, mesh in enumerate(scene_meshes):
        count = len(mesh.triangles)
        if not count:
            continue
        step = section(progress, 100 * done / total, 100 * (done + count) / total)
        key = mesh.material
        wall = None
        if key == "rail":
            if pavement is None:
                pavement = PavementIndex(m for m in scene_meshes if is_road(m.material))
            wall = guardrail_wall(mesh, step, pavement=pavement)
        draws = [(mesh, MATERIALS[key][0], True)] if wall is None else [
            (mesh, "GUARDRAIL", True), (wall, "1WALL", False)]
        material_id = used.index(key)
        for draw, prefix, visible in draws:
            # Large collision meshes produce many chunks. Convert each vertex array once.
            checkpoint(step)
            arrays = tuple(np.asarray(data, dtype=np.float64)
                           for data in (draw.positions, draw.normals, draw.uvs))
            for part, (ids, indices) in enumerate(_chunks(draw, step, physics=prefix[0].isdigit())):
                name = f"{prefix}_{mesh_index:03}_{part:03}"
                stream.write(_mesh_record(name, draw, ids, indices, material_id, step,
                                          visible=visible, track=track, vertex_arrays=arrays))
                meshes += 1
                vertices += len(ids)
                triangles += len(indices) // 6
        done += count
    end = stream.tell()
    stream.seek(count_offset)
    stream.write(struct.pack("<I", meshes + len(markers)))
    stream.seek(end)
    return {"meshes": meshes, "vertices": vertices, "triangles": triangles,
            "materials": len(used), "markers": len(markers)}
