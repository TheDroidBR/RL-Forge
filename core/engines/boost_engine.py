import struct
import zlib
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend

from core.engines.base import BaseSwapEngine
from core.upk import (
    patch_names,
    patch_upk_colors,
    resolve_aes_key_bytes,
    decrypt_upk,
    encrypt_upk,
)
from core.i18n import t


class BoostSwapEngine(BaseSwapEngine):
    """
    Motor especializado em Aceleradores / Turbos (Rocket Boosts).
    Lida com o ecossistema complexo de turbos:
      1. Suporte nativo completo a múltiplos SeekFree Chunks (stride 36 e stride 24),
         preservando eventos Wwise (como Play_UI_BoostFail no Chunk 1 do Alpha Boost)
         que ferramentas comunitárias antigas descartavam por truncamento de stride.
      2. Preservação exata do header binário (in-place null padding, delta = 0),
         evitando deslocamentos de offsets em tabelas de Imports e Exports.
      3. Emissores de partículas e chamas de escape (Flame Burst / CarBoostGlowColor).
      4. Fumaça volumétrica (Inner_Color / Outer_Color).
      5. Tratamento de cor Preto Profundo com micro-epsilon (0.001) para manter
         as matrizes e octrees do motor de física UE3 finitas e 100% estáveis.
    Isolamento total: código de turbos NUNCA afeta rodas, carros ou decalques.
    """

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.is_multichunk = False
        self.chunk_metas: list[tuple[int, int]] = []
        self.chunk_stride: int = 24
        self.orig_total_hdr_sz: int = 0
        self.orig_name_off: int = 0
        self.orig_dep_off: int = 0
        self.orig_data_header_lead: bytes = b""
        self.chunk_offsets_uncomp: list[int] = []

    def decrypt(self, target_file: Path, decrypted_path: Path) -> None:
        self.log(t("log_decrypting", "[1/4] Decrypting {name}...").format(name=target_file.name))

        data = target_file.read_bytes()
        key = resolve_aes_key_bytes(self.target_aes)

        if len(data) < 128:
            decrypt_upk(str(target_file), self.target_aes, str(decrypted_path))
            return

        total_hdr_sz = struct.unpack_from("<i", data, 8)[0]
        folder_len = struct.unpack_from("<i", data, 12)[0]
        pos = 16 + (folder_len if folder_len > 0 else -folder_len * 2)
        pkg_flags = struct.unpack_from("<I", data, pos)[0]
        pos += 4
        name_cnt, name_off, exp_cnt, exp_off, imp_cnt, imp_off, dep_off = struct.unpack_from("<iiiiiii", data, pos)

        enc_len = (total_hdr_sz - name_off + 15) & ~15
        if name_off + enc_len > len(data) or dep_off <= 0:
            decrypt_upk(str(target_file), self.target_aes, str(decrypted_path))
            return

        cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        dec_header = bytearray(cipher.decryptor().update(data[name_off : name_off + enc_len]))

        rel_dep = dep_off - name_off
        if rel_dep < 0 or rel_dep + 4 > len(dec_header):
            decrypt_upk(str(target_file), self.target_aes, str(decrypted_path))
            return

        num_chunks = struct.unpack_from("<i", dec_header, rel_dep)[0]

        if num_chunks <= 1:
            self.is_multichunk = False
            decrypt_upk(str(target_file), self.target_aes, str(decrypted_path))
            return

        stride = 24
        if rel_dep + 4 + 36 <= len(dec_header):
            u0, us0, c0, cs0 = struct.unpack_from("<QiQi", dec_header, rel_dep + 4)
            u1_36 = struct.unpack_from("<Q", dec_header, rel_dep + 4 + 36)[0]
            u1_24 = struct.unpack_from("<Q", dec_header, rel_dep + 4 + 24)[0]
            if u1_36 == (u0 + us0) or (u1_36 > 0 and u1_24 == 0):
                stride = 36

        self.is_multichunk = True
        self.chunk_stride = stride
        self.orig_total_hdr_sz = total_hdr_sz
        self.orig_name_off = name_off
        self.orig_dep_off = dep_off
        self.orig_data_header_lead = bytes(data[:name_off])
        self.chunk_metas = []

        uncomp_chunks = []
        for i in range(num_chunks):
            entry_pos = rel_dep + 4 + i * stride
            u_off, u_sz, c_off, c_sz = struct.unpack_from("<QiQi", dec_header, entry_pos)
            self.chunk_metas.append((u_off, u_sz))

            c_magic, c_block_sz, c_comp_tot, c_uncomp_tot = struct.unpack_from("<IIII", data, c_off)
            num_sub = (c_uncomp_tot + c_block_sz - 1) // c_block_sz
            sub_blocks = [struct.unpack_from("<II", data, c_off + 16 + j * 8) for j in range(num_sub)]

            c_decomp = bytearray()
            cur = c_off + 16 + num_sub * 8
            for sub_csz, sub_usz in sub_blocks:
                c_decomp.extend(zlib.decompress(data[cur : cur + sub_csz]))
                cur += sub_csz
            uncomp_chunks.append(c_decomp)

        # Montar arquivo completo uncompressed:
        # Header: data[:name_off] + dec_header[:total_hdr_sz - name_off]
        full_decrypted = bytearray(data[:name_off])
        full_decrypted.extend(dec_header[: total_hdr_sz - name_off])
        self.chunk_offsets_uncomp = []
        for chunk_data in uncomp_chunks:
            self.chunk_offsets_uncomp.append(len(full_decrypted))
            full_decrypted.extend(chunk_data)

        with open(decrypted_path, "wb") as f:
            f.write(full_decrypted)

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        self.log(t("log_altering_nametable", "[2/4] Altering name table: {target} -> {orig}...").format(
            target=self.target_name, orig=self.orig_name
        ))
        return patch_names(
            data,
            self.target_name,
            self.orig_name,
            equipped_names=equipped_names
        )

    def patch_colors(self, data: bytes) -> bytes:
        if self.rgb_color is None and self.rgb_color_flame is None:
            return data

        self.log(t("log_applying_rgb", "🎨 Applying boost particle & flame RGB paint..."))

        r, g, b = None, None, None
        if self.rgb_color is not None:
            cr, cg, cb = self.rgb_color
            if cr <= 0.02 and cg <= 0.02 and cb <= 0.02:
                cr, cg, cb = 0.001, 0.001, 0.001
            r = cr * self.rgb_intensity
            g = cg * self.rgb_intensity
            b = cb * self.rgb_intensity

        rf, gf, bf = None, None, None
        if self.rgb_color_flame is not None:
            f_r, f_g, f_b = self.rgb_color_flame
            if f_r <= 0.02 and f_g <= 0.02 and f_b <= 0.02:
                f_r, f_g, f_b = 0.001, 0.001, 0.001
            rf = f_r
            gf = f_g
            bf = f_b

        return patch_upk_colors(
            data,
            r=r, g=g, b=b, a=1.0 if r is not None else None,
            rf=rf, gf=gf, bf=bf, af=1.0 if rf is not None else None,
            item_name=self.target_name,
            is_boost=True
        )

    def encrypt(self, patched_path: Path, reenc_path: Path) -> None:
        if not self.is_multichunk:
            super().encrypt(patched_path, reenc_path)
            return

        self.log(t("log_recrypting", "[3/4] Re-encrypting (Lossless Multi-Chunk UE3 Engine)..."))

        patched_data = patched_path.read_bytes()
        key = resolve_aes_key_bytes(self.orig_aes)

        dep_off = self.orig_dep_off
        name_off = self.orig_name_off
        total_hdr_sz = self.orig_total_hdr_sz
        stride = self.chunk_stride

        # Isolar header descompactado modificado
        mod_header = bytearray(patched_data[name_off:total_hdr_sz])

        # Fatias de cada chunk a partir dos offsets mapeados em decrypt
        num_chunks = len(self.chunk_metas)
        block_size = 131072
        comp_streams = []
        cur_comp_off = total_hdr_sz

        rel_dep = dep_off - name_off
        struct.pack_into("<i", mod_header, rel_dep, num_chunks)

        for i in range(num_chunks):
            start_pos = self.chunk_offsets_uncomp[i]
            end_pos = self.chunk_offsets_uncomp[i + 1] if i + 1 < num_chunks else len(patched_data)
            c_raw = patched_data[start_pos:end_pos]

            subs = []
            for s_idx in range(0, len(c_raw), block_size):
                slc = c_raw[s_idx : s_idx + block_size]
                c_slc = zlib.compress(slc, level=9)
                subs.append((len(c_slc), len(slc), c_slc))

            tot_c = sum(x[0] for x in subs)
            tot_u = len(c_raw)
            hdr_b = bytearray(struct.pack("<IIII", 0x9E2A83C1, block_size, tot_c, tot_u))
            for csz, usz, _ in subs:
                hdr_b.extend(struct.pack("<II", csz, usz))
            for _, _, c_slc in subs:
                hdr_b.extend(c_slc)

            c_sz = len(hdr_b)
            comp_streams.append(hdr_b)

            entry_pos = rel_dep + 4 + i * stride
            orig_u_off, _ = self.chunk_metas[i]
            if stride == 36:
                struct.pack_into("<QiQi12s", mod_header, entry_pos, orig_u_off, tot_u, cur_comp_off, c_sz, b"\x00" * 12)
            else:
                struct.pack_into("<QiQi", mod_header, entry_pos, orig_u_off, tot_u, cur_comp_off, c_sz)
            cur_comp_off += c_sz

        # Alinhar mod_header para bloco de 16 bytes do AES
        enc_block = bytearray(mod_header)
        if len(enc_block) % 16 != 0:
            enc_block.extend(b"\x00" * (16 - len(enc_block) % 16))

        cipher_enc = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        enc_res = cipher_enc.encryptor().update(bytes(enc_block))

        out_data = bytearray(self.orig_data_header_lead)
        out_data.extend(enc_res[: total_hdr_sz - name_off])
        for s in comp_streams:
            out_data.extend(s)

        with open(reenc_path, "wb") as f:
            f.write(out_data)
