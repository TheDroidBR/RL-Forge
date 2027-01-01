"""
Real 3D Car Body Mesh Extractor & High-Resolution 2D UV Wireframe Renderer.

Extracts authentic USkeletalMesh LOD0 geometry (positions, unit normals, UV0,
outward-facing CCW triangle indices, and classified material sections) directly
from Rocket League's UE3 (ver=868) body packages:
  - Body_Octane_SF.upk    ("octane")
  - body_grain_SF.upk     ("fennec")
  - Body_MuscleCar_SF.upk ("dominus")

Coordinate & UV conventions (verified against live Steam UPKs and BDS decals):
  - Right-handed 3D space: +X forward (front nose), +Y left (driver side), +Z up (roof).
  - Positions are centered around the mesh bounding-box midpoint so `center` is [0.0, 0.0, 0.0].
  - Triangle indices use outward-facing CCW winding (swapped from UE3's CW index order).
  - Normals are unpacked from UE3 FPackedNormal TangentZ (with smooth CCW face-normal
    fallback if any vertex has a degenerate packed normal).
  - UV0 uses top-left image coordinates: u in [0, 1] left->right, v in [0, 1] top->bottom
    (v=0 is the TOP of the PNG, v=1 is the BOTTOM of the PNG; in WebGL, set
    gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false) when sampling directly with these UVs).

Safety:
  - Strictly read-only on Rocket League folders (`CookedPCConsole` and backups).
  - Prefers clean backups from `get_backup_dir(pkg_dir)` when available.
  - Caches extracted mesh JSON exclusively inside `get_data_dir() / "mesh_cache"`.
"""

from __future__ import annotations

import json
import math
import os
import struct
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageEnhance

from core.decal_injector import (
    _build_name_map,
    _decompress_package_parts,
    _parse_imports_and_exports,
)
from core.neon_injector import _walk_ue3_props
from core.upk import DEFAULT_AES_KEY_BYTES, resolve_aes_key_bytes
from core.utils import get_data_dir

CAR_BODY_PACKAGES: dict[str, str] = {
    "octane": "Body_Octane",
    "fennec": "body_grain",
    "dominus": "Body_MuscleCar",
}

_CACHE_SCHEMA_VERSION = "v2"


def _get_mesh_cache_path(template_id: str) -> Path:
    cache_dir = get_data_dir() / "mesh_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir / f"{template_id}_{_CACHE_SCHEMA_VERSION}.json"


def _resolve_body_upk_path(body_pkg: str, pkg_dir: str | Path) -> Path:
    """
    Resolve the cleanest readable UPK for `body_pkg`.
    Always prefers the clean backup in `get_backup_dir(pkg_dir)` if present (>10 KB),
    falling back to `{pkg_dir}/{body_pkg}_SF.upk`. Never creates or modifies files in RL.
    """
    from core.swapper import get_backup_dir

    cooked = Path(pkg_dir)
    filename = f"{body_pkg}_SF.upk"

    try:
        backup_dir = get_backup_dir(str(cooked))
        bkp_path = backup_dir / filename
        if bkp_path.exists() and bkp_path.stat().st_size > 10240:
            return bkp_path
    except Exception:
        pass

    live_path = cooked / filename
    if live_path.exists():
        return live_path

    # Case-insensitive fallback inside CookedPCConsole (never modifies anything)
    if cooked.exists():
        target_low = filename.lower()
        for entry in cooked.iterdir():
            if entry.is_file() and entry.name.lower() == target_low:
                return entry

    raise FileNotFoundError(f"Body package not found: {live_path}")


def _resolve_aes_key_candidates(body_pkg: str) -> list[bytes]:
    """Return candidate AES-256 keys to try: default RL key + any products.csv entry."""
    keys: list[bytes] = [DEFAULT_AES_KEY_BYTES]
    try:
        from core.swapper import load_products

        target_low = body_pkg.lower()
        for row in load_products():
            pkg = (row.get("Package") or row.get("Name") or "").strip().lower()
            if pkg == target_low:
                aes_str = (row.get("AES") or "").strip()
                if aes_str:
                    k = resolve_aes_key_bytes(aes_str)
                    if k not in keys:
                        keys.append(k)
                break
    except Exception:
        pass
    return keys


def _resolve_object_name(obj_idx: int, imports: list[dict], exports: list[dict]) -> str:
    if obj_idx == 0:
        return "None"
    if obj_idx < 0:
        idx = -obj_idx - 1
        if 0 <= idx < len(imports):
            return imports[idx]["object_name"]
        return f"Import_{idx}"
    idx = obj_idx - 1
    if 0 <= idx < len(exports):
        return exports[idx]["object_name"]
    return f"Export_{idx}"


def _classify_material_role(material_name: str) -> str:
    """
    Classify a UE3 car body material into one of:
      - "glass": windshield / windows
      - "chassis": chassis, trim, undercarriage, tires, lights, exhaust, interior
      - "skin": paintable car body panels that receive custom decals
      - "other": anything else
    """
    low = (material_name or "").strip().lower()
    if not low:
        return "other"

    glass_tokens = ("windshield", "glass", "window", "canopy")
    if any(tok in low for tok in glass_tokens):
        return "glass"

    chassis_tokens = (
        "chassis",
        "trim",
        "tire",
        "wheel",
        "exhaust",
        "interior",
        "engine",
        "light",
        "brake",
        "boost",
        "underbody",
        "undercarriage",
        "frame",
        "grille",
        "vent",
        "chrome",
        "rubber",
        "carbon",
    )
    if any(tok in low for tok in chassis_tokens):
        return "chassis"

    skin_tokens = (
        "skin",
        "body_octane",
        "body_grain",
        "body_musclecar",
        "musclecar_body",
        "paintable",
        "carpaint",
        "decal",
        "body",
    )
    if any(tok in low for tok in skin_tokens):
        return "skin"

    return "other"


def _select_primary_skeletal_mesh(
    exports: list[dict],
    imports: list[dict],
    payload: bytes | bytearray,
    u0: int,
    names: list[str],
    body_pkg: str,
) -> dict:
    """
    Pick the canonical playable SkeletalMesh export for a car body UPK.
    Prefers the `Mesh` ObjectProperty on the non-Dev `ProductAsset_Body_TA` export,
    falling back to the largest `SkeletalMesh` export in the package.
    """
    sk_exports = [e for e in exports if e["class_name"].lower() == "skeletalmesh"]
    if not sk_exports:
        raise ValueError(f"No SkeletalMesh export found in {body_pkg}_SF.upk")

    if len(sk_exports) == 1:
        return sk_exports[0]

    body_low = body_pkg.lower()
    sk_by_1idx = {e["idx"] + 1: e for e in sk_exports}

    # Check ProductAsset_Body_TA exports for the canonical `Mesh` reference
    candidates: list[tuple[int, dict]] = []
    for e in exports:
        if "productasset_body" not in e["class_name"].lower():
            continue
        ename = e["object_name"].lower()
        priority = 0 if ename == body_low else (2 if "dev" in ename else 1)
        try:
            rel = e["serial_offset"] - u0
            blob = payload[rel : rel + e["serial_size"]]
            _, props = _walk_ue3_props(blob, names, 4)
            for pr in props:
                if pr["name"].lower() == "mesh" and pr["type"] == "ObjectProperty":
                    mesh_idx = struct.unpack_from("<i", blob, pr["val_off"])[0]
                    if mesh_idx in sk_by_1idx:
                        candidates.append((priority, sk_by_1idx[mesh_idx]))
        except Exception:
            continue

    if candidates:
        candidates.sort(key=lambda pair: (pair[0], -pair[1]["serial_size"]))
        return candidates[0][1]

    # Fallback: prefer PremiumSkin / largest SkeletalMesh
    sk_exports.sort(
        key=lambda e: (
            0 if "premiumskin" in e["object_name"].lower() else 1,
            -e["serial_size"],
        )
    )
    return sk_exports[0]


def _skip_fbyte_bulk_data(blob: bytes, cur: int) -> int:
    """Advance cursor past an UE3 FByteBulkData header (and inline payload if present)."""
    flags, elem_cnt, bulk_disk = struct.unpack_from("<iii", blob, cur)
    cur += 12
    # BULKDATA_Unused (0x20) or empty inline bulk data (0x00010000 with size 0)
    if bulk_disk == 0 or (flags & 0x00000020):
        return cur
    # External / separate file bulk data carries an 8-byte offset after bulk_disk
    if flags & 0x00000001:  # BULKDATA_StoreInSeparateFile
        return cur + 8
    # Inline payload (possibly with 8-byte file offset if older flags not 0x00010000)
    if not (flags & 0x00010000):
        cur += 8
    return cur + bulk_disk


def _parse_skeletal_mesh_lod0(
    blob: bytes,
    names: list[str],
    imports: list[dict],
    exports: list[dict],
) -> tuple[list[str], list[tuple[int, int, int, int]], list[int], list[tuple[float, float, float]], list[tuple[float, float, float]], list[tuple[float, float]]]:
    """
    Parse UE3 (ver=868, Rocket League) USkeletalMesh LOD0 binary data.

    Returns:
      (material_names, sections[(mat_idx, chunk_idx, base_idx, num_tris)],
       indices, positions[(x,y,z)], packed_normals[(nx,ny,nz)], uv0s[(u,v)])
    """
    end, _ = _walk_ue3_props(blob, names, 4)
    cur = end

    # 1. FBoxSphereBounds: Origin(3f) + BoxExtent(3f) + SphereRadius(1f) = 28 bytes
    cur += 28

    # 2. TArray<UMaterialInterface*> Materials
    mat_cnt = struct.unpack_from("<i", blob, cur)[0]
    cur += 4
    if mat_cnt < 0 or mat_cnt > 256:
        raise ValueError(f"Invalid SkeletalMesh material count: {mat_cnt}")
    mat_refs = struct.unpack_from(f"<{mat_cnt}i", blob, cur)
    cur += mat_cnt * 4
    material_names = [_resolve_object_name(m, imports, exports) for m in mat_refs]

    # 3. FVector Origin(12B) + FRotator RotOrigin(12B)
    cur += 24

    # 4. TArray<FMeshBone> RefSkeleton (52 bytes per bone in RL UE3 ver=868)
    bone_cnt = struct.unpack_from("<i", blob, cur)[0]
    cur += 4
    if bone_cnt < 0 or bone_cnt > 4096:
        raise ValueError(f"Invalid SkeletalMesh bone count: {bone_cnt}")
    cur += bone_cnt * 52

    # 5. SkeletalDepth(i32) + TArray<FStaticLODModel> LODModels count(i32)
    _skel_depth, lod_cnt = struct.unpack_from("<ii", blob, cur)
    cur += 8
    if lod_cnt <= 0 or lod_cnt > 16:
        raise ValueError(f"Invalid SkeletalMesh LOD count: {lod_cnt}")

    # ── LOD 0 (FStaticLODModel) ──────────────────────────────────────────────
    # 6. TArray<FSkelMeshSection> Sections (13 bytes each: mat u16, chunk u16, baseIdx u32, numTris u32, sort u8)
    sec_cnt = struct.unpack_from("<i", blob, cur)[0]
    cur += 4
    if sec_cnt <= 0 or sec_cnt > 256:
        raise ValueError(f"Invalid LOD0 section count: {sec_cnt}")
    sections: list[tuple[int, int, int, int]] = []
    for _ in range(sec_cnt):
        mat_i, chk_i, base_i, num_t, _tri_sort = struct.unpack_from("<HHIIB", blob, cur)
        cur += 13
        sections.append((mat_i, chk_i, base_i, num_t))

    # 7. FMultiSizeIndexContainer: bNeedsCPUAccess(u32) + DataTypeSize(u8) + BulkArray(elemSize, count, data)
    _needs_cpu, _data_type_sz = struct.unpack_from("<IB", blob, cur)
    cur += 5
    idx_elem_sz, idx_cnt = struct.unpack_from("<ii", blob, cur)
    cur += 8
    if idx_elem_sz not in (2, 4) or idx_cnt <= 0:
        raise ValueError(f"Invalid LOD0 index buffer: elem_size={idx_elem_sz}, count={idx_cnt}")
    idx_fmt = f"<{idx_cnt}I" if idx_elem_sz == 4 else f"<{idx_cnt}H"
    indices = list(struct.unpack_from(idx_fmt, blob, cur))
    cur += idx_elem_sz * idx_cnt

    # 8. TArray<WORD> ActiveBoneIndices
    ab_cnt = struct.unpack_from("<i", blob, cur)[0]
    cur += 4 + ab_cnt * 2

    # 9. TArray<FSkelMeshChunk> Chunks
    chk_cnt = struct.unpack_from("<i", blob, cur)[0]
    cur += 4
    if chk_cnt < 0 or chk_cnt > 256:
        raise ValueError(f"Invalid LOD0 chunk count: {chk_cnt}")
    for _ in range(chk_cnt):
        _base_v, rigid_cnt, soft_cnt = struct.unpack_from("<iii", blob, cur)
        cur += 12
        if rigid_cnt > 0:
            # FRigidSkinVertex (Position 12 + TangentXYZ 12 + UV 8 + Bone 1 + Color 4 = ~37B; cooked RL meshes have 0)
            raise ValueError(f"Unexpected non-zero CPU RigidVertices ({rigid_cnt}) in cooked mesh")
        if soft_cnt > 0:
            raise ValueError(f"Unexpected non-zero CPU SoftVertices ({soft_cnt}) in cooked mesh")
        bm_cnt = struct.unpack_from("<i", blob, cur)[0]
        cur += 4 + bm_cnt * 2
        # NumRigidVertices, NumSoftVertices, MaxBoneInfluences
        cur += 12

    # 10. Size(i32), NumVertices(i32), TArray<BYTE> RequiredBones
    _lod_size, num_verts = struct.unpack_from("<ii", blob, cur)
    cur += 8
    req_cnt = struct.unpack_from("<i", blob, cur)[0]
    cur += 4 + req_cnt

    # 11. RawPointIndices (FByteBulkData)
    cur = _skip_fbyte_bulk_data(blob, cur)

    # 12. NumTexCoords(i32) + FVertexBufferGPUSkin header
    _num_uv_lod = struct.unpack_from("<i", blob, cur)[0]
    cur += 4
    num_uv_vb, use_full_uv, _gpu_flag = struct.unpack_from("<III", blob, cur)
    cur += 12
    # MeshExtension(3f) + MeshOrigin(3f)
    _mesh_ext = struct.unpack_from("<3f", blob, cur)
    cur += 12
    _mesh_org = struct.unpack_from("<3f", blob, cur)
    cur += 12

    # Bulk-serialized vertex array: elemSize(i32), count(i32), data
    v_stride, v_cnt = struct.unpack_from("<ii", blob, cur)
    cur += 8
    if v_cnt != num_verts or v_stride < 32:
        raise ValueError(f"Vertex buffer header mismatch: stride={v_stride}, count={v_cnt}, expected_verts={num_verts}")
    if cur + v_stride * v_cnt > len(blob):
        raise ValueError("Vertex buffer extends past SkeletalMesh export bounds")

    uv_size = 8 if use_full_uv else 4
    expected_stride = 28 + max(1, num_uv_vb) * uv_size
    if v_stride < expected_stride:
        raise ValueError(f"Unexpected GPU vertex stride {v_stride} < {expected_stride} (num_uv={num_uv_vb}, full_uv={use_full_uv})")

    # Unpack GPU vertices:
    #   +0..3   TangentX (FPackedNormal, 4B)
    #   +4..7   TangentZ (FPackedNormal, 4B — biased-128 uint8 normal)
    #   +8..11  InfluenceBones (4B)
    #   +12..15 InfluenceWeights (4B)
    #   +16..27 Position (3 x float32)
    #   +28..   UV0..UV(N-1) (2 x float16 if use_full_uv == 0, else 2 x float32)
    positions: list[tuple[float, float, float]] = []
    packed_normals: list[tuple[float, float, float]] = []
    uv0s: list[tuple[float, float]] = []
    uv1s: list[tuple[float, float]] = []
    uv_fmt = "<2f" if use_full_uv else "<2e"
    has_uv1 = num_uv_vb >= 2

    vb_start = cur
    for i in range(v_cnt):
        off = vb_start + i * v_stride
        bx, by, bz, _bw = struct.unpack_from("<4B", blob, off + 4)
        nx = (bx - 127.5) / 127.5
        ny = (by - 127.5) / 127.5
        nz = (bz - 127.5) / 127.5
        n_len = math.sqrt(nx * nx + ny * ny + nz * nz)
        if n_len > 0.25:
            packed_normals.append((nx / n_len, ny / n_len, nz / n_len))
        else:
            packed_normals.append((0.0, 0.0, 0.0))

        px, py, pz = struct.unpack_from("<3f", blob, off + 16)
        positions.append((px, py, pz))

        u, v = struct.unpack_from(uv_fmt, blob, off + 28)
        if not (math.isfinite(u) and math.isfinite(v)):
            u, v = 0.0, 0.0
        uv0s.append((float(u), float(v)))

        if has_uv1:
            u1, v1 = struct.unpack_from(uv_fmt, blob, off + 28 + uv_size)
            if not (math.isfinite(u1) and math.isfinite(v1)):
                u1, v1 = float(u), float(v)
            uv1s.append((float(u1), float(v1)))
        else:
            uv1s.append((float(u), float(v)))

    return material_names, sections, indices, positions, packed_normals, uv0s, uv1s


def _compute_fallback_smooth_normals(
    positions: list[tuple[float, float, float]],
    ccw_indices: list[int],
) -> list[tuple[float, float, float]]:
    """Compute area-weighted smooth vertex normals from outward-facing CCW triangles."""
    acc = [[0.0, 0.0, 0.0] for _ in range(len(positions))]
    for t in range(0, len(ccw_indices) - 2, 3):
        i0, i1, i2 = ccw_indices[t], ccw_indices[t + 1], ccw_indices[t + 2]
        p0, p1, p2 = positions[i0], positions[i1], positions[i2]
        e1x, e1y, e1z = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        e2x, e2y, e2z = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        cx = e1y * e2z - e1z * e2y
        cy = e1z * e2x - e1x * e2z
        cz = e1x * e2y - e1y * e2x
        for vi in (i0, i1, i2):
            a = acc[vi]
            a[0] += cx
            a[1] += cy
            a[2] += cz

    out: list[tuple[float, float, float]] = []
    for ax, ay, az in acc:
        ln = math.sqrt(ax * ax + ay * ay + az * az)
        if ln > 1e-8:
            out.append((ax / ln, ay / ln, az / ln))
        else:
            out.append((0.0, 0.0, 1.0))
    return out


def _extract_car_mesh_from_upk(template_id: str, body_pkg: str, upk_path: Path) -> dict:
    """Decompress a body UPK in memory and build the normalized JSON-serializable mesh dict."""
    raw = upk_path.read_bytes()
    last_err: Exception | None = None
    unpacked = None

    for key in _resolve_aes_key_candidates(body_pkg):
        try:
            unpacked = _decompress_package_parts(raw, key)
            break
        except Exception as exc:
            last_err = exc

    if unpacked is None:
        raise RuntimeError(f"Failed to decrypt/decompress {upk_path.name}: {last_err}")

    summary, dec_hdr, payload, u0, _stride, _chunks = unpacked
    full_dec = bytes(raw[: summary["name_off"]]) + bytes(dec_hdr) + bytes(payload)
    names, _ = _build_name_map(full_dec)
    imports, exports = _parse_imports_and_exports(full_dec, summary, names)

    sk_exp = _select_primary_skeletal_mesh(exports, imports, payload, u0, names, body_pkg)
    rel = sk_exp["serial_offset"] - u0
    sk_blob = bytes(payload[rel : rel + sk_exp["serial_size"]])

    mat_names, raw_sections, raw_indices, all_pos, all_pnorm, all_uv0, all_uv1 = _parse_skeletal_mesh_lod0(
        sk_blob, names, imports, exports
    )

    # Convert UE3 CW triangles -> standard right-handed WebGL outward CCW triangles (i0, i2, i1)
    used_verts: set[int] = set()
    section_tri_lists: list[tuple[str, str, list[int]]] = []
    all_ccw_indices: list[int] = []

    for mat_i, _chk_i, base_i, num_t in raw_sections:
        if num_t <= 0:
            continue
        end_i = base_i + num_t * 3
        if end_i > len(raw_indices):
            continue
        mat_name = mat_names[mat_i] if 0 <= mat_i < len(mat_names) else f"Material_{mat_i}"
        role = _classify_material_role(mat_name)
        sec_ccw: list[int] = []
        for t in range(base_i, end_i, 3):
            i0 = raw_indices[t]
            i1 = raw_indices[t + 2]
            i2 = raw_indices[t + 1]
            if i0 == i1 or i1 == i2 or i0 == i2:
                continue
            sec_ccw.extend((i0, i1, i2))
            used_verts.add(i0)
            used_verts.add(i1)
            used_verts.add(i2)
        if sec_ccw:
            section_tri_lists.append((mat_name, role, sec_ccw))
            all_ccw_indices.extend(sec_ccw)

    if not used_verts or not section_tri_lists:
        raise ValueError(f"SkeletalMesh '{sk_exp['object_name']}' produced zero valid triangles.")

    # Compute smooth fallback normals only if any used vertex has a degenerate packed normal
    needs_fallback = any(
        all_pnorm[vi][0] == 0.0 and all_pnorm[vi][1] == 0.0 and all_pnorm[vi][2] == 0.0
        for vi in used_verts
    )
    fallback_normals = _compute_fallback_smooth_normals(all_pos, all_ccw_indices) if needs_fallback else None

    # Compute overall bounding box across all referenced vertices to center cleanly at [0, 0, 0]
    min_x = min_y = min_z = float("inf")
    max_x = max_y = max_z = float("-inf")
    for vi in used_verts:
        px, py, pz = all_pos[vi]
        if px < min_x:
            min_x = px
        if px > max_x:
            max_x = px
        if py < min_y:
            min_y = py
        if py > max_y:
            max_y = py
        if pz < min_z:
            min_z = pz
        if pz > max_z:
            max_z = pz

    cx = 0.5 * (min_x + max_x)
    cy = 0.5 * (min_y + max_y)
    cz = 0.5 * (min_z + max_z)

    max_r2 = 0.0
    for vi in used_verts:
        px, py, pz = all_pos[vi]
        dx, dy, dz = px - cx, py - cy, pz - cz
        r2 = dx * dx + dy * dy + dz * dz
        if r2 > max_r2:
            max_r2 = r2
    radius = round(math.sqrt(max_r2), 3)

    # Compact each section to local 0-based vertex buffers
    out_sections: list[dict] = []
    for mat_name, role, sec_ccw in section_tri_lists:
        global_to_local: dict[int, int] = {}
        local_positions: list[float] = []
        local_normals: list[float] = []
        local_uvs: list[float] = []
        local_uv1s: list[float] = []
        local_indices: list[int] = []

        for g_idx in sec_ccw:
            l_idx = global_to_local.get(g_idx)
            if l_idx is None:
                l_idx = len(global_to_local)
                global_to_local[g_idx] = l_idx

                px, py, pz = all_pos[g_idx]
                local_positions.extend((
                    round(px - cx, 3),
                    round(py - cy, 3),
                    round(pz - cz, 3),
                ))

                nx, ny, nz = all_pnorm[g_idx]
                if nx == 0.0 and ny == 0.0 and nz == 0.0 and fallback_normals is not None:
                    nx, ny, nz = fallback_normals[g_idx]
                local_normals.extend((round(nx, 3), round(ny, 3), round(nz, 3)))

                u, v = all_uv0[g_idx]
                local_uvs.extend((round(u, 4), round(v, 4)))

                u1, v1 = all_uv1[g_idx]
                local_uv1s.extend((round(u1, 4), round(v1, 4)))

            local_indices.append(l_idx)

        out_sections.append({
            "name": mat_name,
            "role": role,
            "positions": local_positions,
            "normals": local_normals,
            "uvs": local_uvs,
            "uv1s": local_uv1s,
            "indices": local_indices,
        })

    # Order sections deterministically: skin first, then glass, chassis, other
    role_order = {"skin": 0, "glass": 1, "chassis": 2, "other": 3}
    out_sections.sort(key=lambda s: (role_order.get(s["role"], 9), s["name"].lower()))

    return {
        "template_id": template_id,
        "body_pkg": body_pkg,
        "mesh_export": sk_exp["object_name"],
        "center": [0.0, 0.0, 0.0],
        "radius": radius,
        "bbox_min": [round(min_x - cx, 3), round(min_y - cy, 3), round(min_z - cz, 3)],
        "bbox_max": [round(max_x - cx, 3), round(max_y - cy, 3), round(max_z - cz, 3)],
        "up_axis": "z",
        "forward_axis": "x",
        "uv_v_origin": "top",
        "handedness": "right",
        "winding": "ccw",
        "sections": out_sections,
    }


def get_car_mesh_data(
    template_id: str,
    pkg_dir: str | Path,
    force_refresh: bool = False,
    preview_car: str | None = None,
) -> dict:
    """
    Return JSON-serializable 3D car body mesh data for `template_id`
    ("octane", "fennec", "dominus", or "universal").

    For "universal", loads `preview_car` (default "octane") and swaps its `uv1s`
    into `uvs` so Universal decals (Use_UV1=1) wrap accurately in WebGL with zero
    shader changes.

    Results are cached strictly in `get_data_dir() / "mesh_cache" / f"{car_id}_v2.json"`.
    """
    raw_tid = (template_id or "").strip().lower()
    is_universal = raw_tid == "universal"
    if is_universal:
        car_id = (preview_car or "octane").strip().lower()
        if car_id not in CAR_BODY_PACKAGES:
            car_id = "octane"
    else:
        car_id = raw_tid

    body_pkg = CAR_BODY_PACKAGES.get(car_id)
    if not body_pkg:
        raise ValueError(
            f"Unsupported car template_id '{template_id}'. Expected one of: {sorted(list(CAR_BODY_PACKAGES) + ['universal'])}"
        )

    cache_path = _get_mesh_cache_path(car_id)
    mesh_data: dict | None = None
    if not force_refresh and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                isinstance(cached, dict)
                and cached.get("template_id") == car_id
                and isinstance(cached.get("sections"), list)
                and len(cached["sections"]) > 0
                and "uv1s" in cached["sections"][0]
            ):
                mesh_data = cached
        except Exception:
            pass

    if mesh_data is None:
        upk_path = _resolve_body_upk_path(body_pkg, pkg_dir)
        mesh_data = _extract_car_mesh_from_upk(car_id, body_pkg, upk_path)

        # Atomic write into %APPDATA%/RLForge/mesh_cache (never inside Rocket League!)
        try:
            tmp_path = cache_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(mesh_data, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp_path, cache_path)
        except Exception:
            pass

    if is_universal:
        uni_sections = []
        for s in mesh_data["sections"]:
            uni_sections.append({
                **s,
                "uvs": s.get("uv1s") or s["uvs"],
            })
        return {
            **mesh_data,
            "template_id": "universal",
            "preview_car": car_id,
            "uv_channel": 1,
            "sections": uni_sections,
        }

    return mesh_data


def _collect_skin_uv_geometry(
    mesh_data: dict,
    canvas_size: int,
    *,
    skip_wrap_seams: bool = False,
) -> tuple[list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]], list[tuple[tuple[float, float], tuple[float, float]]], list[tuple[tuple[float, float], tuple[float, float]]]]:
    """
    Extract skin-section triangles and deduplicated interior/border UV edges scaled to `canvas_size`.
    Border edges (shared by only 1 triangle in UV space) trace crisp UV island outlines.
    """
    skin_sections = [s for s in mesh_data.get("sections", []) if s.get("role") == "skin"]
    if not skin_sections:
        skin_sections = mesh_data.get("sections", [])[:1]

    scale = float(canvas_size - 1)
    triangles: list[tuple[tuple[float, float], tuple[float, float], tuple[float, float]]] = []
    edge_counts: dict[tuple[tuple[int, int], tuple[int, int]], int] = {}
    edge_coords: dict[tuple[tuple[int, int], tuple[int, int]], tuple[tuple[float, float], tuple[float, float]]] = {}

    for sec in skin_sections:
        uvs = sec["uvs"]
        indices = sec["indices"]
        for t in range(0, len(indices) - 2, 3):
            i0, i1, i2 = indices[t], indices[t + 1], indices[t + 2]
            u0, v0 = uvs[i0 * 2], uvs[i0 * 2 + 1]
            u1, v1 = uvs[i1 * 2], uvs[i1 * 2 + 1]
            u2, v2 = uvs[i2 * 2], uvs[i2 * 2 + 1]

            if skip_wrap_seams:
                du = max(abs(u0 - u1), abs(u1 - u2), abs(u2 - u0))
                dv = max(abs(v0 - v1), abs(v1 - v2), abs(v2 - v0))
                if du > 0.45 or dv > 0.45:
                    continue

            p0 = (u0 * scale, v0 * scale)
            p1 = (u1 * scale, v1 * scale)
            p2 = (u2 * scale, v2 * scale)
            triangles.append((p0, p1, p2))

            # Quantize to 0.0005 UV grid to detect shared interior edges vs UV island seams
            q0 = (round(u0 * 2000), round(v0 * 2000))
            q1 = (round(u1 * 2000), round(v1 * 2000))
            q2 = (round(u2 * 2000), round(v2 * 2000))

            for (qa, qb, pa, pb) in ((q0, q1, p0, p1), (q1, q2, p1, p2), (q2, q0, p2, p0)):
                if qa == qb:
                    continue
                key = (qa, qb) if qa < qb else (qb, qa)
                edge_counts[key] = edge_counts.get(key, 0) + 1
                if key not in edge_coords:
                    edge_coords[key] = (pa, pb)

    interior_edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    border_edges: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for key, cnt in edge_counts.items():
        seg = edge_coords[key]
        if cnt == 1:
            border_edges.append(seg)
        else:
            interior_edges.append(seg)

    return triangles, interior_edges, border_edges


def render_uv_wireframe_image(
    template_id: str,
    pkg_dir: str | Path,
    size: int = 1024,
    style: str = "wireframe",
    preview_car: str | None = None,
) -> Image.Image:
    """
    Render a crisp anti-aliased RGBA UV wireframe guide from the real extracted "skin"
    mesh triangles (2x supersampled and LANCZOS downsampled to `size`).

    Styles:
      - "wireframe": transparent background, subtle dark veil outside UV islands,
        soft translucent cyan fill inside islands, crisp cyan triangle wireframe
        + luminous cyan-white island borders.
      - "uv_blueprint": deep CAD blueprint background with engineering grid +
        subtle stock diffuse/curvature tint inside UV islands + crisp cyan wireframe.
    """
    out_size = max(256, min(2048, int(size)))
    ss_size = out_size * 2
    mode = (style or "wireframe").strip().lower()
    is_uni = (template_id or "").strip().lower() == "universal"

    mesh_data = get_car_mesh_data(template_id, pkg_dir, preview_car=preview_car)
    triangles, interior_edges, border_edges = _collect_skin_uv_geometry(
        mesh_data, ss_size, skip_wrap_seams=is_uni
    )

    # 1. Rasterize binary UV island coverage mask at 2x resolution
    island_mask = Image.new("L", (ss_size, ss_size), 0)
    mask_draw = ImageDraw.Draw(island_mask)
    for tri in triangles:
        mask_draw.polygon(tri, fill=255)

    if mode == "uv_blueprint":
        # Deep studio blueprint background + crisp engineering UV grid
        canvas = Image.new("RGBA", (ss_size, ss_size), (7, 13, 26, 255))
        grid_draw = ImageDraw.Draw(canvas, "RGBA")
        # Minor 1/16 grid
        for step in range(1, 16):
            pos = int(round(step * ss_size / 16.0))
            is_major = (step % 4 == 0)
            col = (42, 118, 175, 78) if is_major else (26, 72, 118, 40)
            w = 2 if is_major else 1
            grid_draw.line([(pos, 0), (pos, ss_size)], fill=col, width=w)
            grid_draw.line([(0, pos), (ss_size, pos)], fill=col, width=w)

        # Subtle real stock diffuse/curvature tint clipped strictly inside UV islands
        try:
            from core.decal_injector import extract_template_uv_image

            diff = extract_template_uv_image(template_id, pkg_dir, kind="diffuse", out_size=out_size).convert("RGB")
            diff_gray = ImageEnhance.Color(diff).enhance(0.28)
            diff_gray = ImageEnhance.Contrast(diff_gray).enhance(1.15)
            # Cool cyan-slate blueprint tint
            r, g, b = diff_gray.split()
            tinted = Image.merge(
                "RGB",
                (
                    r.point(lambda v: int(v * 0.35 + 10)),
                    g.point(lambda v: int(v * 0.62 + 18)),
                    b.point(lambda v: int(v * 0.85 + 28)),
                ),
            ).resize((ss_size, ss_size), Image.Resampling.BILINEAR)
            tinted_rgba = tinted.convert("RGBA")
            tinted_alpha = island_mask.point(lambda v: 135 if v > 0 else 0)
            tinted_rgba.putalpha(tinted_alpha)
            canvas = Image.alpha_composite(canvas, tinted_rgba)
        except Exception:
            # Graceful fallback: soft blueprint cyan fill inside islands
            fill_layer = Image.new("RGBA", (ss_size, ss_size), (14, 62, 102, 255))
            fill_layer.putalpha(island_mask.point(lambda v: 95 if v > 0 else 0))
            canvas = Image.alpha_composite(canvas, fill_layer)

        interior_col = (56, 212, 255, 145)
        border_col = (185, 248, 255, 240)
    else:
        # Transparent overlay mode ("wireframe")
        canvas = Image.new("RGBA", (ss_size, ss_size), (0, 0, 0, 0))

        # Subtle dark veil OUTSIDE UV islands so users see what falls off the car
        outside_mask = ImageChops.invert(island_mask)
        veil_layer = Image.new("RGBA", (ss_size, ss_size), (4, 8, 18, 255))
        veil_layer.putalpha(outside_mask.point(lambda v: 122 if v > 0 else 0))
        canvas = Image.alpha_composite(canvas, veil_layer)

        # Very soft translucent cyan tint INSIDE UV islands
        inside_layer = Image.new("RGBA", (ss_size, ss_size), (0, 200, 255, 255))
        inside_layer.putalpha(island_mask.point(lambda v: 26 if v > 0 else 0))
        canvas = Image.alpha_composite(canvas, inside_layer)

        interior_col = (48, 224, 255, 150)
        border_col = (210, 252, 255, 245)

    # 2. Draw crisp deduplicated interior triangle edges + bright UV island seam borders
    wire_layer = Image.new("RGBA", (ss_size, ss_size), (0, 0, 0, 0))
    wire_draw = ImageDraw.Draw(wire_layer, "RGBA")

    line_w_interior = max(1, ss_size // 1600)
    line_w_border = max(2, ss_size // 700)

    for p0, p1 in interior_edges:
        wire_draw.line([p0, p1], fill=interior_col, width=line_w_interior)

    for p0, p1 in border_edges:
        wire_draw.line([p0, p1], fill=border_col, width=line_w_border)

    canvas = Image.alpha_composite(canvas, wire_layer)
    return canvas.resize((out_size, out_size), Image.Resampling.LANCZOS)
