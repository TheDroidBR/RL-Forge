"""
Inline Custom Decal Injector for Rocket League (AlphaConsole-style, zero .tfc / zero mods/).

Replaces the diffuse (and optionally mask) UTexture2D exports inside an Esports decal
template UPK (e.g. skin_octane_bds_home_SF.upk, Skin_Grain_BDS_Home_SF.upk,
skin_musclecar_bds_home_SF.upk) with inline uncompressed PF_A8R8G8B8 mip data, matching
Psyonix's own inline texture layout (e.g. skin_octane_alpine_esports_SF.upk).

Because the new texture blobs are appended at the end of the uncompressed payload and only
their own export table SerialSize/SerialOffset entries are updated, every other export
keeps its exact original offset and no external .tfc file is created or modified.
"""

from __future__ import annotations

import io
import os
import shutil
import struct
import tempfile
import zlib
from pathlib import Path
from typing import Callable, Iterable

from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from PIL import Image, ImageFilter

from core.upk import (
    DEFAULT_AES_KEY_BYTES,
    UPK_MAGIC,
    _get_name_indices,
    _parse_full_header,
    resolve_aes_key_bytes,
)

# Registry of verified Esports home decal templates sharing the exact same
# `1_Diffuse_Skin` (*_D) + `2_Diffuse_Skin_Mask` (*_RGB) shader layout.
CUSTOM_DECAL_TEMPLATES: dict[str, dict] = {
    "octane": {
        "id": "octane",
        "label": "Octane",
        "template_pkg": "skin_octane_bds_home",
        "default_target_pkg": "Skin_Octane_Stripes",
        "diffuse_export": "skin_octane_BDS_home_D",
        "mask_export": "skin_octane_BDS_home_RGB",
        "match_tokens": ("octane",),
        "exclude_tokens": ("zsr", "twin", "gtr", "hioctane"),
    },
    "fennec": {
        "id": "fennec",
        "label": "Fennec",
        "template_pkg": "skin_grain_bds_home",
        "default_target_pkg": "skin_grain_stripes",
        "diffuse_export": "skin_grain_BDS_Home_D",
        "mask_export": "skin_grain_BDS_Home_RGB",
        "match_tokens": ("skin_grain", "fennec", "body_grain"),
        "exclude_tokens": ("omber", "rx", "zr", "migraine"),
    },
    "dominus": {
        "id": "dominus",
        "label": "Dominus",
        "template_pkg": "skin_musclecar_bds_home",
        "default_target_pkg": "Skin_MuscleCar_Stripes",
        "diffuse_export": "skin_musclecar_BDS_Home_D",
        "mask_export": "skin_musclecar_BDS_Home_RGB",
        "match_tokens": ("skin_musclecar", "dominus", "musclecar"),
        "exclude_tokens": ("gt",),
    },
    "universal": {
        "id": "universal",
        "label": "Universal (Todos os Carros)",
        "template_pkg": "skin_autostreettiger",
        "logo_template_pkg": "skin_autonrg_01",
        "default_target_pkg": "Skin_Octane_Stripes",
        "diffuse_export": "Skin_AutoStreetTiger_D",
        "mask_export": "Skin_autoStreetTiger_RGB",
        "logo_diffuse_export": "skin_autoNRG_01_BG",
        "logo_mask_export": None,
        "logo_export": "skin_autoNRG_01_Logo",
        "logo_mic_name": "MIC_skin_autoNRG_01",
        "logo_template_candidates": (
            {
                "pkg": "skin_autonrg_01",
                "diffuse": "skin_autoNRG_01_BG",
                "mask": None,
                "logo": "skin_autoNRG_01_Logo",
                "mic": "MIC_skin_autoNRG_01",
            },
            {
                "pkg": "skin_autofalcons_01",
                "diffuse": "skin_autofalcons_01_BG",
                "mask": None,
                "logo": "skin_Autofalcons_logo",
                "mic": "MIC_skin_autofalcons_01",
            },
            {
                "pkg": "skin_autonip_01",
                "diffuse": "Skin_autoNip_01_BG",
                "mask": None,
                "logo": "Skin_AutoNip_01_Logo",
                "mic": "MIC_Skin_autoNip_01",
            },
            {
                "pkg": "skin_autotwistedminds_01",
                "diffuse": "skin_autotwistedminds_01_BG",
                "mask": None,
                "logo": "skin_autotwistedminds_01_Logo",
                "mic": "MIC_skin_autotwistedminds_01",
            },
            {
                "pkg": "skin_autounifut_01",
                "diffuse": "skin_autounifut_01_BG",
                "mask": None,
                "logo": "skin_autounifut_01_Logo",
                "mic": "MIC_skin_autounifut_01",
            },
            {
                "pkg": "skin_autosplittone",
                "diffuse": "Skin_AutoSplitTone_D",
                "mask": "Skin_AutoSplitTone_RGB",
                "logo": "Skin_AutoSplitTone_Logo",
                "mic": "Body_Paintable_Diffuse_Emissive_Mat_INST",
            },
        ),
        "match_tokens": (),
        "exclude_tokens": (),
    },
}

MASK_FINISH_PRESETS: dict[str, tuple[int, int, int]] = {
    "matte": (0, 0, 255),      # Standard painted diffuse (verified in-game, clean)
    "metallic": (0, 255, 0),   # Gloss/metallic highlight mask channel
}


def _parse_summary(buf: bytes | bytearray) -> dict:
    folder_len = struct.unpack_from("<i", buf, 12)[0]
    folder_bytes = folder_len if folder_len > 0 else -folder_len * 2
    pos = 16 + folder_bytes
    pkg_flags = struct.unpack_from("<I", buf, pos)[0]
    pos += 4
    name_cnt, name_off, exp_cnt, exp_off, imp_cnt, imp_off, dep_off = struct.unpack_from("<iiiiiii", buf, pos)
    return {
        "total_hdr_size": struct.unpack_from("<i", buf, 8)[0],
        "pkg_flags": pkg_flags,
        "name_cnt": name_cnt,
        "name_off": name_off,
        "exp_cnt": exp_cnt,
        "exp_off": exp_off,
        "imp_cnt": imp_cnt,
        "imp_off": imp_off,
        "dep_off": dep_off,
    }


def _detect_chunk_stride(dec_hdr: bytes | bytearray, rel_dep: int, num_chunks: int) -> int:
    stride = 24
    if num_chunks > 1 and rel_dep + 4 + 36 <= len(dec_hdr):
        u0, us0, _, _ = struct.unpack_from("<QiQi", dec_hdr, rel_dep + 4)
        u1_36 = struct.unpack_from("<Q", dec_hdr, rel_dep + 4 + 36)[0]
        u1_24 = struct.unpack_from("<Q", dec_hdr, rel_dep + 4 + 24)[0]
        if u1_36 == (u0 + us0) or (u1_36 > 0 and u1_24 == 0):
            stride = 36
    return stride


def _decompress_package_parts(raw: bytes, key: bytes) -> tuple[dict, bytearray, bytearray, int, int, list[tuple[int, int, int, int]]]:
    """
    Decrypt header and decompress all SeekFree chunks of an UPK.
    Returns (summary, dec_hdr, all_payload, u0, stride, chunks).
    `dec_hdr` corresponds to raw[name_off : total_hdr_size] (decrypted, unpadded).
    `all_payload` corresponds to virtual uncompressed offsets [u0 .. u0 + len(all_payload)].
    """
    if len(raw) < 128 or struct.unpack_from("<I", raw, 0)[0] != UPK_MAGIC:
        raise ValueError("Invalid UPK magic header.")

    hdr_info = _parse_full_header(raw)
    name_off = struct.unpack_from("<i", raw, hdr_info["name_offset_off"])[0]
    total_hdr = struct.unpack_from("<i", raw, hdr_info["total_header_size_off"])[0]
    dep_off = struct.unpack_from("<i", raw, hdr_info["depends_offset_off"])[0]

    enc_len = total_hdr - name_off
    aligned = (enc_len + 15) & ~15
    cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    dec_hdr = bytearray(cipher.decryptor().update(raw[name_off : name_off + aligned]))[:enc_len]

    rel_dep = dep_off - name_off
    num_chunks = struct.unpack_from("<i", dec_hdr, rel_dep)[0]
    if num_chunks <= 0 or num_chunks > 200:
        raise ValueError(f"Unsupported SeekFree chunk count: {num_chunks}")

    stride = _detect_chunk_stride(dec_hdr, rel_dep, num_chunks)
    chunks: list[tuple[int, int, int, int]] = []
    all_payload = bytearray()

    for i in range(num_chunks):
        uo, us, co, cs = struct.unpack_from("<QiQi", dec_hdr, rel_dep + 4 + i * stride)
        chunks.append((uo, us, co, cs))
        magic, bsz, _, utot = struct.unpack_from("<IIII", raw, co)
        if magic != UPK_MAGIC or bsz <= 0:
            raise ValueError(f"Invalid compression block magic in chunk {i}.")
        nsub = (utot + bsz - 1) // bsz
        sub_off = co + 16
        subs = [struct.unpack_from("<II", raw, sub_off + s * 8) for s in range(nsub)]
        doff = sub_off + nsub * 8
        for csz, usz in subs:
            chunk_bytes = zlib.decompress(raw[doff : doff + csz])
            if len(chunk_bytes) != usz:
                raise ValueError(f"Chunk {i} sub-block decompressed size mismatch.")
            all_payload.extend(chunk_bytes)
            doff += csz

    u0 = chunks[0][0]
    full_dec = bytes(raw[:name_off]) + bytes(dec_hdr) + bytes(all_payload)
    summary = _parse_summary(full_dec)
    return summary, dec_hdr, all_payload, u0, stride, chunks


def _build_name_map(full_dec: bytes) -> tuple[list[str], dict[str, int]]:
    _, names = _get_name_indices(full_dec)
    return names, {n.lower(): i for i, n in enumerate(names)}


def _parse_imports_and_exports(full_dec: bytes, summary: dict, names: list[str]) -> tuple[list[dict], list[dict]]:
    imports: list[dict] = []
    for i in range(summary["imp_cnt"]):
        p = summary["imp_off"] + i * 28
        cp_i, cp_n, cn_i, cn_n, outer, on_i, on_n = struct.unpack_from("<iiiiiii", full_dec, p)
        imports.append({
            "idx": i,
            "class_name": names[cn_i],
            "object_name": names[on_i],
            "outer": outer,
        })

    exports: list[dict] = []
    for i in range(summary["exp_cnt"]):
        p = summary["exp_off"] + i * 72
        cls_i, sup_i, outer_i, on_i, on_n, arch_i, fl_lo, fl_hi, ser_sz, ser_off = struct.unpack_from(
            "<iiiiiiiiii", full_dec, p
        )
        cls_name = imports[-cls_i - 1]["object_name"] if cls_i < 0 else (f"Exp({cls_i})" if cls_i > 0 else "Class")
        exports.append({
            "idx": i,
            "class_name": cls_name,
            "object_name": names[on_i],
            "object_num": on_n,
            "serial_size": ser_sz,
            "serial_offset": ser_off,
            "entry_off": p,
        })
    return imports, exports


def _pack_int_prop(name_map: dict[str, int], prop_name: str, value: int) -> bytes:
    ni = name_map[prop_name.lower()]
    ti = name_map["intproperty"]
    return struct.pack("<iiiiiii", ni, 0, ti, 0, 4, 0, value)


def _pack_bool_prop(name_map: dict[str, int], prop_name: str, value: bool) -> bytes:
    ni = name_map[prop_name.lower()]
    ti = name_map["boolproperty"]
    return struct.pack("<iiiiiiB", ni, 0, ti, 0, 0, 0, 1 if value else 0)


def _pack_byte_enum_prop(name_map: dict[str, int], prop_name: str, enum_type: str, enum_val: str) -> bytes:
    ni = name_map[prop_name.lower()]
    ti = name_map["byteproperty"]
    ei = name_map[enum_type.lower()]
    vi = name_map[enum_val.lower()]
    return struct.pack("<iiiiiiiiii", ni, 0, ti, 0, 8, 0, ei, 0, vi, 0)


def _pack_none_term(name_map: dict[str, int]) -> bytes:
    return struct.pack("<ii", name_map["none"], 0)


def _image_to_bgra(img: Image.Image, target_size: tuple[int, int] | None = None) -> tuple[bytes, int, int]:
    rgba = img.convert("RGBA")
    if target_size is not None and rgba.size != target_size:
        rgba = rgba.resize(target_size, Image.Resampling.LANCZOS)
    w, h = rgba.size
    # Convert RGBA -> BGRA bytes for UE3 PF_A8R8G8B8 (little-endian B, G, R, A)
    r, g, b, a = rgba.split()
    bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()
    return bgra, w, h


def build_inline_texture2d_blob(
    bgra_bytes: bytes,
    width: int,
    height: int,
    name_map: dict[str, int],
    orig_blob: bytes,
    *,
    srgb: bool = True,
    is_ui: bool = False,
) -> bytes:
    """
    Build a UE3 UTexture2D serialized export using a single inline PF_A8R8G8B8 mip
    (flags=0x010000), matching Psyonix's native inline texture format.
    Preserves the original export's trailing 52 bytes (GUID + footer flags).
    """
    expected = width * height * 4
    if len(bgra_bytes) != expected:
        raise ValueError(f"BGRA payload size mismatch: got {len(bgra_bytes)}, expected {expected}")
    if len(orig_blob) < 52:
        raise ValueError("Original Texture2D blob too short to extract 52-byte footer.")

    out = bytearray()
    # NetIndex (-1)
    out.extend(struct.pack("<i", -1))

    # TaggedProperties
    out.extend(_pack_int_prop(name_map, "SizeX", width))
    out.extend(_pack_int_prop(name_map, "SizeY", height))
    out.extend(_pack_int_prop(name_map, "OriginalSizeX", width))
    out.extend(_pack_int_prop(name_map, "OriginalSizeY", height))
    out.extend(_pack_byte_enum_prop(name_map, "Format", "EPixelFormat", "PF_A8R8G8B8"))
    if "bissourceartuncompressed" in name_map:
        out.extend(_pack_bool_prop(name_map, "bIsSourceArtUncompressed", True))
    if not srgb and "srgb" in name_map:
        out.extend(_pack_bool_prop(name_map, "SRGB", False))
    if "compressionnone" in name_map:
        out.extend(_pack_bool_prop(name_map, "CompressionNone", True))
    if "neverstream" in name_map:
        out.extend(_pack_bool_prop(name_map, "NeverStream", True))
    if is_ui and "lodgroup" in name_map and "texturegroup" in name_map and "texturegroup_ui" in name_map:
        out.extend(_pack_byte_enum_prop(name_map, "LODGroup", "TextureGroup", "TEXTUREGROUP_UI"))
    elif "mipgensettings" in name_map and "texturemipgensettings" in name_map and "tmgs_nomipmaps" in name_map:
        out.extend(_pack_byte_enum_prop(name_map, "MipGenSettings", "TextureMipGenSettings", "TMGS_NoMipmaps"))
    out.extend(_pack_none_term(name_map))

    # SourceArt (empty inline bulk data)
    out.extend(struct.pack("<iii", 0x00010000, 0, 0))

    # Mips (count = 1, inline PF_A8R8G8B8 with no 8-byte OffsetInFile)
    out.extend(struct.pack("<i", 1))
    out.extend(struct.pack("<iii", 0x00010000, len(bgra_bytes), len(bgra_bytes)))
    out.extend(bgra_bytes)
    out.extend(struct.pack("<ii", width, height))

    # Preserve original 52-byte trailing TextureFileGuid + footer
    out.extend(orig_blob[-52:])
    return bytes(out)


def _find_texture_export(exports: list[dict], target_names: Iterable[str]) -> dict | None:
    targets = [t.lower() for t in target_names]
    for e in exports:
        if e["class_name"].lower() != "texture2d":
            continue
        nl = e["object_name"].lower()
        if any(nl == t for t in targets):
            return e
    for e in exports:
        if e["class_name"].lower() != "texture2d":
            continue
        nl = e["object_name"].lower()
        if any(nl.endswith(t) for t in targets):
            return e
    return None


def _repack_single_chunk(
    prefix: bytes,
    dec_hdr: bytearray,
    payload: bytearray,
    summary: dict,
    key: bytes,
) -> bytes:
    """
    Repack decrypted header + payload into a single SeekFree compressed chunk and encrypt
    the header with AES-256-ECB (preserving Psyonix's unencrypted partial tail if any).
    """
    name_off = summary["name_off"]
    total_hdr = summary["total_hdr_size"]
    dep_off = summary["dep_off"]
    rel_dep = dep_off - name_off

    block_size = 131072
    subs: list[tuple[bytes, int]] = []
    for off in range(0, len(payload), block_size):
        raw_sub = bytes(payload[off : off + block_size])
        subs.append((zlib.compress(raw_sub, level=9), len(raw_sub)))

    total_comp = sum(len(c) for c, _ in subs)
    comp_chunk = bytearray(struct.pack("<IIII", UPK_MAGIC, block_size, total_comp, len(payload)))
    for c_sub, raw_len in subs:
        comp_chunk.extend(struct.pack("<II", len(c_sub), raw_len))
    for c_sub, _ in subs:
        comp_chunk.extend(c_sub)

    # Write 1-chunk SeekFree table; zero stale extra entries safely up to end of chunk table region
    struct.pack_into("<i", dec_hdr, rel_dep, 1)
    # Use total_hdr as virtual uncompressed start to match native_compress_and_encrypt_upk convention
    struct.pack_into("<QiQi", dec_hdr, rel_dep + 4, total_hdr, len(payload), total_hdr, len(comp_chunk))
    # Clear bytes following entry 0 up to 144B or end of dec_hdr (only within old chunk table bounds)
    # NOTE: Do NOT zero beyond actual chunk table! Compute old chunk table end carefully in caller.

    hdr_len = len(dec_hdr)
    full_blocks = (hdr_len // 16) * 16
    cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    enc_full = cipher.encryptor().update(bytes(dec_hdr[:full_blocks])) if full_blocks > 0 else b""

    out = bytearray(prefix)
    out.extend(enc_full)
    if hdr_len > full_blocks:
        out.extend(dec_hdr[full_blocks:hdr_len])
    out.extend(comp_chunk)
    return bytes(out)


def _repack_preserve_chunks(
    raw: bytes,
    dec_hdr: bytearray,
    payload: bytearray,
    summary: dict,
    chunks: list[tuple[int, int, int, int]],
    stride: int,
    key: bytes,
    original_payload_len: int,
) -> bytes:
    """
    Preserve the exact multi-chunk structure of the template UPK: chunks 0..N-2 stay
    byte-for-byte identical, and only the last chunk (which contains the appended inline
    texture blobs) is recompressed. Zero risk of overflowing the header chunk table.
    """
    name_off = summary["name_off"]
    dep_off = summary["dep_off"]
    rel_dep = dep_off - name_off
    num_chunks = len(chunks)
    last_idx = num_chunks - 1
    last_uo, last_us, last_co, _ = chunks[last_idx]
    u0 = chunks[0][0]

    appended_len = len(payload) - original_payload_len
    new_last_us = last_us + appended_len
    last_rel_start = last_uo - u0
    last_raw = bytes(payload[last_rel_start:])
    if len(last_raw) != new_last_us:
        raise ValueError(f"Last chunk size mismatch: {len(last_raw)} != {new_last_us}")

    block_size = 131072
    subs: list[tuple[bytes, int]] = []
    for off in range(0, len(last_raw), block_size):
        slc = last_raw[off : off + block_size]
        subs.append((zlib.compress(slc, level=9), len(slc)))

    total_comp = sum(len(c) for c, _ in subs)
    last_comp = bytearray(struct.pack("<IIII", UPK_MAGIC, block_size, total_comp, len(last_raw)))
    for c_sub, raw_len in subs:
        last_comp.extend(struct.pack("<II", len(c_sub), raw_len))
    for c_sub, _ in subs:
        last_comp.extend(c_sub)

    entry_pos = rel_dep + 4 + last_idx * stride
    if stride == 36:
        struct.pack_into("<QiQi12s", dec_hdr, entry_pos, last_uo, new_last_us, last_co, len(last_comp), b"\x00" * 12)
    else:
        struct.pack_into("<QiQi", dec_hdr, entry_pos, last_uo, new_last_us, last_co, len(last_comp))

    hdr_len = len(dec_hdr)
    full_blocks = (hdr_len // 16) * 16
    cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    enc_full = cipher.encryptor().update(bytes(dec_hdr[:full_blocks])) if full_blocks > 0 else b""

    out = bytearray(raw[:name_off])
    out.extend(enc_full)
    if hdr_len > full_blocks:
        out.extend(dec_hdr[full_blocks:hdr_len])
    # Copy compressed chunks 0..N-2 verbatim
    total_hdr = summary["total_hdr_size"]
    out.extend(raw[total_hdr:last_co])
    out.extend(last_comp)
    return bytes(out)


def inject_custom_decal_into_template(
    template_upk_path: str | Path,
    diffuse_image_path: str | Path,
    out_upk_path: str | Path,
    *,
    mask_image_path: str | Path | None = None,
    diffuse_export_names: Iterable[str] | None = None,
    mask_export_names: Iterable[str] | None = None,
    logo_image_path: str | Path | None = None,
    logo_export_names: Iterable[str] | None = None,
    diffuse_size: tuple[int, int] = (2048, 2048),
    mask_size: tuple[int, int] = (512, 512),
    logo_size: tuple[int, int] = (512, 512),
    solid_mask_rgb: tuple[int, int, int] = (0, 0, 255),
    aes_key: str | None = None,
) -> dict:
    """
    Create a modified copy of an Esports or Universal decal template UPK with custom inline
    PF_A8R8G8B8 diffuse (and optionally mask / TrimSheet logo) textures. Zero .tfc files
    are created or modified.
    """
    key = resolve_aes_key_bytes(aes_key) if aes_key else DEFAULT_AES_KEY_BYTES
    raw = Path(template_upk_path).read_bytes()
    summary, dec_hdr, payload, u0, stride, chunks = _decompress_package_parts(raw, key)
    orig_payload_len = len(payload)

    name_off = summary["name_off"]
    full_dec = bytes(raw[:name_off]) + bytes(dec_hdr) + bytes(payload)
    names, name_map = _build_name_map(full_dec)
    _, exports = _parse_imports_and_exports(full_dec, summary, names)

    # Locate diffuse texture (*_D)
    diff_candidates = list(diffuse_export_names) if diffuse_export_names else [
        "skin_octane_bds_home_d",
        "skin_grain_bds_home_d",
        "skin_musclecar_bds_home_d",
        "skin_autostreettiger_d",
        "skin_autosplittone_d",
    ]
    diff_exp = _find_texture_export(exports, diff_candidates)
    if diff_exp is None:
        diff_exp = next(
            (e for e in exports if e["class_name"].lower() == "texture2d" and e["object_name"].lower().endswith("_d")),
            None,
        )
    if diff_exp is None:
        raise ValueError(f"Could not locate diffuse Texture2D (*_D) export in {Path(template_upk_path).name}")

    # Locate mask texture (*_RGB) — skip if caller explicitly passed an empty iterable
    mask_exp = None
    if mask_export_names is None:
        mask_candidates = [
            "skin_octane_bds_home_rgb",
            "skin_grain_bds_home_rgb",
            "skin_musclecar_bds_home_rgb",
            "skin_autosplittone_rgb",
        ]
        mask_exp = _find_texture_export(exports, mask_candidates)
        if mask_exp is None:
            mask_exp = next(
                (
                    e for e in exports
                    if e["class_name"].lower() == "texture2d"
                    and e["object_name"].lower().endswith("_rgb")
                    and "flames" not in e["object_name"].lower()
                ),
                None,
            )
    else:
        mc = list(mask_export_names)
        if mc:
            mask_exp = _find_texture_export(exports, mc)

    # Build diffuse inline blob
    diff_img = Image.open(diffuse_image_path)
    diff_bgra, dw, dh = _image_to_bgra(diff_img, diffuse_size)
    diff_orig_rel = diff_exp["serial_offset"] - u0
    diff_orig_blob = bytes(payload[diff_orig_rel : diff_orig_rel + diff_exp["serial_size"]])
    diff_new_blob = build_inline_texture2d_blob(
        diff_bgra, dw, dh, name_map, diff_orig_blob, srgb=True
    )

    new_diff_off = u0 + len(payload)
    payload.extend(diff_new_blob)
    rel_exp_entry = diff_exp["entry_off"] - name_off
    struct.pack_into("<ii", dec_hdr, rel_exp_entry + 32, len(diff_new_blob), new_diff_off)

    result = {
        "diffuse_export": diff_exp["object_name"],
        "diffuse_size": (dw, dh),
        "diffuse_blob_bytes": len(diff_new_blob),
        "mask_export": None,
        "mask_size": None,
        "logo_export": None,
        "logo_size": None,
    }

    # Build mask inline blob (either from provided image or solid base paint mask)
    if mask_exp is not None:
        if mask_image_path is not None:
            m_img = Image.open(mask_image_path)
            m_bgra, mw, mh = _image_to_bgra(m_img, mask_size)
        else:
            m_img = Image.new("RGBA", mask_size, (solid_mask_rgb[0], solid_mask_rgb[1], solid_mask_rgb[2], 255))
            m_bgra, mw, mh = _image_to_bgra(m_img, None)
        mask_orig_rel = mask_exp["serial_offset"] - u0
        mask_orig_blob = bytes(payload[mask_orig_rel : mask_orig_rel + mask_exp["serial_size"]])
        mask_new_blob = build_inline_texture2d_blob(
            m_bgra, mw, mh, name_map, mask_orig_blob, srgb=False
        )
        new_mask_off = u0 + len(payload)
        payload.extend(mask_new_blob)
        rel_mask_entry = mask_exp["entry_off"] - name_off
        struct.pack_into("<ii", dec_hdr, rel_mask_entry + 32, len(mask_new_blob), new_mask_off)
        result["mask_export"] = mask_exp["object_name"]
        result["mask_size"] = (mw, mh)
        result["mask_blob_bytes"] = len(mask_new_blob)

    # Build optional TrimSheet logo inline blob (for Auto-Universal templates like skin_autosplittone)
    if logo_export_names:
        logo_exp = _find_texture_export(exports, logo_export_names)
        if logo_exp is not None:
            if logo_image_path is not None:
                l_img = Image.open(logo_image_path)
                l_bgra, lw, lh = _image_to_bgra(l_img, logo_size)
            else:
                l_img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
                l_bgra, lw, lh = _image_to_bgra(l_img, None)
            logo_orig_rel = logo_exp["serial_offset"] - u0
            logo_orig_blob = bytes(payload[logo_orig_rel : logo_orig_rel + logo_exp["serial_size"]])
            logo_new_blob = build_inline_texture2d_blob(
                l_bgra, lw, lh, name_map, logo_orig_blob, srgb=True
            )
            new_logo_off = u0 + len(payload)
            payload.extend(logo_new_blob)
            rel_logo_entry = logo_exp["entry_off"] - name_off
            struct.pack_into("<ii", dec_hdr, rel_logo_entry + 32, len(logo_new_blob), new_logo_off)
            result["logo_export"] = logo_exp["object_name"]
            result["logo_size"] = (lw, lh)
            result["logo_blob_bytes"] = len(logo_new_blob)

    repacked = _repack_preserve_chunks(
        raw, dec_hdr, payload, summary, chunks, stride, key, orig_payload_len
    )
    out_p = Path(out_upk_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(repacked)
    result["out_path"] = str(out_p)
    result["out_size"] = len(repacked)
    return result


def inject_custom_thumbnail_upk(
    orig_thumb_upk_path: str | Path,
    image_path: str | Path,
    out_upk_path: str | Path,
    *,
    aes_key: str | None = None,
) -> dict:
    """
    Replace the inline 256x256 PF_A8R8G8B8 pixel payload of a decal's _T_SF.upk thumbnail
    in-place (same exact uncompressed size, zero offset shifts).
    """
    key = resolve_aes_key_bytes(aes_key) if aes_key else DEFAULT_AES_KEY_BYTES
    raw = Path(orig_thumb_upk_path).read_bytes()
    summary, dec_hdr, payload, u0, stride, chunks = _decompress_package_parts(raw, key)
    orig_payload_len = len(payload)

    name_off = summary["name_off"]
    full_dec = bytes(raw[:name_off]) + bytes(dec_hdr) + bytes(payload)
    names, _ = _build_name_map(full_dec)
    _, exports = _parse_imports_and_exports(full_dec, summary, names)

    tex_exp = next((e for e in exports if e["class_name"].lower() == "texture2d"), None)
    if tex_exp is None:
        raise ValueError(f"No Texture2D export found in thumbnail {Path(orig_thumb_upk_path).name}")

    rel_off = tex_exp["serial_offset"] - u0
    blob = payload[rel_off : rel_off + tex_exp["serial_size"]]
    # Find tail (w, h, 52B footer) -> inline mip data sits at len(blob) - 60 - expected_len
    w, h = struct.unpack_from("<ii", blob, len(blob) - 60)
    if w <= 0 or h <= 0 or w > 1024 or h > 1024:
        raise ValueError(f"Unexpected thumbnail dimensions: {w}x{h}")
    expected_len = w * h * 4
    data_start = len(blob) - 60 - expected_len
    if data_start < 16:
        raise ValueError("Thumbnail blob does not appear to hold inline PF_A8R8G8B8 pixels.")
    mf, mcnt, mdisk = struct.unpack_from("<iii", blob, data_start - 12)
    if mf != 0x00010000 or mcnt != expected_len or mdisk != expected_len:
        raise ValueError(f"Unexpected thumbnail mip header: flags=0x{mf:X}, cnt={mcnt}, disk={mdisk}")

    img = Image.open(image_path)
    bgra, _, _ = _image_to_bgra(img, (w, h))
    payload[rel_off + data_start : rel_off + data_start + expected_len] = bgra

    repacked = _repack_preserve_chunks(
        raw, dec_hdr, payload, summary, chunks, stride, key, orig_payload_len
    )
    out_p = Path(out_upk_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_bytes(repacked)
    return {"thumb_export": tex_exp["object_name"], "size": (w, h), "out_size": len(repacked)}


def _read_tfc_compressed_mip(tfc_path: Path, offset: int, disk_sz: int, uncomp_sz: int) -> bytes:
    """Read and decompress a single zlib-compressed UE3 TFC mip block."""
    with open(tfc_path, "rb") as f:
        f.seek(offset)
        raw = f.read(disk_sz)
    if len(raw) < 16:
        raise ValueError(f"Truncated TFC mip block in {tfc_path.name}")
    magic, bsz, _ctot, utot = struct.unpack_from("<IIII", raw, 0)
    if magic != UPK_MAGIC:
        raise ValueError(f"Unexpected TFC magic 0x{magic:X} in {tfc_path.name}")
    nsub = (utot + bsz - 1) // bsz
    subs = [struct.unpack_from("<II", raw, 16 + s * 8) for s in range(nsub)]
    doff = 16 + nsub * 8
    out = bytearray()
    for csz, usz in subs:
        chunk = zlib.decompress(raw[doff : doff + csz])
        if len(chunk) != usz:
            raise ValueError(f"TFC sub-block size mismatch: {len(chunk)} != {usz}")
        out.extend(chunk)
        doff += csz
    if len(out) != uncomp_sz:
        raise ValueError(f"TFC mip size mismatch: {len(out)} != {uncomp_sz}")
    return bytes(out)


def _decode_dxt_to_pil(dxt_bytes: bytes, width: int, height: int, fourcc: bytes) -> Image.Image:
    """Decode raw DXT1/DXT5 bytes via Pillow's native DDS reader."""
    hdr = b"DDS " + struct.pack("<IIIIIII44s", 124, 0x00081007, height, width, len(dxt_bytes), 0, 1, b"\x00" * 44)
    pf = struct.pack("<II4sIIIII", 32, 0x4, fourcc, 0, 0, 0, 0, 0)
    tail = struct.pack("<IIIII", 0x1000, 0, 0, 0, 0)
    return Image.open(io.BytesIO(hdr + pf + tail + dxt_bytes)).convert("RGBA")


def _extract_texture_from_template(
    template_upk_path: Path,
    pkg_dir: Path,
    export_name: str,
) -> Image.Image:
    """Extract the top mip of a Texture2D export (inline or streamed from .tfc)."""
    from core.neon_injector import _walk_ue3_props

    raw = template_upk_path.read_bytes()
    summary, dec_hdr, payload, u0, _stride, _chunks = _decompress_package_parts(raw, DEFAULT_AES_KEY_BYTES)
    full_dec = bytes(raw[: summary["name_off"]]) + bytes(dec_hdr) + bytes(payload)
    names, _ = _build_name_map(full_dec)
    _, exports = _parse_imports_and_exports(full_dec, summary, names)

    tex_exp = _find_texture_export(exports, [export_name])
    if tex_exp is None:
        raise ValueError(f"Texture export '{export_name}' not found in {template_upk_path.name}")

    rel = tex_exp["serial_offset"] - u0
    blob = payload[rel : rel + tex_exp["serial_size"]]
    end, props = _walk_ue3_props(blob, names, 4)
    pm = {p["name"]: p for p in props}

    sx = struct.unpack_from("<i", blob, pm["SizeX"]["val_off"])[0] if "SizeX" in pm else 2048
    sy = struct.unpack_from("<i", blob, pm["SizeY"]["val_off"])[0] if "SizeY" in pm else 2048
    tfc_prop = pm.get("TextureFileCacheName")
    if tfc_prop is None:
        raise ValueError(f"Texture '{export_name}' has no TextureFileCacheName.")
    tfc_name = names[struct.unpack_from("<i", blob, tfc_prop["val_off"])[0]]
    tfc_path = pkg_dir / f"{tfc_name}.tfc"
    if not tfc_path.exists():
        raise FileNotFoundError(f"TFC file not found: {tfc_path}")

    # Skip empty SourceArt (12 bytes) and mip count (4 bytes)
    flags, ecnt, disk, off64 = struct.unpack_from("<iiiq", blob, end + 16)
    if flags & 0x00000002:  # BULKDATA_CompressedZlib
        raw_mip = _read_tfc_compressed_mip(tfc_path, off64, disk, ecnt)
    else:
        with open(tfc_path, "rb") as f:
            f.seek(off64)
            raw_mip = f.read(ecnt)

    expected_dxt1 = max(1, (sx + 3) // 4) * max(1, (sy + 3) // 4) * 8
    fourcc = b"DXT1" if len(raw_mip) == expected_dxt1 else b"DXT5"
    return _decode_dxt_to_pil(raw_mip, sx, sy, fourcc)


def _build_mask_overlay_image(tpl_path: Path, cooked: Path, tpl: dict) -> Image.Image:
    """Build translucent silhouette + cyan UV contour from the template's RGB mask."""
    mask = _extract_texture_from_template(tpl_path, cooked, tpl["mask_export"]).convert("RGB")
    # Convert non-black mask pixels into a clean translucent silhouette + cyan contour
    gray = mask.convert("L").point(lambda v: 255 if v > 12 else 0)
    edges = gray.filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > 40 else 0)
    edges = edges.filter(ImageFilter.MaxFilter(5))
    overlay = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    # Subtle dark tint outside islands so the user immediately sees what falls off the car
    outside = gray.point(lambda v: 135 if v == 0 else 0)
    dark_layer = Image.new("RGBA", mask.size, (5, 8, 20, 255))
    overlay.paste(dark_layer, (0, 0), outside)
    # Bright cyan UV island edges
    cyan_layer = Image.new("RGBA", mask.size, (0, 224, 255, 220))
    overlay.paste(cyan_layer, (0, 0), edges)
    return overlay


def extract_template_uv_image(
    template_id: str,
    pkg_dir: str | Path,
    *,
    kind: str = "diffuse",
    out_size: int | None = None,
) -> Image.Image:
    """
    Extract a real UV reference PNG directly from the game's Esports template UPK/.tfc
    or real 3D car body mesh UVs.
    kind:
      - 'diffuse': full stock BDS diffuse artwork showing exact UV islands
      - 'mask': raw RGB mask channel map
      - 'overlay': translucent cyan UV island outline extracted from the mask
      - 'wireframe': crisp anti-aliased 3D mesh UV wireframe (falls back to mask outline)
      - 'uv_blueprint': dark blueprint diffuse + crisp UV wireframe (falls back to mask outline)
    """
    tpl = CUSTOM_DECAL_TEMPLATES.get((template_id or "").lower())
    if not tpl:
        raise ValueError(f"Unknown custom decal template: {template_id}")

    cooked = Path(pkg_dir)
    kind_norm = (kind or "diffuse").strip().lower()

    if kind_norm in ("wireframe", "uv_blueprint"):
        try:
            from core.car_mesh import render_uv_wireframe_image
            img = render_uv_wireframe_image(
                tpl["id"],
                cooked,
                size=out_size or 1024,
                style=kind_norm,
            )
            if out_size is not None and img.size != (out_size, out_size):
                img = img.resize((out_size, out_size), Image.Resampling.LANCZOS)
            return img
        except Exception:
            # Graceful fallback to mask outline if mesh extraction fails
            tpl_path = cooked / f"{tpl['template_pkg']}_SF.upk"
            if not tpl_path.exists():
                raise FileNotFoundError(f"Template package not found: {tpl_path}")
            img = _build_mask_overlay_image(tpl_path, cooked, tpl)
            if out_size is not None and img.size != (out_size, out_size):
                img = img.resize((out_size, out_size), Image.Resampling.LANCZOS)
            return img

    if tpl["id"] == "universal":
        if kind_norm in ("wireframe", "uv_blueprint", "overlay"):
            try:
                from core.car_mesh import render_uv_wireframe_image
                style = "uv_blueprint" if kind_norm == "uv_blueprint" else "wireframe"
                img = render_uv_wireframe_image("universal", cooked, size=out_size or 1024, style=style)
                if out_size is not None and img.size != (out_size, out_size):
                    img = img.resize((out_size, out_size), Image.Resampling.LANCZOS)
                return img
            except Exception:
                pass
        tpl_path = cooked / f"{tpl['template_pkg']}_SF.upk"
        if not tpl_path.exists():
            raise FileNotFoundError(f"Template package not found: {tpl_path}")
        if kind_norm == "mask":
            img = _extract_texture_from_template(tpl_path, cooked, tpl["mask_export"])
        else:
            img = _extract_texture_from_template(tpl_path, cooked, tpl["diffuse_export"])
        if out_size is not None and img.size != (out_size, out_size):
            img = img.resize((out_size, out_size), Image.Resampling.LANCZOS)
        return img

    tpl_path = cooked / f"{tpl['template_pkg']}_SF.upk"
    if not tpl_path.exists():
        raise FileNotFoundError(f"Template package not found: {tpl_path}")

    if kind_norm == "mask":
        img = _extract_texture_from_template(tpl_path, cooked, tpl["mask_export"])
    elif kind_norm == "overlay":
        img = _build_mask_overlay_image(tpl_path, cooked, tpl)
    else:
        img = _extract_texture_from_template(tpl_path, cooked, tpl["diffuse_export"])

    if out_size is not None and img.size != (out_size, out_size):
        img = img.resize((out_size, out_size), Image.Resampling.LANCZOS)
    return img


def list_custom_decal_templates(pkg_dir: str | Path | None, products: list[dict]) -> list[dict]:
    """Return available car UV templates with their matching equippable decals."""
    cooked = Path(pkg_dir) if pkg_dir else None
    decal_items = [p for p in products if (p.get("Slot") or "").strip().lower() == "decal"]
    out: list[dict] = []

    pinned_universal = ("skin_octane_stripes", "skin_grain_stripes", "skin_musclecar_stripes")

    for tid, tpl in CUSTOM_DECAL_TEMPLATES.items():
        if tid == "universal":
            logo_cands = tpl.get("logo_template_candidates", ())
            tpl_exists = False
            if cooked and cooked.exists():
                tpl_exists = (
                    (cooked / f"{tpl['template_pkg']}_SF.upk").exists()
                    or any((cooked / f"{c['pkg']}_SF.upk").exists() for c in logo_cands)
                )
            matching: list[dict] = []
            seen_pkgs: set[str] = set()
            exclude_pkgs = {tpl["template_pkg"].lower()}
            exclude_pkgs.update(c["pkg"].lower() for c in logo_cands)

            for item in decal_items:
                pkg = (item.get("Package") or item.get("Name") or "").strip()
                lbl = (item.get("Label") or pkg).strip()
                pkg_l = pkg.lower()
                if not pkg or pkg_l in seen_pkgs or pkg_l in exclude_pkgs:
                    continue
                is_pinned = pkg_l in pinned_universal
                is_universal_item = ":" not in lbl
                if not is_pinned and not is_universal_item:
                    continue
                if cooked and cooked.exists():
                    if not (cooked / f"{pkg}_SF.upk").exists():
                        continue
                seen_pkgs.add(pkg_l)
                matching.append({
                    "name": item.get("Name", pkg).strip(),
                    "package": pkg,
                    "label": lbl,
                    "has_thumb": bool(cooked and (cooked / f"{pkg}_T_SF.upk").exists()),
                })

            def _uni_sort_key(d: dict) -> tuple[int, str]:
                pl = d["package"].lower()
                if pl in pinned_universal:
                    return (pinned_universal.index(pl), d["label"].lower())
                return (len(pinned_universal) + 1, d["label"].lower())

            matching.sort(key=_uni_sort_key)
            out.append({
                "id": tid,
                "label": tpl["label"],
                "template_pkg": tpl["template_pkg"],
                "default_target_pkg": tpl["default_target_pkg"],
                "available": tpl_exists,
                "target_decals": matching,
            })
            continue

        tpl_exists = False
        if cooked and cooked.exists():
            tpl_exists = (cooked / f"{tpl['template_pkg']}_SF.upk").exists()

        matching = []
        seen_pkgs = set()
        for item in decal_items:
            pkg = (item.get("Package") or item.get("Name") or "").strip()
            lbl = (item.get("Label") or pkg).strip()
            if not pkg or pkg.lower() in seen_pkgs:
                continue
            if pkg.lower() == tpl["template_pkg"].lower():
                continue
            combined = f"{pkg} {lbl}".lower()
            if not any(tok in combined for tok in tpl["match_tokens"]):
                continue
            if any(f" {ex}" in combined or f"_{ex}" in combined or combined.startswith(ex) for ex in tpl["exclude_tokens"]):
                continue
            if cooked and cooked.exists():
                if not (cooked / f"{pkg}_SF.upk").exists():
                    continue
            seen_pkgs.add(pkg.lower())
            matching.append({
                "name": item.get("Name", pkg).strip(),
                "package": pkg,
                "label": lbl,
                "has_thumb": bool(cooked and (cooked / f"{pkg}_T_SF.upk").exists()),
            })

        # Sort with Stripes first, then alphabetical by label
        def _sort_key(d: dict) -> tuple[int, str]:
            is_default = 0 if d["package"].lower() == tpl["default_target_pkg"].lower() else 1
            is_stripes = 0 if "stripes" in d["package"].lower() else 1
            return (is_default, is_stripes, d["label"].lower())

        matching.sort(key=_sort_key)
        out.append({
            "id": tid,
            "label": tpl["label"],
            "template_pkg": tpl["template_pkg"],
            "default_target_pkg": tpl["default_target_pkg"],
            "available": tpl_exists,
            "target_decals": matching,
        })

    return out


def _persist_custom_asset(src_path: str | Path, dest_dir: Path, filename: str) -> str:
    """Copy a user's source image inside the RL Forge backup store so Repair Swaps always finds it."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    src = Path(src_path).resolve()
    dest = (dest_dir / filename).resolve()
    if src != dest:
        shutil.copy2(src, dest)
    return str(dest)


def apply_custom_decal_swap(
    orig_item: dict,
    template_id: str,
    diffuse_image_path: str | Path,
    pkg_dir: str,
    *,
    mask_image_path: str | Path | None = None,
    logo_image_path: str | Path | None = None,
    finish_preset: str = "matte",
    thumb_mode: str = "auto",
    thumb_image_path: str | Path | None = None,
    resolution: int = 2048,
    log_cb: Callable[[str], None] | None = None,
) -> dict:
    """
    Inject a user's custom image inline (zero .tfc / zero mods/) into the car's BDS Home
    template (or Universal UV1 template + optional TrimSheet hood logo), remap it onto
    `orig_item` via DecalSwapEngine (preserving original FGuid), optionally replace the
    inventory thumbnail, validate both files with UE3PackageLoader, and record the recipe
    in `active_swaps.json` so Repair Swaps can restore it after updates.
    """
    from core.engines.decal_engine import DecalSwapEngine
    from core.swapper import get_backup_dir, load_products, record_active_swap
    from core.ue3_loader import UE3PackageLoader
    from core.upk import get_decal_names_from_list, patch_names

    def _log(msg: str) -> None:
        if log_cb:
            log_cb(msg)

    tpl = CUSTOM_DECAL_TEMPLATES.get((template_id or "").lower())
    if not tpl:
        raise ValueError(f"Unknown custom decal template: {template_id}")

    cooked = Path(pkg_dir)
    if not cooked.exists():
        raise FileNotFoundError(f"CookedPCConsole folder not found: {cooked}")

    orig_name = orig_item["Name"].strip()
    orig_pkg = (orig_item.get("Package") or orig_name).strip()
    orig_upk = cooked / f"{orig_pkg}_SF.upk"
    if not orig_upk.exists():
        raise FileNotFoundError(f"Target decal package not found: {orig_upk}")

    diff_src = Path(diffuse_image_path)
    if not diff_src.exists():
        raise FileNotFoundError(f"Diffuse image not found: {diff_src}")

    mask_src: Path | None = None
    if mask_image_path:
        mp = Path(mask_image_path)
        if not mp.exists():
            raise FileNotFoundError(f"Mask image not found: {mp}")
        mask_src = mp

    logo_src: Path | None = None
    if logo_image_path:
        lp = Path(logo_image_path)
        if not lp.exists():
            raise FileNotFoundError(f"Logo image not found: {lp}")
        logo_src = lp

    # Pick Universal template: use `skin_autosplittone` (with TrimSheet hood logo) when a logo
    # is provided; otherwise use clean full-color `skin_autostreettiger` (UseAutoUniversalLogo=0).
    forced_target_mat: str | None = None
    diffuse_export_names: list[str] | None = [tpl["diffuse_export"]]
    mask_export_names: list[str] | None = [tpl["mask_export"]]
    logo_export_names: list[str] | None = None

    if tpl["id"] == "universal":
        if logo_src is not None:
            chosen = None
            for cand in tpl.get("logo_template_candidates", ()):
                if (cooked / f"{cand['pkg']}_SF.upk").exists():
                    chosen = cand
                    break
            if chosen is not None:
                tpl_pkg = chosen["pkg"]
                diffuse_export_names = [chosen["diffuse"]]
                mask_export_names = [chosen["mask"]] if chosen["mask"] else []
                logo_export_names = [chosen["logo"]]
                forced_target_mat = chosen["mic"]
            else:
                tpl_pkg = tpl["template_pkg"]
                diffuse_export_names = [tpl["diffuse_export"]]
                mask_export_names = []  # MIC_skin_autoStreetTiger does not sample Skin_autoStreetTiger_RGB
                logo_export_names = None
                _log("[warn] No Universal logo template found in CookedPCConsole; applying without hood logo.")
        else:
            tpl_pkg = tpl["template_pkg"]
            diffuse_export_names = [tpl["diffuse_export"]]
            mask_export_names = []  # MIC_skin_autoStreetTiger does not sample Skin_autoStreetTiger_RGB
            logo_export_names = None
    else:
        tpl_pkg = tpl["template_pkg"]

    tpl_upk = cooked / f"{tpl_pkg}_SF.upk"
    if not tpl_upk.exists():
        raise FileNotFoundError(f"Template decal package not found: {tpl_upk}")

    thumb_src: Path | None = None
    if thumb_mode == "custom" and thumb_image_path:
        tp = Path(thumb_image_path)
        if not tp.exists():
            raise FileNotFoundError(f"Thumbnail image not found: {tp}")
        thumb_src = tp

    eff_res = 1024 if int(resolution) <= 1024 else 2048
    solid_rgb = MASK_FINISH_PRESETS.get((finish_preset or "matte").lower(), (0, 0, 255))

    backup_dir = get_backup_dir(pkg_dir)
    backup_dir.mkdir(parents=True, exist_ok=True)
    # Persist user source images strictly OUTSIDE the Rocket League directory (%APPDATA%/RLForge)
    from core.decal_library import get_applied_assets_dir
    assets_dir = get_applied_assets_dir() / orig_pkg
    saved_diff = _persist_custom_asset(diff_src, assets_dir, f"diffuse{diff_src.suffix.lower() or '.png'}")
    saved_mask = (
        _persist_custom_asset(mask_src, assets_dir, f"mask{mask_src.suffix.lower() or '.png'}")
        if mask_src is not None
        else None
    )
    saved_logo = (
        _persist_custom_asset(logo_src, assets_dir, f"logo{logo_src.suffix.lower() or '.png'}")
        if logo_src is not None
        else None
    )
    saved_thumb = (
        _persist_custom_asset(thumb_src, assets_dir, f"thumb{thumb_src.suffix.lower() or '.png'}")
        if thumb_src is not None
        else None
    )

    class _PreInjectedDecalEngine(DecalSwapEngine):
        def __init__(self, injected_tpl: Path, *args, explicit_target_mat: str | None = None, **kwargs):
            super().__init__(*args, **kwargs)
            self._injected_tpl = injected_tpl
            self._explicit_target_mat = explicit_target_mat

        def prepare_paths(self) -> tuple[Path, Path, Path]:
            o_file = self.pkg_dir / f"{self.orig_package}_SF.upk"
            if not o_file.exists():
                raise FileNotFoundError(o_file)
            b_file = backup_dir / f"{self.orig_package}_SF.upk"
            if not b_file.exists() or b_file.stat().st_size <= 10240:
                shutil.copy2(o_file, b_file)
                self.log(f"[backup] Original saved: {b_file.name}")
            else:
                self.log(f"[backup] Keeping existing clean backup: {b_file.name}")
            return self._injected_tpl, o_file, b_file

        def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
            if not self._explicit_target_mat:
                return super().patch_nametable(data, equipped_names)
            _, target_names_list = _get_name_indices(data)
            _, target_decal_thumb = get_decal_names_from_list(target_names_list)
            equipped_decal_mat, equipped_decal_thumb = get_decal_names_from_list(equipped_names)
            self.log(f"[info] Decal mapping (explicit): {self._explicit_target_mat} -> {equipped_decal_mat}")
            data = patch_names(
                data,
                self.target_package,
                self.orig_package,
                target_decal_mat=self._explicit_target_mat,
                target_decal_thumb=target_decal_thumb,
                equipped_decal_mat=equipped_decal_mat,
                equipped_decal_thumb=equipped_decal_thumb,
                equipped_names=equipped_names,
            )
            if self.target_name.lower() != self.target_package.lower() or self.orig_name.lower() != self.orig_package.lower():
                data = patch_names(
                    data,
                    self.target_name,
                    self.orig_name,
                    equipped_names=equipped_names,
                )
            return data

    # Check if template itself has a clean backup (prefer original template)
    tpl_backup = backup_dir / f"{tpl_pkg}_SF.upk"
    tpl_source = tpl_backup if (tpl_backup.exists() and tpl_backup.stat().st_size > 10240) else tpl_upk

    _log(f"[1/4] Injecting inline {eff_res}x{eff_res} texture into {tpl['label']} template ({tpl_pkg})...")
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        injected_tpl = td_p / f"{tpl_pkg}_SF.upk"
        inj_info = inject_custom_decal_into_template(
            tpl_source,
            saved_diff,
            injected_tpl,
            mask_image_path=saved_mask,
            diffuse_export_names=diffuse_export_names,
            mask_export_names=mask_export_names,
            logo_image_path=saved_logo,
            logo_export_names=logo_export_names,
            diffuse_size=(eff_res, eff_res),
            mask_size=(512, 512),
            logo_size=(512, 512),
            solid_mask_rgb=solid_rgb,
        )

        # Pre-validate injected template before remapping
        rep_tpl = UE3PackageLoader.validate_file(injected_tpl, DEFAULT_AES_KEY_BYTES)
        if not rep_tpl["is_valid"] or rep_tpl["status"] != "SAFE":
            raise RuntimeError(f"Injected template failed UE3 validation: {rep_tpl.get('predicted_error')}")

        engine = _PreInjectedDecalEngine(
            injected_tpl,
            orig_name=orig_name,
            target_name=tpl_pkg,
            orig_package=orig_pkg,
            target_package=tpl_pkg,
            orig_aes=None,
            target_aes=None,
            pkg_dir=pkg_dir,
            log_cb=_log,
            explicit_target_mat=forced_target_mat,
        )
        engine.execute()

        # Optional inventory thumbnail replacement
        orig_thumb = cooked / f"{orig_pkg}_T_SF.upk"
        thumb_updated = False
        if thumb_mode in ("auto", "custom") and orig_thumb.exists():
            thumb_input = saved_thumb if (thumb_mode == "custom" and saved_thumb) else saved_diff
            thumb_bkp = backup_dir / orig_thumb.name
            if not thumb_bkp.exists() or thumb_bkp.stat().st_size <= 256:
                shutil.copy2(orig_thumb, thumb_bkp)
                _log(f"[backup] Original thumbnail saved: {thumb_bkp.name}")

            # If auto mode, crop to square center so the thumbnail looks balanced in inventory
            thumb_ready_path = Path(thumb_input)
            if thumb_mode == "auto":
                img = Image.open(thumb_input).convert("RGBA")
                w, h = img.size
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                sq = img.crop((left, top, left + side, top + side)).resize((256, 256), Image.Resampling.LANCZOS)
                if logo_src is not None and logo_src.exists():
                    with Image.open(logo_src) as lraw:
                        logo_im = lraw.convert("RGBA")
                        logo_im.thumbnail((148, 148), Image.Resampling.LANCZOS)
                        lw, lh = logo_im.size
                        sq.alpha_composite(logo_im, ((256 - lw) // 2, (256 - lh) // 2))
                tmp_png = td_p / "auto_thumb.png"
                sq.save(tmp_png)
                thumb_ready_path = tmp_png

            new_thumb_upk = td_p / orig_thumb.name
            try:
                inject_custom_thumbnail_upk(thumb_bkp, thumb_ready_path, new_thumb_upk)
                rep_thumb = UE3PackageLoader.validate_file(
                    new_thumb_upk,
                    DEFAULT_AES_KEY_BYTES,
                    orig_backup_path=thumb_bkp,
                    orig_aes_key=DEFAULT_AES_KEY_BYTES,
                    expected_package=f"{orig_pkg}_T",
                )
                if rep_thumb["is_valid"] and rep_thumb["status"] == "SAFE":
                    tmp_dest = orig_thumb.with_suffix(".tmp_swap")
                    shutil.copy2(new_thumb_upk, tmp_dest)
                    os.replace(tmp_dest, orig_thumb)
                    thumb_updated = True
                    _log(f"[thumb] Custom thumbnail applied ({orig_thumb.name})")
                else:
                    _log(f"[warn] Thumbnail skipped (validation failed): {rep_thumb.get('predicted_error')}")
            except Exception as e:
                _log(f"[warn] Thumbnail skipped: {e}")

    # Final validation on the live decal UPK
    orig_bkp = backup_dir / f"{orig_pkg}_SF.upk"
    final_rep = UE3PackageLoader.validate_file(
        orig_upk,
        DEFAULT_AES_KEY_BYTES,
        orig_backup_path=orig_bkp if orig_bkp.exists() else None,
        orig_aes_key=DEFAULT_AES_KEY_BYTES,
        expected_package=orig_pkg,
    )
    if not final_rep["is_valid"] or final_rep["status"] != "SAFE":
        raise RuntimeError(f"Final decal failed UE3 validation: {final_rep.get('predicted_error')}")

    # Record active swap recipe for Repair Swaps
    products = load_products()
    target_item = next(
        (p for p in products if (p.get("Package") or p.get("Name") or "").lower() == tpl_pkg.lower()),
        {"Name": tpl_pkg, "Package": tpl_pkg, "Slot": "Decal", "Label": f"{tpl['label']}: Custom Decal"},
    )
    record_active_swap(
        pkg_dir,
        orig_item,
        target_item,
        custom_decal={
            "template_id": tpl["id"],
            "diffuse_path": saved_diff,
            "mask_path": saved_mask,
            "logo_path": saved_logo,
            "finish_preset": finish_preset,
            "thumb_mode": thumb_mode,
            "thumb_path": saved_thumb,
            "resolution": eff_res,
        },
    )

    _log(f"[done] Custom decal installed on {orig_item.get('Label', orig_pkg)} ({orig_upk.stat().st_size:,d} B) — SAFE!")
    return {
        "orig_package": orig_pkg,
        "template_id": tpl["id"],
        "template_pkg": tpl_pkg,
        "resolution": eff_res,
        "out_size": orig_upk.stat().st_size,
        "thumb_updated": thumb_updated,
        "validation": final_rep,
        "inject_info": inj_info,
    }
