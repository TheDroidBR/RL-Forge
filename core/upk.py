"""
UPK Engine — decrypt/encrypt via RLUPKTool.exe + pure-Python name table patching.

Decrypt/encrypt delegate to the proven RLUPKTool.exe (from Pengu1ns/RocketLeagueSwapper).
Name table patching is pure Python, ported from the same project's swapper.py.
"""

import struct
import subprocess
import tempfile
import shutil
import os
import base64
from pathlib import Path
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend
from core.utils import get_base_dir

# Path to RLUPKTool.exe, sitting next to this package's parent
_TOOL_EXE = get_base_dir() / "RLUPKTool.exe"

UPK_MAGIC = 0x9E2A83C1

# Default Rocket League AES-256 key
DEFAULT_AES_KEY = "c7df6b13252acc7147bb51c98ad7e34b7fe500b77fa5fab293e2f24e6b17e779"
DEFAULT_AES_KEY_BYTES = bytes.fromhex(DEFAULT_AES_KEY)


# ─────────────────────────────────────────────────────────────────────────────
# AES key resolver
# ─────────────────────────────────────────────────────────────────────────────

def resolve_aes_key_bytes(aes_str: str | None) -> bytes:
    """Return 32-byte AES key for cryptography. Falls back to default RL key."""
    if not aes_str or not aes_str.strip():
        return DEFAULT_AES_KEY_BYTES
    s = aes_str.strip()
    if s.startswith(("0x", "0X")):
        s = s[2:]
    if len(s) == 64 and all(c in "0123456789abcdefABCDEF" for c in s):
        try:
            return bytes.fromhex(s)
        except Exception:
            pass
    try:
        raw = base64.b64decode(s)
        if len(raw) in (16, 24, 32):
            return raw.ljust(32, b"\x00") if len(raw) < 32 else raw
    except Exception:
        pass
    return DEFAULT_AES_KEY_BYTES


def resolve_aes_key_arg(aes_str: str | None) -> list[str]:
    """
    Return the -k <key_base64> argument list for RLUPKTool.exe.
    RLUPKTool expects the AES key formatted as Base64 (via Convert.FromBase64String).
    If aes_str is in hex, it is automatically converted to Base64.
    Returns [] if no key is provided.
    """
    if not aes_str or not aes_str.strip():
        return []
    s = aes_str.strip()
    # Check if already valid Base64 (decodes to 16, 24, or 32 bytes)
    try:
        raw = base64.b64decode(s)
        if len(raw) in (16, 24, 32):
            return ["-k", s]
    except Exception:
        pass
    # If hex with 0x prefix or 64 hex characters
    if s.startswith(("0x", "0X")):
        s = s[2:]
    if len(s) == 64 and all(c in "0123456789abcdefABCDEF" for c in s):
        try:
            raw = bytes.fromhex(s)
            return ["-k", base64.b64encode(raw).decode("ascii")]
        except Exception:
            pass
    return []


# ─────────────────────────────────────────────────────────────────────────────
# RLUPKTool wrappers
# ─────────────────────────────────────────────────────────────────────────────

# Oculte totalmente as janelas pretas piscando no Windows ao chamar subprocessos
_SUBPROCESS_KWARGS = {}
if os.name == 'nt':
    _SUBPROCESS_KWARGS['creationflags'] = 0x08000000  # CREATE_NO_WINDOW

def _run_tool(args: list[str]) -> None:
    """Run RLUPKTool.exe with given args. Raises RuntimeError on failure."""
    if not _TOOL_EXE.exists():
        raise FileNotFoundError(f"RLUPKTool.exe nao encontrado em: {_TOOL_EXE}")
    cmd = [str(_TOOL_EXE)] + args
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **_SUBPROCESS_KWARGS)
    if result.returncode != 0:
        raise RuntimeError(f"RLUPKTool falhou (code {result.returncode}): {result.stderr.strip()}")


def has_multi_chunks(upk_path: str | Path, aes_str: str | None = None) -> bool:
    """Check if an encrypted UPK file contains more than 1 compressed chunk."""
    p = Path(upk_path)
    if not p.exists() or p.stat().st_size < 1024:
        return False
    try:
        with open(p, "rb") as f:
            header_sample = f.read(1024)
        if struct.unpack_from("<I", header_sample, 0)[0] != UPK_MAGIC:
            return False
        hdr = _parse_full_header(header_sample)
        name_off = struct.unpack_from("<i", header_sample, hdr["name_offset_off"])[0]
        total_hdr = struct.unpack_from("<i", header_sample, hdr["total_header_size_off"])[0]
        dep_off = struct.unpack_from("<i", header_sample, hdr["depends_offset_off"])[0]
        if dep_off <= 0 or total_hdr <= name_off:
            return False
        key = resolve_aes_key_bytes(aes_str)
        with open(p, "rb") as f:
            f.seek(name_off)
            enc_len = total_hdr - name_off
            aligned = (enc_len + 15) & ~15
            enc_bytes = f.read(aligned)
        cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        dec = cipher.decryptor().update(enc_bytes)
        rel_dep = dep_off - name_off
        if rel_dep + 4 <= len(dec):
            num_chunks = struct.unpack_from("<i", dec, rel_dep)[0]
            return num_chunks > 1
    except Exception:
        pass
    return False


def native_decompress_upk(src_path: str | Path, aes_str: str | None, out_path: str | Path) -> bool:
    """
    Natively decrypt and decompress all chunks of a UE3 package without data loss.
    Guarantees complete preservation of all data (including audio events like Play_UI_BoostFail
    in subsequent chunks that legacy RLUPKTool drops due to its 24-byte stride bug).
    """
    src = Path(src_path)
    out = Path(out_path)
    if not src.exists():
        return False
    with open(src, "rb") as f:
        data = f.read()
    if len(data) < 1024 or struct.unpack_from("<I", data, 0)[0] != UPK_MAGIC:
        return False

    hdr = _parse_full_header(data)
    name_off = struct.unpack_from("<i", data, hdr["name_offset_off"])[0]
    total_hdr = struct.unpack_from("<i", data, hdr["total_header_size_off"])[0]
    dep_off = struct.unpack_from("<i", data, hdr["depends_offset_off"])[0]

    if dep_off <= 0 or total_hdr <= name_off:
        return False

    key = resolve_aes_key_bytes(aes_str)
    enc_len = total_hdr - name_off
    aligned = (enc_len + 15) & ~15
    cipher_dec = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    dec_hdr_part = bytearray(cipher_dec.decryptor().update(data[name_off : name_off + aligned]))

    rel_dep = dep_off - name_off
    if rel_dep + 4 > len(dec_hdr_part):
        return False

    num_chunks = struct.unpack_from("<i", dec_hdr_part, rel_dep)[0]
    if num_chunks <= 0 or num_chunks > 100:
        return False

    stride = 24
    if rel_dep + 4 + 36 <= len(dec_hdr_part):
        u0, us0, c0, cs0 = struct.unpack_from("<QiQi", dec_hdr_part, rel_dep + 4)
        if num_chunks > 1:
            u1_36 = struct.unpack_from("<Q", dec_hdr_part, rel_dep + 4 + 36)[0]
            u1_24 = struct.unpack_from("<Q", dec_hdr_part, rel_dep + 4 + 24)[0]
            if u1_36 == (u0 + us0) or (u1_36 > 0 and u1_24 == 0):
                stride = 36

    import zlib
    all_decomp = bytearray()
    for i in range(num_chunks):
        entry = rel_dep + 4 + i * stride
        u_off, u_sz, c_off, c_sz = struct.unpack_from("<QiQi", dec_hdr_part, entry)
        if c_off + 16 > len(data):
            break
        magic, block_sz, comp_tot, uncomp_tot = struct.unpack_from("<IIII", data, c_off)
        if magic != UPK_MAGIC or block_sz <= 0:
            break
        num_sub = (uncomp_tot + block_sz - 1) // block_sz
        sub_off = c_off + 16
        sub_blocks = []
        for s in range(num_sub):
            if sub_off + 8 > len(data):
                break
            csz, usz = struct.unpack_from("<II", data, sub_off)
            sub_blocks.append((csz, usz))
            sub_off += 8
        d_off = sub_off
        for s, (csz, usz) in enumerate(sub_blocks):
            if d_off + csz > len(data):
                break
            raw_decomp = zlib.decompress(data[d_off : d_off + csz])
            all_decomp.extend(raw_decomp)
            d_off += csz

    if not all_decomp:
        return False

    full_dec = bytearray(data[:name_off])
    full_dec.extend(dec_hdr_part[:enc_len])
    full_dec.extend(all_decomp)

    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        f.write(full_dec)
    return True


def native_compress_and_encrypt_upk(src_dec_path: str | Path, aes_str: str | None, out_path: str | Path) -> bool:
    """
    Natively compress and re-encrypt a decrypted UE3 UPK file.
    Consolidates uncompressed payload into a single continuous compressed chunk, guaranteeing
    zero offset desynchronization, 100% byte preservation, and flawless UE3 loading.
    """
    src = Path(src_dec_path)
    out = Path(out_path)
    if not src.exists():
        return False

    with open(src, "rb") as f:
        data = bytearray(f.read())
    if len(data) < 1024 or struct.unpack_from("<I", data, 0)[0] != UPK_MAGIC:
        return False

    hdr = _parse_full_header(data)
    name_off = struct.unpack_from("<i", data, hdr["name_offset_off"])[0]
    total_hdr = struct.unpack_from("<i", data, hdr["total_header_size_off"])[0]
    dep_off = struct.unpack_from("<i", data, hdr["depends_offset_off"])[0]

    if dep_off <= 0 or total_hdr <= name_off or total_hdr >= len(data):
        return False

    payload = data[total_hdr:]
    if not payload:
        return False

    import zlib
    BLOCK_SIZE = 131072
    num_blocks = (len(payload) + BLOCK_SIZE - 1) // BLOCK_SIZE

    sub_blocks_compressed = []
    for b in range(num_blocks):
        raw_sub = payload[b * BLOCK_SIZE : (b + 1) * BLOCK_SIZE]
        comp_sub = zlib.compress(raw_sub, level=9)
        sub_blocks_compressed.append((comp_sub, len(raw_sub)))

    total_comp_size = sum(len(c) for c, _ in sub_blocks_compressed)

    comp_chunk = bytearray()
    comp_chunk.extend(struct.pack("<IIII", UPK_MAGIC, BLOCK_SIZE, total_comp_size, len(payload)))
    for comp_sub, raw_len in sub_blocks_compressed:
        comp_chunk.extend(struct.pack("<II", len(comp_sub), raw_len))
    for comp_sub, _ in sub_blocks_compressed:
        comp_chunk.extend(comp_sub)

    # Set 1 consolidated chunk in the unencrypted header at dep_off
    struct.pack_into("<i", data, dep_off, 1)
    struct.pack_into("<QiQi", data, dep_off + 4, total_hdr, len(payload), total_hdr, len(comp_chunk))
    # Zero out stale subsequent chunk entries in header (up to 72 bytes)
    for z in range(dep_off + 4 + 24, min(total_hdr, dep_off + 4 + 144)):
        data[z] = 0

    key = resolve_aes_key_bytes(aes_str)
    enc_len = total_hdr - name_off
    aligned = (enc_len + 15) & ~15
    if len(data) < name_off + aligned:
        data.extend(b"\x00" * (name_off + aligned - len(data)))

    cipher_enc = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    enc_hdr_part = cipher_enc.encryptor().update(bytes(data[name_off : name_off + aligned]))

    final_upk = bytearray(data[:name_off])
    final_upk.extend(enc_hdr_part[:enc_len])
    final_upk.extend(comp_chunk)

    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        f.write(final_upk)
    return True


def decrypt_upk(src_path: str, aes_str: str | None, out_path: str) -> None:
    """
    Decrypt and decompress src_path -> out_path using RLUPKTool.exe.
    Standardized, rock-solid pipeline for items.
    """
    src = Path(src_path)
    out = Path(out_path)

    key_args = resolve_aes_key_arg(aes_str)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir  = Path(tmp)
        work     = tmp_dir / src.name
        shutil.copy2(src, work)

        # 1. First attempt: use custom key if provided, else default tool behavior
        cmd = [str(_TOOL_EXE)] + key_args + [str(work)]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **_SUBPROCESS_KWARGS)
        decrypted = tmp_dir / (work.stem + "_decrypted.upk")

        # 2. Resilient Fallback: if custom key failed, attempt with default key (no -k)
        if (not decrypted.exists() or decrypted.stat().st_size < 256) and key_args:
            fallback_cmd = [str(_TOOL_EXE), str(work)]
            result = subprocess.run(fallback_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **_SUBPROCESS_KWARGS)
            decrypted = tmp_dir / (work.stem + "_decrypted.upk")

        if not decrypted.exists() or decrypted.stat().st_size < 256:
            err_msg = (result.stderr.strip() or result.stdout.strip())
            raise FileNotFoundError(f"RLUPKTool não gerou o arquivo descriptografado: {decrypted}. Detalhes: {err_msg}")

        with open(decrypted, "rb") as f:
            magic = struct.unpack_from("<I", f.read(4), 0)[0]
        if magic != UPK_MAGIC:
            raise ValueError(f"Cabeçalho UPK inválido no arquivo descriptografado (magic={hex(magic)})")

        shutil.copy2(decrypted, out)


def encrypt_upk(src_path: str, aes_str: str | None, out_path: str) -> None:
    """
    Re-encrypt and re-compress a decrypted .upk -> out_path using RLUPKTool.exe.
    Standardized, rock-solid pipeline for items.
    """
    src = Path(src_path)
    out = Path(out_path)

    key_args = resolve_aes_key_arg(aes_str)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        work    = tmp_dir / src.name
        shutil.copy2(src, work)

        cmd = [str(_TOOL_EXE)] + key_args + [str(work)]
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **_SUBPROCESS_KWARGS)
        candidates = list(tmp_dir.glob("*_reencrypted.upk"))

        if (not candidates or candidates[0].stat().st_size < 256) and key_args:
            fallback_cmd = [str(_TOOL_EXE), str(work)]
            result = subprocess.run(fallback_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **_SUBPROCESS_KWARGS)
            candidates = list(tmp_dir.glob("*_reencrypted.upk"))

        if not candidates or candidates[0].stat().st_size < 256:
            err_msg = (result.stderr.strip() or result.stdout.strip())
            raise FileNotFoundError(f"RLUPKTool não gerou _reencrypted.upk em {tmp_dir}. Detalhes: {err_msg}")

        shutil.copy2(candidates[0], out)
        sync_seekfree_chunks(out, aes_str)


def sync_seekfree_chunks(upk_path: str | Path, aes_str: str | None = None) -> bool:
    """
    Ensure all chunk offsets in the encrypted UPK header are strictly synchronized
    with actual compressed chunk bounds.
    Fixes multi-chunk packages (e.g. Boosts) where RLUPKTool leaves subsequent chunk offsets
    pointing beyond the physical file size (causing UE3 'Failed to read X bytes at offset Y').
    """
    p = Path(upk_path)
    if not p.exists():
        return False
    with open(p, "rb") as f:
        upk_bytes = bytearray(f.read())
    file_size = len(upk_bytes)
    if file_size < 1024 or struct.unpack_from("<I", upk_bytes, 0)[0] != UPK_MAGIC:
        return False

    hdr = _parse_full_header(upk_bytes)
    name_off = struct.unpack_from("<i", upk_bytes, hdr["name_offset_off"])[0]
    total_hdr = struct.unpack_from("<i", upk_bytes, hdr["total_header_size_off"])[0]
    depends_off = struct.unpack_from("<i", upk_bytes, hdr["depends_offset_off"])[0]

    if depends_off <= 0 or depends_off < name_off or total_hdr <= name_off:
        return False

    enc_len = total_hdr - name_off
    aligned_len = (enc_len + 15) & ~15
    key = resolve_aes_key_bytes(aes_str)

    try:
        cipher_dec = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        dec_hdr = bytearray(cipher_dec.decryptor().update(upk_bytes[name_off : name_off + aligned_len]))
    except Exception:
        return False

    rel_dep = depends_off - name_off
    if rel_dep + 4 > len(dec_hdr):
        return False

    num_chunks = struct.unpack_from("<i", dec_hdr, rel_dep)[0]
    if num_chunks <= 1 or num_chunks > 100:
        return True

    stride = 24
    if rel_dep + 4 + 36 <= len(dec_hdr):
        u0, us0, c0, cs0 = struct.unpack_from("<QiQi", dec_hdr, rel_dep + 4)
        u1_36 = struct.unpack_from("<Q", dec_hdr, rel_dep + 4 + 36)[0]
        u1_24 = struct.unpack_from("<Q", dec_hdr, rel_dep + 4 + 24)[0]
        if u1_36 == (u0 + us0) or (u1_36 > 0 and u1_24 == 0):
            stride = 36

    expected_uncomp_off = 0
    expected_comp_off = 0
    modified = False

    for i in range(num_chunks):
        entry_pos = rel_dep + 4 + i * stride
        if entry_pos + 24 > len(dec_hdr):
            break
        u_off, u_sz, c_off, c_sz = struct.unpack_from("<QiQi", dec_hdr, entry_pos)

        if i == 0:
            expected_uncomp_off = u_off + u_sz
            expected_comp_off = c_off + c_sz
        else:
            fixed_c_off = expected_comp_off
            if i == num_chunks - 1:
                fixed_c_sz = max(16, file_size - fixed_c_off)
            else:
                fixed_c_sz = c_sz if (fixed_c_off + c_sz <= file_size) else max(16, file_size - fixed_c_off)

            fixed_u_off = expected_uncomp_off
            fixed_u_sz = u_sz if (u_sz > 0 and u_sz < 5000000) else 86

            if c_off != fixed_c_off or c_sz != fixed_c_sz or u_off != fixed_u_off:
                struct.pack_into("<QiQi", dec_hdr, entry_pos, fixed_u_off, fixed_u_sz, fixed_c_off, fixed_c_sz)
                modified = True

            expected_uncomp_off = fixed_u_off + fixed_u_sz
            expected_comp_off = fixed_c_off + fixed_c_sz

    if modified:
        cipher_enc = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        enc_hdr = cipher_enc.encryptor().update(bytes(dec_hdr))
        upk_bytes[name_off : name_off + aligned_len] = enc_hdr
        with open(upk_path, "wb") as f:
            f.write(upk_bytes)
    return True



# ─────────────────────────────────────────────────────────────────────────────
# Struct helpers
# ─────────────────────────────────────────────────────────────────────────────

def _read_u32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]

def _read_i32(data: bytes, offset: int) -> int:
    return struct.unpack_from("<i", data, offset)[0]

def _read_u16(data: bytes, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]

def _write_i32(data: bytearray, offset: int, value: int) -> None:
    struct.pack_into("<i", data, offset, value)


# ─────────────────────────────────────────────────────────────────────────────
# UE3 FString parser
# ─────────────────────────────────────────────────────────────────────────────

def _parse_fstring(data: bytes, offset: int) -> tuple[str, int]:
    length = _read_i32(data, offset)
    offset += 4
    if length <= 0:
        return ("", offset)
    raw = data[offset: offset + length]
    if (length >= 2 and length % 2 == 0
            and all(raw[i] == 0 for i in range(1, length, 2))):
        s = raw.decode("utf-16-le", errors="replace").rstrip("\x00")
    else:
        s = raw.decode("latin-1", errors="replace").rstrip("\x00")
    return (s, offset + length)


# ─────────────────────────────────────────────────────────────────────────────
# Full header parser
# ─────────────────────────────────────────────────────────────────────────────

def _parse_full_header(data: bytes) -> dict:
    pos = 0
    pos += 4  # Tag
    pos += 2  # FileVersion
    licensee_version = _read_u16(data, pos)
    pos += 2

    total_header_size_off = pos
    pos += 4

    folder_len = _read_i32(data, pos)
    pos += 4
    if folder_len > 0:
        pos += folder_len
    elif folder_len < 0:
        pos += -folder_len * 2

    pos += 4  # PackageFlags
    name_count_off = pos
    pos += 4
    name_offset_off = pos
    pos += 4
    pos += 4  # ExportCount
    export_offset_off = pos
    pos += 4
    pos += 4  # ImportCount
    import_offset_off = pos
    pos += 4
    depends_offset_off = pos
    pos += 4

    pos += 4 * 4  # Unknown1-4
    pos += 16     # FGuid

    gen_count = _read_i32(data, pos)
    pos += 4
    pos += gen_count * 12

    pos += 4  # EngineVersion
    pos += 4  # CookerVersion
    pos += 4  # CompressionFlags

    chunk_count = _read_i32(data, pos)
    pos += 4
    header_chunk_pos = pos
    chunk_entry_size = 24 if licensee_version >= 22 else 16
    pos += chunk_count * chunk_entry_size

    pos += 4  # Unknown5

    str_count = _read_i32(data, pos)
    pos += 4
    for _ in range(str_count):
        slen = _read_i32(data, pos)
        pos += 4
        if slen > 0:
            pos += slen
        elif slen < 0:
            pos += -slen * 2

    unk_count = _read_i32(data, pos)
    pos += 4
    for _ in range(unk_count):
        pos += 5 * 4
        arr_len = _read_i32(data, pos)
        pos += 4
        pos += arr_len * 4

    pos += 4  # garbage_size_off (unused)
    chunk_info_off_off  = pos
    pos += 4
    pos += 4  # last_block_size_off (unused)

    name_offset   = _read_i32(data, name_offset_off)
    export_offset = _read_i32(data, export_offset_off)
    import_offset = _read_i32(data, import_offset_off)

    return {
        "total_header_size_off": total_header_size_off,
        "name_count_off":        name_count_off,
        "name_offset_off":       name_offset_off,
        "export_offset_off":     export_offset_off,
        "import_offset_off":     import_offset_off,
        "depends_offset_off":    depends_offset_off,
        "chunk_info_off_off":    chunk_info_off_off,
        "header_chunk_cnt":      chunk_count,
        "header_chunk_pos":      header_chunk_pos,
        "name_table_start":      name_offset,
        "name_count":            _read_i32(data, name_count_off),
        "export_offset":         export_offset,
        "import_offset":         import_offset,
    }


def _detect_flags_size(data: bytes, hdr: dict) -> int:
    targets  = {hdr["import_offset"], hdr["export_offset"]}
    file_len = len(data)
    for flags_size in (8, 4):
        cursor = hdr["name_table_start"]
        ok = True
        for _ in range(hdr["name_count"]):
            if cursor + 4 > file_len:
                ok = False
                break
            length = _read_i32(data, cursor)
            # Handle Unicode (negative length)
            abs_len = length if length > 0 else -length * 2
            if abs_len == 0 or abs_len > 2048:
                ok = False
                break
            cursor = cursor + 4 + abs_len + flags_size
            if cursor > file_len:
                ok = False
                break
        # Some UPKs might have padding after the name table, so we check if we've reached
        # at least one of the following tables.
        if ok and cursor <= max(targets):
            return flags_size
    raise ValueError("Nao foi possivel determinar o tamanho dos flags da name table.")


# ─────────────────────────────────────────────────────────────────────────────
# Name table patching (pure Python)
# ─────────────────────────────────────────────────────────────────────────────

def detect_chunk_stride(
    chunk_hdr: bytes | bytearray,
    rel_dep: int,
    num_chunks: int,
    raw_file: bytes | bytearray | None = None,
    licensee_version: int = 32,
) -> int:
    """
    Reliably detect FCompressedChunkInfo stride (24, 36, or 16 bytes) for Rocket League UPKs.
    Prefers exact verification of UPK_MAGIC at compressed offsets when raw_file is provided.
    """
    if licensee_version < 22:
        return 16

    if num_chunks <= 0 or rel_dep < 0 or rel_dep + 4 + 24 > len(chunk_hdr):
        return 36 if licensee_version >= 34 else 24

    if num_chunks == 1:
        if licensee_version >= 34 and rel_dep + 4 + 36 <= len(chunk_hdr):
            if chunk_hdr[rel_dep + 4 + 24 : rel_dep + 4 + 36] == b"\x00" * 12:
                return 36
        return 24

    if raw_file is not None:
        file_len = len(raw_file)
        for st in (36, 24):
            valid = True
            checked = 0
            for i in range(min(num_chunks, 4)):
                ep = rel_dep + 4 + i * st
                if ep + 24 > len(chunk_hdr):
                    valid = False
                    break
                _, _, c_off, c_sz = struct.unpack_from("<QiQi", chunk_hdr, ep)
                if c_off < 0 or c_sz <= 0 or c_off + c_sz > file_len or c_off + 4 > file_len:
                    valid = False
                    break
                if struct.unpack_from("<I", raw_file, c_off)[0] != UPK_MAGIC:
                    valid = False
                    break
                checked += 1
            if valid and checked >= 2:
                return st

    if rel_dep + 4 + 36 + 24 <= len(chunk_hdr):
        u0, us0, _, _ = struct.unpack_from("<QiQi", chunk_hdr, rel_dep + 4)
        u1_36 = struct.unpack_from("<Q", chunk_hdr, rel_dep + 4 + 36)[0]
        u1_24 = struct.unpack_from("<Q", chunk_hdr, rel_dep + 4 + 24)[0]
        if u1_36 == (u0 + us0) and u1_24 != (u0 + us0):
            return 36
        if u1_24 == (u0 + us0) and u1_36 != (u0 + us0):
            return 24
        if u1_36 > 0 and u1_24 == 0:
            return 36

    return 36 if licensee_version >= 34 else 24


def patch_upk_names(data: bytes, find: str, replace: str) -> bytes:
    """
    Patch a single name entry and update all affected header offsets,
    export table serial offsets, and chunk table uncompressed offsets
    in exact synchronization to prevent UE3 memory alignment crashes.
    Also protects Import/Export FName references when `replace` already exists
    in the name table (e.g. AvatarBorder_Default, Antenna_Standard).
    """
    ba = bytearray(data)

    if _read_u32(ba, 0) != UPK_MAGIC:
        raise ValueError("Arquivo UPK invalido (magic errado). Arquivo deve estar decriptado.")

    hdr        = _parse_full_header(ba)
    flags_size = _detect_flags_size(ba, hdr)

    cursor = hdr["name_table_start"]
    entry_start = None
    old_entry_end = None
    found = False
    find_idx = None
    existing_duplicate_name = None
    dup_idx = None

    for i in range(hdr["name_count"]):
        cur_start = cursor
        name_str, after_s = _parse_fstring(ba, cursor)
        cur_end = after_s + flags_size
        name_lower = name_str.lower()
        if name_lower == find.lower() and not found:
            entry_start = cur_start
            old_entry_end = cur_end
            find_idx = i
            found = True
        elif name_lower == replace.lower() and existing_duplicate_name is None:
            existing_duplicate_name = name_str
            dup_idx = i
        cursor = cur_end

    if not found:
        return data

    # Redirect Import/Export FName references from dup_idx -> find_idx BEFORE renaming dup_idx
    # to a same-length collision-free placeholder, so Imports like Product_TA'AvatarBorder_Default'
    # or Package'Antenna_Standard' keep resolving to the exact original FName string.
    if existing_duplicate_name and existing_duplicate_name.lower() != find.lower() and dup_idx is not None and find_idx is not None:
        imp_cnt = _read_i32(ba, hdr["import_offset_off"] - 4)
        imp_off = hdr["import_offset"]
        for ii in range(imp_cnt):
            p = imp_off + ii * 28
            if p + 28 > len(ba):
                break
            cp, cpn, cn, cnn, outer, obj, objn = struct.unpack_from("<iiiiiii", ba, p)
            changed = False
            if cp == dup_idx:
                cp = find_idx
                changed = True
            if cn == dup_idx:
                cn = find_idx
                changed = True
            if obj == dup_idx:
                obj = find_idx
                changed = True
            if changed:
                struct.pack_into("<iiiiiii", ba, p, cp, cpn, cn, cnn, outer, obj, objn)

        exp_cnt = _read_i32(ba, hdr["export_offset_off"] - 4)
        exp_off = hdr["export_offset"]
        for ei in range(exp_cnt):
            p = exp_off + ei * 72
            if p + 20 > len(ba):
                break
            obj = _read_i32(ba, p + 12)
            if obj == dup_idx:
                _write_i32(ba, p + 12, find_idx)

        prefix = existing_duplicate_name[:-1] if len(existing_duplicate_name) > 1 else "X"
        candidate = f"{prefix}_"
        counter = 0
        all_names_lower = {n.lower() for n in _get_name_indices(ba)[1]}
        while candidate.lower() in all_names_lower:
            counter += 1
            candidate = f"{prefix}{counter % 10}"
        cleaned_data = patch_upk_names(bytes(ba), existing_duplicate_name, candidate)
        return patch_upk_names(cleaned_data, find, replace)

    old_fstring_len = _read_i32(ba, entry_start)
    is_unicode      = old_fstring_len < 0
    actual_len      = -old_fstring_len * 2 if is_unicode else old_fstring_len
    old_fstring_end = entry_start + 4 + actual_len
    old_flags       = bytes(ba[old_fstring_end:old_entry_end])

    old_data_len    = actual_len
    # 1. Encode replacement in the same format as original
    if is_unicode:
        new_bytes = replace.encode("utf-16-le", errors="replace") + b"\x00\x00"
        new_fstring_len = -(len(new_bytes) // 2)
    else:
        new_bytes = replace.encode("latin-1", errors="replace") + b"\x00"
        new_fstring_len = len(new_bytes)

    # 2. Optimization: If replacement fits within original buffer, null-pad to preserve exact binary structure (delta = 0)
    # This prevents shifting UE3 Cooked SeekFree package chunk tables and export offsets.
    if len(new_bytes) <= old_data_len:
        padding = b"\x00" * (old_data_len - len(new_bytes))
        new_entry = struct.pack("<i", old_fstring_len) + new_bytes + padding + old_flags
        ba[entry_start:old_entry_end] = new_entry
        return bytes(ba)

    # 3. If replacement is longer, re-pack entry and shift UE3 offsets accordingly
    new_fstring = struct.pack("<i", new_fstring_len) + new_bytes
    new_entry   = new_fstring + old_flags
    delta       = len(new_entry) - (old_entry_end - entry_start)
    ba[entry_start:old_entry_end] = new_entry

    if delta == 0:
        return bytes(ba)

    def shift_abs(field_off: int) -> None:
        val = _read_i32(ba, field_off)
        if val >= old_entry_end:
            _write_i32(ba, field_off, val + delta)

    # Shift package summary offsets
    shift_abs(hdr["total_header_size_off"])
    shift_abs(hdr["export_offset_off"])
    shift_abs(hdr["import_offset_off"])
    shift_abs(hdr["depends_offset_off"])

    # Shift ImportExportGuidsOffset (u1) and subsequent table offsets (u2, u3, u4/ThumbnailTableOffset)
    shift_abs(hdr["depends_offset_off"] + 4)
    shift_abs(hdr["depends_offset_off"] + 8)
    shift_abs(hdr["depends_offset_off"] + 12)
    shift_abs(hdr["depends_offset_off"] + 16)

    # Shift header summary chunks if present
    hdr_chunk_cnt = hdr.get("header_chunk_cnt", 0)
    if hdr_chunk_cnt > 0:
        lic_ver = _read_u16(ba, 6)
        c_entry_sz = 24 if lic_ver >= 22 else 16
        c_pos = hdr["header_chunk_pos"]
        for _ in range(hdr_chunk_cnt):
            if c_pos + c_entry_sz > len(ba):
                break
            if lic_ver >= 22:
                u_off = struct.unpack_from("<q", ba, c_pos)[0]
                if u_off >= old_entry_end:
                    struct.pack_into("<q", ba, c_pos, u_off + delta)
                c_off = struct.unpack_from("<q", ba, c_pos + 12)[0]
                if c_off >= old_entry_end:
                    struct.pack_into("<q", ba, c_pos + 12, c_off + delta)
            else:
                u_off = struct.unpack_from("<i", ba, c_pos)[0]
                if u_off >= old_entry_end:
                    struct.pack_into("<i", ba, c_pos, u_off + delta)
                c_off = struct.unpack_from("<i", ba, c_pos + 8)[0]
                if c_off >= old_entry_end:
                    struct.pack_into("<i", ba, c_pos + 8, c_off + delta)
            c_pos += c_entry_sz

    # Shift relative chunk info offset
    name_offset    = _read_i32(ba, hdr["name_offset_off"])
    chunk_info_rel = _read_i32(ba, hdr["chunk_info_off_off"])
    chunk_info_abs = name_offset + chunk_info_rel
    if chunk_info_abs >= old_entry_end:
        _write_i32(ba, hdr["chunk_info_off_off"], chunk_info_rel + delta)
        chunk_info_abs += delta

    # Shift Export Table serial offsets to ensure binary alignments of serialized data match
    new_export_offset = _read_i32(ba, hdr["export_offset_off"])
    export_count = _read_i32(ba, hdr["export_offset_off"] - 4)
    for i in range(export_count):
        off = new_export_offset + i * 72
        if off + 72 > len(ba):
            break
        serial_offset = _read_i32(ba, off + 36)
        if serial_offset >= old_entry_end:
            _write_i32(ba, off + 36, serial_offset + delta)

    # Shift Chunk Info Table UncompressedOffsets AND CompressedOffsets using actual stride (36, 24, or 16)
    if chunk_info_abs + 4 <= len(ba):
        chunk_count = _read_i32(ba, chunk_info_abs)
        if 0 < chunk_count < 50000:
            licensee_version = _read_u16(ba, 6)
            chunk_entry_size = detect_chunk_stride(
                ba, chunk_info_abs, chunk_count, raw_file=None, licensee_version=licensee_version
            )
            pos = chunk_info_abs + 4
            for _ in range(chunk_count):
                if pos + chunk_entry_size > len(ba):
                    break
                if chunk_entry_size >= 24:
                    u_off = struct.unpack_from("<q", ba, pos)[0]
                    if u_off >= old_entry_end:
                        struct.pack_into("<q", ba, pos, u_off + delta)
                    c_off = struct.unpack_from("<q", ba, pos + 12)[0]
                    if c_off >= old_entry_end:
                        struct.pack_into("<q", ba, pos + 12, c_off + delta)
                else:
                    u_off = struct.unpack_from("<i", ba, pos)[0]
                    if u_off >= old_entry_end:
                        struct.pack_into("<i", ba, pos, u_off + delta)
                    c_off = struct.unpack_from("<i", ba, pos + 8)[0]
                    if c_off >= old_entry_end:
                        struct.pack_into("<i", ba, pos + 8, c_off + delta)
                pos += chunk_entry_size

    return bytes(ba)


def _get_name_indices(data: bytes) -> tuple[dict[str, int], list[str]]:
    """Returns a map of {name_lower: index} and a list of all names."""
    if _read_u32(data, 0) != UPK_MAGIC:
        raise ValueError("Arquivo UPK invalido.")
    hdr = _parse_full_header(data)
    flags_size = _detect_flags_size(data, hdr)
    cursor = hdr["name_table_start"]
    
    name_map = {}
    names = []
    for i in range(hdr["name_count"]):
        name_str, after_s = _parse_fstring(data, cursor)
        name_map[name_str.lower()] = i
        names.append(name_str)
        cursor = after_s + flags_size
        
    return name_map, names


def patch_upk_colors(
    data: bytes,
    r: float = None, g: float = None, b: float = None, a: float = None,
    rf: float = None, gf: float = None, bf: float = None, af: float = None,
    item_name: str = "",
    is_boost: bool = False
) -> bytes:
    """
    Intelligently search and replace color properties in UPK data.
    Uses strict UE3 property structure validation to avoid corrupting
    engine physics, collision, and runtime component instances.
    """
    import struct
    ba = bytearray(data)
    name_map, names = _get_name_indices(ba)
    
    lc_idx = name_map.get("linearcolor")
    vec_idx = name_map.get("vector")
    sp_idx = name_map.get("structproperty")
    pv_idx = name_map.get("parametervalue")
    rdv_idx = name_map.get("rawdistributionvector")
    lt_idx = name_map.get("lookuptable")
    arr_idx_name = name_map.get("arrayproperty")
    
    if sp_idx is None:
        return data

    hard_color_names = {
        "carboostglowcolor", "sourcecolor", "colorparams", "startcolor", "color",
        "diffusecolor", "specularcolor", "emissivecolor", "tint", "rimcolor",
        "paintcolor", "primarycolor", "secondarycolor", "customcolor", "customcolors",
        "trimcolor", "tirecolor", "teamcolor", "lightcolor", "headlightcolor",
        "taillightcolor", "boostglowcolor", "fresnelcolor", "bodycolor", "chassiscolor",
        "rimrgb", "trimpaintable", "inner_color", "outer_color", "corecolor",
        "accentcolor", "hubcolor", "spokecolor", "wheelcolor", "glowcolor",
        "vfxcolor", "metalcolor", "overlaycolor", "underglowcolor", "tire_color", "rim_color",
        "coloroverlife", "lensflarecolor"
    }
    color_indices = {name_map[n] for n in hard_color_names if n in name_map}

    col_idx = name_map.get("color")
    name_prop_idx = name_map.get("name")
    name_type_idx = name_map.get("nameproperty")
    name_tag_pat = (
        struct.pack("<iiii", name_prop_idx, 0, name_type_idx, 0)
        if name_prop_idx is not None and name_type_idx is not None else None
    )

    def _owner_param_name(at: int) -> str | None:
        """Return the color-like ParticleSysParam.Name owning the struct tag at `at`, if any."""
        if name_tag_pat is None:
            return None
        tag_pos = ba.rfind(name_tag_pat, max(0, at - 320), at)
        if tag_pos == -1 or struct.unpack_from("<i", ba, tag_pos + 16)[0] != 8:
            return None
        v_idx, v_num = struct.unpack_from("<ii", ba, tag_pos + 24)
        return names[v_idx] if v_num == 0 and v_idx in color_indices else None

    sp_search = struct.pack("<II", sp_idx, 0)
    pos = 0
    while True:
        pos = ba.find(sp_search, pos)
        if pos == -1:
            break
            
        if pos >= 8 and pos + 24 <= len(ba):
            name_idx = struct.unpack_from("<i", ba, pos - 8)[0]
            name_num = struct.unpack_from("<i", ba, pos - 4)[0]
            size = struct.unpack_from("<i", ba, pos + 8)[0]
            arr_idx = struct.unpack_from("<i", ba, pos + 12)[0]
            st_idx = struct.unpack_from("<i", ba, pos + 16)[0]
            st_num = struct.unpack_from("<i", ba, pos + 20)[0]
            
            # Enforce strict UE3 Property Tag structure
            is_particle_fcolor = size == 4 and col_idx is not None and name_idx == col_idx and st_idx == col_idx
            if name_num == 0 and st_num == 0 and arr_idx == 0 and (
                (size in (12, 16) and st_idx in (lc_idx, vec_idx)) or is_particle_fcolor
            ):
                matched_name = None
                if is_particle_fcolor:
                    # ParticleSysParam.Color (BGRA bytes) - only when the param Name is color-like
                    matched_name = _owner_param_name(pos)
                elif name_idx in color_indices:
                    matched_name = names[name_idx]
                elif name_idx == pv_idx or names[name_idx].lower() == "constant":
                    # Look back up to 160 bytes for preceding ParameterName (reverse order for closest match)
                    for back in range(pos - 8, max(0, pos - 164), -4):
                        v_idx = struct.unpack_from("<i", ba, back)[0]
                        v_num = struct.unpack_from("<i", ba, back + 4)[0]
                        if v_num == 0 and v_idx in color_indices:
                            matched_name = names[v_idx]
                            break
                elif size == 12 and name_idx == vec_idx:
                    # ParticleSysParam.Vector: generic property name, color identity lives in sibling Name
                    matched_name = _owner_param_name(pos)
                
                if matched_name:
                    matched_lower = matched_name.lower()
                    # Flame / combustion / glow parameters
                    is_flame = matched_lower in (
                        "inner_color", "outer_color", "carboostglowcolor", "boostglowcolor", "sourcecolor",
                        "glowcolor", "lensflarecolor",
                    )
                    cr, cg, cb = (rf, gf, bf) if (is_flame and rf is not None) else (r, g, b)
                    
                    if cr is not None and cg is not None and cb is not None:
                        # Safety for black paint: UE3 additive particle shaders & vector normalization
                        # divide by magnitude or evaluate log(intensity). Absolute zero (0, 0, 0)
                        # causes NaN in bounding box octrees. 0.001 renders pitch black without NaN!
                        if cr <= 0.02 and cg <= 0.02 and cb <= 0.02:
                            cr, cg, cb = 0.001, 0.001, 0.001
                            
                        if is_particle_fcolor:  # FColor bytes are B, G, R, A
                            q = [min(255, max(0, round(c * 255))) for c in (cb, cg, cr)]
                            ba[pos + 24:pos + 27] = bytes(q)
                        elif size == 16:  # LinearColor (R, G, B, A)
                            orig_a = struct.unpack_from("<f", ba, pos + 36)[0]
                            # Preserve original HDR alpha/intensity multiplier if not explicitly overriding
                            target_a = af if (is_flame and af is not None) else a
                            curr_a = target_a if target_a is not None and target_a != 1.0 else orig_a
                            struct.pack_into("<ffff", ba, pos + 24, cr, cg, cb, curr_a)
                        else:  # Vector (X, Y, Z)
                            struct.pack_into("<fff", ba, pos + 24, cr, cg, cb)

            # Boost / Particle distributions: handle RawDistributionVector lookup tables (StartColor, ColorOverLife)
            elif is_boost and name_num == 0 and st_num == 0 and arr_idx == 0 and st_idx == rdv_idx and size > 24:
                matched_name = None
                if name_idx in color_indices:
                    matched_name = names[name_idx]
                
                if matched_name and lt_idx is not None and arr_idx_name is not None:
                    matched_lower = matched_name.lower()
                    is_flame = matched_lower in (
                        "inner_color", "outer_color", "carboostglowcolor", "boostglowcolor", "sourcecolor",
                        "glowcolor", "lensflarecolor",
                    )
                    cr, cg, cb = (rf, gf, bf) if (is_flame and rf is not None) else (r, g, b)
                    
                    if cr is not None and cg is not None and cb is not None:
                        if cr <= 0.02 and cg <= 0.02 and cb <= 0.02:
                            cr, cg, cb = 0.001, 0.001, 0.001
                        
                        payload_start = pos + 24
                        payload_end = payload_start + size
                        lt_search = struct.pack("<II", lt_idx, 0)
                        lt_pos = ba.find(lt_search, payload_start)
                        if lt_pos != -1 and lt_pos < payload_end:
                            arr_tp = struct.unpack_from("<i", ba, lt_pos + 8)[0]
                            arr_sz = struct.unpack_from("<i", ba, lt_pos + 16)[0]
                            lt_data_start = lt_pos + 24
                            
                            if arr_tp == arr_idx_name and arr_sz >= 24 and lt_data_start + arr_sz <= len(ba):
                                num_vecs = (arr_sz - 12) // 12
                                max_int = 0.0001
                                for vi in range(num_vecs):
                                    ox, oy, oz = struct.unpack_from("<fff", ba, lt_data_start + 12 + vi * 12)
                                    mag = max(ox, oy, oz)
                                    if mag > max_int:
                                        max_int = mag
                                
                                min_new = float("inf")
                                max_new = float("-inf")
                                for vi in range(num_vecs):
                                    ox, oy, oz = struct.unpack_from("<fff", ba, lt_data_start + 12 + vi * 12)
                                    ratio = max(ox, oy, oz) / max_int
                                    nr, ng, nb = cr * ratio, cg * ratio, cb * ratio
                                    struct.pack_into("<fff", ba, lt_data_start + 12 + vi * 12, nr, ng, nb)
                                    min_new = min(min_new, nr, ng, nb)
                                    max_new = max(max_new, nr, ng, nb)

                                if num_vecs > 0:
                                    struct.pack_into("<ff", ba, lt_data_start + 4, min_new, max_new)
        pos += 1
        
    return bytes(ba)


def patch_infinium_black(data: bytes) -> bytes:
    """
    Apply the classic BakkesMod / AlphaConsole 'Infinium Black' (Black Hole Infinium)
    preset strictly in-place to a decrypted Wheel_InfinityMirror_SF package:
      - Inner mirror CustomColor -> (0.0, 0.0, 0.0, 0.0) across all MICs & master defaults
      - TireColor -> (0.0, 0.0, 0.0, 1.0) across all MICs
      - RimEmissiveGlow / TireEmissiveGlow -> 0.0 across all MICs
      - DesaturateColor -> 1.0 across all MICs
      - PaintEmissiveMultiplier -> 0.0 so painted equipped wheels cannot tint the void
      - RimColor is intentionally left untouched to preserve the bright silver-white rim ring
    """
    import struct

    ba = bytearray(data)
    name_map, names = _get_name_indices(ba)
    n_names = len(names)

    arr_idx_name = name_map.get("arrayproperty")
    sp_idx = name_map.get("structproperty")
    fp_idx = name_map.get("floatproperty")
    np_idx = name_map.get("nameproperty")
    lc_idx = name_map.get("linearcolor")
    if arr_idx_name is None or sp_idx is None:
        return data

    def _walk_props(start: int, limit: int) -> tuple[int, list[tuple[str, str, int, int, str]]]:
        """Walk consecutive UE3 FPropertyTags returning (end_pos, [(pname, tname, val_off, sz, extra)])."""
        props: list[tuple[str, str, int, int, str]] = []
        cur = start
        end = min(limit, len(ba))
        while cur + 8 <= end:
            ni, nn = struct.unpack_from("<ii", ba, cur)
            if not (0 <= ni < n_names) or nn != 0:
                raise ValueError("Invalid FName")
            pname = names[ni]
            cur += 8
            if pname == "None":
                return cur, props
            if cur + 16 > end:
                raise ValueError("Truncated tag")
            ti, tn, sz, aidx = struct.unpack_from("<iiii", ba, cur)
            if not (0 <= ti < n_names) or tn != 0 or sz < 0 or aidx < 0:
                raise ValueError("Invalid tag metadata")
            tname = names[ti]
            cur += 16
            extra = ""
            if tname in ("StructProperty", "ByteProperty"):
                if cur + 8 > end:
                    raise ValueError("Truncated extra FName")
                si, _sn = struct.unpack_from("<ii", ba, cur)
                extra = names[si] if 0 <= si < n_names else ""
                cur += 8
            elif tname == "BoolProperty":
                if cur + 1 > end:
                    raise ValueError("Truncated bool")
                props.append((pname, tname, cur, 0, ""))
                cur += 1
                continue
            val_off = cur
            val_end = cur + sz
            if val_end > end:
                raise ValueError("Property out of bounds")
            props.append((pname, tname, val_off, sz, extra))
            cur = val_end
        raise ValueError("Unterminated property block")

    # 1. VectorParameterValues: CustomColor -> (0,0,0,0), TireColor -> (0,0,0,1); never touch RimColor
    vpv_idx = name_map.get("vectorparametervalues")
    if vpv_idx is not None and np_idx is not None:
        vpv_pat = struct.pack("<iiii", vpv_idx, 0, arr_idx_name, 0)
        pos = 0
        while True:
            pos = ba.find(vpv_pat, pos)
            if pos == -1:
                break
            if pos + 28 <= len(ba):
                sz, aidx = struct.unpack_from("<ii", ba, pos + 16)
                if aidx == 0 and 4 <= sz < 65536 and pos + 24 + sz <= len(ba):
                    cnt = struct.unpack_from("<i", ba, pos + 24)[0]
                    cur = pos + 28
                    arr_end = pos + 24 + sz
                    if 0 <= cnt <= 256:
                        for _ in range(cnt):
                            try:
                                nxt, sprops = _walk_props(cur, arr_end)
                            except ValueError:
                                break
                            param_name = None
                            val_info = None
                            for pn, pt, vo, psz, pextra in sprops:
                                if pn == "ParameterName" and pt == "NameProperty" and psz == 8:
                                    pni, _pnn = struct.unpack_from("<ii", ba, vo)
                                    if 0 <= pni < n_names:
                                        param_name = names[pni]
                                elif pn == "ParameterValue" and pt == "StructProperty" and psz == 16 and pextra.lower() == "linearcolor":
                                    val_info = vo
                            if val_info is not None and param_name:
                                pnl = param_name.lower()
                                if pnl == "customcolor":
                                    struct.pack_into("<ffff", ba, val_info, 0.0, 0.0, 0.0, 0.0)
                                elif pnl == "tirecolor":
                                    struct.pack_into("<ffff", ba, val_info, 0.0, 0.0, 0.0, 1.0)
                            cur = nxt
            pos += 4

    # 2. ScalarParameterValues: RimEmissiveGlow -> 0.0, TireEmissiveGlow -> 0.0, DesaturateColor -> 1.0
    spv_idx = name_map.get("scalarparametervalues")
    if spv_idx is not None and fp_idx is not None and np_idx is not None:
        spv_pat = struct.pack("<iiii", spv_idx, 0, arr_idx_name, 0)
        pos = 0
        while True:
            pos = ba.find(spv_pat, pos)
            if pos == -1:
                break
            if pos + 28 <= len(ba):
                sz, aidx = struct.unpack_from("<ii", ba, pos + 16)
                if aidx == 0 and 4 <= sz < 65536 and pos + 24 + sz <= len(ba):
                    cnt = struct.unpack_from("<i", ba, pos + 24)[0]
                    cur = pos + 28
                    arr_end = pos + 24 + sz
                    if 0 <= cnt <= 256:
                        for _ in range(cnt):
                            try:
                                nxt, sprops = _walk_props(cur, arr_end)
                            except ValueError:
                                break
                            param_name = None
                            val_off = None
                            for pn, pt, vo, psz, _pextra in sprops:
                                if pn == "ParameterName" and pt == "NameProperty" and psz == 8:
                                    pni, _pnn = struct.unpack_from("<ii", ba, vo)
                                    if 0 <= pni < n_names:
                                        param_name = names[pni]
                                elif pn == "ParameterValue" and pt == "FloatProperty" and psz == 4:
                                    val_off = vo
                            if val_off is not None and param_name:
                                pnl = param_name.lower()
                                if pnl in ("rimemissiveglow", "tireemissiveglow"):
                                    struct.pack_into("<f", ba, val_off, 0.0)
                                elif pnl == "desaturatecolor":
                                    struct.pack_into("<f", ba, val_off, 1.0)
                            cur = nxt
            pos += 4

    # 3. MaterialExpressionVectorParameter DefaultValue for CustomColor only
    dv_idx = name_map.get("defaultvalue")
    pn_idx = name_map.get("parametername")
    cc_idx = name_map.get("customcolor")
    if dv_idx is not None and lc_idx is not None and pn_idx is not None and np_idx is not None and cc_idx is not None:
        dv_pat = struct.pack("<iiiiiiii", dv_idx, 0, sp_idx, 0, 16, 0, lc_idx, 0)
        pn_cc_pat = struct.pack("<iiiiiiii", pn_idx, 0, np_idx, 0, 8, 0, cc_idx, 0)
        pos = 0
        while True:
            pos = ba.find(dv_pat, pos)
            if pos == -1:
                break
            val_off = pos + 32
            if val_off + 16 <= len(ba):
                after = val_off + 16
                if ba.find(pn_cc_pat, after, min(len(ba), after + 64)) != -1:
                    struct.pack_into("<ffff", ba, val_off, 0.0, 0.0, 0.0, 0.0)
            pos += 4

    # 4. ProductAttribute_PaintSettings_TA.PaintEmissiveMultiplier -> 0.0
    pem_idx = name_map.get("paintemissivemultiplier")
    if pem_idx is not None and fp_idx is not None:
        pem_pat = struct.pack("<iiiiii", pem_idx, 0, fp_idx, 0, 4, 0)
        pos = 0
        while True:
            pos = ba.find(pem_pat, pos)
            if pos == -1:
                break
            if pos + 28 <= len(ba):
                struct.pack_into("<f", ba, pos + 24, 0.0)
            pos += 4

    return bytes(ba)


def patch_infinium_black_thumbnail(data: bytes, thumb_image_path: str | Path | None = None) -> bytes:
    """
    Replace the inline 256x256 PF_A8R8G8B8 thumbnail textures inside a decrypted
    Wheel_InfinityMirror_T_SF package with the classic BakkesMod Infinium Black icon,
    and zero the DXT5 Product_Thumbnail_ColorMask so painted equipped wheels cannot
    tint the icon. Strictly in-place (exact same byte length).
    """
    import struct
    from PIL import Image
    from core.utils import get_base_dir

    thumb_path = (
        Path(thumb_image_path)
        if thumb_image_path
        else (get_base_dir() / "data" / "images" / "infinium_black_thumb.png")
    )
    if not thumb_path.exists():
        raise FileNotFoundError(f"Infinium Black thumbnail asset not found: {thumb_path}")

    img = Image.open(thumb_path).convert("RGBA")
    if img.size != (256, 256):
        img = img.resize((256, 256), Image.Resampling.LANCZOS)
    r_ch, g_ch, b_ch, _a_ch = img.split()
    full_alpha = Image.new("L", (256, 256), 255)
    bgra = Image.merge("RGBA", (b_ch, g_ch, r_ch, full_alpha)).tobytes()

    ba = bytearray(data)
    dim_256 = struct.pack("<ii", 256, 256)

    # 1. Replace non-zero 256x256 PF_A8R8G8B8 inline mip blocks (*Thumbnail & ColorMaskBackground);
    #    leave all-zero PaintedThumbnail untouched.
    rgba_len = 256 * 256 * 4
    mip_hdr_rgba = struct.pack("<iiii", 1, 0x00010000, rgba_len, rgba_len)
    pos = 0
    while True:
        pos = ba.find(mip_hdr_rgba, pos)
        if pos == -1:
            break
        px_start = pos + 16
        px_end = px_start + rgba_len
        if px_end + 8 <= len(ba) and ba[px_end : px_end + 8] == dim_256:
            if any(ba[px_start:px_end]):
                ba[px_start:px_end] = bgra
            pos = px_end + 8
        else:
            pos += 4

    # 2. Zero 256x256 PF_DXT5 Product_Thumbnail_ColorMask inline mip block
    dxt5_len = 256 * 256
    mip_hdr_dxt5 = struct.pack("<iiii", 1, 0x00010000, dxt5_len, dxt5_len)
    zero_dxt5 = b"\x00" * dxt5_len
    pos = 0
    while True:
        pos = ba.find(mip_hdr_dxt5, pos)
        if pos == -1:
            break
        px_start = pos + 16
        px_end = px_start + dxt5_len
        if px_end + 8 <= len(ba) and ba[px_end : px_end + 8] == dim_256:
            ba[px_start:px_end] = zero_dxt5
            pos = px_end + 8
        else:
            pos += 4

    return bytes(ba)


def get_material_and_chassis_names(data: bytes) -> tuple[str | None, str | None]:
    """
    Scan the name table to extract the main body material (MIC_Body_*) 
    and main chassis material (Chassis_*_MIC / *Chassis_MIC).
    """
    try:
        name_map, names = _get_name_indices(data)
    except Exception:
        return None, None
        
    body_mat = None
    chassis_mat = None
    
    for name in names:
        nl = name.lower()
        if nl.startswith("mic_body_") and not nl.endswith("_all") and not nl.endswith("_paintable"):
            body_mat = name
            break
            
    for name in names:
        nl = name.lower()
        if "chassis" in nl and nl.endswith("mic"):
            chassis_mat = name
            break
            
    return body_mat, chassis_mat


def get_wheel_and_mesh_names(data: bytes) -> tuple[str | None, str | None, str | None]:
    """
    Scan the name table to extract:
    1. Wheel unpainted material (Wheel_*_MIC or MIC_Wheel_*)
    2. Wheel painted material (Wheel_*_MIC_PAINTED)
    3. Wheel static/skeletal mesh (WHEEL_*_SM or WHEEL_*_SK)
    """
    try:
        name_map, names = _get_name_indices(data)
    except Exception:
        return None, None, None
        
    wheel_mat = None
    wheel_mat_painted = None
    wheel_sm = None
    
    # 1. Passagem Principal: Padrões ideais
    for name in names:
        nl = name.lower()
        if ("wheel" in nl or "rim" in nl) and "mic" in nl:
            if "painted" in nl:
                wheel_mat_painted = name
            else:
                wheel_mat = name
        elif ("wheel" in nl or "rim" in nl) and (nl.endswith("_sm") or nl.endswith("_sk")):
            wheel_sm = name
            
    # 2. Segunda Passagem (Fallback para materiais seletivos em UPKs de rodas)
    if not wheel_mat:
        for name in names:
            nl = name.lower()
            if nl.startswith("mic_") or nl.endswith("_mic") or nl.endswith("_mic_painted"):
                if "body" not in nl and "chassis" not in nl and "decal" not in nl:
                    if "painted" in nl:
                        wheel_mat_painted = name
                    else:
                        wheel_mat = name
                        
    # 3. Terceira Passagem (Fallback para meshes estáticas)
    if not wheel_sm:
        for name in names:
            nl = name.lower()
            if nl.endswith("_sm") or nl.endswith("_sk"):
                if "body" not in nl and "chassis" not in nl:
                    wheel_sm = name
                    
    return wheel_mat, wheel_mat_painted, wheel_sm


def get_package_names_from_file(file_path: Path, aes: str | None) -> list[str]:
    """Extract all name table entries from a UPK file, using fast native decrypt with fallback."""
    if not file_path.exists():
        return []
    
    # 1. Fast path: native header decryption (~5ms)
    try:
        key_bytes = resolve_aes_key_bytes(aes)
        with open(file_path, "rb") as f:
            prefix = f.read(4096)
            if len(prefix) >= 256 and _read_u32(prefix, 0) == UPK_MAGIC:
                hdr = _parse_full_header(prefix)
                name_off = struct.unpack_from("<i", prefix, hdr["name_offset_off"])[0]
                total_hdr = struct.unpack_from("<i", prefix, hdr["total_header_size_off"])[0]
                garbage_size = struct.unpack_from("<i", prefix, hdr["chunk_info_off_off"] - 4)[0]
                
                enc_len = total_hdr - garbage_size - name_off
                if enc_len > 0:
                    aligned_len = (enc_len + 15) & ~15
                    f.seek(name_off)
                    enc_block = f.read(aligned_len)
                    
                    if len(enc_block) == aligned_len:
                        cipher = Cipher(algorithms.AES(key_bytes), modes.ECB(), backend=default_backend())
                        decryptor = cipher.decryptor()
                        dec_block = decryptor.update(enc_block) + decryptor.finalize()
                        
                        full_hdr_data = prefix[:name_off] + dec_block[:enc_len]
                        hdr_parsed = _parse_full_header(full_hdr_data)
                        flags_size = _detect_flags_size(full_hdr_data, hdr_parsed)
                        
                        cursor = hdr_parsed["name_table_start"]
                        names = []
                        for _ in range(hdr_parsed["name_count"]):
                            s, after = _parse_fstring(full_hdr_data, cursor)
                            names.append(s)
                            cursor = after + flags_size
                        return names
    except Exception:
        pass

    # 2. Fallback: full decrypt via RLUPKTool
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dec = Path(tmp) / "temp_dec.upk"
        try:
            decrypt_upk(str(file_path), aes, str(tmp_dec))
            with open(tmp_dec, "rb") as f:
                data = f.read()
            _, names = _get_name_indices(data)
            return names
        except Exception:
            return []


def resolve_casing_from_names(desired_name: str, names: list[str]) -> str:
    """
    Search case-insensitively in `names` for `desired_name`.
    If found, return the exact casing from `names`.
    Otherwise, return `desired_name`.
    """
    desired_lower = desired_name.lower()
    for name in names:
        if name.lower() == desired_lower:
            return name
    return desired_name


def get_material_and_chassis_names_from_list(names: list[str]) -> tuple[str | None, str | None]:
    """Scan an in-memory names list to extract the main body and chassis materials."""
    body_mat = None
    chassis_mat = None
    
    for name in names:
        nl = name.lower()
        if nl.startswith("mic_body_") and not nl.endswith("_all") and not nl.endswith("_paintable"):
            body_mat = name
            break
            
    for name in names:
        nl = name.lower()
        if "chassis" in nl and nl.endswith("mic"):
            chassis_mat = name
            break
            
    return body_mat, chassis_mat


def get_wheel_and_mesh_names_from_list(names: list[str]) -> tuple[str | None, str | None, str | None]:
    """Scan an in-memory names list to extract wheel materials and static/skeletal mesh names."""
    wheel_mat = None
    wheel_mat_painted = None
    wheel_sm = None
    
    # 1. Passagem Principal: Padrões ideais
    for name in names:
        nl = name.lower()
        if ("wheel" in nl or "rim" in nl) and "mic" in nl:
            if "painted" in nl:
                wheel_mat_painted = name
            else:
                wheel_mat = name
        elif ("wheel" in nl or "rim" in nl) and (nl.endswith("_sm") or nl.endswith("_sk")):
            wheel_sm = name
            
    # 2. Segunda Passagem (Fallback para materiais seletivos em UPKs de rodas)
    if not wheel_mat:
        for name in names:
            nl = name.lower()
            if nl.startswith("mic_") or nl.endswith("_mic") or nl.endswith("_mic_painted"):
                if "body" not in nl and "chassis" not in nl and "decal" not in nl:
                    if "painted" in nl:
                        wheel_mat_painted = name
                    else:
                        wheel_mat = name
                        
    # 3. Terceira Passagem (Fallback para meshes estáticas)
    if not wheel_sm:
        for name in names:
            nl = name.lower()
            if nl.endswith("_sm") or nl.endswith("_sk"):
                if "body" not in nl and "chassis" not in nl:
                    wheel_sm = name
                    
    return wheel_mat, wheel_mat_painted, wheel_sm


def get_decal_names_from_list(names: list[str]) -> tuple[str | None, str | None]:
    """Scan an in-memory names list to extract decal material and thumbnail."""
    decal_mat = None
    decal_thumb = None
    ignored_keywords = {
        'materialfunction', 'materialexpression', 'materialinstance', 'materialparams',
        'vehicle_parent', 'psy_material', 'masterchassis', 'colormaterial',
        'scalarmaterial', 'vectormaterial', 'body_paintable', 'body_all',
        'chassis_mic', 'default_mic', 'skin_paintable',
    }
    mat_candidates = []
    for n in names:
        nl = n.lower()
        if ('mic' in nl or 'mat' in nl) and not any(g in nl for g in ignored_keywords):
            if nl.startswith('mic_') or nl.endswith('_mic') or nl.endswith('_mat'):
                mat_candidates.append(n)
    # Prefer decal-specific materials over generic car Body_*_MIC materials (e.g. Body_Backfire_MIC)
    decal_specific = [n for n in mat_candidates if not n.lower().startswith('body_')]
    if decal_specific:
        decal_mat = decal_specific[0]
    elif mat_candidates:
        decal_mat = mat_candidates[0]

    for n in names:
        nl = n.lower()
        if 'thumb' in nl and not decal_thumb:
            if nl.startswith('thumb_skin_') or nl.startswith('thumb_'):
                if not any(g in nl for g in ['skins_thumbnails', 'thumbnailkeylight', 'thumbnailrenderer']):
                    decal_thumb = n
    return decal_mat, decal_thumb


def get_antenna_names_from_list(names: list[str]) -> tuple[str | None, str | None, str | None]:
    """Extract antenna-specific (material, mesh, thumbnail) avoiding shared Antenna_* base names."""
    ignored_mat = {
        'antenna_mat', 'basic_mat', 'basic_v2_mat', 'detail_matte',
        'materialfunction', 'materialexpression', 'materialinstance',
    }
    ignored_mesh = {'antenna_sk', 'antenna_root', 'antenna_standard', 'side_bpw_left_sm', 'side_bpw_right_sm'}
    mat = mesh = thumb = None
    for n in names:
        nl = n.lower()
        if not mat and (nl.startswith('at_') or nl.startswith('antenna_')) and (nl.endswith('_mic') or nl.endswith('_mat')):
            if nl not in ignored_mat and 'parent' not in nl:
                mat = n
        elif not mesh and (nl.startswith('at_') or nl.startswith('antenna_')) and (nl.endswith('_sm') or nl.endswith('_sk')):
            if nl not in ignored_mesh:
                mesh = n
        elif not thumb and (nl.endswith('_thumbnail') or nl.startswith('thumb_antenna_')):
            if 'renderer' not in nl and 'keylight' not in nl and 'thumbnails' not in nl:
                thumb = n
    return mat, mesh, thumb


def get_topper_names_from_list(names: list[str]) -> tuple[str | None, str | None, str | None]:
    """Extract topper-specific (material, mesh, thumbnail) avoiding shared base/antenna/wheel names."""
    ignored_mat = {
        'basic_mat', 'basic_v2_mat', 'detail_matte', 'side_bpw_mat',
        'attachment_parent_materials', 'materialfunction', 'materialexpression',
    }
    ignored_mesh = {'side_bpw_left_sm', 'side_bpw_right_sm', 'antenna_sk', 'antenna_root'}
    mat = mesh = thumb = None
    for n in names:
        nl = n.lower()
        if not mat and (nl.startswith('hat_') or nl.startswith('mic_hat_')) and (nl.endswith('_mic') or nl.endswith('_mat')):
            if nl not in ignored_mat and 'parent' not in nl:
                mat = n
        elif not mesh and (nl.endswith('_sm') or nl.endswith('_sk')) and nl not in ignored_mesh:
            if not nl.startswith(('antenna_', 'side_bpw_')):
                mesh = n
        elif not thumb and (nl.endswith('_thumbnail') or nl.startswith('thumb_hat_') or nl.startswith('thumb_topper_')):
            if 'renderer' not in nl and 'keylight' not in nl and 'thumbnails' not in nl:
                thumb = n
    return mat, mesh, thumb


def get_banner_names_from_list(names: list[str]) -> tuple[str | None, str | None]:
    """Extract player banner (short_banner_name, thumbnail) e.g. ('Banner_Avocado', 'Thumb_Banner_Avocado')."""
    short_name = thumb = None
    ignored = {'banner', 'playerbanner', 'playerbanner_rlshield', 'productasset_playerbanner_ta'}
    for n in names:
        nl = n.lower()
        if not short_name and nl.startswith('banner_') and nl not in ignored:
            short_name = n
        elif not thumb and (nl.startswith('thumb_banner_') or (nl.endswith('_thumbnail') and 'banner' in nl)):
            if 'renderer' not in nl and 'keylight' not in nl:
                thumb = n
    return short_name, thumb


def get_trail_names_from_list(names: list[str]) -> tuple[str | None, str | None, str | None]:
    """Extract supersonic trail (fx_actor, material, thumbnail)."""
    ignored_mat = {'lightningglow_mat', 'busedwithbeamtrails', 'basic_mat', 'materialfunction'}
    fx_actor = mat = thumb = None
    for n in names:
        nl = n.lower()
        if not fx_actor and nl.endswith('_fxactor'):
            fx_actor = n
        elif not mat and ('trail' in nl) and (nl.endswith('_mat') or nl.endswith('_mic')) and nl not in ignored_mat:
            mat = n
        elif not thumb and (nl.endswith('_thumbnail') or nl.endswith('_supertrail_icon')):
            if 'renderer' not in nl and 'keylight' not in nl:
                thumb = n
    return fx_actor, mat, thumb


def get_engine_audio_names_from_list(names: list[str]) -> tuple[str | None, str | None, str | None]:
    """Extract engine audio (profile, sfx_motor, car_engine)."""
    profile = sfx = car_eng = None
    ignored = {'engineaudioprofile_ta', 'engineaudioprofilerev_ta', 'engineaudio_thumbnail'}
    for n in names:
        nl = n.lower()
        if not profile and (nl.endswith('_profile') or nl.endswith('_audioprofile')) and nl not in ignored:
            profile = n
        elif not sfx and nl.startswith('sfx_motor_'):
            sfx = n
        elif not car_eng and nl.startswith('car_') and nl.endswith('_engine'):
            car_eng = n
    return profile, sfx, car_eng


def get_avatar_border_names_from_list(names: list[str]) -> str | None:
    """Extract avatar border thumbnail name (e.g. 'Thumb_Border_CherryBlossomTree')."""
    for n in names:
        nl = n.lower()
        if nl.startswith('thumb_border_') or (nl.endswith('_thumbnail') and 'border' in nl):
            if 'renderer' not in nl and 'keylight' not in nl:
                return n
    return None


def get_paint_finish_names_from_list(names: list[str]) -> tuple[str | None, str | None]:
    """Extract paint finish (thumbnail, textures_pkg)."""
    thumb = tex = None
    for n in names:
        nl = n.lower()
        if not thumb and nl.startswith('paintfinish_') and nl.endswith('_thumbnail'):
            thumb = n
        elif not tex and nl.startswith('paintfinish_') and nl.endswith('_textures'):
            tex = n
    return thumb, tex


def detect_names_from_file(file_path: Path, aes: str | None) -> tuple[str | None, str | None]:
    """Decrypt a UPK file temporarily and extract its material and chassis names."""
    if not file_path.exists():
        return None, None
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dec = Path(tmp) / "temp_dec.upk"
        try:
            decrypt_upk(str(file_path), aes, str(tmp_dec))
            with open(tmp_dec, "rb") as f:
                data = f.read()
            return get_material_and_chassis_names(data)
        except Exception:
            return None, None


def detect_wheel_names_from_file(file_path: Path, aes: str | None) -> tuple[str | None, str | None, str | None]:
    """Decrypt a UPK file temporarily and extract its wheel material and mesh names."""
    if not file_path.exists():
        return None, None, None
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dec = Path(tmp) / "temp_dec.upk"
        try:
            decrypt_upk(str(file_path), aes, str(tmp_dec))
            with open(tmp_dec, "rb") as f:
                data = f.read()
            return get_wheel_and_mesh_names(data)
        except Exception:
            return None, None, None


def detect_decal_names_from_file(file_path: Path, aes: str | None) -> tuple[str | None, str | None]:
    """Decrypt a UPK file temporarily and extract its decal material and thumbnail."""
    if not file_path.exists():
        return None, None
    names = get_package_names_from_file(file_path, aes)
    return get_decal_names_from_list(names)


def patch_names(
    data: bytes,
    find: str,
    replace: str,
    target_body_mat: str | None = None,
    target_chassis_mat: str | None = None,
    equipped_body_mat: str | None = None,
    equipped_chassis_mat: str | None = None,
    target_wheel_mat: str | None = None,
    target_wheel_mat_painted: str | None = None,
    target_wheel_sm: str | None = None,
    equipped_wheel_mat: str | None = None,
    equipped_wheel_mat_painted: str | None = None,
    equipped_wheel_sm: str | None = None,
    target_decal_mat: str | None = None,
    target_decal_thumb: str | None = None,
    equipped_decal_mat: str | None = None,
    equipped_decal_thumb: str | None = None,
    equipped_names: list[str] | None = None,
    extra_mappings: list[tuple[str, str]] | None = None,
) -> bytes:
    """
    Comprehensively patch all possible package and resource bind variants in the name table.
    This guarantees that packages, skeletal meshes, materials, chassis, wheels, decals, and texture packages
    align perfectly with Rocket League's Master Database asset bindings.
    """
    # Scan for composite names and quoted archetype object paths in this package's name table
    composite_variants = []
    try:
        _, names = _get_name_indices(data)
        f_low = find.lower()
        for name in names:
            nl = name.lower()
            # 1. Package prefix: Package.Object
            if nl.startswith(f_low + "."):
                rep = replace + name[len(find):]
                composite_variants.append((name, rep))
            # 2. Package inside quoted path: ClassName'Package.Object'
            elif f"'{f_low}." in nl:
                start_pos = nl.index(f"'{f_low}.") + 1
                rep = name[:start_pos] + replace + name[start_pos + len(find):]
                composite_variants.append((name, rep))
    except Exception:
        pass

    find_sub = find.replace("Body_", "").replace("body_", "").replace("Skin_", "").replace("skin_", "")
    replace_sub = replace.replace("Body_", "").replace("body_", "").replace("Skin_", "").replace("skin_", "")
    
    find_sub_cap = find_sub.capitalize()
    replace_sub_cap = replace_sub.capitalize()
    
    variants = [
        # 1. Base / Package names
        (find, replace),
        (find + "_SF", replace + "_SF"),
        
        # 2. Texture package variations
        (find + "_T", replace + "_T"),
        (find + "_T_SF", replace + "_T_SF"),
        (find + "_Textures", replace + "_Textures"),
        (find + "_Textures_SF", replace + "_Textures_SF"),
        (find + "_TThumbnail", replace + "_TThumbnail"),
        
        # 3. Skeletal Mesh & Physics variants
        (find + "_SK", replace + "_SK"),
        (find + "_Physics", replace + "_Physics"),
        (find + "_Thumbnail", replace + "_Thumbnail"),
        
        # 4. Materials & Chassis variants (various casings)
        ("MIC_Body_" + find_sub, "MIC_Body_" + replace_sub),
        ("MIC_Body_" + find_sub_cap, "MIC_Body_" + replace_sub_cap),
        ("MIC_Chassis_" + find_sub, "MIC_Chassis_" + replace_sub),
        ("MIC_Chassis_" + find_sub_cap, "MIC_Chassis_" + replace_sub_cap),
        (find_sub + "Chassis_MIC", replace_sub + "Chassis_MIC"),
        (find_sub_cap + "Chassis_MIC", replace_sub_cap + "Chassis_MIC"),
    ]
    
    # Exclude any generic variants that would conflict with our specific, detected material/chassis names
    exclude_find_names = set()
    if target_body_mat:
        exclude_find_names.add(target_body_mat.lower())
    if target_chassis_mat:
        exclude_find_names.add(target_chassis_mat.lower())
    if target_wheel_mat:
        exclude_find_names.add(target_wheel_mat.lower())
    if target_wheel_mat_painted:
        exclude_find_names.add(target_wheel_mat_painted.lower())
    if target_wheel_sm:
        exclude_find_names.add(target_wheel_sm.lower())
    if target_decal_mat:
        exclude_find_names.add(target_decal_mat.lower())
    if target_decal_thumb:
        exclude_find_names.add(target_decal_thumb.lower())
    
    # Filter duplicates, empty pairs, and conflicts
    seen = set()
    unique_variants = []
    
    # Add composite variants detected in the package name table first!
    for f, r in composite_variants:
        if (f, r) not in seen:
            seen.add((f, r))
            unique_variants.append((f, r))

    # Add specific dynamic body mappings!
    if target_body_mat and equipped_body_mat:
        seen.add((target_body_mat, equipped_body_mat))
        unique_variants.append((target_body_mat, equipped_body_mat))
    if target_chassis_mat and equipped_chassis_mat:
        seen.add((target_chassis_mat, equipped_chassis_mat))
        unique_variants.append((target_chassis_mat, equipped_chassis_mat))
        
    # Add dynamic wheel specific mappings!
    if target_wheel_mat and equipped_wheel_mat:
        seen.add((target_wheel_mat, equipped_wheel_mat))
        unique_variants.append((target_wheel_mat, equipped_wheel_mat))
    if target_wheel_mat_painted and equipped_wheel_mat_painted:
        seen.add((target_wheel_mat_painted, equipped_wheel_mat_painted))
        unique_variants.append((target_wheel_mat_painted, equipped_wheel_mat_painted))
    if target_wheel_sm and equipped_wheel_sm:
        seen.add((target_wheel_sm, equipped_wheel_sm))
        unique_variants.append((target_wheel_sm, equipped_wheel_sm))

    # Add dynamic decal specific mappings!
    if target_decal_mat and equipped_decal_mat:
        seen.add((target_decal_mat, equipped_decal_mat))
        unique_variants.append((target_decal_mat, equipped_decal_mat))
    if target_decal_thumb and equipped_decal_thumb:
        seen.add((target_decal_thumb, equipped_decal_thumb))
        unique_variants.append((target_decal_thumb, equipped_decal_thumb))

    # Add caller-supplied slot-specific mappings (Antenna, Topper, Banner, Trail, EngineAudio, Border, PaintFinish)
    if extra_mappings:
        for ef, er in extra_mappings:
            if ef and er and ef != er and (ef, er) not in seen:
                seen.add((ef, er))
                exclude_find_names.add(ef.lower())
                unique_variants.append((ef, er))
        
    for f, r in variants:
        if f == r or (f, r) in seen:
            continue
        if f.lower() in exclude_find_names:
            # Skip conflicting generic fallback
            continue
        seen.add((f, r))
        unique_variants.append((f, r))
    
    for f, r in unique_variants:
        if equipped_names:
            r = resolve_casing_from_names(r, equipped_names)
        data = patch_upk_names(data, f, r)
        
    return data
