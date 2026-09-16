import os
import shutil
import tempfile
import io
import struct
import zlib
from pathlib import Path
from typing import Callable, Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend

from core.i18n import t
from core.upk import (
    decrypt_upk,
    encrypt_upk,
    patch_names,
    patch_upk_colors,
    get_package_names_from_file,
    resolve_aes_key_bytes,
)
from core.ue3_loader import UE3PackageLoader


class BaseSwapEngine:
    """
    Motor base de swap de UPK.
    Implementa o ciclo de vida completo do swap com garantia de backup,
    isolamento de memória e validação atômica com o UE3PackageLoader.
    Suporta pacotes de único e múltiplos SeekFree Chunks (stride 36 e 24).
    """

    def __init__(
        self,
        orig_name: str,
        target_name: str,
        orig_package: str,
        target_package: str,
        orig_aes: str | None,
        target_aes: str | None,
        pkg_dir: str,
        log_cb: Callable[[str], None] | None = None,
        rgb_color: tuple[float, float, float] | None = None,
        rgb_color_flame: tuple[float, float, float] | None = None,
        rgb_intensity: float = 1.0,
        equipped_is_painted: bool = False,
        **kwargs: Any
    ):
        self.orig_name = orig_name
        self.target_name = target_name
        self.orig_package = orig_package
        self.target_package = target_package
        self.orig_aes = orig_aes
        self.target_aes = target_aes
        self.pkg_dir = Path(pkg_dir)
        self.log_cb = log_cb
        self.rgb_color = rgb_color
        self.rgb_color_flame = rgb_color_flame
        self.rgb_intensity = rgb_intensity
        self.equipped_is_painted = equipped_is_painted
        self.extra_args = kwargs

        # Suporte universal a múltiplos chunks SeekFree
        self.is_multichunk: bool = False
        self.chunk_metas: list[tuple[int, int]] = []
        self.chunk_stride: int = 24
        self.orig_total_hdr_sz: int = 0
        self.orig_name_off: int = 0
        self.orig_dep_off: int = 0
        self.chunk_offsets_uncomp: list[int] = []

    def log(self, message: str) -> None:
        """Envia mensagem ao log callback se disponível."""
        if self.log_cb:
            try:
                self.log_cb(message)
            except UnicodeEncodeError:
                safe_msg = message.encode("ascii", errors="replace").decode("ascii")
                try:
                    self.log_cb(safe_msg)
                except Exception:
                    pass
            except Exception:
                pass

    def get_backup_dir(self) -> Path:
        """Determina diretório de backup seguro."""
        from core.swapper import get_backup_dir
        return get_backup_dir(str(self.pkg_dir))

    def prepare_paths(self) -> tuple[Path, Path, Path]:
        """
        Garante que os arquivos alvo e original existem e prepara o backup original.
        Retorna (target_file, orig_file, backup_path).
        """
        backup_dir = self.get_backup_dir()
        target_backup = backup_dir / f"{self.target_package}_SF.upk"

        if target_backup.exists() and target_backup.stat().st_size > 10240:
            target_file = target_backup
            self.log(t("log_using_original_from_backup", "[info] Using original file for {name} from backup.").format(name=self.target_package))
        else:
            target_file = self.pkg_dir / f"{self.target_package}_SF.upk"

        orig_file = self.pkg_dir / f"{self.orig_package}_SF.upk"

        if not target_file.exists():
            raise FileNotFoundError(f"Arquivo do item alvo não encontrado:\n{target_file}")
        if not orig_file.exists():
            raise FileNotFoundError(f"Arquivo do item original não encontrado:\n{orig_file}")

        backup_dir.mkdir(parents=True, exist_ok=True)
        backup_path = backup_dir / f"{self.orig_package}_SF.upk"
        if not backup_path.exists() or backup_path.stat().st_size <= 10240:
            shutil.copy2(orig_file, backup_path)
            self.log(t("log_original_saved", "[backup] Original saved: {name}").format(name=backup_path.name))
        else:
            self.log(t("log_using_existing_backup", "[info] Using existing original backup."))

        return target_file, orig_file, backup_path

    def decrypt(self, target_file: Path, decrypted_path: Path) -> None:
        """
        Descriptografa o pacote alvo.
        Detecta automaticamente pacotes SeekFree multi-chunk e os descompacta
        de forma íntegra e sem perda de streams (Wwise, partículas, etc.).
        Para pacotes de chunk único ou legados, utiliza decrypt_upk como fallback.
        """
        self.log(t("log_decrypting", "[1/4] Decrypting {name}...").format(name=target_file.name))

        data = target_file.read_bytes()
        key = resolve_aes_key_bytes(self.target_aes)

        if len(data) < 128:
            self.is_multichunk = False
            decrypt_upk(str(target_file), self.target_aes, str(decrypted_path))
            return

        total_hdr_sz = struct.unpack_from("<i", data, 8)[0]
        folder_len = struct.unpack_from("<i", data, 12)[0]
        pos = 16 + (folder_len if folder_len > 0 else -folder_len * 2) + 4
        _, name_off, _, _, _, _, dep_off = struct.unpack_from("<iiiiiii", data, pos)

        enc_len = (total_hdr_sz - name_off + 15) & ~15
        if name_off + enc_len > len(data) or dep_off <= 0:
            self.is_multichunk = False
            decrypt_upk(str(target_file), self.target_aes, str(decrypted_path))
            return

        cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        dec_header = bytearray(cipher.decryptor().update(data[name_off : name_off + enc_len]))

        rel_dep = dep_off - name_off
        if rel_dep < 0 or rel_dep + 4 > len(dec_header):
            self.is_multichunk = False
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

        full_decrypted = bytearray(data[:name_off])
        full_decrypted.extend(dec_header[: total_hdr_sz - name_off])
        self.chunk_offsets_uncomp = []
        for chunk_data in uncomp_chunks:
            self.chunk_offsets_uncomp.append(len(full_decrypted))
            full_decrypted.extend(chunk_data)

        with open(decrypted_path, "wb") as f:
            f.write(full_decrypted)

    def read_equipped_names(self, backup_path: Path) -> list[str]:
        """Lê os FNames do pacote original no backup."""
        return get_package_names_from_file(backup_path, self.orig_aes)

    def patch_nametable(self, data: bytes, equipped_names: list[str]) -> bytes:
        """
        Aplica a substituição na tabela de nomes.
        Pode ser estendido/sobrescrito por cada motor especializado.
        """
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
        """Aplica cores customizadas nos shaders/materiais."""
        if self.rgb_color is None and self.rgb_color_flame is None:
            return data

        self.log(t("log_applying_rgb", "🎨 Applying custom RGB paint..."))
        r, g, b = None, None, None
        if self.rgb_color is not None:
            r, g, b = self.rgb_color
            r, g, b = r * self.rgb_intensity, g * self.rgb_intensity, b * self.rgb_intensity

        rf, gf, bf = None, None, None
        if self.rgb_color_flame is not None:
            rf, gf, bf = self.rgb_color_flame

        return patch_upk_colors(
            data,
            r=r, g=g, b=b, a=1.0 if r is not None else None,
            rf=rf, gf=gf, bf=bf, af=1.0 if rf is not None else None,
            item_name=self.target_name,
            is_boost=False
        )

    def encrypt(self, patched_path: Path, reenc_path: Path) -> None:
        """
        Re-criptografa o pacote modificado.
        Para pacotes multi-chunk, reconstrói os fluxos comprimidos zlib
        e a tabela SeekFree (stride 36 ou 24) com sincronização exata de bounds e offsets.
        Para pacotes normais, utiliza o encrypt_upk padronizado.
        """
        if not self.is_multichunk:
            self.log(t("log_recrypting", "[3/4] Re-encrypting..."))
            encrypt_upk(str(patched_path), self.orig_aes, str(reenc_path))
            return

        self.log(t("log_recrypting", "[3/4] Re-encrypting (Lossless Multi-Chunk UE3 Engine)..."))

        patched_data = patched_path.read_bytes()
        key = resolve_aes_key_bytes(self.orig_aes)

        total_hdr_sz = struct.unpack_from("<i", patched_data, 8)[0]
        folder_len = struct.unpack_from("<i", patched_data, 12)[0]
        pos = 16 + (folder_len if folder_len > 0 else -folder_len * 2) + 4
        _, name_off, _, _, _, _, dep_off = struct.unpack_from("<iiiiiii", patched_data, pos)

        delta = total_hdr_sz - self.orig_total_hdr_sz
        stride = self.chunk_stride

        mod_header = bytearray(patched_data[name_off:total_hdr_sz])
        num_chunks = len(self.chunk_metas)
        block_size = 131072
        comp_streams = []
        cur_comp_off = total_hdr_sz

        rel_dep = dep_off - name_off
        struct.pack_into("<i", mod_header, rel_dep, num_chunks)

        for i in range(num_chunks):
            start_pos = self.chunk_offsets_uncomp[i] + delta
            end_pos = (self.chunk_offsets_uncomp[i + 1] + delta) if i + 1 < num_chunks else len(patched_data)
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
            new_u_off = orig_u_off + delta
            if stride == 36:
                struct.pack_into("<QiQi12s", mod_header, entry_pos, new_u_off, tot_u, cur_comp_off, c_sz, b"\x00" * 12)
            else:
                struct.pack_into("<QiQi", mod_header, entry_pos, new_u_off, tot_u, cur_comp_off, c_sz)
            cur_comp_off += c_sz

        enc_block = bytearray(mod_header)
        if len(enc_block) % 16 != 0:
            enc_block.extend(b"\x00" * (16 - len(enc_block) % 16))

        cipher_enc = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
        enc_res = cipher_enc.encryptor().update(bytes(enc_block))

        out_data = bytearray(patched_data[:name_off])
        out_data.extend(enc_res[: total_hdr_sz - name_off])
        for s in comp_streams:
            out_data.extend(s)

        with open(reenc_path, "wb") as f:
            f.write(out_data)


    def validate(self, reenc_path: Path) -> dict:
        """
        Valida a integridade binária do pacote através do UE3PackageLoader.
        Garante que o jogo nunca receberá um pacote corrompido ou com ponteiro quebrado.
        """
        key_bytes = resolve_aes_key_bytes(self.orig_aes)
        report = UE3PackageLoader.validate_file(reenc_path, key_bytes)
        if not report["is_valid"]:
            err_msg = report.get("predicted_error") or "Falha de integridade estrutural no pacote UPK."
            self.log(f"❌ [ABORTADO] Validador UE3 detectou risco de crash: {err_msg}")
            raise RuntimeError(f"Swap abortado pelo Validador UE3 para prevenir crash do jogo: {err_msg}")

        self.log(t("log_validator_safe", "🛡️ [Validador UE3] Pacote 100% íntegro e seguro para o jogo!"))
        return report

    def install(self, reenc_path: Path, orig_file: Path) -> None:
        """Substituição segura e atômica do arquivo do jogo."""
        self.log(t("log_saving_to", "[4/4] Saving to {name}...").format(name=orig_file.name))
        temp_dest = orig_file.with_suffix(".tmp_swap")
        try:
            shutil.copy2(reenc_path, temp_dest)
            os.replace(temp_dest, orig_file)
        finally:
            if temp_dest.exists():
                try:
                    temp_dest.unlink()
                except Exception:
                    pass

    def execute(self) -> dict:
        """Executa o ciclo completo de swap isolado."""
        target_file, orig_file, backup_path = self.prepare_paths()

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp = Path(tmp_dir)
            decrypted_path = tmp / f"{self.target_package}_SF_decrypted.upk"
            patched_path = tmp / f"{self.orig_package}_SF_decrypted.upk"
            reenc_path = tmp / f"{self.orig_package}_SF.upk"

            # 1. Decriptar
            self.decrypt(target_file, decrypted_path)

            # 2. Ler em memória
            with open(decrypted_path, "rb") as f:
                data = io.BytesIO(f.read()).getvalue()

            # 3. Ler FNames do item equipado
            equipped_names = self.read_equipped_names(backup_path)

            # 4. Trocar tabela de nomes
            patched = self.patch_nametable(data, equipped_names)

            # 5. Aplicar cores
            patched = self.patch_colors(patched)

            # 6. Gravar pacote descriptografado modificado
            with open(patched_path, "wb") as f:
                f.write(patched)

            # 7. Re-criptografar
            self.encrypt(patched_path, reenc_path)

            # 8. Validar estruturalmente com o motor UE3
            val_report = self.validate(reenc_path)

            # 9. Instalar atomicamente no jogo
            self.install(reenc_path, orig_file)

            return val_report
