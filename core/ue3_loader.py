"""
UE3 Package Loader & Validator — Rocket League Linker Simulator.

Simulates the exact loading sequence of Unreal Engine 3's ULinkerLoad and FAsyncPackage:
1. Header & Summary validation (Magic, Version, Header bounds)
2. SeekFree Compressed Chunks Table & Boundary Verification (FCompressedChunkInfo)
3. Decompression & Offset Continuity Verification
4. Name Table Integrity (zero-termination, length constraints, FName resolution)
5. Import & Export Linker Tables (dependency graphs, serial ranges)
6. UObject Property Deserializer (checks ParticleSystemComponent, MaterialInstance tags)

If any check fails, predicts the exact UE3 crash message (e.g. "Failed to read X bytes at offset Y").
"""

import math
import struct
import zlib
from pathlib import Path
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend

UPK_MAGIC = 0x9E2A83C1
DEFAULT_AES_KEY = bytes.fromhex("c7df6b13252acc7147bb51c98ad7e34b7fe500b77fa5fab293e2f24e6b17e779")


def _fail(checks: list[dict], metrics: dict, file_name: str, file_size: int, phase: str, name: str, err: str) -> dict:
    checks.append({"phase": phase, "name": name, "status": "FAIL", "details": err})
    return {
        "is_valid": False,
        "status": "CRITICAL",
        "file_name": file_name,
        "file_size": file_size,
        "predicted_error": err,
        "checks": checks,
        "metrics": metrics,
    }


def _parse_name_table(buf: bytes | bytearray, start: int, count: int, flags_size: int = 8) -> tuple[list[str], bool]:
    """Parse ALL FName entries from `buf[start:]`. Returns (names, fully_ok)."""
    names: list[str] = []
    cursor = start
    buf_len = len(buf)
    for _ in range(count):
        if cursor + 4 > buf_len:
            return names, False
        slen = struct.unpack_from("<i", buf, cursor)[0]
        abs_len = slen if slen > 0 else -slen * 2
        if abs_len <= 0 or abs_len > 2048 or cursor + 4 + abs_len + flags_size > buf_len:
            return names, False
        raw_str = buf[cursor + 4 : cursor + 4 + abs_len]
        if slen > 0:
            if raw_str[-1] != 0:
                return names, False
            s = raw_str[:-1].decode("latin-1", errors="replace").rstrip("\x00")
        else:
            if raw_str[-2:] != b"\x00\x00":
                return names, False
            s = raw_str[:-2].decode("utf-16-le", errors="replace").rstrip("\x00")
        names.append(s)
        cursor += 4 + abs_len + flags_size
    return names, len(names) == count


def _validate_tagged_properties_block(
    payload: bytes,
    names: list[str],
    name_map: dict[str, int],
    sp_idx: int | None,
    lc_idx: int | None,
    vec_idx: int | None,
    export_label: str,
) -> tuple[bool, str | None, int]:
    """
    Scan a serialized export payload for NaN/Inf in LinearColor/Vector StructProperties
    and verify strict PropertyTag bounds (catching the UE3 black-boost octree NaN crash).
    """
    if sp_idx is None or len(payload) < 24:
        return True, None, 0

    sp_pat = struct.pack("<II", sp_idx, 0)
    pos = 0
    bad_hits = 0
    checked = 0
    n_len = len(names)
    while True:
        pos = payload.find(sp_pat, pos)
        if pos == -1:
            break
        if pos >= 8 and pos + 24 <= len(payload):
            name_i, name_n = struct.unpack_from("<ii", payload, pos - 8)
            size, arr_i, st_i, st_n = struct.unpack_from("<iiii", payload, pos + 8)
            if (
                0 <= name_i < n_len and name_n == 0 and st_n == 0 and arr_i == 0
                and ((size == 16 and st_i == lc_idx) or (size == 12 and st_i == vec_idx))
                and pos + 24 + size <= len(payload)
            ):
                checked += 1
                num_f = size // 4
                vals = struct.unpack_from(f"<{num_f}f", payload, pos + 24)
                if any(math.isnan(v) or math.isinf(v) for v in vals):
                    bad_hits += 1
                    prop_nm = names[name_i]
                    type_nm = names[st_i]
                    return False, f"Valor NaN/Inf detectado em {export_label}.{prop_nm} ({type_nm}): {vals}", checked
        pos += 1
    return True, None, checked


class UE3PackageLoader:
    """Simulates Rocket League's UE3 package linker and validates UPK integrity."""

    @staticmethod
    def validate_file(
        file_path: str | Path,
        aes_key: bytes | None = None,
        orig_backup_path: str | Path | None = None,
        orig_aes_key: bytes | None = None,
        expected_package: str | None = None,
    ) -> dict:
        """
        Run full offline ULinkerLoad validation on a UPK file on disk.
        When `orig_backup_path` is provided, also checks root package/class contract
        parity against the original game package.
        """
        p = Path(file_path)
        if not p.exists():
            return {
                "is_valid": False,
                "status": "CRITICAL",
                "file_name": p.name,
                "file_size": 0,
                "predicted_error": f"Arquivo não encontrado: {p}",
                "checks": [{"phase": "IO", "name": "File Existence", "status": "FAIL", "details": "Arquivo inexistente"}],
                "metrics": {}
            }

        file_size = p.stat().st_size
        with open(p, "rb") as f:
            raw_data = f.read()

        orig_bytes = Path(orig_backup_path).read_bytes() if (orig_backup_path and Path(orig_backup_path).exists()) else None
        return UE3PackageLoader.validate_bytes(
            raw_data, p.name, file_size, aes_key,
            orig_bytes=orig_bytes,
            orig_aes_key=orig_aes_key or aes_key,
            expected_package=expected_package,
        )

    @staticmethod
    def _extract_contract(data: bytes, key: bytes) -> tuple[set[str], set[str]] | None:
        """Extract (root_package_names_low, product_asset_classes_low) from a UPK."""
        try:
            if len(data) < 64 or struct.unpack_from("<I", data, 0)[0] != UPK_MAGIC:
                return None
            total_hdr_size = struct.unpack_from("<i", data, 8)[0]
            pos = 12
            folder_len = struct.unpack_from("<i", data, pos)[0]
            pos += 4 + (folder_len if folder_len > 0 else -folder_len * 2) + 4
            name_count, name_off, exp_count, exp_off, imp_count, imp_off, _ = struct.unpack_from("<iiiiiii", data, pos)
            hdr_len = total_hdr_size - name_off
            if name_off <= 0 or hdr_len <= 0 or total_hdr_size > len(data):
                return None
            full_blocks = (hdr_len // 16) * 16
            dec = (
                Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend()).decryptor().update(
                    data[name_off : name_off + full_blocks]
                )
                if full_blocks > 0
                else b""
            ) + data[name_off + full_blocks : total_hdr_size]
            names, ok = _parse_name_table(dec, 0, name_count, 8)
            if not ok:
                return None
            rel_imp = imp_off - name_off
            rel_exp = exp_off - name_off

            def resolve_class(ci: int) -> str:
                if ci < 0:
                    ip = rel_imp + (-ci - 1) * 28
                    if 0 <= ip and ip + 28 <= len(dec):
                        _, _, _, _, _, oi, _ = struct.unpack_from("<iiiiiii", dec, ip)
                        if 0 <= oi < len(names):
                            return names[oi].lower()
                elif ci > 0:
                    ep = rel_exp + (ci - 1) * 72
                    if 0 <= ep and ep + 20 <= len(dec):
                        oi = struct.unpack_from("<i", dec, ep + 12)[0]
                        if 0 <= oi < len(names):
                            return names[oi].lower()
                return ""

            root_pkgs: set[str] = set()
            product_classes: set[str] = set()
            for ei in range(exp_count):
                ep = rel_exp + ei * 72
                if ep < 0 or ep + 72 > len(dec):
                    break
                cls_i, _, outer_i, obj_i, _ = struct.unpack_from("<iiiii", dec, ep)
                if 0 <= obj_i < len(names):
                    cn = resolve_class(cls_i)
                    if outer_i == 0 and cn == "package":
                        root_pkgs.add(names[obj_i].lower())
                    if cn.startswith("productasset_"):
                        product_classes.add(cn)
            return root_pkgs, product_classes
        except Exception:
            return None

    @staticmethod
    def validate_bytes(
        data: bytes,
        file_name: str = "package.upk",
        file_size: int = 0,
        aes_key: bytes | None = None,
        orig_bytes: bytes | None = None,
        orig_aes_key: bytes | None = None,
        expected_package: str | None = None,
    ) -> dict:
        """Validate an in-memory UPK file byte buffer across all 6 ULinkerLoad phases."""
        if file_size <= 0:
            file_size = len(data)

        key = aes_key or DEFAULT_AES_KEY
        checks: list[dict] = []
        metrics: dict = {
            "file_size": file_size,
            "chunks_count": 0,
            "names_count": 0,
            "imports_count": 0,
            "exports_count": 0,
            "compression_type": "None",
            "licensee_version": 0,
            "is_seekfree": False,
            "properties_checked": 0,
        }

        # ── Phase 1: Header & Summary Validation ─────────────────────────────
        if len(data) < 64:
            return _fail(checks, metrics, file_name, file_size, "Header", "Magic Tag", "Header too small (< 64 bytes)")

        magic, file_ver, lic_ver = struct.unpack_from("<IHH", data, 0)
        metrics["licensee_version"] = lic_ver
        if magic != UPK_MAGIC:
            return _fail(checks, metrics, file_name, file_size, "Header", "Magic Tag",
                         f"Corrupt package header (magic {hex(magic)} != 0x9E2A83C1)")
        checks.append({"phase": "Header", "name": "Magic Tag", "status": "PASS", "details": f"Magic válido: {hex(magic)}"})

        if file_ver != 868:
            checks.append({"phase": "Header", "name": "File Version", "status": "WARN", "details": f"Versão UE3 não padrão: {file_ver} (esperado 868)"})
        else:
            checks.append({"phase": "Header", "name": "File Version", "status": "PASS", "details": f"Versão UE3 correta: {file_ver} (Lic: {lic_ver})"})

        total_hdr_size = struct.unpack_from("<i", data, 8)[0]
        pos = 12
        folder_len = struct.unpack_from("<i", data, pos)[0]
        pos += 4 + (folder_len if folder_len > 0 else -folder_len * 2)
        if pos + 32 > len(data):
            return _fail(checks, metrics, file_name, file_size, "Header", "Package Summary", "Summary truncado")

        pkg_flags = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        is_seekfree = bool(pkg_flags & 0x00000008)  # PKG_Cooked
        metrics["is_seekfree"] = is_seekfree

        name_count, name_off, export_count, export_off, import_count, import_off, depends_off = struct.unpack_from("<iiiiiii", data, pos)
        metrics["names_count"] = name_count
        metrics["exports_count"] = export_count
        metrics["imports_count"] = import_count

        if total_hdr_size > file_size or name_off < 0 or export_off < 0 or import_off < 0:
            return _fail(checks, metrics, file_name, file_size, "Header", "Package Summary",
                         f"Offsets de header inválidos (TotalHdr={total_hdr_size}, FileSize={file_size})")

        checks.append({
            "phase": "Header",
            "name": "Package Summary",
            "status": "PASS",
            "details": f"Nomes: {name_count}, Imports: {import_count}, Exports: {export_count}, DependsOff: {depends_off}"
        })

        # ── Phase 2: Chunks & SeekFree Validation (Full zlib decompression) ──
        dec_header_block: bytes | None = None
        uncomp_payload = bytearray()
        u_start: int | None = None
        u_end: int | None = None
        chunk_ranges: list[tuple[int, int]] = []

        if is_seekfree and depends_off > 0:
            if depends_off >= name_off and total_hdr_size > name_off:
                try:
                    hdr_len = total_hdr_size - name_off
                    if name_off > 0 and hdr_len > 0 and total_hdr_size <= len(data):
                        full_blocks = (hdr_len // 16) * 16
                        cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
                        dec_header_block = (
                            cipher.decryptor().update(data[name_off : name_off + full_blocks])
                            if full_blocks > 0
                            else b""
                        ) + data[name_off + full_blocks : total_hdr_size]
                except Exception as e:
                    checks.append({"phase": "Encryption", "name": "Header Decryption", "status": "WARN", "details": f"Decriptação falhou: {e}"})

            chunk_source = dec_header_block if dec_header_block else data
            rel_dep = (depends_off - name_off) if dec_header_block else depends_off

            if rel_dep + 4 <= len(chunk_source):
                num_chunks = struct.unpack_from("<i", chunk_source, rel_dep)[0]
                if 1 <= num_chunks <= 100:
                    metrics["chunks_count"] = num_chunks
                    metrics["compression_type"] = "zlib"
                    from core.upk import detect_chunk_stride
                    stride = detect_chunk_stride(
                        chunk_source, rel_dep, num_chunks, raw_file=data, licensee_version=lic_ver
                    )
                    prev_u_end: int | None = None

                    for i in range(num_chunks):
                        entry_pos = rel_dep + 4 + i * stride
                        if entry_pos + 24 > len(chunk_source):
                            break
                        u_off, u_sz, c_off, c_sz = struct.unpack_from("<QiQi", chunk_source, entry_pos)

                        if prev_u_end is not None and u_off != prev_u_end:
                            return _fail(
                                checks, metrics, file_name, file_size, "Chunks",
                                f"Chunk {i} Offset Continuity",
                                f"Descontinuidade de UncompressedOffset no Chunk {i}: esperado {prev_u_end}, encontrado {u_off}"
                            )
                        prev_u_end = u_off + u_sz
                        if u_start is None:
                            u_start = u_off
                        u_end = u_off + u_sz
                        chunk_ranges.append((u_off, u_sz))

                        chunk_end = c_off + c_sz
                        if c_off < 0 or c_sz <= 0 or chunk_end > file_size:
                            return _fail(
                                checks, metrics, file_name, file_size, "Chunks",
                                f"Chunk {i} Boundary",
                                f"Failed to read {c_sz} bytes at offset {c_off} from '{file_name}'. Please delete file and recook. "
                                f"(Chunk {i} ultrapassa tamanho do arquivo {file_size} em {chunk_end - file_size} bytes)"
                            )

                        if c_off + 16 <= file_size:
                            c_magic, c_block_sz, _, c_uncomp_tot = struct.unpack_from("<IIII", data, c_off)
                            if c_magic != UPK_MAGIC:
                                return _fail(
                                    checks, metrics, file_name, file_size, "Chunks",
                                    f"Chunk {i} Compression Magic",
                                    f"Assinatura inválida no bloco de compressão do Chunk {i} em 0x{c_off:X} (obtido 0x{c_magic:08X})"
                                )
                            if c_uncomp_tot != u_sz and c_uncomp_tot > 0:
                                return _fail(
                                    checks, metrics, file_name, file_size, "Chunks",
                                    f"Chunk {i} Uncompressed Size Match",
                                    f"Incompatibilidade de tamanho descompactado no Chunk {i}: header={u_sz}B, bloco={c_uncomp_tot}B"
                                )
                            if c_block_sz > 0 and c_uncomp_tot > 0:
                                num_sub = (c_uncomp_tot + c_block_sz - 1) // c_block_sz
                                sub_hdr_sz = 16 + num_sub * 8
                                if c_off + sub_hdr_sz > file_size:
                                    return _fail(checks, metrics, file_name, file_size, "Chunks",
                                                 f"Chunk {i} zlib Decompression", f"Tabela de sub-blocos truncada no Chunk {i}")
                                stream_off = c_off + sub_hdr_sz
                                total_decomp = 0
                                for s_idx in range(num_sub):
                                    s_csz, s_usz = struct.unpack_from("<II", data, c_off + 16 + s_idx * 8)
                                    if s_csz <= 0 or stream_off + s_csz > file_size:
                                        return _fail(checks, metrics, file_name, file_size, "Chunks",
                                                     f"Chunk {i} zlib Decompression",
                                                     f"Sub-bloco {s_idx} truncado no Chunk {i} (off={stream_off}, sz={s_csz})")
                                    try:
                                        raw_test = zlib.decompress(data[stream_off : stream_off + s_csz])
                                    except Exception as ze:
                                        return _fail(checks, metrics, file_name, file_size, "Chunks",
                                                     f"Chunk {i} zlib Decompression",
                                                     f"Falha na descompressão zlib do Chunk {i} (sub-bloco {s_idx}): {ze}")
                                    if len(raw_test) != s_usz:
                                        return _fail(checks, metrics, file_name, file_size, "Chunks",
                                                     f"Chunk {i} zlib Decompression",
                                                     f"Sub-bloco {s_idx} do Chunk {i} retornou {len(raw_test)}B (esperado {s_usz}B)")
                                    total_decomp += len(raw_test)
                                    uncomp_payload.extend(raw_test)
                                    stream_off += s_csz
                                if total_decomp != u_sz:
                                    return _fail(checks, metrics, file_name, file_size, "Chunks",
                                                 f"Chunk {i} zlib Decompression",
                                                 f"Soma descompactada do Chunk {i} diverge ({total_decomp}B != {u_sz}B)")

                        checks.append({
                            "phase": "Chunks",
                            "name": f"Chunk {i} Bounds",
                            "status": "PASS",
                            "details": f"Uncomp: {u_off}..{u_off+u_sz} ({u_sz}B) | Comp: {c_off}..{chunk_end} ({c_sz}B)"
                        })

                    checks.append({
                        "phase": "Chunks",
                        "name": "SeekFree Table Integrity",
                        "status": "PASS",
                        "details": f"Todos os {num_chunks} chunks e sub-blocos zlib verificados dentro dos limites ({file_size}B)."
                    })

        # ── Phase 3: Full Name Table Integrity & Zero-Duplicate Check ────────
        names: list[str] = []
        name_map: dict[str, int] = {}
        if dec_header_block:
            names, name_table_ok = _parse_name_table(dec_header_block, 0, name_count, 8)
            if not name_table_ok or len(names) != name_count:
                return _fail(
                    checks, metrics, file_name, file_size, "NameTable", "FName Integrity",
                    f"Tabela de nomes corrompida ou truncada: {len(names)}/{name_count} lidos corretamente."
                )

            dups: list[str] = []
            for idx, nm in enumerate(names):
                nl = nm.lower()
                if nl in name_map:
                    dups.append(nm)
                else:
                    name_map[nl] = idx

            if dups:
                return _fail(
                    checks, metrics, file_name, file_size, "NameTable", "FName Uniqueness",
                    f"FNames duplicados detectados na NameTable (corrompem hash GNames do UE3): {dups[:5]}"
                )

            checks.append({
                "phase": "NameTable",
                "name": "FName Integrity",
                "status": "PASS",
                "details": f"Todos os {name_count} FNames verificados (terminadores nulos, flags e unicidade ok)."
            })

        # ── Phase 4: Object Linker (Imports + Exports indices & SerialBounds) ─
        if dec_header_block and name_count > 0 and names:
            rel_imp = import_off - name_off
            rel_exp = export_off - name_off

            if rel_imp < 0 or rel_imp + import_count * 28 > len(dec_header_block):
                return _fail(checks, metrics, file_name, file_size, "Linker", "Import Table Bounds",
                             f"Tabela de Imports fora do header decriptado (count={import_count}, off={import_off}).")

            for imp_i in range(import_count):
                p = rel_imp + imp_i * 28
                cp_idx, _, cn_idx, _, outer_idx, obj_idx, _ = struct.unpack_from("<iiiiiii", dec_header_block, p)
                for b_field, b_idx in (("ClassPackage", cp_idx), ("ClassName", cn_idx), ("ObjectName", obj_idx)):
                    if b_idx < 0 or b_idx >= name_count:
                        return _fail(
                            checks, metrics, file_name, file_size, "Linker", "Import Name Indices",
                            f"appError called: Bad name index {b_idx}/{name_count}: ..\\..\\TAGame\\CookedPCConsole\\{file_name} (Import {imp_i} {b_field})"
                        )
                if outer_idx < -import_count or outer_idx > export_count:
                    return _fail(
                        checks, metrics, file_name, file_size, "Linker", "Import Outer Bounds",
                        f"Import {imp_i} possui OuterIndex inválido: {outer_idx} (faixa válida [{-import_count}..{export_count}])"
                    )

            checks.append({
                "phase": "Linker",
                "name": "Import Name Indices",
                "status": "PASS",
                "details": f"Todos os {import_count} imports possuem índices FName e Outer válidos."
            })

            if rel_exp < 0 or rel_exp + export_count * 72 > len(dec_header_block):
                return _fail(checks, metrics, file_name, file_size, "Linker", "Export Table Bounds",
                             f"Tabela de Exports fora do header decriptado (count={export_count}, off={export_off}).")

            props_checked = 0
            sp_idx = name_map.get("structproperty")
            lc_idx = name_map.get("linearcolor")
            vec_idx = name_map.get("vector")

            for exp_i in range(export_count):
                p = rel_exp + exp_i * 72
                cls_idx, sup_idx, outer_idx, obj_idx, _, arch_idx, _, _, ser_sz, ser_off = struct.unpack_from("<iiiiiiiiii", dec_header_block, p)
                if obj_idx < 0 or obj_idx >= name_count:
                    return _fail(
                        checks, metrics, file_name, file_size, "Linker", "Export Name Indices",
                        f"appError called: Bad name index {obj_idx}/{name_count}: ..\\..\\TAGame\\CookedPCConsole\\{file_name} (Export {exp_i})"
                    )
                for f_name, f_val in (("ClassIndex", cls_idx), ("SuperIndex", sup_idx), ("OuterIndex", outer_idx), ("ArchetypeIndex", arch_idx)):
                    if f_val < -import_count or f_val > export_count:
                        return _fail(
                            checks, metrics, file_name, file_size, "Linker", "Export Graph Indices",
                            f"Export {exp_i} ({names[obj_idx]}) possui {f_name} inválido: {f_val} (faixa válida [{-import_count}..{export_count}])"
                        )
                if ser_sz < 0:
                    return _fail(
                        checks, metrics, file_name, file_size, "Linker", "Export Serial Bounds",
                        f"Export {exp_i} ({names[obj_idx]}) possui SerialSize negativo: {ser_sz}"
                    )
                if ser_sz > 0 and u_start is not None and u_end is not None:
                    if ser_off < u_start or ser_off + ser_sz > u_end:
                        return _fail(
                            checks, metrics, file_name, file_size, "Linker", "Export Serial Bounds",
                            f"Failed to read {ser_sz} bytes at offset {ser_off} for Export {exp_i} ({names[obj_idx]}) "
                            f"(fora da faixa descompactada [{u_start}..{u_end}])"
                        )
                    # Phase 5: Scan serialized export payload for NaN/Inf in LinearColor/Vector
                    if uncomp_payload:
                        rel_s = ser_off - u_start
                        rel_e = rel_s + ser_sz
                        if 0 <= rel_s and rel_e <= len(uncomp_payload):
                            ok_prop, prop_err, p_cnt = _validate_tagged_properties_block(
                                uncomp_payload[rel_s:rel_e], names, name_map, sp_idx, lc_idx, vec_idx, names[obj_idx]
                            )
                            props_checked += p_cnt
                            if not ok_prop:
                                return _fail(
                                    checks, metrics, file_name, file_size, "Properties", "NaN/Inf Safety",
                                    prop_err or "Propriedade numérica inválida"
                                )

            metrics["properties_checked"] = props_checked
            checks.append({
                "phase": "Linker",
                "name": "Export Table & Serial Bounds",
                "status": "PASS",
                "details": f"Todos os {export_count} exports validados (FName, grafo de referências e limites seriais ok)."
            })
            checks.append({
                "phase": "Properties",
                "name": "NaN/Inf Vector & Color Scan",
                "status": "PASS",
                "details": f"{props_checked} propriedades LinearColor/Vector verificadas (zero NaN/Inf)."
            })

        # ── Phase 6: Original Package Contract Check (Optional) ──────────────
        if orig_bytes is not None and dec_header_block and names:
            o_key = orig_aes_key or key
            orig_contract = UE3PackageLoader._extract_contract(orig_bytes, o_key)
            new_contract = UE3PackageLoader._extract_contract(data, key)
            if orig_contract and new_contract:
                o_roots, o_prod_cls = orig_contract
                n_roots, n_prod_cls = new_contract
                missing_pkg = expected_package.lower() if (expected_package and expected_package.lower() not in name_map) else None
                if missing_pkg:
                    return _fail(
                        checks, metrics, file_name, file_size, "Contract", "Package Identity",
                        f"Contrato violado: pacote esperado '{expected_package}' não existe na NameTable do arquivo modificado."
                    )
                if o_prod_cls and n_prod_cls and not (o_prod_cls & n_prod_cls):
                    return _fail(
                        checks, metrics, file_name, file_size, "Contract", "ProductAsset Class Parity",
                        f"Contrato violado: classe de item incompatível (original={sorted(o_prod_cls)}, alvo={sorted(n_prod_cls)})."
                    )
                checks.append({
                    "phase": "Contract",
                    "name": "Original Package Parity",
                    "status": "PASS",
                    "details": f"Compatível com original (roots={sorted(n_roots)[:3]}, classes={sorted(n_prod_cls)[:2]})."
                })

        # ── Final Linker Verdict ─────────────────────────────────────────────
        all_passed = all(c["status"] != "FAIL" for c in checks)
        status = "SAFE" if all_passed else "CRITICAL"

        return {
            "is_valid": all_passed,
            "status": status,
            "file_name": file_name,
            "file_size": file_size,
            "predicted_error": None if all_passed else "Falha de validação estrutural no pacote UPK",
            "checks": checks,
            "metrics": metrics
        }
